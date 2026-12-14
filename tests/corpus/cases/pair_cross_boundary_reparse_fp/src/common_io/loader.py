from pathlib import Path


def load_shared_rules(path: Path) -> str:
    return path.read_text(encoding="utf-8")
