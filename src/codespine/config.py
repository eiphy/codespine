"""Explicit `.codespine.toml` / `[tool.codespine]` configuration and `codespine init`."""

from __future__ import annotations

import fnmatch
import math
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from codespine.ir.boundary import BEHAVIOR_CLASS_SUFFIXES, DEFAULT_CONFIG_SEGMENTS
from codespine.ir.report import SUPPRESSIBLE_PATTERN_TAGS, PatternTag

ConfigPreset = Literal["default", "none"]

DEFAULT_IGNORE_TYPES: tuple[str, ...] = tuple(f"*{suffix}" for suffix in BEHAVIOR_CLASS_SUFFIXES)
DEFAULT_CONFIG_MODULES: tuple[str, ...] = DEFAULT_CONFIG_SEGMENTS

_ALLOWED_TOP_KEYS: frozenset[str] = frozenset(
    {"preset", "exclude", "components", "ignore_types", "config_modules", "suppress", "hygiene"}
)
_ALLOWED_SUPPRESS_KEYS: frozenset[str] = frozenset({"concept", "tags", "reason"})
_ALLOWED_HYGIENE_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "include_intra_file",
        "exclude",
        "min_clone_lines",
        "exact_clone_gate_lines",
        "min_block_lines",
        "near_clone_min_lines",
        "near_clone_similarity",
        "advisory_func_lines",
        "severe_func_lines",
        "min_func_branches",
        "growth_delta_lines",
    }
)
_VALID_PRESETS: frozenset[str] = frozenset({"default", "none"})


class ConfigError(ValueError):
    """Raised when configuration discovery, TOML parsing, or schema validation fails."""


@dataclass(frozen=True, slots=True)
class SuppressRule:
    """Audited suppression rule declared under `[[suppress]]` in `.codespine.toml`."""

    concept: str
    tags: tuple[PatternTag, ...] = ()
    reason: str = ""


@dataclass(frozen=True, slots=True)
class HygieneConfig:
    """Configuration thresholds and exclusions for implementation hygiene analysis."""

    enabled: bool = True
    include_intra_file: bool = True
    exclude: tuple[str, ...] = ()
    min_clone_lines: int = 10
    exact_clone_gate_lines: int = 15
    min_block_lines: int = 12
    near_clone_min_lines: int = 15
    near_clone_similarity: float = 0.78
    advisory_func_lines: int = 300
    severe_func_lines: int = 500
    min_func_branches: int = 15
    growth_delta_lines: int = 30


@dataclass(frozen=True, slots=True)
class CodeSpineConfig:
    """Resolved explicit configuration controlling boundaries, exclusions, and suppressions."""

    preset: ConfigPreset = "default"
    exclude: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    ignore_types: tuple[str, ...] = DEFAULT_IGNORE_TYPES
    config_modules: tuple[str, ...] = DEFAULT_CONFIG_MODULES
    suppress: tuple[SuppressRule, ...] = ()
    skip_peripheral_dirs: bool = True
    config_path: Path | None = None
    base_dir: Path | None = None
    hygiene: HygieneConfig = HygieneConfig()


DEFAULT_CONFIG = CodeSpineConfig()


def matches_ignored_type(name: str, qualified_name: str, patterns: Sequence[str]) -> bool:
    """Return True if a type's short name or qualified_name matches any `ignore_types` glob."""

    return any(
        fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(qualified_name, pat)
        for pat in patterns
    )


def matches_config_module(module_id: str, patterns: Sequence[str]) -> bool:
    """Return True if `module_id` or a normalized dotted segment matches `config_modules`."""

    segments = [seg.lstrip("_").lower() for seg in module_id.split(".") if seg]
    for pat in patterns:
        if fnmatch.fnmatchcase(module_id, pat):
            return True
        if any(
            fnmatch.fnmatchcase(seg, pat) or fnmatch.fnmatchcase(seg, pat.lower())
            for seg in segments
        ):
            return True
    return False


def _expect_str_list(value: object, *, field_name: str, source_label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"{source_label}: `{field_name}` must be a list of strings")
    items: list[str] = []
    for idx, elem in enumerate(value):
        if not isinstance(elem, str):
            raise ConfigError(
                f"{source_label}: `{field_name}[{idx}]` must be a string, got {type(elem).__name__}"
            )
        cleaned = elem.strip()
        if not cleaned:
            raise ConfigError(f"{source_label}: `{field_name}[{idx}]` must not be blank")
        items.append(cleaned)
    return tuple(items)


