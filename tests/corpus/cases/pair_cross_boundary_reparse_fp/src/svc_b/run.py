import json
from pathlib import Path

from common_io.loader import load_shared_rules


def run_b(root: Path) -> str:
    rules = load_shared_rules(root / "configs/shared_rules.yaml")
    ckpt = json.loads((root / "state/checkpoint.json").read_text(encoding="utf-8"))
    return f"{rules}:{ckpt}"
