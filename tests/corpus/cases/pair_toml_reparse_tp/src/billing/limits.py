import tomllib
from pathlib import Path


def load_billing_limits(root: Path) -> dict:
    raw = (root / "configs/service_limits.toml").read_text(encoding="utf-8")
    return tomllib.loads(raw)
