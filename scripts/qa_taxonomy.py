"""Shared vocabulary for the question-writing extension (angle / direction / fact_id).

[Extension beyond paper] See references/question-craft.md.
"""

ANGLES = (
    "definition",    # what X is
    "purpose",       # what X is for / its role
    "mechanism",     # how X works, steps, procedure
    "cause",         # why / what produces X
    "consequence",   # what X leads to, effects, impact
    "condition",     # prerequisites, constraints, scope, exceptions, when (not) to
    "comparison",    # differences, similarities, trade-offs against other entities
    "parameter",     # concrete values, settings, quantities, identifiers
    "identity",      # which entity matches this description (Step 4)
    "composite",     # deliberately combines several facts/angles (Steps 2, 5)
)

DIRECTIONS = ("forward", "reverse")

# Angles that make a pair "reverse-causal" when paired with direction == "reverse".
CAUSAL_ANGLES = ("cause", "consequence", "condition")

DEFAULT_MAX_ANGLES_PER_FACT = 3


def reverse_causal_gaps(records):
    """Causal facts (``causal: true``) lacking a reverse pair with a causal angle.

    Returns ``{fact_id: first_chunk_id}``. Records are Step 1-4 QA records.
    """
    causal, covered = {}, set()
    for r in records:
        fid = r.get("fact_id")
        if not fid:
            continue
        if r.get("causal") is True and r.get("chunk_ids"):
            causal.setdefault(fid, r["chunk_ids"][0])
        if r.get("direction") == "reverse" and r.get("angle") in CAUSAL_ANGLES:
            covered.add(fid)
    return {f: c for f, c in causal.items() if f not in covered}
