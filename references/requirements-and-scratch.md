# Requirements & `.scratch/` Contract

Defines the two run-level artifacts created at startup by `memo-intake` / `scripts/init_run.py`: `requirements.json` (durable user decisions) and `.scratch/` (working state). Both live under `<run_dir>`. Pipeline layout and invariants: [`schema-and-invariants.md`](schema-and-invariants.md).

## 1. `requirements.json`

Written once by `memo-intake`, read by `SKILL.md` and every support skill in place of ad-hoc defaults. Changing it mid-run is allowed only through `memo-intake` (re-run it, then list affected stages). Validate with `python scripts/init_run.py check --run-dir <run_dir>`.

```json
{
  "schema_version": 1,
  "corpus_name": "my-docs",
  "docs_dir": "docs",
  "mode": "new",
  "target_language": "it",
  "domain": "technical",
  "memory_model": {"name": null, "params_b": 1.5, "tokenizer": null, "training": "full_sft"},
  "executive_model": null,
  "chunking": {"max_words": 4000, "overlap_ratio": 0.1, "max_group_size": 12, "stitch": false},
  "pipeline": {"run_step2": true, "run_step3": true, "abstention": false, "abstention_ratio": 0.1},
  "questions": {"reverse_causal": true, "multi_angle": true, "angles": [], "max_angles_per_fact": 3},
  "export": {"formats": ["jsonl"], "val_ratio": 0.05, "seed": 42, "system_prompt": null, "allow_filenames": [], "bin_dtype": "uint16"}
}
```

| Field | Values / rule |
| :--- | :--- |
| `mode` | `new` (fresh run) or `incremental` (documents added/changed against an existing run; needs the registry from `memo-corpus-delta`) |
| `target_language` | **Required, no default.** ISO-like code or language name; ask the user, proposing the corpus language |
| `domain` | `technical`, `factual`, `code`, `narrative`, `mixed`. `narrative` is the only value that allows `run_step2`/`run_step3` = false, and only with explicit user confirmation (App. E.1) |
| `memory_model.params_b` | Size in billions. `<= 1.5` → recommend `training: full_sft` (App. O) and offer the abstention slice `[Extension beyond paper]` |
| `memory_model.tokenizer` | Required when `export.formats` contains `bin` |
| `chunking.stitch` | `true` → run `prepare_corpus.py --stitch` (join consecutive page-range files cut mid-sentence before chunking). Default `false`; set it at the start, changing it later re-ids documents |
| `chunking.max_group_size` | `2..12`; 12 is the paper-derived cap (Step 5 is `O(k·C²·Q²)`) |
| `questions.*` | `[Extension beyond paper]`, see [`question-craft.md`](question-craft.md). `reverse_causal`: write the effect→cause pair for every causal/precondition relation. `multi_angle`: extra pairs per fact with a distinct angle/direction. `angles`: restrict additional angles to this subset of `qa_taxonomy.ANGLES` (empty = all). `max_angles_per_fact`: 1–6, default 3. When enabled, the validator warns if no reverse-causal pair exists or fewer than 20% of facts have ≥ 2 angles |
| `export.system_prompt` | `null` = omit (paper Sec. 4.2 conditioning); otherwise must be in `target_language` |

`init_run.py init` writes a template with `target_language: null`; `check` fails until it is filled.

## 2. `.scratch/`

Created by `init_run.py init` as `<run_dir>/.scratch/` together with a `.gitignore` containing `*`. It is the working state of the run, never part of the dataset.

```text
.scratch/
├── .gitignore            # "*" — never versioned
├── doc_index.json        # Document index (derived; rebuildable from registry/manifest)
├── chunks_view.jsonl     # Chunk overview without full text: ids, hashes, sizes (derived; rebuildable)
├── glossary.json         # Curated domain terms (NOT rebuildable — never overwrite blindly)
├── vocabulary.json       # Curated naming rules (NOT rebuildable — never overwrite blindly)
├── delta_plan.json       # Written by prepare_corpus.py each run: changed docs, archived files, `todo` units per stage (derived)
├── stale/g<NNN>/         # Shards and merged files archived when their inputs changed (safe to delete once the new run is validated)
├── ops.log               # Append-only JSON Lines operation log
├── audit/<label>/        # memo-qa-audit: lint.json, sample_meta.json, batches/, verdicts/, audit_report.json, failures.jsonl
└── notes/                # Free-form drafts, samples, diagnostics (never read by the pipeline)
```

### Contract files (the only scratch files scripts and subagents may read)

- `glossary.json`: `{"terms": [{"term": "...", "definition": "...", "synonyms": ["..."], "doc_ids": ["..."]}]}`. Subagents receive its path and use `term` as the canonical entity name, so names stay uniform across chunks and documents (supports self-containment and Steps 4–5).
- `vocabulary.json`: `{"preferred": {"<variant>": "<canonical form>"}, "avoid": ["..."], "language": "<target_language>"}`. Spelling, casing, translation choices and forbidden shortcuts.
- `doc_index.json`: `{"documents": [{"doc_id": "...", "path": "...", "title": "...", "num_chunks": 0}]}`.
- `chunks_view.jsonl`: one `{"chunk_id", "doc_id", "group_id", "word_count", "est_tokens"}` per line (no `text`).
- `delta_plan.json`: `{"generation", "ts", "documents": {added, changed, removed, unchanged}, "chunks": {counts}, "archived": [paths], "todo": {"step1": [chunk_ids], "step2": [...], "step3": [...], "step4": [doc_ids], "step5": [group_ids]}}`. The orchestrator dispatches exactly the `todo` units.
- `ops.log`: one JSON object per line: `{"ts": "<UTC ISO>", "step": "...", "unit": "...", "status": "ok|skipped|error", "note": "..."}`. Append with `init_run.py log`; never rewrite.

`audit/<label>/` is written and read only by `scripts/qa_audit.py`; `verdicts/` holds reviewers' work and is not overwritten by re-running `sample` with the same label — use a new label per audit round.

### Rules

1. Glossary and vocabulary are inputs, not outputs: they are passed to subagents by path and are never copied into `question`/`answer` as metadata.
2. Nothing under `.scratch/` is exported: `validate_and_export.py` reads only the named run-dir files, and `prepare_corpus.py` ignores the output directory when discovering sources.
3. Rebuildable files may be regenerated at any time; curated files (`glossary.json`, `vocabulary.json`) are only edited by merging, and `init_run.py init` never overwrites an existing file.
4. Free-form material goes in `notes/` as `YYYY-MM-DD_<topic>.<ext>`. Nothing there is a source of truth.
