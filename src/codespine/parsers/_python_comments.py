"""Token-based extractor for inline `# codespine: ignore` suppression comments."""

from __future__ import annotations

import io
import re
import tokenize

from codespine.ir.facts import SuppressionFact

_IGNORE_DIRECTIVE_RE = re.compile(
    r"^#\s*codespine:\s*ignore(?:\s*\[(?P<tags>[^\]]*)\])?(?=$|\s|--|:)(?P<rest>.*)$",
    re.IGNORECASE,
)

_NON_CODE_TOKENS: frozenset[int] = frozenset(
    {
        tokenize.ENCODING,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.COMMENT,
    }
)


def _is_standalone_comment(tokens: list[tokenize.TokenInfo], idx: int) -> bool:
    line_no = tokens[idx].start[0]
    pos = idx - 1
    while pos >= 0 and tokens[pos].start[0] == line_no:
        if tokens[pos].type not in _NON_CODE_TOKENS:
            return False
        pos -= 1
    return True


def _resolve_decorated_target_line(tokens: list[tokenize.TokenInfo], idx: int) -> int | None:
    """If a standalone comment sits immediately above `@decorator`, return target class/def line."""

    if not _is_standalone_comment(tokens, idx):
        return None
    pos = idx + 1
    n = len(tokens)
    while pos < n and tokens[pos].type in {tokenize.NL, tokenize.COMMENT}:
        pos += 1
    if pos >= n or tokens[pos].type != tokenize.OP or tokens[pos].string != "@":
        return None

    paren_depth = 0
    while pos < n:
        tok = tokens[pos]
        if tok.type == tokenize.OP and tok.string in "([{":
            paren_depth += 1
        elif tok.type == tokenize.OP and tok.string in ")]}":
            paren_depth = max(0, paren_depth - 1)
        elif (
            paren_depth == 0
            and tok.type == tokenize.NAME
            and tok.string in {"class", "def", "async"}
        ):
            return tok.start[0]
        elif tok.type == tokenize.DEDENT:
            return None
        pos += 1
    return None


def extract_inline_suppressions(source: str) -> tuple[SuppressionFact, ...]:
    """Extract inline `# codespine: ignore` directives using Python's `tokenize`."""

    if "codespine" not in source.lower():
        return ()

    found: list[SuppressionFact] = []
    tokens: list[tokenize.TokenInfo] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            tokens.append(tok)
    except (tokenize.TokenError, IndentationError):
        pass

    for idx, tok in enumerate(tokens):
        if tok.type != tokenize.COMMENT:
            continue
        match = _IGNORE_DIRECTIVE_RE.match(tok.string.strip())
        if match is None:
            continue
        raw_tags = match.group("tags")
        tags: list[str] = []
        if raw_tags is not None:
            for piece in raw_tags.split(","):
                cleaned = piece.strip().upper()
                if cleaned and cleaned not in tags:
                    tags.append(cleaned)
            if not tags:
                tags.append("")
        rest = (match.group("rest") or "").lstrip()
        if rest.startswith("--"):
            reason = rest[2:].strip()
        elif rest.startswith(":"):
            reason = rest[1:].strip()
        else:
            reason = rest.strip()
        target_line = _resolve_decorated_target_line(tokens, idx)
        found.append(
            SuppressionFact(
                line=tok.start[0],
                tags=tuple(tags),
                reason=reason,
                target_line=target_line,
            )
        )
    return tuple(found)
