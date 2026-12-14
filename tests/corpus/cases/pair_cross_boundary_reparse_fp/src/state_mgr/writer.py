import json
from pathlib import Path


def save_checkpoint(state_dir: Path) -> None:
    ckpt = state_dir / "state/checkpoint.json"
    ckpt.write_text(json.dumps({"step": 1}), encoding="utf-8")
