import pytest

from helpdesk.graph_lab import GraphLab
from helpdesk.store import DomainError


def test_checkpoint_survives_restart_and_duplicate_approval_is_noop(tmp_path):
    path = str(tmp_path / "checkpoints.sqlite3")
    lab = GraphLab(path)
    pending = lab.start("user-a", "一号工位 A100 无法联网")
    assert pending["status"] == "awaiting_review"
    assert pending["interrupts"][0]["kind"] == "review_proposal"
    run_id = pending["run_id"]
    lab.close()

    reopened = GraphLab(path)
    assert reopened.get("user-a", run_id)["proposal"] == pending["proposal"]
    decision = {"action": "approve", "expected_version": 1}
    approved = reopened.resume("user-a", run_id, decision)
    assert approved["status"] == "approved"
    assert approved["business_write"] is False
    assert approved["next"] == []
    assert reopened.resume("user-a", run_id, decision) == approved
    with pytest.raises(DomainError, match="REVIEW_ALREADY_COMPLETED"):
        reopened.resume("user-a", run_id, {"action": "reject", "expected_version": 1})
    reopened.close()


def test_graph_authorization_and_version_precede_resume(tmp_path):
    lab = GraphLab(str(tmp_path / "checkpoints.sqlite3"))
    pending = lab.start("user-a", "设备不能启动")
    run_id = pending["run_id"]
    with pytest.raises(DomainError, match="GRAPH_RUN_NOT_FOUND"):
        lab.get("user-b", run_id)
    with pytest.raises(DomainError, match="GRAPH_RUN_NOT_FOUND"):
        lab.resume("user-b", run_id, {"action": "approve", "expected_version": 1})
    with pytest.raises(DomainError, match="REVIEW_VERSION_CONFLICT"):
        lab.resume("user-a", run_id, {"action": "approve", "expected_version": 2})
    assert lab.get("user-a", run_id)["status"] == "awaiting_review"
    assert (
        lab.resume("user-a", run_id, {"action": "reject", "expected_version": 1})[
            "status"
        ]
        == "rejected"
    )
    lab.close()
