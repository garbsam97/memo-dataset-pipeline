# Question Craft: Angles, Direction, Reverse-Causal Pairs `[Extension beyond paper]`

Shared writing rules for every subagent that produces QA pairs. The paper (Sec. 4.1) mitigates the reversal curse with Step 4 and builds compositional questions in Steps 2 and 5. This reference makes two further goals explicit and checkable: **multi-angle coverage** (the same fact reachable from different questions) and **reverse-causal coverage** (effect → cause, outcome → precondition). Both are gated by `requirements.json → questions` and clearly labelled as extensions.

Why not paraphrase: the paper excludes paraphrasing and repeated sampling (App. E.2) as redundant. Multi-angle here means a *different question about the same fact* (different angle or direction), never the same question reworded.

## 1. Fields

| Field | Values | Meaning |
| :--- | :--- | :--- |
| `angle` | `definition`, `purpose`, `mechanism`, `cause`, `consequence`, `condition`, `comparison`, `parameter`, `identity`, `composite` | The knowledge facet the question probes (vocabulary: `scripts/qa_taxonomy.py`) |
| `direction` | `forward` / `reverse` | `forward`: from subject/cause/precondition to property/effect. `reverse`: starts from the property/effect/outcome and asks for the subject/cause/precondition |
| `fact_id` | `<chunk_id>__f<NNN>` | Step 1 only. Groups the pairs that express the same underlying fact; a new fact gets a new number |

Step 1 additionally sets `causal: true` on pairs whose fact states or derives a causal, enabling, triggering or precondition relation; that flag is what makes reverse-causal coverage measurable (see §3).

All three are optional for the validator but **Steps 1, 3, 4, 5 must set `angle` and `direction`**; Step 1 must also set `fact_id`. Step 3 preserves all three unchanged.

## 2. Multi-angle rules (Step 1)

1. Assign each distinct fact a `fact_id`. Write its primary pair first (`forward`, the most natural angle).
2. When `questions.multi_angle` is true, add further pairs for the same `fact_id` **only if** the chunk supports another angle and the pair is genuinely different: its `(angle, direction)` must differ from every other pair of that fact. At most `questions.max_angles_per_fact` pairs per fact (default 3).
3. If `questions.angles` is non-empty, use only those angles for additional pairs.
4. Never add an angle the text does not support; a thin fact keeps a single pair.

Illustration (language is `target_language`; the examples are only illustrative):

| Fact: "Il Compattatore riduce la memoria perché elimina i blocchi duplicati" | angle | direction |
| :--- | :--- | :--- |
| Che cosa fa il Compattatore per ridurre l'uso di memoria? | `mechanism` | `forward` |
| Quale componente riduce la memoria eliminando i blocchi duplicati? | `identity` | `reverse` |
| Per quale ragione il Compattatore riduce l'uso di memoria? | `cause` | `forward` |

## 3. Reverse-causal rules (Steps 1, 4, 5)

When `questions.reverse_causal` is true:

1. For **every** causal, enabling, triggering or precondition relation stated or strictly derivable in the source, mark its pairs `causal: true` and write the forward pair (cause → effect) **and** the reverse pair (effect/symptom → cause/precondition), with `direction: "reverse"` and `angle` in `cause`, `consequence` or `condition`.
2. **Uniqueness gate**: a reverse question must have one defensible answer within the corpus. If several causes exist, either (a) add the distinguishing context to the question, or (b) ask for the full set and list every cause in the answer. Never present one of several causes as *the* cause.
3. **Direction gate**: the question must start from the effect. "Che cosa causa X?" is reverse; "Che effetto ha Y?" is forward.
4. In Step 5, multi-hop chains spanning chunks (A→B in one, B→C in another) get a forward chain question and a reverse question from C back to the root cause; cite every supporting chunk.

## 4. Anti-patterns (Step 3 discards or fixes these)

- Two pairs of the same `fact_id` with identical `(angle, direction)` (a paraphrase).
- A reverse pair whose answer is only one of several valid causes.
- Questions that name the answer (shortcut), or that reveal the cause in the effect clue.
- Adding an angle by inventing facts not in the source.
- Changing `angle`, `direction` or `fact_id` during rewriting.

## 5. Glossary and vocabulary

When `<run_dir>/.scratch/glossary.json` / `vocabulary.json` paths are passed, use each glossary `term` as the canonical entity name and apply `vocabulary.json` preferences (spelling, casing, avoided forms). They never appear as metadata inside `question`/`answer`.
