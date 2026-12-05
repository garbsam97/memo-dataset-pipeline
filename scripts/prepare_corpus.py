#!/usr/bin/env python3
"""Prepare a user documentation corpus for the MeMo Reflection QA pipeline.

Implements Appendix D chunking (single-chunk for compact documents, structure-preserving
line-based sliding window with overlap for long documents) and initial document grouping
bounded by --max-group-size to control Step 5's O(k * C^2 * Q^2) cost.

Also supports --sync-groups <run_dir> to re-sync group_id in chunks.jsonl after
manual edits to groups.json.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

DEFAULT_EXTENSIONS = {
    ".md",
    ".txt",
    ".rst",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".tex",
    ".html",
    ".csv",
}

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}


def is_relative_to(path: Path, other: Path) -> bool:
    try:
        path.resolve().relative_to(other.resolve())
        return True
    except ValueError:
        return False


def discover_files(input_path: Path, extensions: set[str], output_path: Path) -> list[Path]:
    if input_path.is_file():
        return [input_path]
    files: list[Path] = []
    out_resolved = output_path.resolve()
    for p in sorted(input_path.rglob("*")):
        if not p.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in p.relative_to(input_path).parts[:-1]):
            continue
        if is_relative_to(p, out_resolved):
            continue
        if p.suffix.lower() in extensions:
            files.append(p)
    return files


def chunk_text_preserving_lines(text: str, max_words: int, overlap_ratio: float) -> list[str]:
    """Split text into chunks of <= max_words while preserving newlines and indentation."""
    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped.split()) <= max_words:
        return [stripped]

    # Build atomic line units; only split an individual line if that single line exceeds max_words.
    units: list[tuple[str, int]] = []
    for line in stripped.splitlines():
        words = line.split()
        if len(words) <= max_words:
            units.append((line, len(words)))
        else:
            # Single giant line fallback: split into word slices
            step_w = max(1, max_words - int(max_words * overlap_ratio))
            pos = 0
            while pos < len(words):
                end_w = min(len(words), pos + max_words)
                slice_text = " ".join(words[pos:end_w])
                units.append((slice_text, end_w - pos))
                if end_w == len(words):
                    break
                pos += step_w

    overlap_words = int(max_words * overlap_ratio) if overlap_ratio > 0.0 else 0
    chunks: list[str] = []
    start = 0
    n = len(units)

    while start < n:
        cur_words = 0
        end = start
        while end < n and (cur_words + units[end][1] <= max_words or end == start):
            cur_words += units[end][1]
            end += 1

        chunk_str = "\n".join(u[0] for u in units[start:end]).strip()
        if chunk_str:
            chunks.append(chunk_str)

        if end >= n:
            break

        if overlap_words <= 0:
            start = end
        else:
            # Walk backward from `end` to gather ~overlap_words while ensuring forward progress
            back_words = 0
            next_start = end
            while next_start > start + 1 and back_words < overlap_words:
                next_start -= 1
                back_words += units[next_start][1]
            start = next_start if next_start > start else end

    return chunks


def balanced_batches(items: list, max_size: int) -> list[list]:
    """Partition items into batches of <= max_size, avoiding an orphan batch of size 1."""
    if len(items) <= max_size:
        return [items] if items else []

    batches = [items[i : i + max_size] for i in range(0, len(items), max_size)]
    if len(batches) >= 2 and len(batches[-1]) == 1 and max_size >= 3:
        moved = batches[-2].pop()
        batches[-1].insert(0, moved)
    return batches


def sync_groups(run_dir: Path) -> None:
    """Re-sync group_id inside chunks.jsonl and num_groups in manifest.json from groups.json."""
    run_dir = run_dir.resolve()
    groups_path = run_dir / "groups.json"
    chunks_path = run_dir / "chunks.jsonl"
    manifest_path = run_dir / "manifest.json"

    if not groups_path.exists() or not chunks_path.exists():
        raise SystemExit(f"Expected groups.json and chunks.jsonl in {run_dir}")

    groups = json.loads(groups_path.read_text(encoding="utf-8-sig"))
    chunk_to_group: dict[str, str] = {}
    oversized: list[str] = []
    for g in groups:
        gid = g["group_id"]
        cids = g.get("chunk_ids", [])
        if len(cids) > 12:
            oversized.append(f"{gid} ({len(cids)} chunks)")
        for cid in cids:
            chunk_to_group[cid] = gid

    updated_chunks: list[dict] = []
    with chunks_path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            rec["group_id"] = chunk_to_group.get(rec["chunk_id"], "grp_000")
            updated_chunks.append(rec)

    with chunks_path.open("w", encoding="utf-8") as f:
        for rec in updated_chunks:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        manifest["num_groups"] = len(groups)
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    msg = f"Synced {len(updated_chunks)} chunks across {len(groups)} groups in {run_dir}"
    if oversized:
        msg += f" (WARNING: groups exceeding cap C<=12: {', '.join(oversized)})"
    print(msg)


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare corpus for MeMo pipeline.")
    parser.add_argument("--input", type=Path, help="Input file or directory")
    parser.add_argument("--output", type=Path, help="Run output directory")
    parser.add_argument(
        "--sync-groups",
        type=Path,
        help="Re-sync group_id in chunks.jsonl from an edited groups.json inside this run directory",
    )
    parser.add_argument("--max-words", type=int, default=4000, help="Max words per chunk (default: 4000)")
    parser.add_argument("--overlap-ratio", type=float, default=0.10, help="Sliding window overlap in [0, 1) (default: 0.10)")
    parser.add_argument("--max-group-size", type=int, default=12, help="Max chunks per Step 5 group (default: 12)")
    parser.add_argument(
        "--extensions",
        type=str,
        default=",".join(sorted(DEFAULT_EXTENSIONS)),
        help="Comma-separated file extensions to ingest",
    )
    args = parser.parse_args()

    if args.sync_groups is not None:
        sync_groups(args.sync_groups)
        return

    if args.input is None or args.output is None:
        raise SystemExit("Both --input and --output are required unless --sync-groups is specified.")
    if args.max_words <= 0:
        raise SystemExit(f"--max-words must be > 0 (got {args.max_words})")
    if not (0.0 <= args.overlap_ratio < 1.0):
        raise SystemExit(f"--overlap-ratio must be in [0.0, 1.0) (got {args.overlap_ratio})")
    if args.max_group_size < 2:
        raise SystemExit(f"--max-group-size must be >= 2 (got {args.max_group_size})")

    extensions = {
        ext.strip().lower() if ext.strip().startswith(".") else f".{ext.strip().lower()}"
        for ext in args.extensions.split(",")
        if ext.strip()
    }

    input_path = args.input.resolve()
    if not input_path.exists():
        raise SystemExit(f"Input path does not exist: {input_path}")

    output_path = args.output.resolve()
    files = discover_files(input_path, extensions, output_path)
    if not files:
        raise SystemExit(f"No matching files found under {input_path} for extensions {sorted(extensions)}")

    output_path.mkdir(parents=True, exist_ok=True)
    chunks_out = output_path / "chunks.jsonl"
    groups_out = output_path / "groups.json"
    manifest_out = output_path / "manifest.json"

    docs_meta: list[dict] = []
    skipped_empty_files: list[str] = []
    encoding_replacements: dict[str, int] = {}
    all_chunks: list[dict] = []
    forbidden_tokens: set[str] = set()
    single_chunk_by_dir: dict[str, list[dict]] = defaultdict(list)
    groups: list[dict] = []

    doc_counter = 0
    for file_path in files:
        rel_path = (
            file_path.name
            if input_path.is_file()
            else str(file_path.relative_to(input_path)).replace("\\", "/")
        )
        raw_text = file_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if not raw_text:
            skipped_empty_files.append(rel_path)
            continue

        repl_count = raw_text.count("\ufffd")
        if repl_count > 0:
            encoding_replacements[rel_path] = repl_count

        doc_counter += 1
        doc_id = f"doc_{doc_counter:03d}"
        parent_key = str(Path(rel_path).parent).replace("\\", "/")

        text_chunks = chunk_text_preserving_lines(raw_text, args.max_words, args.overlap_ratio)
        total_chunks = len(text_chunks)

        forbidden_tokens.add(doc_id)
        forbidden_tokens.add(file_path.name)
        if "/" in rel_path:
            forbidden_tokens.add(rel_path)

        doc_chunk_ids: list[str] = []
        for c_idx, c_text in enumerate(text_chunks):
            chunk_id = f"{doc_id}__c{c_idx:02d}"
            forbidden_tokens.add(chunk_id)
            wc = len(c_text.split())
            est_tokens = int(round(wc * 1.3))
            rec = {
                "chunk_id": chunk_id,
                "doc_id": doc_id,
                "group_id": "grp_000",
                "chunk_index": c_idx,
                "total_chunks": total_chunks,
                "word_count": wc,
                "est_tokens": est_tokens,
                "text": c_text,
            }
            all_chunks.append(rec)
            doc_chunk_ids.append(chunk_id)

        doc_entry = {
            "doc_id": doc_id,
            "source_rel_path": rel_path,
            "word_count": len(raw_text.split()),
            "num_chunks": total_chunks,
            "chunk_ids": doc_chunk_ids,
        }
        docs_meta.append(doc_entry)

        if total_chunks > 1:
            for sub in balanced_batches(doc_chunk_ids, args.max_group_size):
                groups.append(
                    {
                        "group_id": f"grp_{len(groups) + 1:03d}",
                        "rationale": f"multi_chunk_doc:{rel_path}",
                        "doc_ids": [doc_id],
                        "chunk_ids": sub,
                    }
                )
        else:
            single_chunk_by_dir[parent_key].append(doc_entry)

    if not docs_meta:
        raise SystemExit(f"All {len(files)} discovered files were empty; nothing to prepare.")

    for parent_key in sorted(single_chunk_by_dir):
        for batch in balanced_batches(single_chunk_by_dir[parent_key], args.max_group_size):
            groups.append(
                {
                    "group_id": f"grp_{len(groups) + 1:03d}",
                    "rationale": f"folder:{parent_key}",
                    "doc_ids": [e["doc_id"] for e in batch],
                    "chunk_ids": [cid for e in batch for cid in e["chunk_ids"]],
                }
            )

    chunk_to_group = {cid: g["group_id"] for g in groups for cid in g["chunk_ids"]}
    for rec in all_chunks:
        rec["group_id"] = chunk_to_group.get(rec["chunk_id"], "grp_000")

    with chunks_out.open("w", encoding="utf-8") as f:
        for rec in all_chunks:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    groups_out.write_text(json.dumps(groups, indent=2, ensure_ascii=False), encoding="utf-8")

    manifest = {
        "input_path": str(input_path),
        "num_documents": len(docs_meta),
        "num_chunks": len(all_chunks),
        "num_groups": len(groups),
        "max_words": args.max_words,
        "overlap_ratio": args.overlap_ratio,
        "max_group_size": args.max_group_size,
        "total_words": sum(d["word_count"] for d in docs_meta),
        "est_total_tokens": sum(c["est_tokens"] for c in all_chunks),
        "skipped_empty_files": skipped_empty_files,
        "encoding_replacements": encoding_replacements,
        "forbidden_leak_tokens": sorted(forbidden_tokens),
        "documents": docs_meta,
    }
    manifest_out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"Prepared {len(docs_meta)} documents -> {len(all_chunks)} chunks "
        f"across {len(groups)} groups in {output_path}"
        + (f" (skipped {len(skipped_empty_files)} empty files)" if skipped_empty_files else "")
    )


if __name__ == "__main__":
    main()
