"""Opt-in RabbitMQ checks use an isolated uniquely named durable queue."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from helpdesk.jobs import RabbitBroker, pending_events, process_event, publish_pending
from helpdesk.store import Store, users


def test_real_rabbitmq_confirm_ack_and_duplicate_delivery(tmp_path):
    url = os.environ.get("RABBITMQ_TEST_URL")
    if not url:
        pytest.skip("RABBITMQ_TEST_URL not set; RabbitMQ behavior is not verified")
    store = Store(f"sqlite:///{tmp_path / 'mq.db'}")
    store.seed_demo("mq-test-password")
    with store.engine.connect() as connection:
        uid = connection.scalar(
            select(users.c.id).where(users.c.username == "alpha-agent")
        )
    job = store.submit_document(uid, "MQ 导入", "持久消息与手动确认")
    [event] = pending_events(store)
    queue = f"helpdesk-agent.test.{uuid4().hex}"
    broker = RabbitBroker(url, queue)
    try:
        assert publish_pending(store, broker.publish) == 1
        broker.publish(event)  # Simulate a confirmed publish whose SQL mark was lost.
        assert broker.consume_one(store) == "completed"
        assert broker.consume_one(store) == "completed"
        assert store.get_job(uid, job["id"])["attempts"] == 1
        assert (
            broker.channel.queue_declare(queue=queue, passive=True).method.message_count
            == 0
        )

        another = store.submit_document(uid, "ACK 丢失", "提交后断连需要重投")
        another_event = {"id": another["id"], "generation": 1}
        broker.publish(another_event)
        method, _, _ = broker.channel.basic_get(queue=queue, auto_ack=False)
        assert method is not None
        assert process_event(store, another_event) == "completed"
        broker.close()  # No ACK: broker redelivers after the consumer connection closes.
        broker = RabbitBroker(url, queue)
        assert broker.consume_one(store) == "completed"
        assert store.get_job(uid, another["id"])["attempts"] == 1
    finally:
        if broker.connection.is_open:
            broker.channel.queue_delete(queue=queue)
            broker.close()
        store.engine.dispose()
