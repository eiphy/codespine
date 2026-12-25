from pathlib import Path


def snapshot_policy(root: Path) -> str:
    return (root / "configs/policy.toml").read_text(encoding="utf-8")
