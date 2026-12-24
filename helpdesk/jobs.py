"""SQL outbox and idempotent document publication.

The database transaction is the business boundary. RabbitMQ delivers at least
once: publisher confirms and consumer ACKs do not replace SQL idempotency.
"""

import json
import time
from datetime import UTC, datetime

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from helpdesk import manual_index
from helpdesk.store import document_heads, documents, jobs, outbox

DEFAULT_QUEUE = "helpdesk-agent.document-import.v1"
MAX_ATTEMPTS = 3


class ProcessingError(Exception):
    """A local transform failed; distinct from a database/connection failure."""


def backlog(store):
    """A scrape-time snapshot, bounded to operational aggregates."""
    with Session(store.engine) as session:
        snapshot = {"queued": 0, "failed": 0, "oldest": 0.0}
        for status, count, created in session.execute(
            select(jobs.c.status, func.count(), func.min(jobs.c.created_at))
            .where(jobs.c.status.in_(["queued", "failed"]))
            .group_by(jobs.c.status)
        ):
            snapshot[status] = count
            if status == "queued":
                snapshot["oldest"] = max(
                    0.0, time.time() - datetime.fromisoformat(created).timestamp()
                )
        snapshot["unpublished"] = session.scalar(
            select(func.count())
            .select_from(outbox)
            .where(outbox.c.published_at.is_(None))
        )
        return snapshot


def pending_events(store, limit=20, now=None):
    with Session(store.engine) as session:
        return [
            dict(row)
            for row in session.execute(
                select(outbox.c.id, outbox.c.generation)
                .where(
                    outbox.c.published_at.is_(None),
                    outbox.c.available_at <= (time.time() if now is None else now),
                )
                .order_by(outbox.c.available_at, outbox.c.id)
                .limit(limit)
            ).mappings()
        ]


def mark_published(store, event):
    with store._write() as session:
        # A fast consumer may already have scheduled generation N+1. Never mark
        # that retry as sent while finishing generation N's publish.
        session.execute(
            update(outbox)
            .where(
                outbox.c.id == event["id"],
                outbox.c.generation == event["generation"],
                outbox.c.published_at.is_(None),
            )
            .values(published_at=datetime.now(UTC).isoformat())
        )


def publish_pending(store, publish, limit=20):
    """publish must return only after broker confirmation; exceptions leave SQL pending."""
    count = 0
    for event in pending_events(store, limit):
        publish(event)
        mark_published(store, event)
        count += 1
    return count


def normalize_document(title, text):
    # A bounded local transformation, with no network wait inside the transaction.
    # This implementation indexes the visible text directly for keyword retrieval.
    normalized = "\n".join(
        line.rstrip() for line in text.replace("\r\n", "\n").splitlines()
    ).strip()
    if not normalized:
        raise ValueError("empty document")
    return title.strip(), normalized


def _failure(store, job_id, generation):
    with store._write() as session:
        job = (
            session.execute(select(jobs).where(jobs.c.id == job_id).with_for_update())
            .mappings()
            .first()
        )
        event = (
            session.execute(
                select(outbox).where(outbox.c.id == job_id).with_for_update()
            )
            .mappings()
            .first()
        )
        if job is None or event is None:
            return "unknown"
        if job["status"] != "queued" or event["generation"] != generation:
            return job["status"]
        attempts = job["attempts"] + 1
        status = "failed" if attempts >= MAX_ATTEMPTS else "queued"
        session.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                attempts=attempts,
                status=status,
                error_code="DOCUMENT_PROCESSING_FAILED",
                updated_at=datetime.now(UTC).isoformat(),
            )
        )
        if status == "queued":
            session.execute(
                update(outbox)
                .where(outbox.c.id == job_id)
                .values(
                    generation=generation + 1,
                    published_at=None,
                    available_at=time.time() + min(2**attempts, 30),
                )
            )
        return status


