#!/usr/bin/env python3
"""Freeze the current validated export as a versioned release and diff it against the previous one.

Run after `validate_and_export.py` exits 0. Creates
  <run_dir>/releases/g<generation>-<UTC timestamp>/
    qa_pairs.jsonl, memo_sft*.{jsonl,json,parquet}, report.json, registry.json, groups.json, links.jsonl (when present)
    release.json   id, generation, file hashes, counts per step, previous release id
    diff.json      pairs added/removed/unchanged vs the previous release (keyed by question+answer hash)

Binary exports (bin*/) are not copied (large, rebuildable from memo_sft); release.json records their absence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

COPY_NAMES = ("qa_pairs.jsonl", "report.json", "registry.json", "groups.json", "links.jsonl")
COPY_GLOBS = ("memo_sft*.jsonl", "memo_sft*.json", "memo_sft*.parquet", "qa_pairs.json")


def pair_key(item: dict) -> str:
    return hashlib.sha256((item["question"].strip() + "\n" + item["answer"].strip()).encode("utf-8")).hexdigest()


def diff_qa(previous: list[dict], current: list[dict], sample: int = 20) -> dict:
    prev = {pair_key(i): i for i in previous}
    cur = {pair_key(i): i for i in current}
    added = [cur[k] for k in cur if k not in prev]
    removed = [prev[k] for k in prev if k not in cur]
    return {
        "previous_pairs": len(prev),
        "current_pairs": len(cur),
        "added": len(added),
        "removed": len(removed),
        "unchanged": len(cur) - len(added),
        "added_by_step": dict(Counter(i["step"] for i in added)),
        "removed_by_step": dict(Counter(i["step"] for i in removed)),
        "added_sample": [i["question"] for i in added[:sample]],
        "removed_sample": [i["question"] for i in removed[:sample]],
    }


def read_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def snapshot(run_dir: Path, label: str | None = None) -> Path:
    report_path = run_dir / "report.json"
    qa_path = run_dir / "qa_pairs.jsonl"
    if not report_path.exists() or not qa_path.exists():
        raise SystemExit("report.json / qa_pairs.jsonl missing: run validate_and_export.py first.")
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if report.get("error_count", 0) != 0:
        raise SystemExit("report.json has errors; a release can only freeze a validated export.")
    registry_path = run_dir / "registry.json"
    generation = json.loads(registry_path.read_text(encoding="utf-8-sig")).get("generation", 0) if registry_path.exists() else 0

    releases = run_dir / "releases"
    previous = sorted(p for p in releases.glob("g*") if (p / "release.json").exists()) if releases.is_dir() else []
    prev_dir = previous[-1] if previous else None

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    release_id = f"g{generation:03d}-{stamp}" + (f"-{label}" if label else "")
    dest = releases / release_id
    dest.mkdir(parents=True)

    names = [n for n in COPY_NAMES if (run_dir / n).exists()]
    for pattern in COPY_GLOBS:
        names += [p.name for p in sorted(run_dir.glob(pattern)) if p.is_file()]
    files = {}
    for name in dict.fromkeys(names):
        shutil.copy2(run_dir / name, dest / name)
        files[name] = {"sha256": sha256_file(dest / name), "bytes": (dest / name).stat().st_size}

    current = read_jsonl(qa_path)
    meta = {
        "release_id": release_id,
        "generation": generation,
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "previous": prev_dir.name if prev_dir else None,
        "num_pairs": len(current),
        "pairs_by_step": dict(Counter(i["step"] for i in current)),
        "files": files,
        "binary_export_present": any((run_dir / d).is_dir() for d in ("bin", "bin_train", "bin_val")),
    }
    (dest / "release.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    if prev_dir and (prev_dir / "qa_pairs.jsonl").exists():
        diff = diff_qa(read_jsonl(prev_dir / "qa_pairs.jsonl"), current)
        diff["against"] = prev_dir.name
        (dest / "diff.json").write_text(json.dumps(diff, indent=2, ensure_ascii=False), encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Freeze the validated export as a versioned release.")
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--label", help="Optional suffix for the release id (e.g. 'added-api-docs')")
    args = ap.parse_args(argv)
    dest = snapshot(args.run_dir, args.label)
    meta = json.loads((dest / "release.json").read_text(encoding="utf-8"))
    print(f"Release {meta['release_id']}: {meta['num_pairs']} pairs ({meta['pairs_by_step']})")
    if (dest / "diff.json").exists():
        d = json.loads((dest / "diff.json").read_text(encoding="utf-8"))
        print(f"  vs {d['against']}: +{d['added']} -{d['removed']} ={d['unchanged']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
