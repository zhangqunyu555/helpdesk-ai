import pytest

from scripts.restore_drill import check, names, parse


def test_restored_counts_alone_cannot_mask_changed_or_missing_rows():
    tables = names("users\ntickets\nreceipts\nalembic_version")
    good = parse(
        tables, "helpdesk.users\t321\nhelpdesk.tickets\t200\nhelpdesk.receipts\t14"
    )
    assert good == {"users": 321, "tickets": 200, "receipts": 14}
    check(good, dict(good))
    with pytest.raises(ValueError):
        check(good, {**good, "tickets": 201})
    with pytest.raises(ValueError):
        parse(tables, "helpdesk.users\t321\nhelpdesk.tickets\t200")
    with pytest.raises(ValueError):
        parse(
            tables, "helpdesk.users\tNULL\nhelpdesk.tickets\t200\nhelpdesk.receipts\t14"
        )
    with pytest.raises(ValueError):
        names("tickets\nusers\nreceipts\ninvalid-table")


def test_every_sequential_query_includes_equivalent_answers():
    from scripts.restore_drill import compare_reads

    samples = {
        k: [[i + 1, str(i)] for i in range(20)] for k in ("exact", "generic", "summary")
    }
    report = compare_reads(samples, samples)
    assert (
        report["summary"]["before"]["p95_ms"] == 19
        and report["generic"]["paired"] == 20
    )
    changed = {**samples, "summary": samples["summary"][:-1] + [[100, "altered"]]}
    with pytest.raises(ValueError):
        compare_reads(samples, changed)
    with pytest.raises(ValueError):
        compare_reads(samples, {**samples, "exact": []})


def test_explain_only_exports_operator_counts_never_sql_or_parameters():
    from scripts.read_window import plan_nodes, target_tables

    tree = """-> Group aggregate: count(0)  (cost=2 rows=3) (actual time=1.2..2.3 rows=3 loops=1)
    -> Index lookup on tickets using ix_example (team_id='hidden')  (cost=3 rows=9) (actual time=0.004..2 rows=500e+3 loops=1)
    -> Single-row index lookup on documents using PRIMARY (id='sensitive')
       (actual time=0.001..0.003 rows=0.5 loops=4)"""
    nodes = plan_nodes(tree)
    assert [node["rows"] for node in nodes] == [3, 500000, 0.5]
    assert [node["loops"] for node in nodes] == [1, 1, 4]
    assert "hidden" not in str(nodes) and "sensitive" not in str(nodes)
    assert target_tables("SELECT count(*) FROM tickets") == ["tickets"]
    assert target_tables("select x FROM manual_postings JOIN documents ON x = y") == [
        "documents",
        "manual_postings",
    ]
    for sql in (
        "SELECT * FROM users",
        "SELECT * FROM tickets FOR UPDATE",
        "UPDATE tickets SET status='open'",
        "SELECT * FROM tickets; SELECT 1",
    ):
        assert not target_tables(sql)
    with pytest.raises(ValueError):
        plan_nodes("no actual counters")


def test_diagnostics_are_separate_from_timed_windows_and_require_both_sides():
    from scripts.restore_drill import plan_report

    sources = {"exact": "documents", "generic": "documents", "summary": "tickets"}
    sample = {
        kind: [
            {"tables": [name], "returned": 3, "operators": [{"rows": 70, "loops": 1}]}
        ]
        for kind, name in sources.items()
    }
    other = {
        **sample,
        "summary": [
            {
                "tables": ["ticket_counts"],
                "returned": 3,
                "operators": [{"rows": 12, "loops": 1}],
            }
        ],
    }
    proof = plan_report(sample, other)
    assert proof["summary"]["before"]["largest_iterator_per_loop"] == 70
    assert proof["summary"]["after"]["largest_iterator_per_loop"] == 12
    with pytest.raises(ValueError):
        plan_report(sample, {**other, "exact": []})
