#!/usr/bin/env python3
"""Sample-based quality audit of a MeMo QA dataset (support for skill memo-qa-audit).

Subcommands (all work on <run_dir>/qa_pairs.jsonl produced by validate_and_export.py):

  lint    Deterministic checks: compound questions, over-long questions/answers, answer
          contained in the question (shortcut), near-duplicate questions.
  sample  Stratified, seeded sample written as review batches that carry the source chunk
          text, for reviewer subagents (agents/qa-reviewer.md) to judge.
  report  Aggregate the reviewers' verdicts into pass rates; exit 1 below the thresholds.

Everything is written under <run_dir>/.scratch/audit/<label>/ and never enters the dataset.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_taxonomy import CAUSAL_ANGLES  # noqa: E402

CRITERIA = ("faithful", "self_contained", "single_answer", "angle_ok", "direction_ok", "no_shortcut")
DEFAULT_THRESHOLDS = {
    "faithful": 0.95,
    "self_contained": 0.95,
    "single_answer": 0.95,
    "no_shortcut": 0.95,
    "angle_ok": 0.80,
    "direction_ok": 0.80,
}
WORD = re.compile(r"\w+", re.UNICODE)


def read_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def audit_dir(run_dir: Path, label: str | None) -> Path:
    label = label or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return run_dir / ".scratch" / "audit" / label


def tokens(text: str) -> list[str]:
    return [t.lower() for t in WORD.findall(text)]


# ------------------------------------------------------------------------ lint

def lint_pairs(pairs: list[dict], max_q_words: int = 60, max_a_words: int = 120, dup_threshold: float = 0.85) -> dict:
    flags: dict[str, list[dict]] = defaultdict(list)

    def flag(kind: str, pair: dict, detail: str = "") -> None:
        flags[kind].append({"id": pair["id"], "detail": detail})

    for p in pairs:
        q, a = p["question"], p["answer"]
        qw, aw = tokens(q), tokens(a)
        if q.count("?") >= 2:
            flag("compound_question", p, f"{q.count('?')} question marks")
        if len(qw) > max_q_words:
            flag("long_question", p, f"{len(qw)} words")
        if len(aw) > max_a_words:
            flag("long_answer", p, f"{len(aw)} words")
        if 1 <= len(aw) <= 8 and len(a.strip()) >= 3:
            na = " ".join(aw)
            if na and re.search(rf"(?<!\w){re.escape(na)}(?!\w)", " ".join(qw)):
                flag("answer_in_question", p, a.strip()[:60])

    skipped = None
    if len(pairs) > 4000:
        skipped = f"near-duplicate check skipped: {len(pairs)} pairs > 4000"
    else:
        sets = [(p["id"], frozenset(tokens(p["question"]))) for p in pairs]
        for i in range(len(sets)):
            ai, a = sets[i]
            if not a:
                continue
            for j in range(i + 1, len(sets)):
                bj, b = sets[j]
                if not b:
                    continue
                inter = len(a & b)
                if inter / len(a | b) >= dup_threshold:
                    flags["near_duplicate_question"].append({"id": ai, "detail": f"~ {bj}"})
    return {
        "pairs": len(pairs),
        "counts": {k: len(v) for k, v in sorted(flags.items())},
        "flags": {k: v for k, v in sorted(flags.items())},
        "notes": [skipped] if skipped else [],
    }


# ---------------------------------------------------------------------- sample

def is_step5(p: dict) -> bool:
    return str(p.get("step", "")).startswith("step5")


def is_reverse_causal(p: dict) -> bool:
    return p.get("direction") == "reverse" and p.get("angle") in CAUSAL_ANGLES


def stratified_sample(pairs: list[dict], size: int, seed: int, extra_ids: set[str],
                      min_step5: int = 0, min_reverse_causal: int = 0) -> list[dict]:
    """Proportional allocation over (step, direction) with >= 1 per stratum, plus lint-flagged pairs."""
    rng = random.Random(seed)
    strata: dict[tuple, list[dict]] = defaultdict(list)
    for p in pairs:
        strata[(p["step"], p.get("direction") or "-")].append(p)
    total = len(pairs)
    chosen: dict[str, dict] = {}
    for key in sorted(strata):
        members = sorted(strata[key], key=lambda p: p["id"])
        k = max(1, round(size * len(members) / total))
        for p in rng.sample(members, min(k, len(members))):
            chosen[p["id"]] = p
    by_id = {p["id"]: p for p in pairs}
    for pid in sorted(extra_ids):
        if pid in by_id:
            chosen.setdefault(pid, by_id[pid])
    # Quotas: rare but critical slices must be audited even when proportionally tiny.
    for pred, minimum in ((is_step5, min_step5), (is_reverse_causal, min_reverse_causal)):
        have = sum(1 for p in chosen.values() if pred(p))
        pool = sorted((p for p in pairs if pred(p) and p["id"] not in chosen), key=lambda p: p["id"])
        for p in rng.sample(pool, min(max(0, minimum - have), len(pool))):
            chosen[p["id"]] = p
    return sorted(chosen.values(), key=lambda p: p["id"])


def cmd_sample(args) -> int:
    run_dir = args.run_dir
    pairs = read_jsonl(run_dir / "qa_pairs.jsonl")
    chunks = {c["chunk_id"]: c["text"] for c in read_jsonl(run_dir / "chunks.jsonl")}
    out = audit_dir(run_dir, args.label)
    lint = lint_pairs(pairs)
    flagged = {f["id"] for items in lint["flags"].values() for f in items}
    sample = stratified_sample(pairs, args.size, args.seed, flagged if args.include_flagged else set(),
                               args.min_step5, args.min_reverse_causal)
    rows = []
    for p in sample:
        rows.append({
            "id": p["id"], "step": p["step"], "angle": p.get("angle"), "direction": p.get("direction"),
            "question": p["question"], "answer": p["answer"],
            "source_chunks": [{"chunk_id": c, "text": chunks.get(c, "")} for c in p["chunk_ids"]],
        })
    batches = [rows[i : i + args.batch_size] for i in range(0, len(rows), args.batch_size)]
    for n, batch in enumerate(batches, start=1):
        write_jsonl(out / "batches" / f"batch_{n:02d}.jsonl", batch)
    (out / "verdicts").mkdir(parents=True, exist_ok=True)
    meta = {"label": out.name, "seed": args.seed, "size_requested": args.size, "sampled": len(rows),
            "batches": len(batches), "ids": [r["id"] for r in rows], "lint_flagged_included": args.include_flagged}
    (out / "sample_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "lint.json").write_text(json.dumps(lint, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Sampled {len(rows)} pairs in {len(batches)} batch(es) -> {out / 'batches'}")
    print(f"Reviewers write verdicts to {out / 'verdicts'}/<batch>.jsonl")
    return 0


def cmd_lint(args) -> int:
    pairs = read_jsonl(args.run_dir / "qa_pairs.jsonl")
    res = lint_pairs(pairs, args.max_question_words, args.max_answer_words, args.dup_threshold)
    out = audit_dir(args.run_dir, args.label)
    out.mkdir(parents=True, exist_ok=True)
    (out / "lint.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Linted {res['pairs']} pairs: {res['counts'] or 'no findings'} -> {out / 'lint.json'}")
    for note in res["notes"]:
        print("NOTE:", note)
    return 1 if args.strict and res["counts"] else 0


# ---------------------------------------------------------------------- report

def aggregate(verdicts: list[dict], sample_ids: list[str], pairs_by_id: dict[str, dict]) -> dict:
    by_id = {v["id"]: v for v in verdicts}
    rates: dict[str, dict] = {}
    for crit in CRITERIA:
        vals = [v[crit] for v in verdicts if isinstance(v.get(crit), bool)]
        rates[crit] = {"n": len(vals), "pass": sum(vals), "rate": round(sum(vals) / len(vals), 4) if vals else None}
    by_step: dict[str, dict] = {}
    for sid, group in _group(verdicts, pairs_by_id, "step").items():
        by_step[sid] = {c: _rate(group, c) for c in CRITERIA}
    by_direction: dict[str, dict] = {}
    for did, group in _group(verdicts, pairs_by_id, "direction").items():
        by_direction[did] = {c: _rate(group, c) for c in CRITERIA}
    return {
        "sampled": len(sample_ids),
        "reviewed": len(set(by_id) & set(sample_ids)),
        "missing": sorted(set(sample_ids) - set(by_id)),
        "unknown_ids": sorted(set(by_id) - set(sample_ids)),
        "rates": rates,
        "by_step": by_step,
        "by_direction": by_direction,
    }


def _group(verdicts: list[dict], pairs_by_id: dict[str, dict], field: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for v in verdicts:
        p = pairs_by_id.get(v["id"])
        if p is not None:
            out[str(p.get(field) or "-")].append(v)
    return out


def _rate(group: list[dict], crit: str):
    vals = [v[crit] for v in group if isinstance(v.get(crit), bool)]
    return round(sum(vals) / len(vals), 4) if vals else None


def evaluate(agg: dict, thresholds: dict[str, float], allow_partial: bool) -> list[str]:
    problems = []
    if agg["missing"] and not allow_partial:
        problems.append(f"{len(agg['missing'])} sampled pair(s) have no verdict")
    if agg["unknown_ids"]:
        problems.append(f"{len(agg['unknown_ids'])} verdict(s) refer to ids outside the sample")
    for crit, minimum in thresholds.items():
        r = agg["rates"][crit]["rate"]
        if r is not None and r < minimum:
            problems.append(f"{crit}: {r:.0%} < {minimum:.0%}")
    return problems


def cmd_report(args) -> int:
    run_dir = args.run_dir
    out = audit_dir(run_dir, args.label)
    meta = json.loads((out / "sample_meta.json").read_text(encoding="utf-8"))
    pairs_by_id = {p["id"]: p for p in read_jsonl(run_dir / "qa_pairs.jsonl")}
    verdicts: list[dict] = []
    bad: list[str] = []
    for f in sorted((out / "verdicts").glob("*.jsonl")):
        for n, v in enumerate(read_jsonl(f), start=1):
            if not isinstance(v.get("id"), str) or any(c in v and not isinstance(v[c], (bool, type(None))) for c in CRITERIA):
                bad.append(f"{f.name}:{n}")
                continue
            verdicts.append(v)
    agg = aggregate(verdicts, meta["ids"], pairs_by_id)
    thresholds = dict(DEFAULT_THRESHOLDS)
    if args.min_rate is not None:
        for k in ("faithful", "self_contained", "single_answer", "no_shortcut"):
            thresholds[k] = args.min_rate
    problems = evaluate(agg, thresholds, args.allow_partial)
    if bad:
        problems.append(f"{len(bad)} malformed verdict line(s): {', '.join(bad[:5])}")
    failures = [v for v in verdicts if any(v.get(c) is False for c in CRITERIA)]
    write_jsonl(out / "failures.jsonl", [
        {"id": v["id"], "failed": [c for c in CRITERIA if v.get(c) is False], "note": v.get("note", ""),
         "question": pairs_by_id.get(v["id"], {}).get("question", ""),
         "chunk_ids": pairs_by_id.get(v["id"], {}).get("chunk_ids", [])}
        for v in failures])
    report = {**agg, "thresholds": thresholds, "problems": problems, "failures": len(failures)}
    (out / "audit_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Reviewed {agg['reviewed']}/{agg['sampled']} sampled pairs; failures={len(failures)}")
    for crit, r in agg["rates"].items():
        print(f"  {crit:15s} {('%.0f%%' % (r['rate'] * 100)) if r['rate'] is not None else 'n/a':>5s}  (n={r['n']})")
    for p in problems:
        print("PROBLEM:", p, file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Sample-based QA audit.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--run-dir", required=True, type=Path)
        p.add_argument("--label", help="Audit label (default: today's UTC date)")

    p_lint = sub.add_parser("lint", help="Deterministic checks")
    common(p_lint)
    p_lint.add_argument("--max-question-words", type=int, default=60)
    p_lint.add_argument("--max-answer-words", type=int, default=120)
    p_lint.add_argument("--dup-threshold", type=float, default=0.85)
    p_lint.add_argument("--strict", action="store_true", help="Exit 1 when anything is flagged")

    p_s = sub.add_parser("sample", help="Create review batches")
    common(p_s)
    p_s.add_argument("--size", type=int, default=40)
    p_s.add_argument("--batch-size", type=int, default=20)
    p_s.add_argument("--seed", type=int, default=7)
    p_s.add_argument("--include-flagged", action="store_true", help="Also review every lint-flagged pair")
    p_s.add_argument("--min-step5", type=int, default=10, help="Minimum Step 5 pairs in the sample (default 10)")
    p_s.add_argument("--min-reverse-causal", type=int, default=10, help="Minimum reverse-causal pairs in the sample (default 10)")

    p_r = sub.add_parser("report", help="Aggregate reviewer verdicts")
    common(p_r)
    p_r.add_argument("--min-rate", type=float, help="Override the minimum for faithful/self_contained/single_answer/no_shortcut")
    p_r.add_argument("--allow-partial", action="store_true", help="Do not fail when some sampled pairs lack a verdict")

    args = ap.parse_args(argv)
    return {"lint": cmd_lint, "sample": cmd_sample, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
