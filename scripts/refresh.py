#!/usr/bin/env python3
"""Refresh markets, ETF holdings, and ETF flows.

Each fetcher writes one file and leaves that file untouched when it fails.
A failing source does not stop the others. The process exits 0 when at least
one source succeeds, and 1 only when every source failed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEPS = (
    ("markets", ("fetch_markets.py",)),
    ("dram", ("fetch_dram.py",)),
    ("ncld", ("fetch_dram.py", "--fund", "ncld")),
    ("soxx", ("fetch_soxx.py",)),
    ("flows", ("fetch_flows.py",)),
    ("morning", ("fetch_morning.py",)),
)


def main() -> None:
    self_test = "--self-test" in sys.argv
    codes: dict[str, int] = {}
    for name, script in STEPS:
        cmd = [sys.executable, str(ROOT / "scripts" / script[0]), *script[1:]]
        if self_test:
            cmd.append("--self-test")
        print(f"== {name}", flush=True)
        proc = subprocess.run(cmd, cwd=ROOT)
        codes[name] = proc.returncode
        print(f"== {name} exit {proc.returncode}", flush=True)
    failed = [name for name, code in codes.items() if code != 0]
    if self_test:
        if failed:
            raise SystemExit(f"self-test failed: {', '.join(failed)}")
        print("refresh self-test ok")
        return
    if len(failed) == len(codes):
        print("all sources failed; left each last-good file", file=sys.stderr)
        raise SystemExit(1)
    if failed:
        print("left last-good file for: " + ", ".join(failed), flush=True)


if __name__ == "__main__":
    main()