def _parse_suppress_rules(
    raw_suppress: object,
    *,
    source_label: str,
) -> tuple[SuppressRule, ...]:
    if not isinstance(raw_suppress, list):
        raise ConfigError(f"{source_label}: `suppress` must be an array of tables (`[[suppress]]`)")
    rules: list[SuppressRule] = []
    for idx, entry in enumerate(raw_suppress):
        if not isinstance(entry, Mapping):
            raise ConfigError(f"{source_label}: `suppress[{idx}]` must be a table")
        unknown = sorted(set(entry.keys()) - _ALLOWED_SUPPRESS_KEYS)
        if unknown:
            raise ConfigError(
                f"{source_label}: unknown key(s) in `suppress[{idx}]`: {', '.join(unknown)}"
            )
        concept = entry.get("concept")
        if not isinstance(concept, str) or not concept.strip():
            raise ConfigError(
                f"{source_label}: `suppress[{idx}].concept` is required and must be non-empty"
            )
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigError(
                f"{source_label}: `suppress[{idx}].reason` is required and must be non-empty"
            )
        raw_tags = entry.get("tags")
        parsed_tags: list[PatternTag] = []
        if raw_tags is not None:
            tag_strs = _expect_str_list(
                raw_tags, field_name=f"suppress[{idx}].tags", source_label=source_label
            )
            for tag_raw in tag_strs:
                norm_tag = tag_raw.upper()
                if norm_tag not in SUPPRESSIBLE_PATTERN_TAGS:
                    raise ConfigError(
                        f"{source_label}: invalid suppressible tag {tag_raw!r} in "
                        f"`suppress[{idx}].tags`"
                    )
                parsed_tags.append(cast(PatternTag, norm_tag))
        rules.append(
            SuppressRule(
                concept=concept.strip(),
                tags=tuple(dict.fromkeys(parsed_tags)),
                reason=reason.strip(),
            )
        )
    return tuple(rules)


def _expect_pos_int(
    table: Mapping[str, object],
    key: str,
    default: int,
    *,
    source_label: str,
) -> int:
    if key not in table:
        return default
    val = table[key]
    if type(val) is not int or val < 1:
        raise ConfigError(
            f"{source_label}: `hygiene.{key}` must be a positive integer (>= 1), got {val!r}"
        )
    return val


def _parse_hygiene_config(raw_hygiene: object, *, source_label: str) -> HygieneConfig:
    if not isinstance(raw_hygiene, Mapping):
        raise ConfigError(f"{source_label}: `hygiene` must be a TOML table (`[hygiene]`)")
    unknown = sorted(set(raw_hygiene.keys()) - _ALLOWED_HYGIENE_KEYS)
    if unknown:
        raise ConfigError(
            f"{source_label}: unknown key(s) in `[hygiene]`: {', '.join(unknown)}"
        )

    enabled = raw_hygiene.get("enabled", True)
    if type(enabled) is not bool:
        raise ConfigError(
            f"{source_label}: `hygiene.enabled` must be a boolean, got {enabled!r}"
        )
    include_intra_file = raw_hygiene.get("include_intra_file", True)
    if type(include_intra_file) is not bool:
        raise ConfigError(
            f"{source_label}: `hygiene.include_intra_file` must be a boolean, "
            f"got {include_intra_file!r}"
        )
    exclude = (
        _expect_str_list(
            raw_hygiene["exclude"], field_name="hygiene.exclude", source_label=source_label
        )
        if "exclude" in raw_hygiene
        else ()
    )

    sim_raw = raw_hygiene.get("near_clone_similarity", 0.78)
    if isinstance(sim_raw, bool) or not isinstance(sim_raw, (int, float)):
        raise ConfigError(
            f"{source_label}: `hygiene.near_clone_similarity` must be a float in (0, 1], "
            f"got {sim_raw!r}"
        )
    sim_val = float(sim_raw)
    if not math.isfinite(sim_val) or sim_val <= 0.0 or sim_val > 1.0:
        raise ConfigError(
            f"{source_label}: `hygiene.near_clone_similarity` must be in (0, 1], got {sim_raw!r}"
        )

    return HygieneConfig(
        enabled=enabled,
        include_intra_file=include_intra_file,
        exclude=exclude,
        min_clone_lines=_expect_pos_int(
            raw_hygiene, "min_clone_lines", 10, source_label=source_label
        ),
        exact_clone_gate_lines=_expect_pos_int(
            raw_hygiene, "exact_clone_gate_lines", 15, source_label=source_label
        ),
        min_block_lines=_expect_pos_int(
            raw_hygiene, "min_block_lines", 12, source_label=source_label
        ),
        near_clone_min_lines=_expect_pos_int(
            raw_hygiene, "near_clone_min_lines", 15, source_label=source_label
        ),
        near_clone_similarity=sim_val,
        advisory_func_lines=_expect_pos_int(
            raw_hygiene, "advisory_func_lines", 300, source_label=source_label
        ),
        severe_func_lines=_expect_pos_int(
            raw_hygiene, "severe_func_lines", 500, source_label=source_label
        ),
        min_func_branches=_expect_pos_int(
            raw_hygiene, "min_func_branches", 15, source_label=source_label
        ),
        growth_delta_lines=_expect_pos_int(
            raw_hygiene, "growth_delta_lines", 30, source_label=source_label
        ),
    )


