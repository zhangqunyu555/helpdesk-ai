"""Exercise optional NumPy scoring without external models or downloads."""

import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpdesk.embeddings import DIM, PROMPT, Index, build


class Encoder:
    def __init__(self):
        self.fingerprint = {"local": "synthetic"}

    def encode(self, batch):
        vectors = np.zeros((len(batch), DIM), dtype="<f4")
        for row, label in enumerate(batch):
            if label.startswith(PROMPT):
                vectors[row, 0] = 1
            elif label == "用户的描述":
                vectors[row, 1] = 1
            elif label.startswith("原文"):
                vectors[row, 0] = 1
            elif label.startswith(("第二种", "其他团队")):
                vectors[row, 1] = 1
            else:
                vectors[row, 2] = 1
        return vectors


def main():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "vectors"
        catalog = [
            {
                "id": str(n),
                "version": 1,
                "title": title,
                "team_id": team,
                "text": "合成手册的内容",
            }
            for n, (title, team) in enumerate(
                [
                    ("原文", "team"),
                    ("其他团队", "other"),
                    ("第二种", None),
                    ("无关内容", "team"),
                ]
            )
        ]
        encoder = Encoder()
        build(catalog, encoder, target)
        query = Index(encoder, target)
        hits = query.candidates("team", "用户的描述")
        assert [(r.identifier, r.score) for r in hits] == [("0", 1), ("2", 1)], hits
        assert [r.identifier for r in query.candidates("other", "用户的描述")] == [
            "1",
            "2",
        ]
        assert query.lock.acquire(blocking=False)
        try:
            assert query.candidates("team", "用户的描述") is None
        finally:
            query.lock.release()
        print(
            "Both query representations passed with stable ties, isolated scopes and bounded admission"
        )


if __name__ == "__main__":
    main()
