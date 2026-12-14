from pathlib import Path


def read_payout_rules(root: Path) -> str:
    with open(root / "configs/billing_rules.yaml", encoding="utf-8") as handle:
        return handle.read()
