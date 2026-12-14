from pathlib import Path


def read_pricing_rules(root: Path) -> str:
    return (root / "configs/billing_rules.yaml").read_text(encoding="utf-8")
