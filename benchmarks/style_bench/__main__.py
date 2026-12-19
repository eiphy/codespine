"""Module entrypoint for `python -m benchmarks.style_bench`."""

from __future__ import annotations

import sys

from benchmarks.style_bench.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
