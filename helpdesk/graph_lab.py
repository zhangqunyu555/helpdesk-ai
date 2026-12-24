"""A direct LangGraph lesson: persisted state, human interrupt, explicit resume.

This deliberately proposes/reviews text only. Approval is not a ticket commit;
production writes continue to use Store.confirm_draft and its SQL receipt.
"""

import sqlite3
import threading
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from helpdesk.store import DomainError


class ReviewState(TypedDict, total=False):
    owner_id: str
    message: str
    proposal: dict
    version: int
    status: str
    decision: str


def prepare(state: ReviewState):
    # A deterministic lesson node, explicitly not advertised as an AI model.
    return {
        "proposal": {
            "title": state["message"].splitlines()[0][:120],
            "description": state["message"],
        },
        "version": 1,
        "status": "awaiting_review",
    }


def human_review(state: ReviewState):
    # LangGraph reruns this node on resume. Keep pre-interrupt code side-effect-free.
    decision = interrupt(
        {
            "kind": "review_proposal",
            "proposal": state["proposal"],
            "expected_version": state["version"],
            "notice": "教学实验：审批只改变图状态，不创建工单。",
        }
    )
    if not isinstance(decision, dict) or decision.get("action") not in (
        "approve",
        "reject",
    ):
        raise DomainError(422, "INVALID_REVIEW_DECISION")
    if (
        type(decision.get("expected_version")) is not int
        or decision["expected_version"] != state["version"]
    ):
        raise DomainError(409, "REVIEW_VERSION_CONFLICT")
    return {
        "decision": decision["action"],
        "status": "approved" if decision["action"] == "approve" else "rejected",
    }


class GraphLab:
    def __init__(self, checkpoint_path: str):
        path = Path(checkpoint_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        saver = SqliteSaver(self.connection)
        graph = StateGraph(ReviewState)
        graph.add_node("prepare", prepare)
        graph.add_node("human_review", human_review)
        graph.add_edge(START, "prepare")
        graph.add_edge("prepare", "human_review")
        graph.add_edge("human_review", END)
        self.graph = graph.compile(checkpointer=saver)
        # Serialize API accesses in this single-process teaching service. A shared
        # production graph service would need a cross-process run lock as well.
        self.lock = threading.RLock()

    @staticmethod
    def _config(run_id):
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 8}

    def _state(self, user_id, run_id):
        snapshot = self.graph.get_state(self._config(run_id))
        if not snapshot.values or snapshot.values.get("owner_id") != user_id:
            raise DomainError(404, "GRAPH_RUN_NOT_FOUND")
        return snapshot

    @staticmethod
    def _view(run_id, snapshot):
        return {
            "run_id": run_id,
            **snapshot.values,
            "next": list(snapshot.next),
            "interrupts": [
                item.value for task in snapshot.tasks for item in task.interrupts
            ],
            "simulation": True,
            "business_write": False,
        }

    def start(self, user_id: str, message: str):
        message = message.strip()
        if not message or len(message) > 8000:
            raise DomainError(422, "INVALID_GRAPH_MESSAGE")
        run_id = uuid4().hex
        with self.lock, tracing_context(enabled=False):
            self.graph.invoke(
                {"owner_id": user_id, "message": message}, self._config(run_id)
            )
            return self.get(user_id, run_id)

    def get(self, user_id: str, run_id: str):
        with self.lock:
            return self._view(run_id, self._state(user_id, run_id))

    def resume(self, user_id: str, run_id: str, decision: dict):
        with self.lock, tracing_context(enabled=False):
            snapshot = self._state(user_id, run_id)
            if not isinstance(decision, dict) or decision.get("action") not in (
                "approve",
                "reject",
            ):
                raise DomainError(422, "INVALID_REVIEW_DECISION")
            if (
                type(decision.get("expected_version")) is not int
                or decision["expected_version"] != snapshot.values["version"]
            ):
                raise DomainError(409, "REVIEW_VERSION_CONFLICT")
            if not snapshot.next:
                if snapshot.values.get("decision") != decision["action"]:
                    raise DomainError(409, "REVIEW_ALREADY_COMPLETED")
                return self._view(run_id, snapshot)
            self.graph.invoke(Command(resume=decision), self._config(run_id))
            return self.get(user_id, run_id)

    def close(self):
        self.connection.close()