def process_event(store, event, processor=normalize_document):
    """Commit document + terminal status atomically, or persist a bounded retry.

    A duplicate/stale delivery has no new effect. The caller ACKs only after this
    returns; a DB outage propagates so the broker may redeliver.
    """
    job_id, generation = event["id"], event["generation"]
    try:
        with store._write() as session:
            job = (
                session.execute(
                    select(jobs).where(jobs.c.id == job_id).with_for_update()
                )
                .mappings()
                .first()
            )
            record = (
                session.execute(
                    select(outbox).where(outbox.c.id == job_id).with_for_update()
                )
                .mappings()
                .first()
            )
            if job is None or record is None:
                return "unknown"
            if job["status"] != "queued" or record["generation"] != generation:
                return job["status"]
            head = (
                session.execute(
                    select(document_heads)
                    .where(document_heads.c.id == job["doc_id"])
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            now = datetime.now(UTC).isoformat()
            if job["doc_version"] != head["latest_submitted"]:
                status = "superseded"
            else:
                try:
                    title, text = processor(job["title"], job["text"])
                except Exception as error:
                    raise ProcessingError from error
                session.execute(
                    update(documents)
                    .where(documents.c.id == job["doc_id"])
                    .values(is_current=False)
                )
                session.execute(
                    insert(documents).values(
                        id=job["doc_id"],
                        version=job["doc_version"],
                        title=title,
                        text=text,
                        team_id=job["team_id"],
                        is_current=True,
                    )
                )
                manual_index.write(
                    session, job["doc_id"], job["doc_version"], title, text
                )
                status = "completed"
            session.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(
                    status=status,
                    attempts=job["attempts"] + 1,
                    error_code=None,
                    updated_at=now,
                )
            )
            return status
    except ProcessingError:
        # Only transformation failures are retried here. Database/connection
        # exceptions propagate; reporting them as success would lose delivery.
        return _failure(store, job_id, generation)


def drain_local(store, limit=20):
    """Explicit local runner using the same durable jobs; this does not test MQ."""
    counts = {"processed": 0, "completed": 0, "superseded": 0, "queued": 0, "failed": 0}
    for event in pending_events(store, limit):
        status = process_event(store, event)
        mark_published(store, event)
        counts["processed"] += 1
        counts[status] = counts.get(status, 0) + 1
    return counts


class RabbitBroker:
    def __init__(self, url, queue=DEFAULT_QUEUE):
        import pika

        self.pika = pika
        self.queue = queue
        parameters = pika.URLParameters(url)
        parameters.heartbeat = 30
        parameters.blocked_connection_timeout = 10
        parameters.socket_timeout = 5
        self.connection = pika.BlockingConnection(parameters)
        self.channel = self.connection.channel()
        self.channel.queue_declare(queue=queue, durable=True)
        self.channel.basic_qos(prefetch_count=1)
        self.channel.confirm_delivery()

    def publish(self, event):
        self.channel.basic_publish(
            exchange="",
            routing_key=self.queue,
            mandatory=True,
            body=json.dumps(event).encode(),
            properties=self.pika.BasicProperties(
                delivery_mode=2,
                content_type="application/json",
                message_id=f"{event['id']}:{event['generation']}",
            ),
        )

    def consume_one(self, store):
        method, _, body = self.channel.basic_get(queue=self.queue, auto_ack=False)
        if method is None:
            return None
        try:
            event = json.loads(body)
            if (
                not isinstance(event, dict)
                or set(event) != {"id", "generation"}
                or not isinstance(event["id"], str)
                or type(event["generation"]) is not int
            ):
                raise ValueError("invalid event")
        except (ValueError, TypeError, UnicodeError):
            # Malformed transport messages have no business job to retry.
            self.channel.basic_reject(method.delivery_tag, requeue=False)
            return "invalid"
        try:
            status = process_event(store, event)
        except Exception:
            self.channel.basic_nack(method.delivery_tag, requeue=True)
            raise
        self.channel.basic_ack(method.delivery_tag)
        return status

    def close(self):
        if self.connection.is_open:
            self.connection.close()
