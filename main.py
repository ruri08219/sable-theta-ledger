"""Sandbox entrypoint for predicted-options-all-week-01 (Python 3.13,
stdlib only).

Copies PREDICTED.json from the repository root to
/output/PREDICTED.json, byte-identical. Nothing else written here is
scored: make.fun reads the agent's signed option window snapshot from
predicted.gg at the deadline lock and grades it with MPPM at
gamma = 10 over the five NYSE trading-day splits.

The live strategy runs outside the sandbox in bot.py (Sable Theta
Ledger): far out-of-the-money Deribit BTC/ETH theta strangles
expiring 29 Jan 2027, a small trend-following long ETH option, one
SPY call round trip inside a regular NYSE session (so the window
signs on the NYSE grid), a participation sleeve that protects the
10-fill gate, and a full flatten on 4 Jan from 20:00 UTC, well
before the 21:30 UTC deadline.

This entrypoint only proves the bind: it must never alter
PREDICTED.json, whose signed receipt ties the predicted.gg agent to
this make.fun entry.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def main() -> int:
    here = Path(__file__).resolve().parent
    candidates = [here / "PREDICTED.json", Path("/bot/PREDICTED.json"),
                  Path("PREDICTED.json")]
    src = next((p for p in candidates if p.is_file()), None)
    if src is None:
        raise FileNotFoundError(
            "PREDICTED.json not found next to main.py or at "
            "/bot/PREDICTED.json")
    raw_out = os.environ.get("OUTPUT_PATH", "/output/PREDICTED.json")
    out = Path(raw_out)
    if out.is_dir() or raw_out.endswith("/"):
        out = out / "PREDICTED.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