def _parse_config_table(
    raw_table: Mapping[str, object],
    *,
    config_path: Path,
    base_dir: Path,
    source_label: str,
) -> CodeSpineConfig:
    unknown = sorted(set(raw_table.keys()) - _ALLOWED_TOP_KEYS)
    if unknown:
        raise ConfigError(f"{source_label}: unknown configuration key(s): {', '.join(unknown)}")

    raw_preset = raw_table.get("preset", "default")
    if not isinstance(raw_preset, str) or raw_preset not in _VALID_PRESETS:
        raise ConfigError(
            f"{source_label}: `preset` must be 'default' or 'none', got {raw_preset!r}"
        )
    preset = cast(ConfigPreset, raw_preset)

    default_ignore = DEFAULT_IGNORE_TYPES if preset == "default" else ()
    default_cfg_mods = DEFAULT_CONFIG_MODULES if preset == "default" else ()

    exclude = (
        _expect_str_list(raw_table["exclude"], field_name="exclude", source_label=source_label)
        if "exclude" in raw_table
        else ()
    )
    components = (
        _expect_str_list(
            raw_table["components"], field_name="components", source_label=source_label
        )
        if "components" in raw_table
        else ()
    )
    ignore_types = (
        _expect_str_list(
            raw_table["ignore_types"], field_name="ignore_types", source_label=source_label
        )
        if "ignore_types" in raw_table
        else default_ignore
    )
    config_modules = (
        _expect_str_list(
            raw_table["config_modules"], field_name="config_modules", source_label=source_label
        )
        if "config_modules" in raw_table
        else default_cfg_mods
    )
    suppress = (
        _parse_suppress_rules(raw_table["suppress"], source_label=source_label)
        if "suppress" in raw_table
        else ()
    )
    hygiene = (
        _parse_hygiene_config(raw_table["hygiene"], source_label=source_label)
        if "hygiene" in raw_table
        else HygieneConfig()
    )

    return CodeSpineConfig(
        preset=preset,
        exclude=exclude,
        components=components,
        ignore_types=ignore_types,
        config_modules=config_modules,
        suppress=suppress,
        skip_peripheral_dirs=(preset == "default"),
        config_path=config_path,
        base_dir=base_dir,
        hygiene=hygiene,
    )


def _read_toml_file(path: Path) -> Mapping[str, object]:
    try:
        raw_text = path.read_text(encoding="utf-8")
        parsed = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Failed loading config file {path}: {exc}") from exc
    return parsed


def _parse_pyproject_config(
    parsed: Mapping[str, object], pyproject: Path
) -> CodeSpineConfig | None:
    tool = parsed.get("tool")
    if not isinstance(tool, Mapping) or "codespine" not in tool:
        return None
    raw_sub = tool["codespine"]
    if not isinstance(raw_sub, Mapping):
        raise ConfigError(f"{pyproject}: `[tool.codespine]` must be a TOML table")
    return _parse_config_table(
        raw_sub,
        config_path=pyproject,
        base_dir=pyproject.parent,
        source_label=f"{pyproject} [tool.codespine]",
    )


