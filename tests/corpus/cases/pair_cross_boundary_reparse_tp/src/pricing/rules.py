from pathlib import Path

import yaml


def read_pricing_rules(root: Path) -> dict:
    return yaml.safe_load((root / "configs/billing_rules.yaml").read_text(encoding="utf-8"))
