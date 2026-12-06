#!/usr/bin/env python3
"""Validate MeMo Reflection QA stages, audit invariants, and export SFT datasets.

Supported export formats (--formats, comma-separated or 'all'):
- jsonl   : chat-formatted JSONL (memo_sft.jsonl) + qa_pairs.jsonl
- json    : JSON array (memo_sft.json) + qa_pairs.json
- parquet : Apache Parquet (memo_sft.parquet) via pyarrow
- bin     : Memory-mapped uint16/uint32 token shards + int32 answer-masked labels
            + index.json compatible with llm_scratch.binary_dataset.BinaryShardedDataset

Checks:
- Required manifest.json (UTF-8 / UTF-8-BOM safe)
- Schema validity, field types, ID uniqueness, origin_step on step3_verified
- Case-insensitive shortcut leakage detection (with --allow-filenames allowlist)
- Step 5 multi-source support invariant (list type + >= 2 distinct chunk_ids or doc_ids)
- Step 4 target-entity leakage warning
- Coverage against chunks.jsonl and groups.json (including mandatory Step 5 on C >= 2)
- Deduplication + conflicting-answer detection
- Appendix K gzip level-9 compression ratio (computed excluding abstention.jsonl)
- Deterministic shuffling (--seed) and optional train/val split (--val-ratio)
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from qa_taxonomy import ANGLES, CAUSAL_ANGLES, DIRECTIONS

ALLOWED_STEPS = {
    "step1_direct",
    "step1_indirect",
    "step2_consolidated",
    "step3_verified",
    "step4_entity",
    "step5_converging",
    "step5_parallel",
    "abstention",
}

ALLOWED_ORIGIN_STEPS = {
    "step1_direct",
    "step1_indirect",
    "step2_consolidated",
}

ALLOWED_RELATION_TYPES = {
    None,
    "intra_chunk_consolidation",
    "entity_surfacing",
    "converging_clues",
    "parallel_properties",
    "abstention",
}

SUPPORTED_FORMATS = {"jsonl", "json", "parquet", "bin"}

POINTER_WARNING_RE = re.compile(
    r"\b(in the table above|as noted above|in this document|in the text above|"
    r"the author states|across both documents|in section\s+\d+|"
    r"nel documento sopra|il documento sopra|nella tabella sopra|"
    r"in questo file|questo documento|questo modulo|secondo il testo|sezione\s+\d+)\b",
    re.IGNORECASE,
)


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records: list[dict] = []
    with path.open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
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


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def find_leakage(text: str, forbidden_tokens: list[str]) -> list[str]:
    hits: list[str] = []
    for tok in forbidden_tokens:
        if not tok:
            continue
        pattern = r"(?<![A-Za-z0-9_])" + re.escape(tok) + r"(?![A-Za-z0-9_])"
        if re.search(pattern, text, flags=re.IGNORECASE):
            hits.append(tok)
    return hits


def compute_question_metrics(records: list[dict]) -> dict:
    """Coverage of the question-writing extension (angle / direction / fact_id)."""
    angle_counts = Counter(r["angle"] for r in records if r.get("angle"))
    direction_counts = Counter(r["direction"] for r in records if r.get("direction"))
    facts: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for r in records:
        if r.get("fact_id") and r.get("angle") and r.get("direction"):
            facts[r["fact_id"]].add((r["angle"], r["direction"]))
    multi = sum(1 for slots in facts.values() if len(slots) >= 2)
    causal_facts = {r["fact_id"] for r in records if r.get("causal") is True and r.get("fact_id")}
    reversed_facts = {
        r["fact_id"] for r in records
        if r.get("fact_id") and r.get("direction") == "reverse" and r.get("angle") in CAUSAL_ANGLES
    }
    covered_causal = len(causal_facts & reversed_facts)
    reverse_causal = sum(1 for r in records if r.get("direction") == "reverse" and r.get("angle") in CAUSAL_ANGLES)
    tagged = sum(1 for r in records if r.get("angle") and r.get("direction"))
    cross = [r for r in records if r.get("step") in ("step5_converging", "step5_parallel")]
    cited = Counter(min(len(set(r.get("chunk_ids") or [])), 4) for r in cross)
    return {
        "step5_pairs": len(cross),
        "step5_share": round(len(cross) / len(records), 4) if records else 0.0,
        "step5_chunks_cited": {("4+" if k == 4 else str(k)): v for k, v in sorted(cited.items())},
        "step5_reverse_pairs": sum(1 for r in cross if r.get("direction") == "reverse"),
        "pairs_tagged": tagged,
        "pairs_total": len(records),
        "angle_counts": dict(angle_counts),
        "direction_counts": dict(direction_counts),
        "facts_total": len(facts),
        "facts_with_multiple_angles": multi,
        "multi_angle_fact_ratio": round(multi / len(facts), 4) if facts else 0.0,
        "reverse_causal_pairs": reverse_causal,
        "causal_facts": len(causal_facts),
        "causal_facts_with_reverse": covered_causal,
        "reverse_causal_coverage": round(covered_causal / len(causal_facts), 4) if causal_facts else None,
    }


def load_question_options(run_dir: Path) -> dict:
    path = run_dir / "requirements.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")).get("questions", {}) or {}
    except (ValueError, OSError):
        return {}


def format_qa_record(r: dict) -> dict:
    rec = {
        "id": r["id"],
        "question": r["question"].strip(),
        "answer": r["answer"].strip(),
        "step": r["step"],
        "origin_step": r.get("origin_step"),
        "doc_ids": r["doc_ids"],
        "chunk_ids": r["chunk_ids"],
        "group_id": r.get("group_id"),
        "entities": r.get("entities", []),
        "relation_type": r.get("relation_type"),
    }
    for key in ("fact_id", "angle", "direction", "causal"):
        if r.get(key) is not None:
            rec[key] = r[key]
    return rec


def format_sft_record(rec: dict, system_prompt: str) -> dict:
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": rec["question"].strip()})
    messages.append({"role": "assistant", "content": rec["answer"].strip()})
    return {"messages": messages}


def parse_formats(raw: str) -> list[str]:
    items = [x.strip().lower() for x in raw.split(",") if x.strip()]
    if not items:
        return ["jsonl"]
    if "all" in items:
        return ["jsonl", "json", "parquet", "bin"]
    invalid = [x for x in items if x not in SUPPORTED_FORMATS]
    if invalid:
        raise SystemExit(f"Unsupported format(s): {invalid}. Choose from {sorted(SUPPORTED_FORMATS)} or 'all'.")
    # Preserve user order without duplicates
    seen: set[str] = set()
    ordered: list[str] = []
    for x in items:
        if x not in seen:
            seen.add(x)
            ordered.append(x)
    return ordered


def export_jsonl(path: Path, items: list[dict]) -> str:
    with path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return str(path)


def export_json(path: Path, items: list[dict]) -> str:
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(path)


def export_parquet(path: Path, records: list[dict], system_prompt: str) -> str:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise SystemExit(
            "Parquet export requires 'pyarrow'. Install it (e.g. `uv add pyarrow` or `pip install pyarrow`)."
        ) from exc

    rows = []
    for r in records:
        sft = format_sft_record(r, system_prompt)
        rows.append(
            {
                "id": r["id"],
                "question": r["question"].strip(),
                "answer": r["answer"].strip(),
                "step": r["step"],
                "origin_step": r.get("origin_step"),
                "doc_ids": r["doc_ids"],
                "chunk_ids": r["chunk_ids"],
                "group_id": r.get("group_id"),
                "entities": r.get("entities", []),
                "relation_type": r.get("relation_type"),
                "messages": sft["messages"],
            }
        )
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, path)
    return str(path)


class _TokenizerAdapter:
    """Unified wrapper over local tokenizers.Tokenizer JSON or HF AutoTokenizer."""

    def __init__(self, tokenizer_spec: str) -> None:
        self.spec = tokenizer_spec
        self.mode = ""
        self.tok: Any = None
        self.vocab_size = 0
        self.eos_id: int | None = None
        self.tokenizer_id = tokenizer_spec

        p = Path(tokenizer_spec)
        if p.is_file() and p.suffix.lower() == ".json":
            try:
                from tokenizers import Tokenizer
            except ImportError as exc:
                raise SystemExit("Loading a tokenizer.json file requires the 'tokenizers' package.") from exc
            self.tok = Tokenizer.from_file(str(p))
            self.mode = "tokenizers"
            self.vocab_size = int(self.tok.get_vocab_size())
            self.tokenizer_id = p.stem
            for cand in ("<|eot_id|>", "<|im_end|>", "<eos>", "</s>", "<|endoftext|>"):
                tid = self.tok.token_to_id(cand)
                if tid is not None:
                    self.eos_id = int(tid)
                    break
        else:
            try:
                from transformers import AutoTokenizer
            except ImportError as exc:
                raise SystemExit(
                    "Loading a HuggingFace tokenizer directory/ID requires the 'transformers' package."
                ) from exc
            self.tok = AutoTokenizer.from_pretrained(tokenizer_spec)
            self.mode = "transformers"
            self.vocab_size = int(len(self.tok))
            self.eos_id = int(self.tok.eos_token_id) if self.tok.eos_token_id is not None else None
            self.tokenizer_id = p.name if p.exists() else tokenizer_spec

    def encode_sft_example(self, messages: list[dict], question: str, answer: str, system_prompt: str) -> tuple[list[int], list[int]]:
        """Return (token_ids, labels) where prompt tokens have label -100 and answer tokens have label == token_id."""
        if self.mode == "transformers" and getattr(self.tok, "chat_template", None):
            prompt_msgs = [m for m in messages if m["role"] != "assistant"]
            prompt_str = self.tok.apply_chat_template(prompt_msgs, tokenize=False, add_generation_prompt=True)
            full_str = self.tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=False)
            prompt_ids = list(self.tok.encode(prompt_str, add_special_tokens=False))
            full_ids = list(self.tok.encode(full_str, add_special_tokens=False))
            if self.eos_id is not None and (not full_ids or full_ids[-1] != self.eos_id):
                full_ids.append(self.eos_id)
            mask_len = min(len(prompt_ids), len(full_ids))
            labels = [-100] * mask_len + full_ids[mask_len:]
            return full_ids, labels

        # Fallback formatting (works cleanly for raw tokenizers.Tokenizer or models without chat_template)
        prefix = f"System: {system_prompt}\n\n" if system_prompt else ""
        prompt_text = f"{prefix}Question: {question.strip()}\nAnswer: "
        answer_text = f"{answer.strip()}"

        if self.mode == "tokenizers":
            prompt_ids = list(self.tok.encode(prompt_text).ids)
            answer_ids = list(self.tok.encode(answer_text).ids)
        else:
            prompt_ids = list(self.tok.encode(prompt_text, add_special_tokens=False))
            answer_ids = list(self.tok.encode(answer_text, add_special_tokens=False))

        if self.eos_id is not None:
            answer_ids.append(self.eos_id)

        full_ids = prompt_ids + answer_ids
        labels = [-100] * len(prompt_ids) + answer_ids
        return full_ids, labels


def export_binary(
    out_dir: Path,
    records: list[dict],
    system_prompt: str,
    tokenizer: _TokenizerAdapter,
    dtype_name: str,
    max_shard_tokens: int,
) -> dict[str, Any]:
    try:
        import numpy as np
    except ImportError as exc:
        raise SystemExit("Binary export requires 'numpy'. Install it (e.g. `uv add numpy`).") from exc

    if dtype_name == "uint16" and tokenizer.vocab_size > 65535:
        print(
            f"WARNING: vocab_size={tokenizer.vocab_size} exceeds uint16 max (65535); upgrading binary dtype to uint32.",
            file=sys.stderr,
        )
        dtype_name = "uint32"

    np_dtype = np.uint16 if dtype_name == "uint16" else np.uint32
    out_dir.mkdir(parents=True, exist_ok=True)

    shards_meta: list[dict[str, Any]] = []
    cur_tokens: list[int] = []
    cur_labels: list[int] = []
    total_tokens = 0
    shard_idx = 0

    def flush_shard() -> None:
        nonlocal shard_idx, cur_tokens, cur_labels, total_tokens
        if not cur_tokens:
            return
        tok_name = f"shard_{shard_idx:04d}.bin"
        lbl_name = f"shard_{shard_idx:04d}.labels.bin"
        np.array(cur_tokens, dtype=np_dtype).tofile(str(out_dir / tok_name))
        np.array(cur_labels, dtype=np.int32).tofile(str(out_dir / lbl_name))
        shards_meta.append(
            {
                "path": tok_name,
                "labels_path": lbl_name,
                "num_tokens": len(cur_tokens),
            }
        )
        total_tokens += len(cur_tokens)
        shard_idx += 1
        cur_tokens = []
        cur_labels = []

    for r in records:
        sft = format_sft_record(r, system_prompt)
        ids, lbls = tokenizer.encode_sft_example(sft["messages"], r["question"], r["answer"], system_prompt)
        if cur_tokens and len(cur_tokens) + len(ids) > max_shard_tokens:
            flush_shard()
        cur_tokens.extend(ids)
        cur_labels.extend(lbls)

    flush_shard()

    index_data = {
        "tokenizer_id": tokenizer.tokenizer_id,
        "vocab_size": tokenizer.vocab_size,
        "dtype": dtype_name,
        "labels_dtype": "int32",
        "total_tokens": total_tokens,
        "total_examples": len(records),
        "shards": shards_meta,
    }
    index_path = out_dir / "index.json"
    index_path.write_text(json.dumps(index_data, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"index": str(index_path), "total_tokens": total_tokens, "num_shards": len(shards_meta), "dtype": dtype_name}


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate and export MeMo SFT dataset.")
    parser.add_argument("--run-dir", required=True, type=Path, help="Pipeline run directory")
    parser.add_argument(
        "--formats",
        type=str,
        default="jsonl",
        help="Comma-separated export formats: jsonl,json,parquet,bin or 'all' (default: jsonl)",
    )
    parser.add_argument(
        "--tokenizer",
        type=str,
        default="",
        help="Tokenizer path (tokenizer.json or HF dir) or HF repo ID; required when 'bin' is in --formats",
    )
    parser.add_argument(
        "--bin-dtype",
        choices=["uint16", "uint32"],
        default="uint16",
        help="Token dtype for binary shards (default: uint16, compatible with BinaryShardedDataset)",
    )
    parser.add_argument(
        "--bin-shard-tokens",
        type=int,
        default=100_000_000,
        help="Max tokens per binary shard (default: 100000000)",
    )
    parser.add_argument(
        "--system-prompt",
        type=str,
        default="",
        help="Optional system prompt in target_language (default: empty / omitted per Sec. 4.2)",
    )
    parser.add_argument("--skip-step3", action="store_true", help="Use step2_con.jsonl as base QA when Step 3 was skipped")
    parser.add_argument("--allow-missing-step5", action="store_true", help="Allow missing Step 5 coverage on C>=2 groups")
    parser.add_argument(
        "--allow-filenames",
        type=str,
        default="",
        help="Comma-separated filenames exempted from leakage detection (e.g. pyproject.toml)",
    )
    parser.add_argument(
        "--min-multi-angle-ratio",
        type=float,
        default=0.2,
        help="With questions.multi_angle enabled, warn when fewer than this fraction of facts have >= 2 angles (default 0.2)",
    )
    parser.add_argument(
        "--min-reverse-causal-coverage",
        type=float,
        default=0.8,
        help="With questions.reverse_causal enabled and >= 3 causal facts, warn below this share of causal facts having a reverse causal pair (default 0.8)",
    )
    parser.add_argument("--allow-warnings", action="store_true", help="Exit 0 even when soft warnings are present")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for shuffling & val split (default: 42)")
    parser.add_argument("--no-shuffle", action="store_true", help="Disable deterministic shuffling of exported splits")
    parser.add_argument("--val-ratio", type=float, default=0.0, help="Optional validation split ratio in [0.0, 0.5)")
    args = parser.parse_args()

    formats = parse_formats(args.formats)
    if "bin" in formats and not args.tokenizer.strip():
        raise SystemExit("--tokenizer is required when 'bin' is included in --formats.")
    if args.bin_shard_tokens <= 0:
        raise SystemExit(f"--bin-shard-tokens must be > 0 (got {args.bin_shard_tokens})")
    if not (0.0 <= args.val_ratio < 0.5):
        raise SystemExit(f"--val-ratio must be in [0.0, 0.5) (got {args.val_ratio})")

    run_dir = args.run_dir.resolve()
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"Required manifest.json not found in {run_dir}; run prepare_corpus.py first.")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    allow_filenames = {x.strip().lower() for x in args.allow_filenames.split(",") if x.strip()}
    forbidden_tokens: list[str] = [
        tok
        for tok in manifest.get("forbidden_leak_tokens", [])
        if tok.lower() not in allow_filenames
    ]

    valid_doc_ids = {d["doc_id"] for d in manifest.get("documents", [])}
    chunks_path = run_dir / "chunks.jsonl"
    valid_chunk_ids = {c["chunk_id"] for c in load_jsonl(chunks_path)} if chunks_path.exists() else set()
    groups_path = run_dir / "groups.json"
    groups = json.loads(groups_path.read_text(encoding="utf-8-sig")) if groups_path.exists() else []

    base_stage_path = run_dir / ("step2_con.jsonl" if args.skip_step3 else "step3_ver.jsonl")
    if not base_stage_path.exists():
        raise SystemExit(
            f"Required base QA file missing: {base_stage_path} "
            f"(use --skip-step3 if Step 3 was intentionally skipped)."
        )

    stage_files = [
        base_stage_path,
        run_dir / "step4_ent.jsonl",
        run_dir / "step5_cross.jsonl",
        run_dir / "abstention.jsonl",
    ]

    all_records: list[dict] = []
    for sf in stage_files:
        all_records.extend(load_jsonl(sf))

    if not all_records:
        raise SystemExit(f"No QA records found across stage files in {run_dir}.")

    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    question_to_answers: dict[str, set[str]] = defaultdict(set)

    valid_records: list[dict] = []
    schema_errors_dropped = 0
    duplicates_removed = 0
    step_counts: Counter[str] = Counter()
    origin_step_counts: Counter[str] = Counter()
    covered_chunks: set[str] = set()
    covered_docs: set[str] = set()
    step5_groups_covered: set[str] = set()
    seen_fact_slots: set[tuple[str, str, str]] = set()

    for idx, rec in enumerate(all_records):
        rec_id = rec.get("id")
        if not isinstance(rec_id, str) or not rec_id.strip():
            errors.append(f"record_{idx}: missing or invalid 'id'")
            schema_errors_dropped += 1
            continue
        if rec_id in seen_ids:
            errors.append(f"{rec_id}: duplicate record id")
        seen_ids.add(rec_id)

        q = rec.get("question")
        a = rec.get("answer")
        step = rec.get("step")
        doc_ids = rec.get("doc_ids")
        chunk_ids = rec.get("chunk_ids")
        entities = rec.get("entities")
        rel_type = rec.get("relation_type", None)

        record_invalid = False
        if not isinstance(q, str) or not q.strip():
            errors.append(f"{rec_id}: missing or empty 'question'")
            record_invalid = True
        if not isinstance(a, str) or not a.strip():
            errors.append(f"{rec_id}: missing or empty 'answer'")
            record_invalid = True
        if step not in ALLOWED_STEPS:
            errors.append(f"{rec_id}: invalid step '{step}'")
            record_invalid = True
        if not isinstance(doc_ids, list) or not all(isinstance(x, str) for x in doc_ids):
            errors.append(f"{rec_id}: 'doc_ids' must be a list of strings")
            record_invalid = True
        if not isinstance(chunk_ids, list) or not all(isinstance(x, str) for x in chunk_ids):
            errors.append(f"{rec_id}: 'chunk_ids' must be a list of strings")
            record_invalid = True
        if entities is not None and (not isinstance(entities, list) or not all(isinstance(x, str) for x in entities)):
            errors.append(f"{rec_id}: 'entities' must be a list of strings")
            record_invalid = True
        if rel_type not in ALLOWED_RELATION_TYPES:
            errors.append(f"{rec_id}: invalid relation_type '{rel_type}'")
            record_invalid = True
        angle, direction, fact_id = rec.get("angle"), rec.get("direction"), rec.get("fact_id")
        if angle is not None and angle not in ANGLES:
            errors.append(f"{rec_id}: invalid angle '{angle}' (allowed: {', '.join(ANGLES)})")
            record_invalid = True
        if direction is not None and direction not in DIRECTIONS:
            errors.append(f"{rec_id}: invalid direction '{direction}' (allowed: {', '.join(DIRECTIONS)})")
            record_invalid = True
        if rec.get("causal") is not None and not isinstance(rec.get("causal"), bool):
            errors.append(f"{rec_id}: 'causal' must be a boolean when present")
            record_invalid = True
        if fact_id is not None and not (isinstance(fact_id, str) and fact_id.strip()):
            errors.append(f"{rec_id}: 'fact_id' must be a non-empty string when present")
            record_invalid = True

        if record_invalid:
            schema_errors_dropped += 1
            continue

        if step != "abstention":
            unknown_docs = [d for d in doc_ids if valid_doc_ids and d not in valid_doc_ids]
            unknown_chunks = [c for c in chunk_ids if valid_chunk_ids and c not in valid_chunk_ids]
            if unknown_docs:
                errors.append(f"{rec_id}: unknown doc_ids {unknown_docs}")
            if unknown_chunks:
                errors.append(f"{rec_id}: unknown chunk_ids {unknown_chunks}")

        if step == "step3_verified":
            orig = rec.get("origin_step")
            if orig not in ALLOWED_ORIGIN_STEPS:
                errors.append(f"{rec_id}: step3_verified requires valid origin_step (got '{orig}')")

        q_leaks = find_leakage(q, forbidden_tokens)
        a_leaks = find_leakage(a, forbidden_tokens)
        if q_leaks or a_leaks:
            errors.append(f"{rec_id}: shortcut leakage detected (q={q_leaks}, a={a_leaks})")

        if step in {"step5_converging", "step5_parallel"}:
            if len(set(chunk_ids)) < 2 and len(set(doc_ids)) < 2:
                errors.append(f"{rec_id}: {step} must cite >= 2 distinct chunk_ids or doc_ids")
            if isinstance(rec.get("group_id"), str):
                step5_groups_covered.add(rec["group_id"])

        if step == "step4_entity" and entities:
            target_ent = entities[0].strip()
            if len(target_ent) >= 3:
                ent_pat = r"(?<![A-Za-z0-9_])" + re.escape(target_ent) + r"(?![A-Za-z0-9_])"
                if re.search(ent_pat, q, flags=re.IGNORECASE):
                    warnings.append(f"{rec_id}: step4_entity question appears to name target entity '{target_ent}'")

        if POINTER_WARNING_RE.search(q) or POINTER_WARNING_RE.search(a):
            warnings.append(f"{rec_id}: possible non-self-contained pointer phrase")

        norm_q = normalize_text(q)
        norm_a = normalize_text(a)
        key = (norm_q, norm_a)
        if key in seen_keys:
            duplicates_removed += 1
            continue
        seen_keys.add(key)
        question_to_answers[norm_q].add(norm_a)

        if isinstance(fact_id, str) and angle is not None and direction is not None:
            slot = (fact_id, angle, direction)
            if slot in seen_fact_slots:
                warnings.append(f"{rec_id}: fact '{fact_id}' already has a pair with angle '{angle}' / direction '{direction}' (paraphrase?)")
            seen_fact_slots.add(slot)

        valid_records.append(rec)
        step_counts[step] += 1
        if step == "step3_verified" and rec.get("origin_step"):
            origin_step_counts[rec["origin_step"]] += 1
        covered_chunks.update(chunk_ids)
        covered_docs.update(doc_ids)

    conflicting_q = [q for q, ans_set in question_to_answers.items() if len(ans_set) > 1]
    for cq in conflicting_q[:20]:
        warnings.append(f"Conflicting answers for identical question: '{cq[:80]}'")

    # Bridge groups (kind == "bridge") are optional: an empty Step 5 shard there is legitimate.
    multi_chunk_groups = [
        g for g in groups if len(g.get("chunk_ids", [])) >= 2 and g.get("kind") != "bridge"
    ]
    for g in groups:
        if len(g.get("chunk_ids", [])) > 12:
            warnings.append(f"Group {g['group_id']} exceeds cap C<=12 ({len(g['chunk_ids'])} chunks)")
    missing_step5_groups = [
        g["group_id"] for g in multi_chunk_groups if g["group_id"] not in step5_groups_covered
    ]
    if missing_step5_groups and (run_dir / "step5_units.json").exists():
        # Unit-based Step 5: merge_shards already verified every unit shard; a group may legitimately yield 0 pairs.
        warnings.append(f"Step 5 produced no pairs for {len(missing_step5_groups)} group(s): {', '.join(missing_step5_groups[:10])}")
    elif missing_step5_groups and not args.allow_missing_step5:
        errors.append(
            f"Mandatory Step 5 missing for {len(missing_step5_groups)} multi-chunk group(s): "
            f"{', '.join(missing_step5_groups[:10])}"
        )

    non_abstention = [r for r in valid_records if r["step"] != "abstention"]
    question_metrics = compute_question_metrics(non_abstention)
    question_opts = load_question_options(run_dir)
    if question_opts.get("reverse_causal") and non_abstention and question_metrics["reverse_causal_pairs"] == 0:
        warnings.append("questions.reverse_causal is enabled but no reverse-causal pair (direction=reverse, angle in cause/consequence/condition) exists")
    if (
        question_opts.get("reverse_causal")
        and question_metrics["causal_facts"] >= 3
        and question_metrics["reverse_causal_coverage"] < args.min_reverse_causal_coverage
    ):
        warnings.append(
            f"only {question_metrics['reverse_causal_coverage']:.0%} of causal facts "
            f"({question_metrics['causal_facts_with_reverse']}/{question_metrics['causal_facts']}) have a reverse causal pair "
            f"(minimum {args.min_reverse_causal_coverage:.0%})"
        )
    if question_opts.get("multi_angle") and question_metrics["facts_total"] >= 5 and (
        question_metrics["multi_angle_fact_ratio"] < args.min_multi_angle_ratio
    ):
        warnings.append(
            f"questions.multi_angle is enabled but only {question_metrics['multi_angle_fact_ratio']:.0%} of facts have >= 2 angles "
            f"(minimum {args.min_multi_angle_ratio:.0%})"
        )
    combined_bytes = "\n".join(
        f"{r['question']}\n{r['answer']}" for r in non_abstention
    ).encode("utf-8")
    compressed_bytes = gzip.compress(combined_bytes, compresslevel=9) if combined_bytes else b""
    compression_ratio = round(len(combined_bytes) / len(compressed_bytes), 2) if compressed_bytes else 0.0

    abstention_count = step_counts.get("abstention", 0)
    abstention_ratio = round(abstention_count / len(valid_records), 4) if valid_records else 0.0

    max_listed = 200
    report: dict[str, Any] = {
        "run_dir": str(run_dir),
        "skip_step3": args.skip_step3,
        "exported_formats": formats,
        "exported_files": {},
        "total_input_records": len(all_records),
        "total_deduped_records": len(valid_records),
        "schema_errors_dropped": schema_errors_dropped,
        "duplicates_removed": duplicates_removed,
        "conflicting_questions_count": len(conflicting_q),
        "step_counts": dict(step_counts),
        "origin_step_counts": dict(origin_step_counts),
        "coverage": {
            "chunks_covered": len(covered_chunks),
            "chunks_total": len(valid_chunk_ids),
            "docs_covered": len(covered_docs),
            "docs_total": len(valid_doc_ids),
            "step5_groups_covered": len(step5_groups_covered),
            "step5_groups_required": len(multi_chunk_groups),
        },
        "question_metrics": question_metrics,
        "abstention_ratio": abstention_ratio,
        "gzip_compression_ratio_non_abstention": compression_ratio,
        "recommended_sft_epochs_heuristic": 2 if compression_ratio >= 4.5 else 3,
        "recommended_lr": 2e-5,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors_truncated": len(errors) > max_listed,
        "warnings_truncated": len(warnings) > max_listed,
        "errors": errors[:max_listed],
        "warnings": warnings[:max_listed],
    }

    report_path = run_dir / "report.json"
    if errors:
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"VALIDATION FAILED with {len(errors)} error(s). See {report_path}", file=sys.stderr)
        for e in errors[:10]:
            print(f"  ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)

    if warnings and not args.allow_warnings:
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            f"VALIDATION STOPPED with {len(warnings)} warning(s) (pass --allow-warnings to override). "
            f"See {report_path}",
            file=sys.stderr,
        )
        for w in warnings[:10]:
            print(f"  WARNING: {w}", file=sys.stderr)
        raise SystemExit(1)

    export_records = list(valid_records)
    if not args.no_shuffle:
        rng = random.Random(args.seed)
        rng.shuffle(export_records)

    has_split = args.val_ratio > 0.0 and len(export_records) >= 2
    if has_split:
        val_size = max(1, int(round(len(export_records) * args.val_ratio)))
        val_recs = export_records[:val_size]
        train_recs = export_records[val_size:]
    else:
        train_recs, val_recs = [], []

    qa_items = [format_qa_record(r) for r in export_records]
    registry_path = run_dir / "registry.json"
    if registry_path.exists():
        # Provenance lives in qa_pairs (metadata) only; it never enters question/answer or memo_sft.
        registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
        for item in qa_items:
            item["provenance"] = {
                "generation": registry.get("generation"),
                "chunks": {c: registry["chunks"][c]["sha256"] for c in item["chunk_ids"] if c in registry.get("chunks", {})},
                "docs": {d: registry["documents"][d]["path"] for d in item["doc_ids"] if d in registry.get("documents", {})},
            }
    sft_items = [format_sft_record(r, args.system_prompt) for r in export_records]
    train_sft = [format_sft_record(r, args.system_prompt) for r in train_recs]
    val_sft = [format_sft_record(r, args.system_prompt) for r in val_recs]

    exported_files: dict[str, Any] = {}

    # Always write canonical qa_pairs.jsonl archive
    exported_files["qa_pairs_jsonl"] = export_jsonl(run_dir / "qa_pairs.jsonl", qa_items)

    if "jsonl" in formats:
        info: dict[str, str] = {"all": export_jsonl(run_dir / "memo_sft.jsonl", sft_items)}
        if has_split:
            info["train"] = export_jsonl(run_dir / "memo_sft_train.jsonl", train_sft)
            info["val"] = export_jsonl(run_dir / "memo_sft_val.jsonl", val_sft)
        exported_files["jsonl"] = info

    if "json" in formats:
        info = {
            "all": export_json(run_dir / "memo_sft.json", sft_items),
            "qa_pairs": export_json(run_dir / "qa_pairs.json", qa_items),
        }
        if has_split:
            info["train"] = export_json(run_dir / "memo_sft_train.json", train_sft)
            info["val"] = export_json(run_dir / "memo_sft_val.json", val_sft)
        exported_files["json"] = info

    if "parquet" in formats:
        info = {"all": export_parquet(run_dir / "memo_sft.parquet", export_records, args.system_prompt)}
        if has_split:
            info["train"] = export_parquet(run_dir / "memo_sft_train.parquet", train_recs, args.system_prompt)
            info["val"] = export_parquet(run_dir / "memo_sft_val.parquet", val_recs, args.system_prompt)
        exported_files["parquet"] = info

    if "bin" in formats:
        tok = _TokenizerAdapter(args.tokenizer.strip())
        bin_info: dict[str, Any] = {
            "all": export_binary(run_dir / "bin", export_records, args.system_prompt, tok, args.bin_dtype, args.bin_shard_tokens)
        }
        if has_split:
            bin_info["train"] = export_binary(
                run_dir / "bin_train", train_recs, args.system_prompt, tok, args.bin_dtype, args.bin_shard_tokens
            )
            bin_info["val"] = export_binary(
                run_dir / "bin_val", val_recs, args.system_prompt, tok, args.bin_dtype, args.bin_shard_tokens
            )
        exported_files["bin"] = bin_info

    report["exported_files"] = exported_files
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    split_msg = f", split train={len(train_recs)} / val={len(val_recs)}" if has_split else ""
    print(
        f"Exported {len(export_records)} QA pairs in formats={formats} "
        f"(gzip ratio {compression_ratio}x, warnings={len(warnings)}{split_msg}) -> {run_dir}"
    )


if __name__ == "__main__":
    main()