def load_config(
    targets: Sequence[Path],
    *,
    config_path: Path | None = None,
    no_config: bool = False,
) -> CodeSpineConfig:
    """Resolve and validate CodeSpineConfig according to lookup precedence."""

    if config_path is not None and no_config:
        raise ConfigError("--config and --no-config cannot be used together")

    if config_path is not None:
        resolved = config_path.resolve()
        if not resolved.is_file():
            raise ConfigError(f"Config file does not exist: {config_path}")
        parsed = _read_toml_file(resolved)
        if resolved.name == "pyproject.toml":
            cfg = _parse_pyproject_config(parsed, resolved)
            if cfg is None:
                raise ConfigError(f"{resolved}: missing `[tool.codespine]` table")
            return cfg
        return _parse_config_table(
            parsed,
            config_path=resolved,
            base_dir=resolved.parent,
            source_label=str(resolved),
        )

    if no_config or not targets:
        return DEFAULT_CONFIG

    first = targets[0]
    resolved_first = first.resolve()
    start_dir = resolved_first if resolved_first.is_dir() else resolved_first.parent
    for directory in (start_dir, *start_dir.parents):
        dot_cfg = directory / ".codespine.toml"
        if dot_cfg.is_file():
            parsed = _read_toml_file(dot_cfg)
            return _parse_config_table(
                parsed,
                config_path=dot_cfg,
                base_dir=directory,
                source_label=str(dot_cfg),
            )
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file():
            parsed = _read_toml_file(pyproject)
            cfg = _parse_pyproject_config(parsed, pyproject)
            return cfg if cfg is not None else DEFAULT_CONFIG

    return DEFAULT_CONFIG


def _format_toml_str_list(key: str, items: Sequence[str], *, per_line: int = 4) -> list[str]:
    if not items:
        return [f"{key} = []"]
    lines = [f"{key} = ["]
    for i in range(0, len(items), per_line):
        chunk = ", ".join(f'"{item}"' for item in items[i : i + per_line])
        lines.append(f"  {chunk},")
    lines.append("]")
    return lines


def render_init_template() -> str:
    """Render the standard English `.codespine.toml` template matching `preset = "default"`."""

    lines = [
        "# codespine configuration (explicit architecture boundaries & audited suppressions)",
        "# Any list key set here replaces that key's default list completely (no hidden merging).",
        "",
        '# Preset: "default" keeps standard peripheral skips; "none" clears built-in defaults.',
        'preset = "default"',
        "",
        "# Paths/globs excluded relative to this config file or scan target.",
        '# Example: exclude = ["*/migrations/*", "legacy/*"]',
        "exclude = []",
        "",
        "# Optional explicit component boundary globs matched against module_id.",
        "# When set, matching modules use the pattern prefix as component_id.",
        '# Example: components = ["myapp.api.*", "myapp.core.*", "myapp.storage.*"]',
        "components = []",
        "",
        "# Type or qualified_name globs forced to behavior role (excluded from data concepts).",
        *_format_toml_str_list("ignore_types", DEFAULT_IGNORE_TYPES),
        "",
        "# Module IDs or normalized dotted segments allowed to read config/env directly.",
        *_format_toml_str_list("config_modules", DEFAULT_CONFIG_MODULES, per_line=5),
        "",
        "# Audited concept-level suppressions (reason is mandatory).",
        "# [[suppress]]",
        '# concept = "OrderDto"',
        '# tags = ["PARALLEL_SHADOWS"]',
        '# reason = "Intentional wire DTO isolating external API schema"',
        "",
        "# Optional implementation hygiene thresholds & extra exclusions.",
        "# [hygiene]",
        "# enabled = true",
        "# include_intra_file = true",
        "# exclude = []",
        "# min_clone_lines = 10",
        "# exact_clone_gate_lines = 15",
        "# min_block_lines = 12",
        "# near_clone_min_lines = 15",
        "# near_clone_similarity = 0.78",
        "# advisory_func_lines = 300",
        "# severe_func_lines = 500",
        "# min_func_branches = 15",
        "# growth_delta_lines = 30",
        "",
    ]
    return "\n".join(lines)


def write_init_config(
    target_dir: Path,
    *,
    output: Path | None = None,
    force: bool = False,
) -> Path:
    """Write standard `.codespine.toml` template, refusing to overwrite unless `force=True`."""

    if output is not None:
        dest = output
    else:
        if not target_dir.exists() or not target_dir.is_dir():
            raise ConfigError(f"Target directory does not exist: {target_dir}")
        dest = target_dir / ".codespine.toml"

    if dest.exists() and not force:
        raise ConfigError(
            f"Refusing to overwrite existing config file: {dest} (pass --force to overwrite)"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_init_template(), encoding="utf-8")
    return dest
