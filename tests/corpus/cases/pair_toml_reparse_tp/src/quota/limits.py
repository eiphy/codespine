from pathlib import Path

import tomli


def load_quota_limits(root: Path) -> dict:
    with open(root / "configs/service_limits.toml", "rb") as fh:
        return tomli.load(fh)
