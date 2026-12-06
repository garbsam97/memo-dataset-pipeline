---
name: memo-intake
description: >-
  Collect and record the user's requirements (target language, Memory Model size,
  domain, chunking, export) and initialise the run directory with its .scratch/
  working area before a MeMo dataset run. Use first, whenever the user wants to
  build or update a MeMo Reflection QA dataset, before memo-dataset-pipeline.
---

# MeMo Intake

Turns the user's intent into `<run_dir>/requirements.json` and creates `<run_dir>/.scratch/`. The main skill (`memo-dataset-pipeline`) refuses to start without a valid `requirements.json`.

`<memo_dir>` is the repository/skill root that contains `scripts/` and `references/` (two levels above this file). Contract for both artifacts: [`references/requirements-and-scratch.md`](../../references/requirements-and-scratch.md).

## Procedure

1. **Locate the run.** `<run_dir>` = `data/memo/<corpus_name>/` (lowercase slug of the docs directory basename unless the user names one). If `<run_dir>/requirements.json` exists, read it, show the current values, and ask only what the user wants to change.
2. **Initialise** (never overwrites existing files):
   ```bash
   python "<memo_dir>/scripts/init_run.py" init --run-dir <run_dir>
   ```
3. **Ask for what cannot be inferred**, in one batch, proposing a default for each and marking the first choice as recommended:
   - `target_language` — propose the language of the corpus (sample a few documents). No silent default.
   - `domain` — `technical` / `factual` / `code` / `narrative` / `mixed`. Skipping Steps 2–3 is allowed **only** for `narrative`, and only if the user confirms.
   - `memory_model` — size (`params_b`), tokenizer, training mode. At `params_b <= 1.5` recommend `full_sft` and offer the abstention slice (labelled *Extension beyond paper*).
   - `mode` — `new`, or `incremental` when `<run_dir>` already holds a registry/shards from an earlier run.
   - `export` — formats, `val_ratio`, `system_prompt` (in `target_language`, or none), `allow_filenames` for code/config corpora. `bin` needs a tokenizer.
   - Optional: chunk size/overlap/group cap, `chunking.stitch` (ask when the sample documents begin or end mid-sentence or show `Source Pages: …`), `executive_model`, question options (`reverse_causal`, `multi_angle`, `angles`, `max_angles_per_fact` — *Extension beyond paper*, see [`references/question-craft.md`](../../references/question-craft.md)). Defaults: both on, all angles, 3 per fact; turn them off for a strict paper-faithful dataset.
   Do not ask about values the user already gave or that the corpus answers.
4. **Write** the answers into `<run_dir>/requirements.json` (keep the template's other fields), then validate:
   ```bash
   python "<memo_dir>/scripts/init_run.py" check --run-dir <run_dir>
   ```
   Fix every reported problem; exit 0 is the gate.
5. **Seed the scratch contract files** when the corpus is known: set `language` in `.scratch/vocabulary.json` to `target_language`. Leave `glossary.json` empty — it is filled during the run and curated, never regenerated.
6. **Log** the intake: `init_run.py log --run-dir <run_dir> --step intake --unit requirements --status ok --note "<summary>"`.
7. **Hand off**: summarise the recorded requirements in a few lines and continue with `memo-dataset-pipeline`.

## Rules

- Record decisions, not guesses: every field the user did not choose stays at its documented default and is shown as such in the summary.
- Never edit `requirements.json` from other skills; send the user back here.
- Never delete or overwrite `.scratch/glossary.json` or `.scratch/vocabulary.json`.
- **Done when**: `init_run.py check` exits 0 and `.scratch/` exists with its `.gitignore`.
