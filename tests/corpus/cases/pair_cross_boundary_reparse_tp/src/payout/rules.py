from pathlib import Path

import yaml


def read_payout_rules(root: Path) -> dict:
    with open(root / "configs/billing_rules.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)
