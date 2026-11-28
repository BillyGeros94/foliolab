"""Variety and quality of the written notes (phase 5b step 9, D92): read from a saved evaluation run written with the
writer on (python -m evaluation.score --agent groq --write). The numbers are scored elsewhere; this measures the prose:

  repeated openings  the share of notes whose first three words another note also starts with (lower is better)
  stock phrases      notes using a phrase the writer must not use (agent.agent.STOCK); 0 is the aim
  accepted           notes that passed every check (numbers, advice, direction, stock phrases); the rest fell back to
                     our own sentence and observations
  chart kinds        how many kinds of chart the answers used (bars, lines, two panels, scatter, ...)
  sentences          the average length of a note

Usage: python -m evaluation.variety evaluation/runs/<run>.json
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path


def opening(text: str) -> str:
    return " ".join(re.findall(r"[^\W\d_]+", text.lower())[:3])


def sentences(text: str) -> int:
    return max(1, len(re.findall(r"[.!?](\s|$)", text.strip())))


def measure(log: list[dict]) -> dict:
    from agent.agent import STOCK
    notes = [e for e in log if e.get("kind") == "answer" and e.get("text")]
    if not notes:
        return {"notes": 0}
    opens = Counter(opening(e["text"]) for e in notes)
    repeated = sum(c for c in opens.values() if c > 1)
    stock = [e["text"][:80] for e in notes if STOCK.search(e["text"])]
    written = [e for e in notes if e.get("write") is not None]
    charts = Counter(e.get("chart") or "none" for e in notes)
    return {"notes": len(notes), "repeated_openings": repeated / len(notes), "top_openings": opens.most_common(3),
            "stock_phrases": len(stock), "stock_examples": stock[:3],
            "accepted": (sum(bool(e["write"].get("accepted")) for e in written) / len(written)) if written else None,
            "chart_kinds": len([k for k in charts if k != "none"]), "charts": dict(charts),
            "sentences": sum(sentences(e["text"]) for e in notes) / len(notes)}


def report(m: dict) -> str:
    if not m.get("notes"):
        return "no written notes in this run (run the score with --write)"
    acc = "-" if m["accepted"] is None else f"{m['accepted']:.0%}"
    return "\n".join([
        f"notes {m['notes']}: repeated openings {m['repeated_openings']:.0%}, stock phrases {m['stock_phrases']}, "
        f"accepted {acc}, {m['sentences']:.1f} sentences on average",
        f"chart kinds {m['chart_kinds']}: {m['charts']}",
        "most common openings: " + "; ".join(f"'{o}' x{c}" for o, c in m["top_openings"])]
        + ([f"stock phrase: {s}" for s in m["stock_examples"]] if m["stock_examples"] else []))


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__)
        return 1
    run = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    print(report(measure(run.get("log", []))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
