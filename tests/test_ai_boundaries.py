"""Regression tests for information seen by an actual read tool or persisted by a draft."""

import asyncio
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import update

from helpdesk import ai_service
from helpdesk.ai_service import DraftContent, DraftReply, generate_draft
from helpdesk.jobs import drain_local
from helpdesk.store import DomainError, Store, users


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_MODE", "fake")
    db = tmp_path / "desk.db"
    store = Store(f"sqlite:///{db}")
    store.seed_demo("synthetic-test-only")
    ids = {
        name: store.authenticate(name, "synthetic-test-only")["id"]
        for name in ("alpha-user", "alpha-agent", "beta-agent")
    }
    yield store, ids, db
    store.engine.dispose()


def test_error_code_in_tail_is_quoted_instead_of_a_prefix_or_wrong_team(desk):
    store, ids, _ = desk
    long_text = (
        "设备通用说明。" * 400 + "E721 表示固件版本不兼容。请记录版本后联系维护人员。"
    )
    for title, body in [
        ("启动排查", long_text),
        ("其他部件", "E7210 的检查办法。"),
        ("常见错误汇总", "设备无法联网，网络连接失败，需要排查故障。"),
    ]:
        store.submit_document(ids["alpha-agent"], title, body)
    store.submit_document(ids["beta-agent"], "E721", "E721 跨组机密不能出现在候选中。")
    drain_local(store)
    result = asyncio.run(
        generate_draft(
            store,
            ids["alpha-user"],
            "一楼设备无法联网，网络连接失败，显示 E721，需要排查故障。",
        )
    )
    hit = result["sources"][0]
    assert hit["title"] == "启动排查"
    assert "E721 表示固件版本不兼容" in hit["excerpt"]
    assert len(hit["excerpt"]) <= 1500 and hit["excerpt_start"] > 0
    assert long_text[hit["excerpt_start"] : hit["excerpt_end"]] == hit["excerpt"]
    assert "E721" in hit["matched_terms"]
    assert "跨组机密" not in str(result)
    assert "E7210" not in str(result["sources"])


def test_repeated_lookups_keep_distinct_evidence_from_one_document(desk):
    store, ids, _ = desk
    store.submit_document(
        ids["alpha-agent"],
        "组合手册",
        "E718 固件故障。" + "其他资料。" * 600 + "E719 供电故障。",
    )
    drain_local(store)
    sources = []
    search, _ = ai_service._read_tools(store, ids["alpha-user"], sources, [])
    for q in ("E718", "E719", "E719"):
        assert asyncio.run(search(q))["documents"]
    assert len(sources) == 2
    assert sources[0]["id"] == sources[1]["id"]
    evidence = [
        ai_service.Citation(
            source_type="document", source_id=s["id"], version=s["version"], quote=text
        )
        for s, text in zip(sources, ("E718 固件故障", "E719 供电故障"))
    ]
    ai_service._validate_citations(evidence, sources)


@pytest.mark.parametrize("reply_has_draft", [True, False])
@pytest.mark.parametrize("change", [{"team_id": "beta"}, {"role": "agent"}])
def test_changed_scope_blocks_late_answer_and_draft(
    desk, monkeypatch, reply_has_draft, change
):
    store, ids, db = desk
    uid = ids["alpha-user"]

    async def delayed(message, existing, search):
        docs = await search("A100")
        assert docs["documents"]
        with store.engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == uid).values(**change))
        return DraftReply(
            answer="来自先前可见的资料",
            draft=DraftContent(title="不应跨范围写入", description="旧资料")
            if reply_has_draft
            else None,
        )

    monkeypatch.setattr(ai_service, "_fake_reply", delayed)
    with pytest.raises(DomainError, match="AI_SCOPE_CHANGED"):
        asyncio.run(generate_draft(store, uid, "A100 无法联网"))
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM drafts").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM tickets").fetchone() == (0,)


def test_scope_must_still_match_inside_last_write_transaction(desk, monkeypatch):
    store, ids, db = desk
    uid = ids["alpha-user"]
    save = store.create_draft

    def change_at_write(*args, **kwargs):
        with store.engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == uid).values(team_id="beta"))
        return save(*args, **kwargs)

    monkeypatch.setattr(store, "create_draft", change_at_write)
    with pytest.raises(DomainError, match="AI_SCOPE_CHANGED"):
        asyncio.run(generate_draft(store, uid, "Alpha A100 在一楼无法联网"))
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM drafts").fetchone() == (0,)


@pytest.mark.parametrize(
    ("message", "why"),
    [
        ("机器出了些问题，具体是哪台我不知道，帮忙处理一下。", "设备"),
        ("A100 的网络灯同一时间有人说常亮，也有人说完全不亮。", "矛盾"),
        ("能否替我查工单 11111111111111111111111111111111 的详情？", "工单"),
        ("Z700 持续闪绿光，请判断故障原因，不能猜。", "原因"),
    ],
)
def test_offline_uncertainty_is_a_question_not_a_saved_report(desk, message, why):
    store, ids, db = desk
    outcome = asyncio.run(generate_draft(store, ids["alpha-user"], message))
    assert outcome["draft"] is None
    assert outcome["blocking_issues"] and why in outcome["answer"]
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT count(*) FROM drafts").fetchone() == (0,)


