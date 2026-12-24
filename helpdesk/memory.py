"""Only user-supplied facts may persist. No provider output or repair note enters a slot."""

import json
import re
from dataclasses import dataclass
from time import time as now
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, insert, select, update
from sqlalchemy.orm import Session

from helpdesk.errors import DomainError
from helpdesk.schema import memory_slots as slots
from helpdesk.schema import ticket_events, tickets

Kind = Literal["profile", "context"]
REVISION = r"^(empty|[0-9a-f]{32})$"
Revision = Annotated[str, Field(pattern=REVISION)]
Active = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Code = Annotated[
    str, Field(min_length=2, max_length=24, pattern=r"^[a-zA-Z0-9]+(-[a-zA-Z0-9]+)*$")
]


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: Code

    @field_validator("device")
    @classmethod
    def identifier(cls, value):
        if (
            not re.search(r"[A-Za-z]", value)
            or not re.search(r"[0-9]", value)
            or re.search(r"[0-9]{8}", value)
        ):
            raise ValueError("Use an equipment code")
        return value.upper()


class Profile(Device):
    expected_revision: Revision
    area: Code | None = None
    days: int = Field(ge=1, le=90, strict=True)
    consent: bool = Field(strict=True)

    @field_validator("consent")
    @classmethod
    def confirmed(cls, value):
        if not value:
            raise ValueError("Explicit consent required")
        return value

    @field_validator("area")
    @classmethod
    def area_code(cls, value):
        if value is None:
            return None
        if len(value) > 12 or re.search(r"[0-9]{8}", value):
            raise ValueError("Use a short site code")
        return value.upper()


class MemoryUse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    profile_revision: Active | None = None
    keep_revision: Revision | None = None
    resume_revision: Active | None = None

    @model_validator(mode="after")
    def meaningful(self):
        if self.keep_revision and self.resume_revision:
            raise ValueError("Choose either a new or ongoing clarification")
        if not (self.profile_revision or self.keep_revision or self.resume_revision):
            raise ValueError("No memory selected")
        return self


@dataclass(frozen=True)
class Plan:
    choice: MemoryUse
    parts: list[str]
    message: str


def _key(user, kind):
    return {"owner_id": user["id"], "team_id": user["team_id"], "kind": kind}


def _match(key):
    return and_(*(slots.c[k] == v for k, v in key.items()))


def _get(session, user, kind, lock=False):
    query = select(slots).where(_match(_key(user, kind)))
    row = session.execute(query.with_for_update() if lock else query).mappings().first()
    if row is None:
        return {"revision": "empty", "value": None, "expires_at": None}
    active = row["expires_at"] is not None and row["expires_at"] > now()
    return {
        "revision": row["revision"],
        "value": json.loads(row["payload"]) if active else None,
        "expires_at": row["expires_at"] if active else None,
    }


def _checked(session, user, kind, expected, *, active=None, lock=False):
    row = _get(session, user, kind, lock)
    if row["revision"] != expected or (
        active is not None and active != (row["value"] is not None)
    ):
        raise DomainError(409, "MEMORY_CHANGED")
    return row


def _put(session, user, kind, revision, value=None, expires=None):
    # Callers hold the user row (or a SQLite write lock), including first insert.
    key = _key(user, kind)
    changes = {
        "revision": uuid4().hex,
        "payload": json.dumps(value, ensure_ascii=False) if value is not None else None,
        "expires_at": expires,
    }
    if revision == "empty":
        session.execute(insert(slots).values(**key, **changes))
    else:
        result = session.execute(
            update(slots)
            .where(_match(key), slots.c.revision == revision)
            .values(**changes)
        )
        if result.rowcount != 1:
            raise DomainError(409, "MEMORY_CHANGED")
    return {"revision": changes["revision"], "value": value, "expires_at": expires}


def _check_use(session, user, choice, *, lock):
    profile = pending = None
    if choice.profile_revision:
        profile = _checked(
            session, user, "profile", choice.profile_revision, active=True, lock=lock
        )["value"]
    if choice.resume_revision or choice.keep_revision:
        pending = _checked(
            session,
            user,
            "context",
            choice.resume_revision or choice.keep_revision,
            active=bool(choice.resume_revision),
            lock=lock,
        )
    return profile, pending


def finish(session, user, plan, *, drafted, blocked=False):
    """Run in the draft transaction. Rollback restores pending context as well."""
    choice = plan.choice
    _, pending = _check_use(session, user, choice, lock=True)
    if drafted and choice.resume_revision:
        pending = _put(session, user, "context", choice.resume_revision)
    elif blocked and pending:
        pending = _put(
            session,
            user,
            "context",
            pending["revision"],
            plan.parts,
            pending["expires_at"] or now() + 1800,
        )
    return pending["revision"] if pending and pending["value"] else None


