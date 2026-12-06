---
name: memo-qa-audit
description: >-
  Audit the quality of a validated MeMo Reflection QA dataset by sampling: deterministic lint
  (compound questions, shortcuts, near-duplicates) plus independent reviewer subagents that
  check faithfulness, self-containment, single-answer reverse questions, angle and direction.
  Use after memo-dataset-pipeline Step 7 and before freezing a release or training.
---

# MeMo QA Audit

`validate_and_export.py` checks schema, leakage and coverage; it cannot tell whether an answer is *true* to the source. This skill samples the exported pairs, has independent reviewers judge them against the source chunks, and turns the result into pass rates with thresholds. `<memo_dir>` is the repository root containing `scripts/` (two levels above this file).

## Procedure

1. **Precondition**: `<run_dir>/qa_pairs.jsonl` and `chunks.jsonl` exist (Step 7 exited 0). Pick a `<label>` (default: today's date); everything goes to `<run_dir>/.scratch/audit/<label>/`.
2. **Lint** (free, deterministic):
   ```bash
   python "<memo_dir>/scripts/qa_audit.py" lint --run-dir <run_dir> --label <label>
   ```
   Findings: `compound_question`, `long_question`, `long_answer`, `answer_in_question`, `near_duplicate_question` (details in `lint.json`).
3. **Sample**:
   ```bash
   python "<memo_dir>/scripts/qa_audit.py" sample --run-dir <run_dir> --label <label> --size 40 --include-flagged [--min-step5 10 --min-reverse-causal 10]
   ```
   Stratified over (step, direction), seeded, plus every lint-flagged pair. Writes `batches/batch_NN.jsonl` carrying the source chunk text. Use a larger `--size` (e.g. 150–300) for a dataset you will train on.
4. **Review**: for each batch dispatch **`memo-qa-reviewer`** ([`agents/qa-reviewer.md`](../../agents/qa-reviewer.md), parallel batches of 4–6) with `batch_path` and `output_shard_path` = `verdicts/batch_NN.jsonl`. Skip batches whose verdict file already exists.
5. **Report**:
   ```bash
   python "<memo_dir>/scripts/qa_audit.py" report --run-dir <run_dir> --label <label>
   ```
   Pass rates per criterion, per step and per direction in `audit_report.json`; failing pairs with the reviewer's note in `failures.jsonl`. Exit 1 when `faithful`, `self_contained`, `single_answer` or `no_shortcut` is below 95%, `angle_ok`/`direction_ok` below 80%, or sampled pairs lack a verdict.
6. **Act on failures** (never edit exported files by hand):
   - `faithful` / `self_contained` failures → archive the affected chunks' Step 3 shards and re-dispatch `memo-verifier` for them, then re-run the merges and Step 7.
   - `single_answer` / `direction_ok` / `angle_ok` failures concentrated in one step → fix the prompt (`agents/*.md`, `references/question-craft.md`) and regenerate that step for the affected units.
   - `answer_in_question`, compound or duplicate findings → same: prompt fix + regenerate, or discard at Step 3.
   - Re-audit with a **new label** (same seed would resample the same pairs) after fixes.

## Rules

- Reviewers are read-only and judge against the source text only; do not tell them what verdict you expect.
- An audit is evidence about a sample, not a guarantee: state the sample size next to every rate you report.
- Audit artifacts live in `.scratch/audit/` (contract in [`references/requirements-and-scratch.md`](../../references/requirements-and-scratch.md)); verdict files are review work and are not regenerated automatically.
- **Done when**: `qa_audit.py report` exits 0 for the chosen label, or the remaining failures are listed to the user with their counts.
