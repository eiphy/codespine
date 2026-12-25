from pathlib import Path

from shared_cfg.parser import parse_named_yaml


def load_spec_a(root: Path) -> dict:
    raw = (root / "configs/pipeline_spec.yaml").read_text(encoding="utf-8")
    return parse_named_yaml(raw)
