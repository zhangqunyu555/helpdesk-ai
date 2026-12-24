"""Short SQL transactions for identities, scoped data and reliable ticket creation."""

import base64
import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from uuid import uuid4

from pwdlib import PasswordHash
from sqlalchemy import (
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    case,
    create_engine,
    event,
    false,
    func,
    insert,
    inspect,
    or_,
    select,
    update,
)
from sqlalchemy import (
    text as sql_text,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from helpdesk.observability import request_id


class DomainError(Exception):
    def __init__(self, status_code: int, code: str):
        self.status_code = status_code
        self.code = code
        super().__init__(code)


metadata = MetaData()
users = Table(
    "users",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("username", String(80), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("team_id", String(32), nullable=False),
    Column("role", String(16), nullable=False),
    Column("session_version", Integer, server_default="1", nullable=False),
    Column("is_demo", Boolean, server_default=false(), nullable=False),
)
drafts = Table(
    "drafts",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("owner_id", String(32), ForeignKey("users.id"), nullable=False),
    Column("team_id", String(32), nullable=False),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("ticket_id", String(32)),
    Column("confirmed_version", Integer),
    Column("updated_at", String(40), nullable=False, server_default=""),
)
Index(
    "ix_drafts_owner_updated",
    drafts.c.team_id,
    drafts.c.owner_id,
    drafts.c.updated_at,
    drafts.c.id,
)
tickets = Table(
    "tickets",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team_id", String(32), nullable=False, index=True),
    Column("requester_id", String(32), ForeignKey("users.id"), nullable=False),
    Column(
        "assignee_id", String(32), ForeignKey("users.id", name="fk_ticket_assignee")
    ),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("version", Integer, nullable=False),
    Column("source_draft_id", String(32), ForeignKey("drafts.id"), unique=True),
    Column("created_at", String(40), nullable=False),
)
Index(
    "ix_tickets_queue",
    tickets.c.team_id,
    tickets.c.assignee_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)
ticket_events = Table(
    "ticket_events",
    metadata,
    Column("ticket_id", String(32), ForeignKey("tickets.id"), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("kind", String(20), nullable=False),
    Column("actor_id", String(32), ForeignKey("users.id"), nullable=False),
    Column("actor", String(80), nullable=False),
    Column("note", Text, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("request_id", String(32)),
)

receipts = Table(
    "receipts",
    metadata,
    Column("user_id", String(32), ForeignKey("users.id"), primary_key=True),
    Column(
        "key",
        String(128).with_variant(String(128, collation="utf8mb4_bin"), "mysql"),
        primary_key=True,
    ),
    Column("fingerprint", String(64), nullable=False),
    Column("ticket_id", String(32), ForeignKey("tickets.id"), nullable=False),
)
documents = Table(
    "documents",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("title", String(200), nullable=False),
    Column("text", Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False),
    Column("team_id", String(32)),
    Column("is_current", Boolean, nullable=False),
)


# Both pagination filters match a leftmost index prefix; id breaks timestamp ties.
Index("ix_tickets_team_created", tickets.c.team_id, tickets.c.created_at, tickets.c.id)
Index(
    "ix_tickets_owner_created",
    tickets.c.team_id,
    tickets.c.requester_id,
    tickets.c.created_at,
    tickets.c.id,
)
Index(
    "ix_tickets_team_status_created",
    tickets.c.team_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)
Index(
    "ix_tickets_owner_status_created",
    tickets.c.team_id,
    tickets.c.requester_id,
    tickets.c.status,
    tickets.c.created_at,
    tickets.c.id,
)

document_heads = Table(
    "document_heads",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("team_id", String(32), nullable=False),
    Column("latest_submitted", Integer, nullable=False),
)
jobs = Table(
    "document_jobs",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("team_id", String(32), nullable=False),
    Column("submitted_by", String(32), ForeignKey("users.id"), nullable=False),
    Column("doc_id", String(64), ForeignKey("document_heads.id"), nullable=False),
    Column("doc_version", Integer, nullable=False),
    Column("title", String(200), nullable=False),
    Column("text", Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False),
    Column("status", String(20), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("error_code", String(64)),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)
Index("ix_jobs_team_created", jobs.c.team_id, jobs.c.created_at, jobs.c.id)
outbox = Table(
    "outbox",
    metadata,
    Column("id", String(32), ForeignKey("document_jobs.id"), primary_key=True),
    Column("generation", Integer, nullable=False),
    Column("published_at", String(40)),
    Column("available_at", Float, nullable=False),
)
Index("ix_outbox_pending", outbox.c.published_at, outbox.c.available_at)


draft_evidence = Table(
    "draft_evidence",
    metadata,
    Column("draft_id", String(32), ForeignKey("drafts.id"), primary_key=True),
    Column("draft_version", Integer, primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("source_type", String(16), nullable=False),
    Column("source_id", String(64), nullable=False),
    Column("version", Integer, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("quote_length", Integer, nullable=False),
    Column("quote_digest", String(64), nullable=False),
)

SCHEMA_REVISION = "006_draft_evidence"


@lru_cache(maxsize=1)
def _dummy_hash():
    return PasswordHash.recommended().hash(uuid4().hex)


class Store:
    def __init__(self, database_url: str, *, initialize=True):
        self.managed = not initialize
        self.password_hash = PasswordHash.recommended()
        options = {"pool_pre_ping": True, "hide_parameters": True}
        if database_url.startswith("sqlite"):
            options["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if database_url in ("sqlite://", "sqlite:///:memory:"):
                options["poolclass"] = StaticPool
        elif database_url.startswith("mysql"):
            # Read results committed while waiting for another transaction's lock.
            options.update(
                isolation_level="READ COMMITTED",
                pool_timeout=3,
                pool_recycle=1200,
                connect_args={
                    "connect_timeout": 3,
                    "read_timeout": 8,
                    "write_timeout": 8,
                },
            )
        self.engine = create_engine(database_url, **options)
        if self.engine.dialect.name == "sqlite":

            @event.listens_for(self.engine, "connect")
            def configure_sqlite(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")

        if not initialize:
            return
        metadata.create_all(self.engine)
        required = {"is_demo", "session_version"}
        if not required.issubset(
            {c["name"] for c in inspect(self.engine).get_columns("users")}
        ) or "assignee_id" not in {
            c["name"] for c in inspect(self.engine).get_columns("tickets")
        }:
            raise RuntimeError(
                "Older schema detected. Back up and run alembic upgrade head first."
            )
        if "updated_at" not in {
            c["name"] for c in inspect(self.engine).get_columns("drafts")
        }:
            # Older standalone demos used create_all without an Alembic version.
            # Add only the missing column. Never assign a made-up date to old records.
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE drafts ADD COLUMN updated_at VARCHAR(40) NOT NULL DEFAULT ''"
                )
        for index in drafts.indexes:
            index.create(self.engine, checkfirst=True)
        # v0.1 databases already have tickets: create_all does not add new indexes.
        for index in tickets.indexes:
            index.create(self.engine, checkfirst=True)

    def ready(self):
        try:
            with self.engine.connect() as c:
                if not self.managed:
                    return c.scalar(sql_text("SELECT 1")) == 1
                current = (
                    c.execute(sql_text("SELECT version_num FROM alembic_version"))
                    .scalars()
                    .all()
                )
                return (
                    current == [SCHEMA_REVISION]
                    and c.scalar(
                        select(users.c.id).where(users.c.is_demo.is_(True)).limit(1)
                    )
                    is None
                )
        except SQLAlchemyError:
            return False

    @contextmanager
    def _write(self):
        with Session(self.engine) as session, session.begin():
            if self.engine.dialect.name == "sqlite":
                # Database-level serialization also works across processes.
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session

    def _user(
        self, session, user_id, *, expected_scope=None, lock=False, session_version=None
    ):
        query = select(users).where(users.c.id == user_id)
        if lock or expected_scope is not None:
            # A role change must serialize with the final short AI write.
            query = query.with_for_update()
        row = session.execute(query).mappings().first()
        if (
            row is None
            or (self.managed and row["is_demo"])
            or (
                session_version is not None
                and session_version != row["session_version"]
            )
        ):
            raise DomainError(401, "UNAUTHENTICATED")
        if (
            expected_scope is not None
            and (row["team_id"], row["role"]) != expected_scope
        ):
            raise DomainError(403, "AI_SCOPE_CHANGED")
        return {key: row[key] for key in ("id", "username", "team_id", "role")}

    @staticmethod
    def _content(title, description):
        if not isinstance(title, str) or not isinstance(description, str):
            raise DomainError(422, "INVALID_CONTENT")
        title, description = title.strip(), description.strip()
        if not title or len(title) > 120 or not description or len(description) > 8000:
            raise DomainError(422, "INVALID_CONTENT")
        return title, description

    @staticmethod
    def _version(version):
        if type(version) is not int or version < 1:
            raise DomainError(422, "INVALID_VERSION")

    @staticmethod
    def _fingerprint(key, payload):
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise DomainError(422, "INVALID_IDEMPOTENCY_KEY")
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    @staticmethod
    def _ticket_filter(user):
        scope = tickets.c.team_id == user["team_id"]
        if user["role"] != "agent":
            scope &= tickets.c.requester_id == user["id"]
        return scope

    def _ticket(self, session, user, ticket_id):
        row = (
            session.execute(
                select(tickets).where(
                    tickets.c.id == ticket_id, self._ticket_filter(user)
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise DomainError(404, "TICKET_NOT_FOUND")
        return dict(row)

    @staticmethod
    def _draft(session, user, draft_id, lock=False):
        query = select(drafts).where(
            drafts.c.id == draft_id,
            drafts.c.owner_id == user["id"],
            drafts.c.team_id == user["team_id"],
        )
        if lock:
            query = query.with_for_update()
        row = session.execute(query).mappings().first()
        if row is None:
            raise DomainError(404, "DRAFT_NOT_FOUND")
        return dict(row)

    def _replay(self, session, user, key, fingerprint):
        receipt = (
            session.execute(
                select(receipts).where(
                    receipts.c.user_id == user["id"], receipts.c.key == key
                )
            )
            .mappings()
            .first()
        )
        if receipt is None:
            return None
        if receipt["fingerprint"] != fingerprint:
            raise DomainError(409, "IDEMPOTENCY_KEY_REUSED")
        # A receipt never replaces current authorization checks.
        return self._ticket(session, user, receipt["ticket_id"])

    def _recover_receipt(self, user_id, key, fingerprint, error):
        # A concurrent transaction may have won the unique receipt insertion.
        with Session(self.engine) as session:
            user = self._user(session, user_id)
            ticket = self._replay(session, user, key, fingerprint)
            if ticket is not None:
                return ticket, False
        raise error

    @staticmethod
    def _new_ticket(user, title, description, draft_id=None):
        return {
            "id": uuid4().hex,
            "team_id": user["team_id"],
            "requester_id": user["id"],
            "assignee_id": None,
            "title": title,
            "description": description,
            "status": "open",
            "version": 1,
            "source_draft_id": draft_id,
            "created_at": datetime.now(UTC).isoformat(),
        }

    def seed_demo(self, password: str):
        if self.managed:
            raise RuntimeError("Demo seeding disabled on managed databases")
        if not isinstance(password, str) or len(password) < 8:
            raise DomainError(422, "DEMO_PASSWORD_TOO_SHORT")
        accounts = [
            ("alpha-user", "alpha", "requester"),
            ("alpha-peer", "alpha", "requester"),
            ("alpha-agent", "alpha", "agent"),
            ("alpha-backup", "alpha", "agent"),
            ("beta-user", "beta", "requester"),
            ("beta-agent", "beta", "agent"),
        ]
        samples = [
            (
                "public-safety",
                "设备安全检查（合成资料）",
                None,
                (
                    "# 设备安全检查\n出现冒烟、焦味、漏电或电池鼓包时，立即停止使用，"
                    "在安全条件下断电并联系处理人员。不要自行拆机。记录设备编号、"
                    "故障现象、发生时间和已尝试操作。"
                ),
            ),
            (
                "alpha-network",
                "Alpha 团队网络排查（合成资料）",
                "alpha",
                (
                    "# Alpha 设备网络\n适用型号 A100。无法联网时先检查网络指示灯，"
                    "记录错误码，确认连接的是 Alpha-Lab 网络。可以重启设备一次。"
                    "仍失败则提交工单，附设备编号、发生时间及错误码；不要恢复出厂设置。"
                ),
            ),
            (
                "beta-printer",
                "Beta 团队打印设备（合成资料）",
                "beta",
                (
                    "# Beta 打印设备\n适用型号 B200。卡纸时先暂停打印并断电，"
                    "按面板指示打开维护盖，小心取出松动纸张；不要强拉卡住的部件。"
                    "记录设备编号与错误码，仍异常则联系 Beta 处理人员。"
                ),
            ),
        ]
        with self._write() as session:
            password_hash = None
            for username, team_id, role in accounts:
                exists = session.scalar(
                    select(users.c.id).where(users.c.username == username)
                )
                if exists is None:
                    if password_hash is None:
                        password_hash = self.password_hash.hash(password)
                    session.execute(
                        insert(users).values(
                            id=uuid4().hex,
                            username=username,
                            team_id=team_id,
                            role=role,
                            password_hash=password_hash,
                            is_demo=True,
                        )
                    )
            for document_id, title, team_id, text in samples:
                exists = session.scalar(
                    select(documents.c.id).where(documents.c.id == document_id)
                )
                if exists is None:
                    session.execute(
                        insert(documents).values(
                            id=document_id,
                            title=title,
                            text=text,
                            team_id=team_id,
                            version=1,
                            is_current=True,
                        )
                    )

    def authenticate(self, username, password, *, with_version=False):
        with Session(self.engine) as session:
            row = (
                session.execute(select(users).where(users.c.username == username))
                .mappings()
                .first()
            )
        # Release the DB connection before spending CPU and RAM on Argon2.
        digest = row["password_hash"] if row else _dummy_hash()
        if (
            not self.password_hash.verify(password, digest)
            or not row
            or (self.managed and row["is_demo"])
        ):
            return None
        user = {k: row[k] for k in ("id", "username", "team_id", "role")}
        return (user, row["session_version"]) if with_version else user

    def get_user(self, user_id, *, session_version=None):
        with Session(self.engine) as session:
            try:
                return self._user(session, user_id, session_version=session_version)
            except DomainError:
                return None

    def list_tickets(self, uid):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            return [
                dict(row)
                for row in session.execute(
                    select(tickets)
                    .where(self._ticket_filter(user))
                    .order_by(tickets.c.created_at.desc(), tickets.c.id)
                ).mappings()
            ]

    def get_ticket(self, uid, tid):
        with Session(self.engine) as session:
            return self._ticket(session, self._user(session, uid), tid)

    @staticmethod
    def _record(session, user, ticket, kind, note=""):
        # (ticket, version) identifies a single durable change. A replay is not a change.
        session.execute(
            insert(ticket_events).values(
                ticket_id=ticket["id"],
                version=ticket["version"],
                kind=kind,
                actor_id=user["id"],
                actor=user["username"],
                note=note,
                created_at=ticket["created_at"]
                if kind == "created"
                else datetime.now(UTC).isoformat(),
                request_id=request_id.get() or None,
            )
        )

    def _insert_ticket(self, session, user, ticket):
        session.execute(insert(tickets).values(**ticket))
        self._record(session, user, ticket, "created")

    def timeline(self, uid, tid):
        with Session(self.engine) as session:
            ticket = self._ticket(session, self._user(session, uid), tid)
            # READ COMMITTED can observe a later write between these two reads.
            # Limit to the visible snapshot instead of mixing versions.
            query = (
                select(ticket_events)
                .where(
                    ticket_events.c.ticket_id == tid,
                    ticket_events.c.version <= ticket["version"],
                )
                .order_by(ticket_events.c.version)
            )
            return {
                "ticket": ticket,
                "events": [dict(row) for row in session.execute(query).mappings()],
            }

    def ticket_summary(self, uid):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            counts = {"open": 0, "in_progress": 0, "resolved": 0, "mine": 0}
            query = (
                select(
                    tickets.c.status,
                    func.count(),
                    func.sum(case((tickets.c.assignee_id == uid, 1), else_=0)),
                )
                .where(self._ticket_filter(user))
                .group_by(tickets.c.status)
            )
            for state, total, mine in session.execute(query):
                counts[state] = total
                if state == "in_progress" and user["role"] == "agent":
                    counts["mine"] = int(mine)
            return counts

    def create_ticket(self, uid, title, description, key):
        title, description = self._content(title, description)
        fingerprint = self._fingerprint(
            key,
            {
                "operation": "create_ticket",
                "title": title,
                "description": description,
            },
        )
        try:
            with self._write() as session:
                user = self._user(session, uid)
                existing = self._replay(session, user, key, fingerprint)
                if existing is not None:
                    return existing, False
                ticket = self._new_ticket(user, title, description)
                self._insert_ticket(session, user, ticket)
                session.execute(
                    insert(receipts).values(
                        user_id=uid,
                        key=key,
                        fingerprint=fingerprint,
                        ticket_id=ticket["id"],
                    )
                )
                return ticket, True
        except IntegrityError as error:
            return self._recover_receipt(uid, key, fingerprint, error)

    @staticmethod
    def _transition(user, ticket, status):
        """Return the event and new assignee, or reject a forbidden transition."""
        uid, state, owner = user["id"], ticket["status"], ticket["assignee_id"]
        if state == "resolved" and status == "open" and uid == ticket["requester_id"]:
            return "reopened", None
        if user["role"] != "agent":
            raise DomainError(403, "AGENT_REQUIRED")
        if state == "in_progress" and owner is not None and owner != uid:
            raise DomainError(403, "NOT_ASSIGNEE")
        if status == "in_progress" and (
            state == "open" or (state == "in_progress" and owner is None)
        ):
            # A ticket carried over from before assignment tracking needs a claim.
            return "claimed", uid
        if status == state:
            return None, owner
        if state == "in_progress" and owner == uid:
            if status == "open":
                return "released", None
            if status == "resolved":
                return "resolved", uid
        raise DomainError(409, "INVALID_STATUS_TRANSITION")

    def update_ticket(self, uid, tid, status, expected_version, note=""):
        self._version(expected_version)
        if status not in ("open", "in_progress", "resolved"):
            raise DomainError(422, "INVALID_STATUS")
        if not isinstance(note, str) or len(note.strip()) > 1200:
            raise DomainError(422, "INVALID_NOTE")
        note = note.strip()
        with self._write() as session:
            user = self._user(session, uid, lock=True)
            ticket = self._ticket(session, user, tid)
            if ticket["version"] != expected_version:
                raise DomainError(409, "VERSION_CONFLICT")
            kind, owner = self._transition(user, ticket, status)
            if not kind:
                if note:
                    raise DomainError(409, "NO_STATUS_CHANGE")
                return ticket
            if kind in ("resolved", "reopened", "released") and not note:
                raise DomainError(422, "NOTE_REQUIRED")
            changed = session.execute(
                update(tickets)
                .where(
                    tickets.c.id == tid,
                    tickets.c.version == expected_version,
                    self._ticket_filter(user),
                )
                .values(status=status, version=expected_version + 1, assignee_id=owner)
            )
            if changed.rowcount != 1:
                raise DomainError(409, "VERSION_CONFLICT")
            current = self._ticket(session, user, tid)
            self._record(session, user, current, kind, note)
            return current

    def _source(self, session, user, item, lock):
        """Read a current, authorized version. Shared locks cover the short write only."""
        if item["source_type"] == "document":
            statement = select(documents.c.title, documents.c.text).where(
                documents.c.id == item["source_id"],
                documents.c.version == item["version"],
                documents.c.is_current.is_(True),
                or_(
                    documents.c.team_id.is_(None),
                    documents.c.team_id == user["team_id"],
                ),
            )
        elif item["source_type"] == "ticket":
            statement = select(tickets.c.title, tickets.c.description).where(
                tickets.c.id == item["source_id"],
                tickets.c.version == item["version"],
                self._ticket_filter(user),
            )
        else:
            return None
        if lock:
            statement = statement.with_for_update(read=True)
        return session.execute(statement).first()

    def _save_evidence(self, session, user, draft, citations):
        for position, ref in enumerate(citations):
            row = self._source(session, user, ref, lock=True)
            quote = ref["quote"]
            if not row or not quote or quote not in row[1]:
                raise DomainError(409, "AI_SOURCE_CHANGED")
            session.execute(
                insert(draft_evidence).values(
                    draft_id=draft["id"],
                    draft_version=draft["version"],
                    position=position,
                    source_type=ref["source_type"],
                    source_id=ref["source_id"],
                    version=ref["version"],
                    start_offset=row[1].index(quote),
                    quote_length=len(quote),
                    quote_digest=hashlib.sha256(quote.encode()).hexdigest(),
                )
            )

    def _evidence(self, session, user, draft, *, require_current=False):
        refs = (
            session.execute(
                select(draft_evidence)
                .where(
                    draft_evidence.c.draft_id == draft["id"],
                    draft_evidence.c.draft_version == draft["version"],
                )
                .order_by(draft_evidence.c.position)
            )
            .mappings()
            .all()
        )
        items = []
        for ref in refs:
            source = self._source(session, user, ref, lock=require_current)
            start = ref["start_offset"]
            quote = source[1][start : start + ref["quote_length"]] if source else ""
            if (
                not quote
                or hashlib.sha256(quote.encode()).hexdigest() != ref["quote_digest"]
            ):
                if require_current:
                    raise DomainError(409, "AI_SOURCE_CHANGED")
                # Don't reveal identifiers, titles or quotes after access changes.
                items.append({"current": False})
            else:
                items.append(
                    {
                        "current": True,
                        "source_type": ref["source_type"],
                        "source_id": ref["source_id"],
                        "version": ref["version"],
                        "title": source[0],
                        "quote": quote,
                    }
                )
        return {"version": draft["version"], "items": items}

    def draft_evidence(self, uid, did):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            return self._evidence(session, user, self._draft(session, user, did))

    def create_draft(
        self, uid, title, description, *, expected_scope=None, citations=()
    ):
        title, description = self._content(title, description)
        with self._write() as session:
            user = self._user(session, uid, expected_scope=expected_scope)
            draft = {
                "id": uuid4().hex,
                "owner_id": uid,
                "team_id": user["team_id"],
                "title": title,
                "description": description,
                "version": 1,
                "status": "editable",
                "ticket_id": None,
                "confirmed_version": None,
                "updated_at": datetime.now(UTC).isoformat(timespec="microseconds"),
            }
            session.execute(insert(drafts).values(**draft))
            self._save_evidence(session, user, draft, citations)
            return draft

    def get_draft(self, uid, did):
        with Session(self.engine) as session:
            return self._draft(session, self._user(session, uid), did)

    def update_draft(
        self,
        uid,
        did,
        title,
        description,
        expected_version,
        *,
        expected_scope=None,
        citations=(),
    ):
        title, description = self._content(title, description)
        self._version(expected_version)
        with self._write() as session:
            user = self._user(session, uid, expected_scope=expected_scope)
            draft = self._draft(session, user, did, lock=True)
            if draft["status"] != "editable":
                raise DomainError(409, "DRAFT_ALREADY_CONFIRMED")
            if draft["version"] != expected_version:
                raise DomainError(409, "VERSION_CONFLICT")
            changed = session.execute(
                update(drafts)
                .where(
                    drafts.c.id == did,
                    drafts.c.version == expected_version,
                    drafts.c.status == "editable",
                )
                .values(
                    title=title,
                    description=description,
                    version=expected_version + 1,
                    updated_at=datetime.now(UTC).isoformat(timespec="microseconds"),
                )
            )
            if changed.rowcount != 1:
                raise DomainError(409, "VERSION_CONFLICT")
            updated = self._draft(session, user, did)
            self._save_evidence(session, user, updated, citations)
            return updated

    def confirm_draft(self, uid, did, expected_version, key):
        self._version(expected_version)
        fingerprint = self._fingerprint(
            key,
            {
                "operation": "confirm_draft",
                "draft_id": did,
                "version": expected_version,
            },
        )
        try:
            with self._write() as session:
                user = self._user(session, uid)
                existing = self._replay(session, user, key, fingerprint)
                if existing is not None:
                    return existing, False
                draft = self._draft(session, user, did, lock=True)
                if draft["status"] == "confirmed":
                    if draft["confirmed_version"] != expected_version:
                        raise DomainError(409, "VERSION_CONFLICT")
                    ticket = self._ticket(session, user, draft["ticket_id"])
                    created = False
                else:
                    if draft["version"] != expected_version:
                        raise DomainError(409, "VERSION_CONFLICT")
                    self._evidence(session, user, draft, require_current=True)
                    ticket = self._new_ticket(
                        user, draft["title"], draft["description"], did
                    )
                    changed = session.execute(
                        update(drafts)
                        .where(
                            drafts.c.id == did,
                            drafts.c.version == expected_version,
                            drafts.c.status == "editable",
                        )
                        .values(
                            status="confirmed",
                            ticket_id=ticket["id"],
                            confirmed_version=expected_version,
                            updated_at=datetime.now(UTC).isoformat(
                                timespec="microseconds"
                            ),
                            version=expected_version + 1,
                        )
                    )
                    if changed.rowcount != 1:
                        raise DomainError(409, "VERSION_CONFLICT")
                    self._insert_ticket(session, user, ticket)
                    created = True
                session.execute(
                    insert(receipts).values(
                        user_id=uid,
                        key=key,
                        fingerprint=fingerprint,
                        ticket_id=ticket["id"],
                    )
                )
                return ticket, created
        except IntegrityError as error:
            return self._recover_receipt(uid, key, fingerprint, error)

    @staticmethod
    def _catalog(user, *, body=False):
        c = documents.c
        writable = case(
            (c.team_id == user["team_id"], user["role"] == "agent"), else_=False
        )
        query = select(c.id, c.title, c.version, writable.label("can_edit")).where(
            c.is_current.is_(True),
            or_(c.team_id.is_(None), c.team_id == user["team_id"]),
        )
        return query.add_columns(c.text) if body else query

    def manuals(self, uid, q, after, limit):
        with Session(self.engine) as session:
            query = self._catalog(self._user(session, uid))
            if q.strip():
                query = query.where(
                    documents.c.title.contains(q.strip(), autoescape=True)
                )
            if after:
                query = query.where(documents.c.id > after)
            rows = (
                session.execute(query.order_by(documents.c.id).limit(limit + 1))
                .mappings()
                .all()
            )
            return {
                "items": [dict(row) for row in rows[:limit]],
                "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
            }

    def manual(self, uid, document_id):
        with Session(self.engine) as session:
            query = self._catalog(self._user(session, uid), body=True).where(
                documents.c.id == document_id
            )
            row = session.execute(query).mappings().first()
            if not row:
                raise DomainError(404, "DOCUMENT_NOT_FOUND")
            return dict(row)

    def list_documents(self, uid):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            return [
                dict(row)
                for row in session.execute(
                    select(
                        documents.c.id,
                        documents.c.title,
                        documents.c.text,
                        documents.c.version,
                    )
                    .where(
                        documents.c.is_current.is_(True),
                        or_(
                            documents.c.team_id.is_(None),
                            documents.c.team_id == user["team_id"],
                        ),
                    )
                    .order_by(documents.c.id)
                ).mappings()
            ]

    @staticmethod
    def _page(session, query, timestamp, identifier, limit, cursor):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise DomainError(422, "INVALID_PAGE_LIMIT")
        if cursor:
            try:
                if len(cursor) > 512:
                    raise ValueError("cursor too long")
                boundary = json.loads(
                    base64.b64decode(cursor, altchars=b"-_", validate=True)
                )
                if not (
                    isinstance(boundary, list)
                    and len(boundary) == 2
                    and all(
                        isinstance(value, str) and len(value) <= 64
                        for value in boundary
                    )
                    and boundary[1]
                ):
                    raise ValueError("invalid cursor")
            except (ValueError, TypeError, UnicodeError):
                raise DomainError(422, "INVALID_CURSOR") from None
            stamp, last_id = boundary
            query = query.where(
                or_(timestamp < stamp, and_(timestamp == stamp, identifier < last_id))
            )
        rows = (
            session.execute(
                query.order_by(timestamp.desc(), identifier.desc()).limit(limit + 1)
            )
            .mappings()
            .all()
        )
        items = [dict(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = base64.urlsafe_b64encode(
                json.dumps(
                    [items[-1][timestamp.name], items[-1][identifier.name]]
                ).encode()
            ).decode()
        return {"items": items, "next_cursor": next_cursor}

    def page_tickets(
        self, uid, limit=20, cursor=None, status=None, *, mine=False, q=""
    ):
        if status is not None and status not in ("open", "in_progress", "resolved"):
            raise DomainError(422, "INVALID_STATUS")
        with Session(self.engine) as session:
            user = self._user(session, uid)
            query = select(tickets).where(self._ticket_filter(user))
            if mine:
                if user["role"] != "agent":
                    raise DomainError(403, "AGENT_REQUIRED")
                query = query.where(
                    tickets.c.assignee_id == uid, tickets.c.status == "in_progress"
                )
            if q.strip():
                term = q.strip()
                query = query.where(
                    or_(
                        tickets.c.id.startswith(term, autoescape=True),
                        tickets.c.title.contains(term, autoescape=True),
                        tickets.c.description.contains(term, autoescape=True),
                    )
                )
            if status is not None:
                query = query.where(tickets.c.status == status)
            return self._page(
                session, query, tickets.c.created_at, tickets.c.id, limit, cursor
            )

    def page_drafts(self, uid, limit=20, cursor=None, status=None):
        if status is not None and status not in ("editable", "confirmed"):
            raise DomainError(422, "INVALID_STATUS")
        with Session(self.engine) as session:
            user = self._user(session, uid)
            c = drafts.c
            query = select(
                c.id, c.title, c.version, c.status, c.ticket_id, c.updated_at
            ).where(c.owner_id == user["id"], c.team_id == user["team_id"])
            if status is not None:
                query = query.where(c.status == status)
            return self._page(session, query, c.updated_at, c.id, limit, cursor)

    @staticmethod
    def _agent(user):
        if user["role"] != "agent":
            raise DomainError(403, "AGENT_REQUIRED")

    @staticmethod
    def _job_result(row):
        return {
            key: row[key]
            for key in (
                "id",
                "doc_id",
                "doc_version",
                "status",
                "attempts",
                "error_code",
                "title",
                "created_at",
                "updated_at",
            )
        }

    def submit_document(self, uid, title, text, doc_id=None):
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title.strip()) > 200
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 50000
        ):
            raise DomainError(422, "INVALID_DOCUMENT")
        if doc_id is not None and (
            not isinstance(doc_id, str) or not 1 <= len(doc_id) <= 64
        ):
            raise DomainError(422, "INVALID_DOCUMENT_ID")
        with self._write() as session:
            user = self._user(session, uid)
            self._agent(user)
            if doc_id:
                head = (
                    session.execute(
                        select(document_heads)
                        .where(
                            document_heads.c.id == doc_id,
                            document_heads.c.team_id == user["team_id"],
                        )
                        .with_for_update()
                    )
                    .mappings()
                    .first()
                )
                if head is None:
                    # Lock an existing version before bootstrapping its head; this
                    # serializes concurrent first imports of a v0.1 document.
                    old = (
                        session.execute(
                            select(documents)
                            .where(
                                documents.c.id == doc_id,
                                documents.c.team_id == user["team_id"],
                            )
                            .order_by(documents.c.version.desc())
                            .with_for_update()
                        )
                        .mappings()
                        .first()
                    )
                    if old is None:
                        raise DomainError(404, "DOCUMENT_NOT_FOUND")
                    head = (
                        session.execute(
                            select(document_heads)
                            .where(document_heads.c.id == doc_id)
                            .with_for_update()
                        )
                        .mappings()
                        .first()
                    )
                    if head is None:
                        session.execute(
                            insert(document_heads).values(
                                id=doc_id,
                                team_id=user["team_id"],
                                latest_submitted=old["version"],
                            )
                        )
                        head = {"latest_submitted": old["version"]}
                version = head["latest_submitted"] + 1
                session.execute(
                    update(document_heads)
                    .where(document_heads.c.id == doc_id)
                    .values(latest_submitted=version)
                )
            else:
                doc_id, version = uuid4().hex, 1
                session.execute(
                    insert(document_heads).values(
                        id=doc_id, team_id=user["team_id"], latest_submitted=version
                    )
                )
            now = datetime.now(UTC).isoformat()
            job = {
                "id": uuid4().hex,
                "team_id": user["team_id"],
                "submitted_by": uid,
                "doc_id": doc_id,
                "doc_version": version,
                "title": title.strip(),
                "text": text.strip(),
                "status": "queued",
                "attempts": 0,
                "error_code": None,
                "created_at": now,
                "updated_at": now,
            }
            session.execute(insert(jobs).values(**job))
            session.execute(
                insert(outbox).values(
                    id=job["id"], generation=1, published_at=None, available_at=0
                )
            )
            return self._job_result(job)

    def get_job(self, uid, jid):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            self._agent(user)
            row = (
                session.execute(
                    select(jobs).where(
                        jobs.c.id == jid, jobs.c.team_id == user["team_id"]
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise DomainError(404, "JOB_NOT_FOUND")
            return self._job_result(row)

    def list_jobs(self, uid):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            self._agent(user)
            return [
                self._job_result(row)
                for row in session.execute(
                    select(jobs)
                    .where(jobs.c.team_id == user["team_id"])
                    .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
                    .limit(100)
                ).mappings()
            ]

    def list_document_versions(self, uid, doc_id):
        with Session(self.engine) as session:
            user = self._user(session, uid)
            self._agent(user)
            rows = [
                dict(row)
                for row in session.execute(
                    select(documents)
                    .where(
                        documents.c.id == doc_id, documents.c.team_id == user["team_id"]
                    )
                    .order_by(documents.c.version.desc())
                ).mappings()
            ]
            if not rows:
                raise DomainError(404, "DOCUMENT_NOT_FOUND")
            return rows

    def document_revision(self, uid):
        # Authorize and read only revision metadata on the cache hit path; do not
        # load the document bodies that Redis is meant to cache.
        with Session(self.engine) as session:
            user = self._user(session, uid)
            visible = [
                (row.id, row.version)
                for row in session.execute(
                    select(documents.c.id, documents.c.version)
                    .where(
                        documents.c.is_current.is_(True),
                        or_(
                            documents.c.team_id.is_(None),
                            documents.c.team_id == user["team_id"],
                        ),
                    )
                    .order_by(documents.c.id)
                )
            ]
        return hashlib.sha256(json.dumps(visible, sort_keys=True).encode()).hexdigest()