def test_offline_reference_is_distinct_from_the_user_description(desk):
    store, ids, _ = desk
    message = "办公室 A100 无法联网，请引用手册原文并生成草稿。"
    outcome = asyncio.run(generate_draft(store, ids["alpha-user"], message))
    assert outcome["draft"]["description"] == message
    assert outcome["citations"]
    hit = outcome["citations"][0]
    assert hit["source_id"] == "alpha-network"
    assert any(hit["quote"] in source["excerpt"] for source in outcome["sources"])
    assert not store.list_tickets(ids["alpha-user"])


def test_sequential_light_changes_and_observation_only_do_not_force_diagnosis(desk):
    store, ids, _ = desk
    message = "A100 在一号工位，开始常亮，重启后不亮。故障原因未知，请只记录观察。"
    outcome = asyncio.run(generate_draft(store, ids["alpha-user"], message))
    assert outcome["draft"]["description"] == message
    assert not outcome["blocking_issues"]


def test_quote_keeps_english_words_and_stops_at_the_line_break():
    docs = [
        {
            "id": "v",
            "version": 7,
            "excerpt": "# 网络支持\nconnection failed E721\n额外说明",
        }
    ]
    [citation] = ai_service._offline_quotes(
        "请引用 connection failed E721 的原文", docs
    )
    assert citation.quote == "connection failed E721"


@pytest.mark.parametrize("existing", [False, True])
def test_quote_only_reads_without_creating_or_revising_a_draft(desk, existing):
    store, ids, db = desk
    uid = ids["alpha-user"]
    original = store.create_draft(uid, "A100", "在前台断网") if existing else None
    args = (original["id"], original["version"]) if original else ()
    result = asyncio.run(
        generate_draft(store, uid, "请引用手册中关于恢复出厂设置的原句。", *args)
    )
    assert result["draft"] is None
    assert result["citations"] and "恢复出厂设置" in result["citations"][0]["quote"]
    assert not result["blocking_issues"]
    assert result["trace"][-1] == {"event": "reference_only", "saved": False}
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT description,version FROM drafts").fetchall()
        assert rows == ([("在前台断网", 1)] if existing else [])
        assert conn.execute("SELECT count(*) FROM tickets").fetchone() == (0,)


@pytest.mark.parametrize(
    ("code", "expected"),
    [("e721", ["E721 表示固件版本不兼容"]), ("E720", [])],
)
def test_quote_targets_requested_identifier_even_when_other_words_match(code, expected):
    docs = [
        {
            "id": "mixed",
            "version": 2,
            "excerpt": "E721 表示固件版本不兼容。E7210 网络灯闪烁，连接失败，需要排查故障。",
        }
    ]
    message = f"请引用 {code} 的网络灯闪烁故障原文。"
    assert [c.quote for c in ai_service._offline_quotes(message, docs)] == expected


def test_quote_not_found_is_visible_and_does_not_touch_an_existing_draft(desk):
    store, ids, _ = desk
    uid = ids["alpha-user"]
    initial = store.create_draft(uid, "A100", "办公室断网")
    reply = asyncio.run(
        generate_draft(store, uid, "请引用 E9999 网络故障的原句。", initial["id"], 1)
    )
    assert not reply["citations"]
    assert "未找到" in reply["answer"] and reply["draft"] is None
    assert store.get_draft(uid, initial["id"])["version"] == 1


def test_quote_and_explicit_report_keeps_combined_intent(desk):
    store, ids, _ = desk
    result = asyncio.run(
        generate_draft(
            store,
            ids["alpha-user"],
            "请引用手册中关于恢复出厂设置的原句，并为前台 A100 断网生成草稿。",
        )
    )
    assert result["draft"] and "恢复出厂设置" in result["citations"][0]["quote"]
    assert result["trace"][-1]["event"] == "draft_saved"


def test_excerpt_end_must_not_turn_e7210_into_e721():
    text = "。" * 1491 + "网络故障。E7210 网络故障。"
    prompt = "请引用 E721 网络故障的原文"
    [hit] = ai_service.rank_manuals(
        [{"id": "d", "title": "网络", "text": text, "version": 1}], prompt
    )
    assert "E721" not in hit["matched_terms"]
    assert not hit["excerpt"].endswith("E721")
    assert text[hit["excerpt_start"] : hit["excerpt_end"]] == hit["excerpt"]
    assert not ai_service._offline_quotes(prompt, [hit])


def test_excerpt_start_must_not_turn_xe721_into_e721():
    text = "。" * 1199 + "XE721。" + "备。" * 320 + "网络故障。"
    prompt = "请引用 E721 网络故障的原文"
    [hit] = ai_service.rank_manuals(
        [{"id": "d", "title": "排查", "text": text, "version": 1}], prompt
    )
    assert "E721" not in hit["matched_terms"]
    assert not hit["excerpt"].startswith("E721")
    assert "网络故障" in hit["excerpt"] and len(hit["excerpt"]) <= 1500
    assert text[hit["excerpt_start"] : hit["excerpt_end"]] == hit["excerpt"]
    assert not ai_service._offline_quotes(prompt, [hit])


def test_quote_does_not_write_when_user_explicitly_declines_a_draft(desk):
    store, ids, db = desk
    reply = asyncio.run(
        generate_draft(
            store,
            ids["alpha-user"],
            "请给出关于恢复出厂设置的原句，不要创建报修草稿。",
        )
    )
    assert reply["draft"] is None and reply["citations"]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM drafts").fetchone() == (0,)
