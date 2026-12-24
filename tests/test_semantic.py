"""Optional embeddings narrow candidates. The SQL catalog owns all evidence."""

import asyncio
import itertools
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from helpdesk.ai_service import search_references
from helpdesk.jobs import drain_local
from helpdesk.schema import documents, users
from helpdesk.semantic import Candidate, section_digest, sections
from helpdesk.store import Store


@pytest.fixture
def desk(tmp_path):
    store = Store(f"sqlite:///{tmp_path / 'desk.db'}")
    store.seed_demo("temp-password")
    with store.engine.connect() as db:
        ids = dict(db.execute(select(users.c.username, users.c.id)).all())
    yield store, ids
    store.engine.dispose()


def candidate(doc, **changes):
    data = {
        "identifier": doc["id"],
        "version": doc["version"],
        "start": 0,
        "stop": len(doc["text"]),
        "fingerprint": section_digest(doc["title"], doc["text"]),
        "score": 0.8,
    }
    return Candidate(**{**data, **changes})


def test_chunking_preserves_body_offsets_and_never_empty():
    text = "联网失败。" * 1000 + "结束"
    spans = list(sections(text))
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    assert len(spans) < 40 and all(0 < end - start <= 320 for start, end in spans)
    assert all(left[1] > right[0] for left, right in itertools.pairwise(spans))
    assert list(sections("")) == []


def test_vectors_bypass_ids_and_do_not_trust_the_artifact(desk):
    store, ids = desk
    user = store.get_user(ids["alpha-user"])
    job = store.submit_document(
        ids["alpha-agent"], "显示器", "外接副屏信号不稳。登记电缆型号。"
    )
    drain_local(store)
    with store.engine.connect() as db:
        rows = {row["id"]: row for row in db.execute(select(documents)).mappings()}
    mine = rows[job["doc_id"]]
    called = []

    def get(team, question):
        assert not store.engine.pool.checkedout(), (
            "Do not pin a SQL connection during inference"
        )
        called.append((team, question))
        return [
            candidate(rows["beta-printer"], score=1),
            candidate(mine, fingerprint="bad"),
            candidate(mine, version=6),
            candidate(mine, start=-2),
            candidate(mine),
        ]

    store.semantic = SimpleNamespace(candidates=get)
    question = "第二块大电视开始跳来跳去"
    result = asyncio.run(search_references(store, user, question))
    assert (
        called == [("alpha", question)] and result["trace"][0]["retrieval"] == "hybrid"
    )
    assert [s["id"] for s in result["sources"]] == [mine["id"]]
    assert result["sources"][0]["excerpt"] == mine["text"]
    assert store.search_manuals(user["id"], "A100")
    assert len(called) == 1
    store.submit_document(ids["alpha-agent"], "换版", "新证据无法定位。", mine["id"])
    drain_local(store)
    assert not store.search_manuals(user["id"], question)


def test_busy_local_encoder_degrades_observably_to_authorized_lexical(desk):
    store, ids = desk
    user = store.get_user(ids["alpha-user"])
    store.semantic = SimpleNamespace(candidates=lambda *_: None)
    result = asyncio.run(search_references(store, user, "无法联网"))
    assert result["trace"][0]["retrieval"] == "lexical_fallback"
    assert result["sources"][0]["id"] == "alpha-network"
    assert result["metrics"]["model_calls"] == 0