class MemoryStore:
    def __init__(self, store):
        self.store = store

    def _owner(self, session, actor, version):
        return self.store._user(
            session,
            actor["id"],
            expected_scope=(actor["team_id"], actor["role"]),
            session_version=version,
        )

    def read(self, actor, version):
        with self.store._write() as session:
            user = self._owner(session, actor, version)
            return {kind: _get(session, user, kind) for kind in ("profile", "context")}

    def save(self, actor, version, profile):
        with self.store._write() as session:
            user = self._owner(session, actor, version)
            _checked(session, user, "profile", profile.expected_revision, lock=True)
            return _put(
                session,
                user,
                "profile",
                profile.expected_revision,
                {"device": profile.device, "area": profile.area},
                now() + profile.days * 86400,
            )

    def clear(self, actor, version, kind, revision):
        with self.store._write() as session:
            user = self._owner(session, actor, version)
            _checked(session, user, kind, revision, lock=True)
            return _put(session, user, kind, revision)

    def prepare(self, uid, scope, version, choice, message):
        # No locks survive inference. Every dependency is re-read on completion.
        with Session(self.store.engine) as session:
            user = self.store._user(
                session, uid, expected_scope=scope, session_version=version
            )
            profile, pending = _check_use(session, user, choice, lock=False)
        parts = [*(pending["value"] if choice.resume_revision else []), message]
        message = "\n补充：".join(parts)
        if profile:
            # Do not silently mix a saved model with a different model in the incident.
            codes = re.findall(
                r"(?<![A-Z0-9-])[A-Z]{1,8}-?[0-9]{2,7}(?:-?[A-Z0-9]+)?(?![A-Z0-9-])",
                message.upper(),
            )
            if any(
                code not in {profile["device"], profile["area"]}
                and not re.fullmatch(r"(?:E|ERR)[0-9]+", code)
                for code in codes
            ):
                raise DomainError(409, "MEMORY_DEVICE_CONFLICT")
            details = "本次选用设备 " + profile["device"]
            if profile["area"]:
                details += "，位置 " + profile["area"]
            message = details + "。\n" + message
        if len(parts) > 5 or len(message) > 8000:
            raise DomainError(422, "MEMORY_CONTEXT_LIMIT")
        return Plan(choice, parts, message)

    def no_draft(self, uid, scope, version, plan, blocked):
        with self.store._write() as session:
            user = self.store._user(
                session, uid, expected_scope=scope, session_version=version
            )
            return (
                finish(session, user, plan, drafted=False, blocked=blocked)
                if plan
                else None
            )

    def repairs(self, actor, version, device):
        """Inspect up to 100 recent resolutions. Return at most three outside the prompt."""
        pattern = re.compile(
            r"(?<![0-9A-Za-z-])" + re.escape(device) + r"(?![0-9A-Za-z-])",
            re.IGNORECASE | re.ASCII,
        )
        with Session(self.store.engine) as session:
            user = self._owner(session, actor, version)
            query = (
                select(
                    tickets.c.id,
                    tickets.c.title,
                    tickets.c.description,
                    tickets.c.version,
                    ticket_events.c.note,
                )
                .join(
                    ticket_events,
                    and_(
                        ticket_events.c.ticket_id == tickets.c.id,
                        ticket_events.c.version == tickets.c.version,
                    ),
                )
                .where(
                    tickets.c.team_id == user["team_id"],
                    tickets.c.requester_id == user["id"],
                    tickets.c.status == "resolved",
                    ticket_events.c.kind == "resolved",
                )
                .order_by(tickets.c.created_at.desc(), tickets.c.id.desc())
                .limit(100)
            )
            items = []
            for row in session.execute(query):
                if pattern.search(row.title) or pattern.search(row.description):
                    items.append(
                        {
                            "ticket_id": row.id,
                            "title": row.title,
                            "version": row.version,
                            "note": row.note,
                        }
                    )
                    if len(items) == 3:
                        break
            return {"items": items}

    def purge(self, limit):
        with self.store._write() as session:
            query = (
                select(
                    slots.c.owner_id, slots.c.team_id, slots.c.kind, slots.c.revision
                )
                .where(slots.c.expires_at <= now())
                .order_by(
                    slots.c.expires_at, slots.c.owner_id, slots.c.team_id, slots.c.kind
                )
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            victims = session.execute(query).mappings().all()
            for row in victims:
                # Preserve the last revision even if an expired row was read just before cleanup.
                session.execute(
                    update(slots)
                    .where(_match(row))
                    .values(payload=None, expires_at=None)
                )
            return len(victims)
