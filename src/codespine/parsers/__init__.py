"""Language frontends and default FactExtractor registry."""

from __future__ import annotations

from codespine.parsers.base import FactExtractor
from codespine.parsers.python import PythonAstExtractor


def default_extractors() -> tuple[FactExtractor, ...]:
    """Return built-in language extractors (v0.0 ships Python only)."""

    return (PythonAstExtractor(),)


__all__ = ["FactExtractor", "PythonAstExtractor", "default_extractors"]
