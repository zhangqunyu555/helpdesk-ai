"""Repeatable diagnostic of candidate selection vs usable evidence. No models."""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from helpdesk.retrieval import rank_manuals


def old_words(text):
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    for phrase in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(phrase[i : i + 2] for i in range(len(phrase) - 1))
    return words


def prefix_baseline(docs, prompt):
    """Freeze the earlier whole-document overlap and fixed prefix for comparison."""
    want = old_words(prompt)
    ranked = [(len(want & old_words(d["title"] + " " + d["text"])), d) for d in docs]
    ranked.sort(key=lambda v: (-v[0], v[1]["id"]))
    return [{"id": d["id"], "excerpt": d["text"][:1500]} for n, d in ranked[:3] if n]


def fixtures():
    visible = [
        ("overview", "网络排查", "设备无法联网，网络连接失败，需要排查故障。"),
        ("firmware", "网关手册", "概述。" * 910 + "E721 表示固件版本不兼容。"),
        ("other", "接口说明", "E7210 表示音频接口丢帧。"),
        (
            "multi",
            "打印手册",
            "E718 固件故障。" + "日常操作。" * 600 + "E719 供电故障。",
        ),
        ("boundary", "校验说明", "无。" * 749 + "ERR72 表示缺少介质。"),
        ("box", "提示灯", "A100 的状态灯会持续闪烁。"),
        ("paper", "打印维护", "B200 卡纸时记录打印批次。"),
    ]
    corpus = [{"id": i, "title": t, "text": b, "version": 1} for i, t, b in visible]
    # These are development probes, deliberately including the known regressions.
    cases = [
        ("long-tail", "E721", "firmware", "固件版本不兼容"),
        (
            "distractor",
            "设备无法联网，网络连接失败，显示 E721，需要排查故障。",
            "firmware",
            "固件版本不兼容",
        ),
        ("longer-code", "E7210", "other", "音频接口丢帧"),
        ("first-section", "e718", "multi", "固件故障"),
        ("last-section", "E719", "multi", "供电故障"),
        ("split-token", "ERR72", "boundary", "缺少介质"),
        ("device", "A100 状态灯", "box", "持续闪烁"),
        ("common", "B200 卡纸", "paper", "打印批次"),
        ("unknown-code", "E7211", None, None),
        ("absent", "量子传送门", None, None),
    ]
    return corpus, cases


def measure(fn, docs, cases):
    rows = []
    for name, prompt, doc, fragment in cases:
        found = fn(docs, prompt)
        expected = doc is not None
        rows.append(
            {
                "id": name,
                "query": prompt,
                "gold": doc,
                "phrase": fragment,
                "ids": [d["id"] for d in found],
                "document_at_1": (bool(found) and found[0]["id"] == doc)
                if expected
                else None,
                "evidence_at_1": (
                    bool(found)
                    and found[0]["id"] == doc
                    and fragment in found[0]["excerpt"]
                )
                if expected
                else None,
                "empty_when_absent": None if expected else not found,
            }
        )
    stats = {}
    for key in ("document_at_1", "evidence_at_1", "empty_when_absent"):
        vals = [r[key] for r in rows if r[key] is not None]
        stats[key] = {"passed": sum(vals), "total": len(vals)}
    return {"metrics": stats, "cases": rows}


def report():
    docs, cases = fixtures()
    return {
        "scope": "synthetic development probes, no model or production traffic",
        "baseline": measure(prefix_baseline, docs, cases),
        "current": measure(rank_manuals, docs, cases),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = report()
    for name in ("baseline", "current"):
        print(name, result[name]["metrics"])
    if args.output:
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
            f.write("\n")
