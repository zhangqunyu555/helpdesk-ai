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
