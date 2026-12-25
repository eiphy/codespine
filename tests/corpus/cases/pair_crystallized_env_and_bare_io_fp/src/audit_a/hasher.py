import hashlib
from pathlib import Path


def digest_policy(root: Path) -> str:
    raw = (root / "configs/policy.toml").read_bytes()
    return hashlib.sha256(raw).hexdigest()
