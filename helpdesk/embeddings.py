"""Optional read-only local BGE snapshot. Never loads a pickle or downloads weights."""

import argparse
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path
from threading import BoundedSemaphore

from sqlalchemy import create_engine, select

from helpdesk.config import database_target
from helpdesk.schema import documents
from helpdesk.semantic import Candidate, section_digest, sections

FORMAT = "bge-zh-sections-v1"
DIM = 512
MAX_SECTIONS = 150_000
PROMPT = "为这个句子生成表示以用于检索相关文章："


def checksum(path):
    with path.open("rb") as raw:
        return hashlib.file_digest(raw, "sha256").hexdigest()


class BGE:
    def __init__(self, directory):
        import torch
        from transformers import AutoModel, AutoTokenizer

        root = Path(directory).resolve(strict=True)
        self.fingerprint = {
            name: checksum(root / name)
            for name in (
                "model.safetensors",
                "config.json",
                "tokenizer.json",
                "tokenizer_config.json",
                "vocab.txt",
                "special_tokens_map.json",
            )
        }
        torch.set_num_threads(2)
        self.tokenizer = AutoTokenizer.from_pretrained(
            root, local_files_only=True, trust_remote_code=False
        )
        self.model = AutoModel.from_pretrained(
            root, local_files_only=True, trust_remote_code=False, use_safetensors=True
        ).eval()
        if self.model.config.hidden_size != DIM:
            raise ValueError("Expected a 512-dimensional local encoder")

    def encode(self, texts):
        import torch

        with torch.inference_mode():
            inputs = self.tokenizer(
                texts,
                padding=True,
                truncation=True,
                max_length=512,
                return_tensors="pt",
            )
            values = self.model(**inputs).last_hidden_state[:, 0]
            return (
                torch.nn.functional.normalize(values, dim=1)
                .numpy()
                .astype("<f4", copy=False)
            )


def pages(engine):
    last = None
    while True:
        query = (
            select(documents)
            .where(documents.c.is_current.is_(True))
            .order_by(documents.c.id)
            .limit(128)
        )
        if last is not None:
            query = query.where(documents.c.id > last)
        with engine.connect() as db:
            batch = db.execute(query).mappings().all()
        if not batch:
            return
        last = batch[-1]["id"]
        yield from batch


def build(catalog, encoder, directory):
    """Write a new immutable snapshot. The final manifest is the commit marker."""
    path = Path(directory)
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    names = ("vectors.f32", "sections.jsonl")
    count = 0
    batch = []
    with (path / names[0]).open("xb") as matrix, (path / names[1]).open("x") as entries:
        for row in catalog:
            for start, stop in sections(row["text"]):
                part = row["text"][start:stop]
                count += 1
                if count > MAX_SECTIONS:
                    raise ValueError("Catalog exceeds in-process index capacity")
                entries.write(
                    json.dumps(
                        [
                            row["team_id"],
                            row["id"],
                            row["version"],
                            start,
                            stop,
                            section_digest(row["title"], part),
                        ]
                    )
                    + "\n"
                )
                batch.append(row["title"][:80] + "\n" + part)
                if len(batch) == 16:
                    encoder.encode(batch).tofile(matrix)
                    batch.clear()
        if batch:
            encoder.encode(batch).tofile(matrix)
    if not count:
        raise ValueError("No active sections to index")
    info = {
        "format": FORMAT,
        "encoder": encoder.fingerprint,
        "sections": count,
        "files": {n: checksum(path / n) for n in names},
    }
    (path / "manifest.json").write_text(
        json.dumps(info, sort_keys=True, indent=2) + "\n"
    )
    return info


class Index:
    def __init__(self, encoder, directory):
        import numpy as np

        path = Path(directory)
        meta = json.loads((path / "manifest.json").read_bytes())
        if (
            meta["format"] != FORMAT
            or meta["encoder"] != encoder.fingerprint
            or not 0 < meta["sections"] <= MAX_SECTIONS
        ):
            raise ValueError("Model or index format mismatch")
        for name in ("vectors.f32", "sections.jsonl"):
            if checksum(path / name) != meta["files"][name]:
                raise ValueError("Snapshot integrity check failed")
        data = np.fromfile(path / "vectors.f32", dtype="<f4").reshape(
            meta["sections"], DIM
        )
        if not np.isfinite(data).all():
            raise ValueError("Snapshot contains invalid vectors")
        self.encoder = encoder
        self.lock = BoundedSemaphore(1)
        lookup = defaultdict(list)
        self.records = []
        with (path / "sections.jsonl").open() as entries:
            for i, line in enumerate(entries):
                team, *entry = json.loads(line)
                self.records.append(entry)
                lookup[team].append(i)
        if len(self.records) != meta["sections"]:
            raise ValueError("Snapshot count mismatch")
        # Partition before scoring, including global sections but no foreign teams.
        self.groups = {team: (rows, data[rows]) for team, rows in lookup.items()}

    def candidates(self, team, query):
        import numpy as np

        if not self.lock.acquire(blocking=False):
            return None
        try:
            # One batch, two views of the same full text. Keep one score per
            # section, never two competing rows for one piece of evidence.
            vectors = self.encoder.encode([PROMPT + query, query])
            if not np.isfinite(vectors).all():
                return None
            matches = []
            for key in (team, None):
                if key in self.groups:
                    numbers, matrix = self.groups[key]
                    scores = (matrix @ vectors.T).max(axis=1)
                    # Stable tie-breaking follows the deterministic snapshot row order.
                    for index in np.argsort(-scores, kind="stable")[:12]:
                        if scores[index] >= 0.5:
                            matches.append((float(scores[index]), numbers[index]))
            matches.sort(key=lambda pair: (-pair[0], pair[1]))
            return [
                Candidate(*self.records[n], score=score) for score, n in matches[:12]
            ]
        except (RuntimeError, ArithmeticError, ValueError):
            return None
        finally:
            self.lock.release()


def configured():
    model = os.getenv("BGE_MODEL_DIR")
    snapshot = os.getenv("BGE_SNAPSHOT")
    if not model and not snapshot:
        return None
    if not model or not snapshot:
        raise ValueError("Configure both BGE_MODEL_DIR and BGE_SNAPSHOT")
    return Index(BGE(model), snapshot)


def main():
    cli = argparse.ArgumentParser(
        description="Build a private BGE snapshot of current SQL manuals"
    )
    cli.add_argument("--model", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    url = database_target()
    if not url:
        cli.error("An explicit DATABASE_URL is required")
    engine = create_engine(url, hide_parameters=True)
    try:
        info = build(pages(engine), BGE(args.model), args.output)
    finally:
        engine.dispose()
    print("Indexed sections", info["sections"])


if __name__ == "__main__":
    main()
