---
name: memo-dataset-pipeline
description: >-
  Build a MeMo (Memory as a Model) Reflection QA SFT dataset from user
  documentation or a local corpus. Use when the user supplies docs to convert
  into a Memory Model training dataset or asks to run the MeMo data synthesis
  pipeline.
---

# MeMo Reflection QA Dataset Pipeline

Orchestrates the 5-step synthesis pipeline from *MeMo: Memory as a Model* (arXiv:2605.15156v2, Alg. 1) to build `Q_final = Q_ver ∪ Q_ent ∪ Q_cross` using isolated subagents and deterministic scripts.

Run the `memo-intake` skill ([`skills/memo-intake/SKILL.md`](skills/memo-intake/SKILL.md)) first: it records the user's requirements in `<run_dir>/requirements.json` and creates `<run_dir>/.scratch/` ([`references/requirements-and-scratch.md`](references/requirements-and-scratch.md)). Do not start Step 1 until `python "<skill_dir>/scripts/init_run.py" check --run-dir <run_dir>` exits 0.

Read [`references/schema-and-invariants.md`](references/schema-and-invariants.md) before starting. After Step 7 export, consult [`references/training-notes.md`](references/training-notes.md) for SFT hyperparameters and epoch guidance.

## Setup Defaults

- **`<skill_dir>`**: Use the absolute path to the directory containing the loaded `SKILL.md`. Resolve scripts, references, and subagent prompt files from this directory. Run the scripts from the user's project directory so relative corpus and output paths resolve there.
- **Runtime**: Use Python 3.10 or later. Ingest, merging, and JSON/JSONL export use the standard library. Parquet requires `pyarrow`. Binary export requires `numpy` and either `tokenizers` for a local `tokenizer.json` or `transformers` for a Hugging Face tokenizer directory or model ID.
- **`<run_dir>`**: `data/memo/<corpus_name>/`, where `<corpus_name>` is the lowercase slug of `<docs_dir>` basename unless specified by the user.
- **`requirements.json`**: Source of truth for `target_language`, domain toggles (Steps 2–3), chunking, abstention, and export options; the flags shown below must match it. Log each stage to `.scratch/ops.log` with `init_run.py log`.
- **Question writing** `[Extension beyond paper]`: pass `requirements.json → questions` (`question_options`) to every subagent. Pairs carry `fact_id`/`angle`/`direction` ([`references/question-craft.md`](references/question-craft.md)); the validator reports coverage in `report.json → question_metrics` and warns when an enabled option yields nothing.
- **`.scratch/`**: Pass `glossary.json` and `vocabulary.json` by path to subagents so entity names stay uniform; never export or cite anything from it.
- **Parallelism & Resumability**: Dispatch subagents in parallel batches of 4–6 units using the shard protocol in [`references/schema-and-invariants.md`](references/schema-and-invariants.md). Skip any unit whose shard file already exists and is valid JSONL.
- **Subagent prompts**: Read the linked Markdown file for each role and pass its contents with the assignment when dispatching the subagent.

## Pipeline Steps

### 1. Ingest, Chunk, and Group

Run [`scripts/prepare_corpus.py`](scripts/prepare_corpus.py):

```bash
python "<skill_dir>/scripts/prepare_corpus.py" \
  --input <docs_dir> \
  --output <run_dir>
```

- **Page-range exports** (`[Extension beyond paper]`, `requirements.chunking.stitch`): if source files are consecutive pieces cut mid-sentence (e.g. `Source Pages: 38 to 39`), add `--stitch`. Files are joined into one logical document *before* chunking (successor = forward/back nav link, else natural filename order; join only when the earlier file ends mid-sentence), so the 10% chunk overlap covers the seam. The id derives from the first file's path; members are listed as `source_rel_paths` and `manifest.stitched_sequences`. Keep the flag identical across runs, since changing it re-ids documents. Limitation: it restores adjacency, it cannot recover text the export dropped (figure pages).
- Review `<run_dir>/groups.json`: group topically related compact documents together while keeping every group at `C <= 12` chunks. If you edit `groups.json`, re-sync `chunks.jsonl` with:
  ```bash
  python "<skill_dir>/scripts/prepare_corpus.py" --sync-groups <run_dir>
  ```
- **Incremental by default**: if `<run_dir>/registry.json` exists, the same command computes a delta against it (ids are path-derived and never shift): new/changed/removed documents invalidate only the dependent shards, which are **moved** (not deleted) to `<run_dir>/.scratch/stale/g<NNN>/` together with the merged/exported files derived from them. Existing groups keep their ids; new chunks join them or open new groups. Use `--dry-run` to preview, `--full-rebuild` to start over (required for legacy runs that have shards but no registry).
- **What to dispatch**: read `<run_dir>/.scratch/delta_plan.json` → `todo` lists, per stage, the units still lacking a valid shard. Dispatch only those; then re-run **every** merge below (stale merged files were archived, so skipping one fails loudly) and Step 7.
- **Done when**: `<run_dir>/manifest.json`, `chunks.jsonl`, `groups.json` and `registry.json` exist, `num_documents >= 1`, and every group has `len(chunk_ids) <= 12`.

