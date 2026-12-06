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
from datetime import datetime, timezone
from pathlib import Path

import corpus_registry as reg
import stitch
from corpus_registry import balanced_batches  # noqa: F401  (re-exported for callers)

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
        if reg.is_bridge(g):
            continue  # bridge groups overlap primary groups; a chunk's group_id is its primary group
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

    prev_registry = reg.load_registry(run_dir)
    if prev_registry is not None:
        stale_groups = reg.stale_for_group_edit(prev_registry, groups)
        generation = prev_registry.get("generation", 1) + (1 if stale_groups else 0)
        archived = reg.archive_stale(run_dir, generation, {"step5": stale_groups}) if stale_groups else []
        prev_registry["groups"] = {g["group_id"]: {"chunk_ids": g.get("chunk_ids", [])} for g in groups}
        prev_registry["generation"] = generation
        reg.write_registry(run_dir, prev_registry)
        if stale_groups:
            print(f"Groups changed vs registry: {', '.join(stale_groups)}; archived {len(archived)} stale file(s) "
                  f"(Step 5 for these groups must be regenerated)")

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
    parser.add_argument(
        "--full-rebuild",
        action="store_true",
        help="Ignore registry.json and re-prepare from scratch; existing shards/merged files are archived, not deleted",
    )
    parser.add_argument(
        "--stitch",
        action="store_true",
        help="Join consecutive files cut mid-sentence (page-range exports) into one logical document before chunking",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the delta plan without writing or moving anything")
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

    registry = reg.load_registry(output_path)
    shards_dir = output_path / "shards"
    has_shards = shards_dir.is_dir() and any(shards_dir.rglob("*.jsonl"))
    if args.full_rebuild:
        previous = None
    elif registry is None and has_shards:
        raise SystemExit(
            f"{output_path} has shards but no {reg.REGISTRY_NAME} (legacy run with positional ids). "
            "Re-run with --full-rebuild: existing shards are archived under .scratch/stale/, not deleted."
        )
    else:
        previous = registry
    generation = (registry or {}).get("generation", 0) + 1 if (registry or has_shards) else 1

    docs_meta: list[dict] = []
    skipped_empty_files: list[str] = []
    encoding_replacements: dict[str, int] = {}
    all_chunks: list[dict] = []
    forbidden_tokens: set[str] = set()
    taken_ids: dict[str, str] = {}

    def rel_of(fp: Path) -> str:
        return fp.name if input_path.is_file() else str(fp.relative_to(input_path)).replace("\\", "/")

    file_texts: dict[Path, str] = {}
    for fp in files:
        t = fp.read_text(encoding="utf-8-sig", errors="replace").strip()
        if t:
            file_texts[fp] = t
        else:
            skipped_empty_files.append(rel_of(fp))
    if args.stitch:
        sequences = stitch.plan_sequences(list(file_texts), file_texts)
    else:
        sequences = [[fp] for fp in file_texts]
    stitched_sequences = [[rel_of(fp) for fp in seq] for seq in sequences if len(seq) > 1]

    for seq in sequences:
        file_path = seq[0]
        rel_path = rel_of(file_path)
        member_paths = [rel_of(fp) for fp in seq]
        raw_text = (
            stitch.stitch_texts([file_texts[fp] for fp in seq]).strip() if len(seq) > 1 else file_texts[file_path]
        )

        repl_count = raw_text.count("�")
        if repl_count > 0:
            encoding_replacements[rel_path] = repl_count

        doc_id = reg.stable_doc_id(rel_path, taken_ids)
        taken_ids[doc_id] = rel_path

        text_chunks = chunk_text_preserving_lines(raw_text, args.max_words, args.overlap_ratio)
        total_chunks = len(text_chunks)

        forbidden_tokens.add(doc_id)
        for fp, mp in zip(seq, member_paths):
            forbidden_tokens.add(fp.name)
            if "/" in mp:
                forbidden_tokens.add(mp)

        doc_chunk_ids: list[str] = []
        chunk_sha: dict[str, str] = {}
        for c_idx, c_text in enumerate(text_chunks):
            chunk_id = f"{doc_id}__c{c_idx:02d}"
            forbidden_tokens.add(chunk_id)
            wc = len(c_text.split())
            sha = reg.sha256_text(c_text)
            all_chunks.append(
                {
                    "chunk_id": chunk_id,
                    "doc_id": doc_id,
                    "group_id": "grp_000",
                    "chunk_index": c_idx,
                    "total_chunks": total_chunks,
                    "word_count": wc,
                    "est_tokens": int(round(wc * 1.3)),
                    "sha256": sha,
                    "text": c_text,
                }
            )
            doc_chunk_ids.append(chunk_id)
            chunk_sha[chunk_id] = sha

        docs_meta.append(
            {
                "doc_id": doc_id,
                "source_rel_path": rel_path,
                **({"source_rel_paths": member_paths} if len(seq) > 1 else {}),
                "sha256": reg.sha256_text(raw_text),
                "word_count": len(raw_text.split()),
                "num_chunks": total_chunks,
                "chunk_ids": doc_chunk_ids,
                "chunk_sha": chunk_sha,
            }
        )

    if not docs_meta:
        raise SystemExit(f"All {len(files)} discovered files were empty; nothing to prepare.")

    groups_out = output_path / "groups.json"
    prev_groups: list[dict] = []
    if previous is not None and groups_out.exists():
        prev_groups = json.loads(groups_out.read_text(encoding="utf-8-sig"))
    prev_primary, prev_bridges = reg.split_groups(prev_groups)
    primary = reg.assign_groups(
        prev_primary, docs_meta, args.max_group_size, reserved_ids=tuple(g["group_id"] for g in prev_bridges)
    )
    groups = sorted(
        primary + reg.carry_bridges(prev_bridges, docs_meta), key=lambda g: reg._group_number(g["group_id"])
    )
    chunk_to_group = {cid: g["group_id"] for g in primary for cid in g["chunk_ids"]}
    for rec in all_chunks:
        rec["group_id"] = chunk_to_group.get(rec["chunk_id"], "grp_000")

    if previous is None and (registry is not None or has_shards):
        # Full rebuild over an existing run: every existing unit is stale.
        delta = reg.compute_delta(None, docs_meta, groups)
        for stage in reg.STAGES:
            delta["stale"][stage] = sorted(reg.existing_units(output_path, stage))
    else:
        delta = reg.compute_delta(previous, docs_meta, groups)

    changed_anything = any(delta["stale"][st] for st in reg.STAGES)
    if previous is not None and not changed_anything:
        generation = previous.get("generation", generation)  # nothing changed: same generation

    summary = (
        f"Delta (generation {generation}): docs +{len(delta['documents']['added'])} "
        f"~{len(delta['documents']['changed'])} -{len(delta['documents']['removed'])} "
        f"={len(delta['documents']['unchanged'])}; chunks +{len(delta['chunks']['added'])} "
        f"~{len(delta['chunks']['changed'])} -{len(delta['chunks']['removed'])} "
        f"={len(delta['chunks']['unchanged'])}; stale step5 groups: {len(delta['stale']['step5'])}"
    )
    if args.dry_run:
        print("[dry-run] " + summary)
        print(json.dumps(delta, indent=2, ensure_ascii=False))
        return

    output_path.mkdir(parents=True, exist_ok=True)
    archived = reg.archive_stale(output_path, generation, delta["stale"])

    with (output_path / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for rec in all_chunks:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    groups_out.write_text(json.dumps(groups, indent=2, ensure_ascii=False), encoding="utf-8")

    public_docs = [{k: v for k, v in d.items() if k != "chunk_sha"} for d in docs_meta]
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
        "stitched_sequences": stitched_sequences,
        "skipped_empty_files": skipped_empty_files,
        "encoding_replacements": encoding_replacements,
        "forbidden_leak_tokens": sorted(forbidden_tokens),
        "documents": public_docs,
    }
    (output_path / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    new_registry = reg.build_registry(
        previous,
        generation,
        {"max_words": args.max_words, "overlap_ratio": args.overlap_ratio, "max_group_size": args.max_group_size},
        docs_meta,
        groups,
    )
    reg.write_registry(output_path, new_registry)

    chunk_ids = [c["chunk_id"] for c in all_chunks]
    todo = reg.todo_units(output_path, chunk_ids, [d["doc_id"] for d in docs_meta], groups)
    scratch = output_path / ".scratch"
    if scratch.is_dir():
        (scratch / "doc_index.json").write_text(
            json.dumps(
                {"documents": [{"doc_id": d["doc_id"], "path": d["source_rel_path"], "title": Path(d["source_rel_path"]).stem,
                                "num_chunks": d["num_chunks"]} for d in docs_meta]},
                indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        with (scratch / "chunks_view.jsonl").open("w", encoding="utf-8") as f:
            for c in all_chunks:
                f.write(json.dumps({k: c[k] for k in ("chunk_id", "doc_id", "group_id", "word_count", "est_tokens", "sha256")},
                                   ensure_ascii=False) + "\n")
        (scratch / "delta_plan.json").write_text(
            json.dumps(
                {"generation": generation, "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "documents": delta["documents"], "chunks": {k: len(v) for k, v in delta["chunks"].items()},
                 "archived": archived, "todo": todo},
                indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        with (scratch / "ops.log").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "step": "prepare",
                                "unit": f"generation_{generation}", "status": "ok", "note": summary}, ensure_ascii=False) + "\n")

    print(
        f"Prepared {len(docs_meta)} documents -> {len(all_chunks)} chunks "
        f"across {len(groups)} groups in {output_path}"
        + (f" (skipped {len(skipped_empty_files)} empty files)" if skipped_empty_files else "")
    )
    print(summary)
    if archived:
        print(f"Archived {len(archived)} stale file(s) under .scratch/stale/g{generation:03d}/")
    print("Units to (re)generate: " + ", ".join(f"{st}={len(u)}" for st, u in todo.items()))


if __name__ == "__main__":
    main()
