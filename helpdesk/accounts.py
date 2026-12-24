"""Provision identities from a trusted terminal. Never accept passwords in argv."""

import argparse
import getpass
import re
import sys
from uuid import uuid4

from sqlalchemy import insert, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from helpdesk.config import database_target
from helpdesk.store import DomainError, Store, users


def _hash(store, password):
    if not 15 <= len(password) <= 256 or not password.strip():
        raise DomainError(422, "PASSWORD_LENGTH_15_TO_256")
    return store.password_hash.hash(password)


def _valid(name, limit):
    return (
        isinstance(name, str)
        and len(name) <= limit
        and re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name)
    )


def provision(store, username, team, role, password):
    if (
        not _valid(username, 80)
        or not _valid(team, 32)
        or role not in ("requester", "agent")
    ):
        raise DomainError(422, "INVALID_ACCOUNT")
    digest = _hash(store, password)
    try:
        with store.engine.begin() as c:
            c.execute(
                insert(users).values(
                    id=uuid4().hex,
                    username=username,
                    team_id=team,
                    role=role,
                    password_hash=digest,
                )
            )
    except IntegrityError:
        raise DomainError(409, "ACCOUNT_EXISTS") from None


def reset_password(store, username, password):
    if not _valid(username, 80):
        raise DomainError(422, "INVALID_ACCOUNT")
    digest = _hash(store, password)
    with store.engine.begin() as c:
        changed = c.execute(
            update(users)
            .where(users.c.username == username, users.c.is_demo.is_(False))
            .values(password_hash=digest, session_version=users.c.session_version + 1)
        )
        if changed.rowcount != 1:
            raise DomainError(404, "ACCOUNT_NOT_FOUND")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    create = modes.add_parser("create")
    create.add_argument("--team", required=True)
    create.add_argument("--role", choices=["requester", "agent"], required=True)
    for cmd in [create, modes.add_parser("reset")]:
        cmd.add_argument("username")
        cmd.add_argument(
            "--password-stdin",
            action="store_true",
            help="Read a single line from a trusted pipe",
        )
    args = parser.parse_args()
    url = database_target()
    if not url:
        parser.error("DATABASE_URL is required")
    store = Store(url, initialize=False)
    try:
        if not store.ready():
            parser.error("Not ready. Check DB, migrations and demo data.")
        if args.password_stdin:
            password = sys.stdin.readline(259).rstrip("\r\n")
        else:
            if not sys.stdin.isatty():
                parser.error("Use an interactive terminal or --password-stdin")
            password = getpass.getpass("New password (15–256 characters): ")
            if password != getpass.getpass("Repeat password: "):
                parser.error("Passwords do not match")
        if args.action == "create":
            provision(store, args.username, args.team, args.role, password)
            print("Account created")
        else:
            reset_password(store, args.username, password)
            print("Password changed. Previous tokens revoked.")
    except DomainError as exc:
        parser.error(exc.code)
    except SQLAlchemyError:
        parser.error("Database unavailable")
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