### 2. Step 1 — Fact Extraction (`Q_dir`, `Q_indir`)

For each `chunk_id` in `chunks.jsonl`, dispatch **`memo-fact-extractor`** ([`agents/fact-extractor.md`](agents/fact-extractor.md)) writing to `<run_dir>/shards/step1/<chunk_id>.jsonl`.

Then merge:
```bash
python "<skill_dir>/scripts/merge_shards.py" \
  --shards-dir <run_dir>/shards/step1 \
  --output <run_dir>/step1_raw.jsonl \
  --expected-from <run_dir>/chunks.jsonl --id-field chunk_id
```

- **Done when**: `merge_shards.py` exits 0 with zero missing `chunk_id` shards and every non-trivial chunk has `step1_direct` pairs (plus `step1_indirect` where grounded inferences exist).

**Reverse-causal fill pass** (`questions.reverse_causal`, `[Extension beyond paper]`): run `python "<skill_dir>/scripts/coverage_gaps.py" reverse --run-dir <run_dir>`. It lists causal facts (`causal: true`) with no reverse causal pair in `.scratch/reverse_gaps.json`. For each chunk listed, dispatch **`memo-reverse-causal-filler`** ([`agents/reverse-causal-filler.md`](agents/reverse-causal-filler.md)) writing `<run_dir>/shards/step1_rev/<chunk_id>.jsonl`; append those records to the chunk's Step 1 shard (or merge with `--also-include`), re-merge, and re-run the detector. At most 2 rounds; residual gaps are reported by the validator.

### 3. Step 2 — Consolidation (`Q_mrg` → `Q_con`)

- **Domain toggle (App. E.1)**: Run by default for technical, factual, or code corpora. Skip **only** if the user explicitly confirms the corpus is pure long-form narrative fiction; if skipped, copy `<run_dir>/step1_raw.jsonl` to `<run_dir>/step2_con.jsonl` and proceed to Step 4.
- Otherwise, for each `chunk_id` in `chunks.jsonl`, dispatch **`memo-consolidator`** ([`agents/consolidator.md`](agents/consolidator.md)) writing `Q_mrg` only to `<run_dir>/shards/step2/<chunk_id>.jsonl` (empty file if 0 clusters).
- Merge `Q_raw ∪ Q_mrg`:
  ```bash
  python "<skill_dir>/scripts/merge_shards.py" \
    --shards-dir <run_dir>/shards/step2 \
    --also-include <run_dir>/step1_raw.jsonl \
    --output <run_dir>/step2_con.jsonl \
    --expected-from <run_dir>/chunks.jsonl --id-field chunk_id
  ```
- **Done when**: `merge_shards.py` exits 0 with every `chunk_id` accounted for in `step2_con.jsonl`.

### 4. Step 3 — Verification & Rewriting (`Q_ver`)

- **Domain toggle (App. E.1)**: Run by default. Skip **only** if the user explicitly confirms long-form narrative prose with cross-paragraph pronouns; if skipped, leave `step3_ver.jsonl` absent, read `step2_con.jsonl` in Steps 5–6, and pass `--skip-step3` in Step 7.
- Otherwise, for each `chunk_id` in `chunks.jsonl`, dispatch **`memo-verifier`** ([`agents/self-containment-verifier.md`](agents/self-containment-verifier.md)) with `chunks.jsonl` + `step2_con.jsonl`, writing to `<run_dir>/shards/step3/<chunk_id>.jsonl`.
- Merge:
  ```bash
  python "<skill_dir>/scripts/merge_shards.py" \
    --shards-dir <run_dir>/shards/step3 \
    --output <run_dir>/step3_ver.jsonl \
    --expected-from <run_dir>/chunks.jsonl --id-field chunk_id
  ```
- **Done when**: `merge_shards.py` exits 0 with every `chunk_id` audited and written to `step3_ver.jsonl`.

### 5. Step 4 — Entity Surfacing (`Q_ent`)

Let `<base_qa>` be `<run_dir>/step3_ver.jsonl` (or `step2_con.jsonl` if Step 3 was skipped).

For each `doc_id` in `manifest.json`, dispatch **`memo-entity-surfacer`** ([`agents/entity-surfacer.md`](agents/entity-surfacer.md)) with `<base_qa>` filtered by `doc_id`, writing to `<run_dir>/shards/step4/<doc_id>.jsonl` (empty file if the document has no salient named entities).

Merge:
```bash
python "<skill_dir>/scripts/merge_shards.py" \
  --shards-dir <run_dir>/shards/step4 \
  --output <run_dir>/step4_ent.jsonl \
  --expected-from <run_dir>/manifest.json --id-field doc_id
```

- **Done when**: `merge_shards.py` exits 0 with every `doc_id` processed into `step4_ent.jsonl`.

### 6. Step 5 — Cross-Document Synthesis (`Q_cross`)

**Link graph first** (`[Extension beyond paper]`, skill [`memo-link-graph`](skills/memo-link-graph/SKILL.md)): run `python "<skill_dir>/scripts/build_links.py" --run-dir <run_dir> --base-qa <base_qa>`. It writes `links.jsonl` and adds `kind: "bridge"` groups for strongly linked documents that sit in different primary groups (cap `C <= 12` still applies), so cross-document relations are not lost to the grouping.

