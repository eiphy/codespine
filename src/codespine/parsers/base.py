"""Language frontend FactExtractor protocol."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from codespine.ir.facts import ModuleFacts, ParseError


class FactExtractor(Protocol):
    """Protocol implemented by every language-specific static fact extractor."""

    @property
    def language(self) -> str:
        """Canonical language name emitted into `ModuleFacts.language`."""
        ...

    @property
    def extensions(self) -> tuple[str, ...]:
        """Supported lowercase file extensions (including leading dot)."""
        ...

    def extract_file(
        self,
        file_path: Path,
        *,
        module_id: str,
        package_id: str,
    ) -> tuple[ModuleFacts | None, ParseError | None]:
        """Parse one file and return `(ModuleFacts, None)` or `(None, ParseError)`."""
        ...
