# MeMo Dataset Schema & Invariants Reference

Single source of truth for file layouts, JSONL schemas, shard I/O, and hard invariants in `memo-dataset-pipeline` (*MeMo: Memory as a Model*, arXiv:2605.15156v2, Alg. 1).

Run-level inputs (`requirements.json`, `.scratch/`): [`requirements-and-scratch.md`](requirements-and-scratch.md).

For post-export SFT training hyperparameters and paper ablations, read [`training-notes.md`](training-notes.md) after Step 7.

## 1. Run Directory Layout

```text
<run_dir>/                              # Default: data/memo/<corpus_name>/
├── requirements.json                   # User requirements (memo-intake); see requirements-and-scratch.md
├── .scratch/                           # Working state (doc index, chunk view, glossary, vocabulary, ops.log); never exported
├── manifest.json                       # Documents (source_rel_path; source_rel_paths + stitched_sequences when --stitch), word/token stats, forbidden leak tokens
├── registry.json                       # Stable ids + content hashes + group membership (basis for delta runs)
├── chunks.jsonl                        # Chunked corpus documents
├── groups.json                         # Document/chunk groups G = {G_1, ..., G_R} for Step 5 (primary + optional `kind: "bridge"` groups)
├── links.jsonl                         # [Extension beyond paper] Document link graph (build_links.py)
├── releases/g<gen>-<UTC>[-label]/      # Frozen validated exports + release.json + diff.json (snapshot_release.py)
├── shards/                             # Parallel subagent outputs (resumable per unit)
│   ├── step1/<chunk_id>.jsonl
│   ├── step2/<chunk_id>.jsonl          # Q_mrg only
│   ├── step3/<chunk_id>.jsonl
│   ├── step4/<doc_id>.jsonl
│   ├── step1_rev/<chunk_id>.jsonl      # reverse-causal filler output (merged into step1)
│   └── step5/<unit_id>.jsonl           # unit = pair/chain from step5_units.json
├── step1_raw.jsonl                     # Merged Q_raw = Q_dir ∪ Q_indir
├── step2_con.jsonl                     # Merged Q_con = Q_raw ∪ Q_mrg
├── step3_ver.jsonl                     # Merged Q_ver
├── step4_ent.jsonl                     # Merged Q_ent
├── step5_units.json                    # plan_step5.py: Step 5 pair/chain units (ids s5_<hash>)
├── step5_cross.jsonl                   # Merged Q_cross
├── abstention.jsonl                    # [Extension beyond paper] Optional out-of-corpus slice
├── qa_pairs.{jsonl,json}               # Final deduplicated QA pairs with full metadata (json when --formats json)
├── memo_sft.{jsonl,json,parquet}       # Shuffled SFT dataset in requested formats
├── memo_sft_{train,val}.{jsonl,json,parquet} # Optional splits (when --val-ratio > 0)
├── bin/                                # Optional binary memmap export (--formats bin)
│   ├── index.json                      # Compatible with BinaryShardedDataset
│   ├── shard_0000.bin                  # uint16 (or uint32) contiguous token IDs
│   └── shard_0000.labels.bin           # int32 labels (-100 on prompt, token_id on answer)
├── bin_{train,val}/                    # Optional binary splits (when --val-ratio > 0)
└── report.json                         # Audit summary, coverage, leakage, gzip ratio
```

## 2. Schemas

### `chunks.jsonl`
```json
{
  "chunk_id": "doc_001__c00",
  "doc_id": "doc_001",
  "group_id": "grp_001",
  "chunk_index": 0,
  "total_chunks": 1,
  "sha256": "<hash of text>",
  "word_count": 850,
  "est_tokens": 1105,
  "text": "..."
}
```

