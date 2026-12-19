from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from pipeforge.manifest import load_job_spec
from pipeforge.runner import build_container_args
from pipeforge.scheduler import format_resource_claim
from pipeforge.validator import validate_job_identity


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pipeforge")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_comp = sub.add_parser("compile")
    p_comp.add_argument("--manifest", type=Path, required=True)

    args = parser.parse_args(argv)
    spec = load_job_spec(args.manifest.read_text(encoding="utf-8"))
    ident = validate_job_identity(spec)
    if args.cmd == "compile":
        print(
            json.dumps(
                {
                    "allocation": format_resource_claim(spec),
                    "container_cmd": build_container_args(spec),
                    "identity": ident,
                },
                sort_keys=True,
            )
        )
        return 0
    return 2
