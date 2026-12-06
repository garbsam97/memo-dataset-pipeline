#!/usr/bin/env python3
"""Deterministically merge per-unit JSONL shards produced by parallel MeMo subagents.

Validates JSON syntax and dict structure per line, optionally prepends/includes a base
JSONL file (e.g. Q_raw ∪ Q_mrg for Step 2), and verifies that every expected unit ID
(from chunks.jsonl, manifest.json, or groups.json) has a corresponding shard file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_expected_ids(path: Path, id_field: str, min_chunks: int) -> list[str]:
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return []

    if path.suffix.lower() == ".jsonl":
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
        if isinstance(data, dict) and "documents" in data and id_field == "doc_id":
            items = data["documents"]
        elif isinstance(data, dict) and isinstance(data.get("units"), list):
            items = data["units"]
        elif isinstance(data, list):
            items = data
        else:
            raise SystemExit(f"Unsupported expected-from JSON structure in {path}")

    ids: list[str] = []
    for item in items:
        if min_chunks > 0:
            cids = item.get("chunk_ids")
            if isinstance(cids, list) and len(cids) < min_chunks:
                continue
        val = item.get(id_field)
        if isinstance(val, str) and val:
            ids.append(val)
    return sorted(set(ids))


def read_validated_jsonl(path: Path) -> list[dict]:
    records: list[dict] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"Invalid JSON in {path}:{line_no}: {exc}") from exc
            if not isinstance(obj, dict):
                raise SystemExit(f"Expected JSON object in {path}:{line_no}, got {type(obj).__name__}")
            records.append(obj)
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge parallel MeMo subagent JSONL shards.")
    parser.add_argument("--shards-dir", required=True, type=Path, help="Directory containing <unit_id>.jsonl shards")
    parser.add_argument("--output", required=True, type=Path, help="Merged output JSONL path")
    parser.add_argument("--also-include", type=Path, help="Optional base JSONL to include (e.g. step1_raw.jsonl)")
    parser.add_argument("--expected-from", type=Path, help="Optional chunks.jsonl / manifest.json / groups.json")
    parser.add_argument("--id-field", type=str, default="chunk_id", help="Field name for expected unit IDs")
    parser.add_argument("--min-chunks", type=int, default=0, help="Filter expected groups to len(chunk_ids) >= N")
    args = parser.parse_args()

    shards_dir = args.shards_dir.resolve()
    if not shards_dir.exists():
        raise SystemExit(f"Shards directory does not exist: {shards_dir}")

    shard_files = sorted(p for p in shards_dir.glob("*.jsonl") if p.is_file())
    present_ids = {p.stem for p in shard_files}

    if args.expected_from is not None:
        expected_ids = load_expected_ids(args.expected_from.resolve(), args.id_field, args.min_chunks)
        missing = [uid for uid in expected_ids if uid not in present_ids]
        if missing:
            print(
                f"MISSING {len(missing)} shard(s) in {shards_dir}: {', '.join(missing[:20])}"
                + (" ..." if len(missing) > 20 else ""),
                file=sys.stderr,
            )
            raise SystemExit(1)

    merged: list[dict] = []
    if args.also_include is not None:
        base_path = args.also_include.resolve()
        if not base_path.exists():
            raise SystemExit(f"--also-include file does not exist: {base_path}")
        merged.extend(read_validated_jsonl(base_path))

    for sf in shard_files:
        merged.extend(read_validated_jsonl(sf))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as out:
        for rec in merged:
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Merged {len(shard_files)} shard(s) -> {len(merged)} records in {args.output}")


if __name__ == "__main__":
    main()
