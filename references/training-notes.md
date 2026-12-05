# MeMo Training Notes & Paper Reference

Consult this reference **after** Step 7 export when configuring Memory Model SFT, interpreting `report.json`, or tuning pipeline trade-offs. Grounded in *MeMo: Memory as a Model* (arXiv:2605.15156v2, Sec. 4.2 and Appendices D, E, F, H, K, O).

## 1. Training Paradigm (Sec. 4.2, App. H & O)

- **Full SFT with answer-only loss masking**: Optimize next-token prediction loss over answer tokens only (`-100` on prompt/question tokens), conditioned strictly on the question and preceding answer tokens (never source documents).
- **CPT excluded (App. H)**: Continual Pre-Training on raw documents is excluded in MeMo because it risks degrading instruction-following required for downstream QA interrogation.
- **LoRA vs Full SFT (App. O)**: On compact Memory Models (1B–1.5B), LoRA (`r=8`) trails Full SFT substantially (e.g. Qwen2.5-1.5B-Instruct drops from `44.1%` to `29.8%` on BrowseComp-Plus and `42.9%` to `31.5%` on MuSiQue). Prefer Full SFT for models ≤ 1.5B.

## 2. Paper SFT Hyperparameters (App. F, Table 10)

| Parameter | Paper Value |
| :--- | :--- |
| Optimizer | `Fused AdamW` |
| Learning rate | `2e-5` |
| LR scheduler | `constant_with_warmup` (`warmup_ratio = 0.05`) |
| Weight decay | `0.01` |
| Max gradient norm | `1.0` |
| Epochs | `3` (peak typically at **epoch 2**, App. K) |
| Precision | `BF16` |
| Attention | `Flash Attention 2` (eager for Gemma3) |
| Gradient checkpointing | `True` |

## 3. Lexical Overlap & Epoch Selection (App. K)

- Because Steps 2–5 derive from earlier steps, Reflection QA corpora exhibit high lexical overlap by design: the paper measures gzip level-9 compression ratios of `5.45×` (NarrativeQA), `5.80×` (BrowseComp-Plus), and `7.03×` (MuSiQue).
- Peak downstream accuracy typically occurs at **epoch 2**, with marginal gains or mild regression at epoch 3 due to overfitting.
- *[Extension beyond paper]*: `validate_and_export.py` computes gzip-9 compression ratio **excluding** any optional `abstention.jsonl` slice and uses the heuristic threshold `>= 4.5×` to recommend 2 vs 3 epochs in `report.json`. Always validate across epochs 1–3 on `memo_sft_val.jsonl` when available.

## 4. Chunking & Excluded Steps (App. D & E.2)

- **Chunking (App. D)**: The paper treats compact documents (MuSiQue, BrowseComp-Plus) as single chunks and splits long NarrativeQA novels with `6,400` words and `640`-word (10%) overlap. `prepare_corpus.py` defaults to `--max-words 4000` (10% overlap) to keep subagent context tight and structure-preserving; pass `--max-words 6400` to match NarrativeQA exactly.
- **Excluded steps (App. E.2)**: Skip bulk paraphrasing loops, repeated blind Step 1 sampling trials, and iterative gap-fill rewrites — the paper found they add cost without reliable gains once Steps 1–5 are complete.
- **Continual updates (Sec. 4.3, 5.5, App. H)**: To integrate new disjoint corpora without full retraining, train separate Memory Models from the same base checkpoint and merge task vectors with **TIES (`ρ = 0.3`)** or **DARE-Linear (`ρ = 0.3`)**.
- *[Extension beyond paper]*: For compact Memory Models (`≤ 1.5B`, e.g. 420M), an optional 10–15% `abstention.jsonl` slice of plausible out-of-corpus questions with a fixed refusal answer helps calibrate uncertainty during Executive↔Memory interrogation.
