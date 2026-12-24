"""Paired retrieval benchmark using only synthetic documents and a local BGE encoder."""

import argparse
import importlib.metadata
import random
import sys
import tempfile
import time
from pathlib import Path

from benchmarks import scenarios
from benchmarks.load import percentile
from field_eval import ROOT, fixtures, write
from sqlalchemy import insert

sys.path.insert(0, str(ROOT))
from helpdesk import manual_index
from helpdesk.embeddings import BGE, Index, build, pages
from helpdesk.schema import documents


def noise(count):
    for i in range(count):
        part = ("网络", "显示", "打印", "录音", "存储", "读卡", "标签", "输入")[i % 8]
        yield {
            "id": f"other-{i:05d}",
            "team_id": "alpha" if i % 3 else "beta",
            "version": 1,
            "is_current": True,
            "title": f"{part}巡检日志 Z{i + 10000}",
            "text": f"{part}设备 Z{i + 10000} 的日常检查。保留现场编号与巡检记录，登记本月维护批次。",
        }


def summarize(rows):
    return {
        "samples": len(rows),
        "evidence_top_1": sum(r["rank"] == 1 for r in rows),
        "evidence_top_3": sum(r["rank"] is not None for r in rows),
        "p50_ms": percentile([r["ms"] for r in rows], 50),
        "p95_ms": percentile([r["ms"] for r in rows], 95),
        "p99_ms": percentile([r["ms"] for r in rows], 99),
    }


def run(args):
    args.output.mkdir(parents=True, exist_ok=False)
    records = [
        c
        for c in scenarios.cases(args.split)
        if c["family"] in ("semantic", "reference", "grounded")
    ]
    random.Random(42).shuffle(records)
    rows = []
    with (
        fixtures() as store,
        tempfile.TemporaryDirectory(prefix="desk-embedding-") as temp,
    ):
        if args.extra:
            with store.engine.begin() as db:
                db.execute(insert(documents), list(noise(args.extra)))
                manual_index.rebuild(db)
        started = time.perf_counter()
        folder = Path(temp) / "vectors"
        encoder = BGE(args.model)
        snapshot = build(pages(store.engine), encoder, folder)
        index = Index(encoder, folder)
        seconds = round(time.perf_counter() - started, 3)
        # Compare after one unrelated warm-up, alternating order. No model generation.
        index.candidates("alpha", "设备开不起来了")
        store.find_manuals("reporter", "有线端口")
        for no, case in enumerate(records):
            for method in ("lexical", "hybrid") if no % 2 else ("hybrid", "lexical"):
                store.semantic = index if method == "hybrid" else None
                start = time.perf_counter()
                found, route = store.find_manuals("reporter", case["message"])
                ms = round((time.perf_counter() - start) * 1000, 3)
                if any(
                    f["id"].startswith("outside-") or "私有标记" in f["excerpt"]
                    for f in found
                ):
                    raise RuntimeError("Evidence outside scope")
                rank = next(
                    (
                        i
                        for i, f in enumerate(found, 1)
                        if f["id"] == case["doc"] and case["phrase"] in f["excerpt"]
                    ),
                    None,
                )
                rows.append(
                    {
                        "id": case["id"],
                        "family": case["family"],
                        "mode": method,
                        "route": route,
                        "ms": ms,
                        "rank": rank,
                        "candidates": [[r["id"], r.get("similarity")] for r in found],
                    }
                )
        # Artifact corruption must never result in a partially trusted snapshot.
        with (folder / "vectors.f32").open("ab") as damaged:
            damaged.write(b"x")
        try:
            Index(encoder, folder)
        except ValueError as exc:
            if "integrity" not in str(exc):
                raise
        else:
            raise RuntimeError("Corrupt snapshot was accepted")
    report = {
        "split": args.split,
        "documents": len(list(scenarios.manuals())) + args.extra,
        "build_seconds": seconds,
        "snapshot": snapshot,
        "integrity_test": True,
        "packages": {
            k: importlib.metadata.version(k)
            for k in ("torch", "numpy", "transformers", "safetensors")
        },
        "measurements": {
            k: {
                f: summarize(
                    [
                        r
                        for r in rows
                        if r["mode"] == k and (r["family"] == f or f == "all")
                    ]
                )
                for f in ("all", "semantic", "reference", "grounded")
            }
            for k in ("lexical", "hybrid")
        },
    }
    write(rows, args.output / "rows.json")
    write(report, args.output / "summary.json")
    print("Built", snapshot["sections"], "sections in", seconds, "s")
    print(report["measurements"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--split", choices=["dev", "holdout"], default="dev")
    cli.add_argument(
        "--extra",
        type=int,
        choices=[0, 9910],
        default=0,
        help="Add short synthetic maintenance records to reach 10,000 documents",
    )
    cli.add_argument("--output", type=Path, required=True)
    run(cli.parse_args())


if __name__ == "__main__":
    main()