**Mandatory** for every *primary* group `G_i` in `groups.json` (no `kind: "bridge"`) with `len(chunk_ids) >= 2` (covers both multi-chunk documents and multi-document groups). Bridge groups are dispatched too but may legitimately yield an empty shard.

**Plan units** (`[Extension beyond paper]`): a whole group is too large for one subagent (Step 5 is `O(k·C²·Q²)`), so run `python "<skill_dir>/scripts/plan_step5.py" --run-dir <run_dir>`. It splits each group into `pair` (2 chunks, link-seeded) and `chain` (3 chunks a→b→c) units with content-derived ids `s5_<hash>` in `step5_units.json`, archives orphan shards, and refreshes `todo.step5`.

For each unit in `todo.step5`, dispatch **`memo-cross-doc-synthesizer`** ([`agents/cross-doc-synthesizer.md`](agents/cross-doc-synthesizer.md)) with `<base_qa>` + `step4_ent.jsonl` filtered to the unit's `chunk_ids`, writing to `<run_dir>/shards/step5/<unit_id>.jsonl`.

Merge:
```bash
python "<skill_dir>/scripts/merge_shards.py"   --shards-dir <run_dir>/shards/step5   --output <run_dir>/step5_cross.jsonl   --expected-from <run_dir>/step5_units.json --id-field unit_id --min-chunks 2
```

- **Done when**: `merge_shards.py` exits 0 with every unit of `step5_units.json` synthesized into `step5_cross.jsonl`; check `question_metrics.step5_share` and `step5_chunks_cited` in the report.

### 6b. Optional Abstention Slice `[Extension beyond paper]`

Only when targeting a compact Memory Model (`≤ 1.5B`) and requested by the user: generate 10–15% plausible out-of-corpus questions in `target_language` paired with a fixed refusal string (e.g. `"Informazione non presente in memoria."` in IT, `"Information not available in memory."` in EN) and write them to `<run_dir>/abstention.jsonl` using the `abstention` schema in [`references/schema-and-invariants.md`](references/schema-and-invariants.md).

### 7. Validate, Audit, and Export SFT Dataset

Run [`scripts/validate_and_export.py`](scripts/validate_and_export.py):

```bash
python "<skill_dir>/scripts/validate_and_export.py" \
  --run-dir <run_dir> \
  --formats jsonl \
  --val-ratio 0.05 \
  --seed 42
```

- `--formats` accepts any comma-separated subset of `jsonl`, `json`, `parquet`, `bin`, or `all` (default: `jsonl`). `--tokenizer` is required only when `bin` is requested (`--bin-dtype uint16|uint32`, default `uint16` compatible with `llm_scratch.binary_dataset.BinaryShardedDataset`, plus parallel `int32` `-100`-masked labels).
- Add `--skip-step3` if Step 3 was skipped.
- Review `report.json → question_metrics` (angle/direction counts, facts with ≥ 2 angles, reverse-causal pairs). Fix a shortfall by re-dispatching `memo-fact-extractor` for the affected chunks, not by lowering `--min-multi-angle-ratio`.
- Add `--system-prompt "<prompt in target_language>"` if the target chat template requires a system prompt (omit for pure Sec. 4.2 question→answer conditioning or models like Gemma).
- Add `--allow-filenames <name1,name2>` for code/config corpora where filenames (e.g. `pyproject.toml`) are legitimate domain entities.
- **Recovery loop**: If `validate_and_export.py` exits non-zero, inspect `<run_dir>/report.json`, re-dispatch `memo-verifier` (for leakage/self-containment errors) or `memo-cross-doc-synthesizer` (for Step 5 support errors) on the affected unit shards, re-run `merge_shards.py`, and re-run `validate_and_export.py`.
- **Done when**: `validate_and_export.py` exits 0 (`error_count == 0`, `warning_count == 0` unless `--allow-warnings` is explicitly justified), and `report.json` confirms coverage of all chunks, documents, and primary `len(chunk_ids) >= 2` groups.
- `qa_pairs.*` carries a `provenance` block per pair (registry generation, chunk hashes, source paths); it never enters `memo_sft*` or the question/answer text.

### 7b. Audit Quality (recommended before training)

Run the [`memo-qa-audit`](skills/memo-qa-audit/SKILL.md) skill: deterministic lint plus independent reviewer subagents over a stratified sample. Fix what it reports before freezing a release. The sample guarantees minimum quotas of Step 5 and reverse-causal pairs (`--min-step5`, `--min-reverse-causal`, default 10 each).

### 8. Freeze a Release

After a successful Step 7, version the result and see what changed since the previous run:

```bash
python "<skill_dir>/scripts/snapshot_release.py" --run-dir <run_dir> --label <short-note>
```

It copies the validated export into `<run_dir>/releases/g<generation>-<UTC>-<label>/` with `release.json` and a `diff.json` (pairs added/removed/unchanged against the previous release, by question+answer hash). Report the diff to the user after every incremental run.