### QA Pair Record (`shards/*/*.jsonl` and merged `step*.jsonl`)
```json
{
  "id": "doc_001__c00__dir_001",
  "question": "Quale valore imposta Assistant-Only Loss Masking sui token non appartenenti alla risposta?",
  "answer": "Imposta a -100 la loss su tutti i token esclusi quelli della risposta.",
  "step": "step1_direct",
  "origin_step": null,
  "doc_ids": ["doc_001"],
  "chunk_ids": ["doc_001__c00"],
  "group_id": "grp_001",
  "entities": ["Assistant-Only Loss Masking"],
  "relation_type": null,
  "fact_id": "doc_a1b2c3d4__c00__f001",
  "angle": "parameter",
  "direction": "forward"
}
```

`fact_id`, `angle` and `direction` are `[Extension beyond paper]` (vocabulary in `scripts/qa_taxonomy.py`, writing rules in [`question-craft.md`](question-craft.md)). They are optional for the validator, which rejects unknown `angle`/`direction` values, warns when two pairs of one `fact_id` share `(angle, direction)`, and reports coverage in `report.json → question_metrics`. They are preserved by Step 3, exported to `qa_pairs.*`, and never enter `memo_sft*`. Step 1/3/4/5 pairs are expected to set `angle` and `direction`; only Step 1 sets `fact_id` and the optional boolean `causal` (fact expresses a causal/enabling/precondition relation). Reverse-causal coverage = share of `causal` facts that also have a pair with `direction: "reverse"` and `angle` ∈ {cause, consequence, condition}.

| Stage | `step` value | `id` pattern | `relation_type` | `origin_step` | Cardinality |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Step 1a | `step1_direct` | `<chunk_id>__dir_NNN` | `null` | `null` / omitted | 1 `chunk_id`, 1 `doc_id` |
| Step 1b | `step1_indirect` | `<chunk_id>__ind_NNN` | `null` | `null` / omitted | 1 `chunk_id`, 1 `doc_id` |
| Step 2 | `step2_consolidated` | `<chunk_id>__mrg_NNN` | `"intra_chunk_consolidation"` | `null` / omitted | 1 `chunk_id`, 1 `doc_id` |
| Step 3 | `step3_verified` | preserve original `id` | preserve original `relation_type` | original `step` (required) | preserve `chunk_ids`/`doc_ids` |
| Step 4 | `step4_entity` | `<doc_id>__ent_NNN` | `"entity_surfacing"` | `null` / omitted | ≥ 1 `chunk_ids`, 1 `doc_id` |
| Step 5a | `step5_converging` | `<unit_id>__crs_NNN` | `"converging_clues"` | `null` / omitted | ≥ 2 distinct `chunk_ids` or `doc_ids` |
| Step 5b | `step5_parallel` | `<unit_id>__crs_NNN` | `"parallel_properties"` | `null` / omitted | ≥ 2 distinct `chunk_ids` or `doc_ids` |
| Opt. 6b | `abstention` | `abs_NNN` | `"abstention"` | `null` / omitted | `doc_ids: []`, `chunk_ids: []`, `group_id: null` |

- `doc_ids`, `chunk_ids`, and `entities` must always be JSON arrays of strings (never bare strings).
- In Step 4 for a multi-chunk document spanning multiple groups, set `group_id` to the document's primary (first) group ID and list all supporting `chunk_ids`.

### `memo_sft.jsonl` (Training Export)
Only `question` and `answer` enter the model prompt/completion (with optional `system` message if `--system-prompt` is non-empty; omitted by default).
```json
{
  "messages": [
    {"role": "user", "content": "<question>"},
    {"role": "assistant", "content": "<answer>"}
  ]
}
```

### Ids and `registry.json`

