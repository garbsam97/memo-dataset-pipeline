#!/usr/bin/env python3
"""Coverage gap detector. [Extension beyond paper]

  coverage_gaps.py reverse --run-dir <run_dir> [--input step1_raw.jsonl]

Lists causal facts without a reverse causal pair, grouped by chunk, and writes
``.scratch/reverse_gaps.json`` = {"chunks": {chunk_id: [fact_id, ...]}, "count": N}.
Exit 0 always (informational); the orchestrator dispatches the filler per chunk.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_taxonomy import reverse_causal_gaps  # noqa: E402


def load(path: Path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["reverse"])
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--input", default="step1_raw.jsonl")
    a = ap.parse_args()
    run = Path(a.run_dir)
    recs = load(run / a.input)
    gaps = reverse_causal_gaps(recs)
    by_chunk: dict[str, list[str]] = {}
    for fid, cid in gaps.items():
        by_chunk.setdefault(cid, []).append(fid)
    out = {"chunks": by_chunk, "count": len(gaps)}
    scratch = run / ".scratch"
    scratch.mkdir(exist_ok=True)
    (scratch / "reverse_gaps.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"reverse-causal gaps: {len(gaps)} facts in {len(by_chunk)} chunks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
