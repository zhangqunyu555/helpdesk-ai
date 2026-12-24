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