- `doc_id` = `doc_` + first 8 hex of SHA-256 of the document's relative path (extended in 2-hex steps only on collision). Independent of which other documents exist; a renamed/moved file is a remove + add. Treat ids as opaque.
- `chunk_id` = `<doc_id>__cNN` (position inside the document). Freshness is decided by `sha256`, not by the id.
- `group_id` = `grp_NNN`, allocated once and kept across runs; a hand-edited `groups.json` is respected (run `prepare_corpus.py --sync-groups` afterwards, which invalidates Step 5 for edited groups).
- `registry.json`: `{version, generation, updated, params, documents{doc_id: {path, sha256, chunk_ids}}, chunks{chunk_id: {doc_id, sha256}}, groups{group_id: {chunk_ids}}}`. It describes the inputs the current shards were produced from. `generation` increases only when something became stale.
- Invalidation rules: chunk added/changed/removed → its `step1/2/3` shards; its document's `step4` shard; every group containing a chunk of that document, plus groups whose chunk set changed, plus removed groups → `step5` shard (unit ids derive from chunk hashes, so edited chunks yield new units and orphan shards are archived by `plan_step5.py`). Stale shards and the merged files of the earliest stale stage and every later stage, plus the exports, are moved to `.scratch/stale/g<NNN>/`.
- Changing only the glossary/vocabulary does **not** invalidate shards.

### Links and bridge groups `[Extension beyond paper]`

`links.jsonl` — one edge per line:
```json
{"src_doc": "doc_a1b2c3d4", "dst_doc": "doc_e5f6a7b8", "type": "link|mention|shared_entity",
 "weight": 3.0, "evidence_chunks": {"doc_a1b2c3d4": ["doc_a1b2c3d4__c00"], "doc_e5f6a7b8": ["doc_e5f6a7b8__c00"]},
 "detail": ["guide/config.md"]}
```
Weights: `link` 3 per occurrence, `mention` 1, `shared_entity` = number of shared entities. Evidence chunks are capped at 3 per document.

Group entries gain an optional `kind`: absent/`"primary"` groups partition chunks (a chunk's `group_id` is always its primary group); `"bridge"` groups reuse chunks of linked documents from different primary groups, obey `C <= 12`, keep their id across runs when ≥ 50% of their chunks overlap, and are exempt from the mandatory-Step-5 coverage check.

`qa_pairs.*` records gain `provenance: {generation, chunks{chunk_id: sha256}, docs{doc_id: path}}` (metadata only; absent from `memo_sft*`).

## 3. Subagent Shard I/O & Resumability Protocol

1. **Pass references, not raw dumps**: Dispatch each subagent with file paths (`<run_dir>/chunks.jsonl`, `<run_dir>/step3_ver.jsonl`, etc.), the exact unit ID (`chunk_id`, `doc_id`, or `group_id`), `target_language`, and its exact `output_shard_path` (`<run_dir>/shards/<stage>/<unit_id>.jsonl`).
2. **Write-to-shard, reply-with-telemetry**: Every subagent writes pure JSONL (0 or more lines, UTF-8 without BOM) to `output_shard_path` and replies with a single structured summary line (`OK | unit=<id> | ...`). If a unit legitimately produces 0 pairs (e.g. no multi-fact clusters in Step 2), write an empty shard file so resumability marks the unit complete.
3. **Resumability**: Before dispatching a stage, skip any unit whose shard file already exists and passes JSON validation. Freshness is guaranteed by `prepare_corpus.py` archiving stale shards on every run (see *Ids and `registry.json`*); never hand-copy shards between runs.
4. **Deterministic merge**: After all units in a stage complete, run `scripts/merge_shards.py` to build the stage JSONL file. Never let parallel subagents append to the same file.

## 4. Hard Invariants

1. **Standalone domain anchoring (zero shortcut signals)**: Anchor every question and answer exclusively with explicit domain entity names and self-contained context. Keep `doc_id`, `chunk_id`, file paths, source filenames, section numbers, and watermarks strictly out of `question` and `answer`. *(For code/config repos where a filename such as `pyproject.toml` is a genuine domain concept, pass `--allow-filenames` to `validate_and_export.py`.)*
2. **Self-containment**: Every question and answer must stand alone without the source text, resolving all pronouns, implicit pointers, and temporal/spatial anchors explicitly.
3. **Strict corpus grounding**: Every answer must be concise, factual, and strictly derivable from the source corpus.
4. **Language consistency**: Write all questions, answers, optional system prompts, and optional refusal strings in `target_language` (explicit user choice, or matching the source corpus language).
5. **Bounded group size**: Keep every group in `groups.json` at `C <= 12` chunks to bound Step 5's `O(k · C² · Q²)` cost.
