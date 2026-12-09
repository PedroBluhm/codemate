"""Configuration: defaults < codemate.toml < environment < CLI."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, get_args

from codemate.scope.roots import Language


class ConfigError(Exception):
    """Raised for an unreadable, malformed or invalid configuration."""


@dataclass
class Thresholds:
    ccn_medium: int = 10
    ccn_high: int = 20
    nloc: int = 50
    params: int = 5
    duplication_min_tokens: int = 50
    function_coverage: int = 80


@dataclass
class TestOverride:
    __test__ = False  # not a pytest test class

    command: str | None = None
    build: str | None = None
    files: list[str] | None = None
    python: str | None = None


DEFAULT_CLASS_STRING_PATTERN = (
    r"""^['"`]?(h-|bg-|grid|flex|text-|border|w-|inline-|min-|shrink|sr-only|truncate|px-|gap-|mt-|ml-|rounded)"""
)


@dataclass
class MutationConfig:
    parallel: bool = True
    browser: bool = False
    class_string_pattern: str = DEFAULT_CLASS_STRING_PATTERN


@dataclass
class NPlusOneConfig:
    command: str | None = None
    report: str | None = None


def _default_conventions() -> list[str]:
    return ["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]


@dataclass
class Config:
    base: str = "main"
    ignore: list[str] = field(default_factory=list)
    phases_enabled: set[int] = field(default_factory=lambda: {0, 1, 2, 3, 4, 5})
    thresholds: Thresholds = field(default_factory=Thresholds)
    tests: dict[str, TestOverride] = field(default_factory=dict)
    conventions_paths: list[str] = field(default_factory=_default_conventions)
    max_annotations: int = 150
    mutation: MutationConfig = field(default_factory=MutationConfig)
    nplusone: NPlusOneConfig = field(default_factory=NPlusOneConfig)
    jobs: int | None = None

    def test_override(self, root_path: str, language: str) -> TestOverride | None:
        """The ``<path>:<language>`` entry, else the plain ``<path>`` entry, else None."""
        return self.tests.get(f"{root_path}:{language}") or self.tests.get(root_path)


CONFIG_FILE = "codemate.toml"

# Scalar sections: TOML section -> dataclass holding its keys.
_SECTION_CLASSES: dict[str, type] = {
    "thresholds": Thresholds,
    "mutation": MutationConfig,
    "nplusone": NPlusOneConfig,
}
_TOP_LEVEL_KEYS = {"base", "ignore", "jobs", "phases", "thresholds", "tests",
                   "conventions", "agent", "mutation", "nplusone"}
_TYPES = {"int": int, "bool": bool, "str": str, "int | None": int, "str | None": str}


def _field_types(cls: type) -> dict[str, type]:
    return {f.name: _TYPES[str(f.type)] for f in fields(cls)}


def _check_type(name: str, value: Any, expected: type) -> Any:
    ok = isinstance(value, expected) and (expected is bool or not isinstance(value, bool))
    if not ok:
        raise ConfigError(f"{name}: expected {expected.__name__}, got {type(value).__name__}")
    return value


def _check_str_list(name: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{name}: expected a list of strings")
    return list(value)


def _check_phases(name: str, value: Any) -> set[int]:
    if (not isinstance(value, (list, set, tuple, frozenset))
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        raise ConfigError(f"{name}: expected a list of integers")
    return set(value)


def _table(name: str, value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name}: expected a table")
    for key in value:
        if key not in allowed:
            raise ConfigError(f"unknown key in {CONFIG_FILE}: {name}.{key}")
    return value


def _read_file(repo: Path) -> dict[str, Any]:
    path = repo / CONFIG_FILE
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid {CONFIG_FILE}: {exc}") from exc
    for key in data:
        if key not in _TOP_LEVEL_KEYS:
            raise ConfigError(f"unknown key in {CONFIG_FILE}: {key}")
    return data


def _apply_section(target: Any, section: str, values: dict[str, Any]) -> None:
    types = _field_types(type(target))
    for key, value in _table(section, values, set(types)).items():
        setattr(target, key, _check_type(f"{section}.{key}", value, types[key]))


def _apply_file(cfg: Config, data: dict[str, Any]) -> None:
    if "base" in data:
        cfg.base = _check_type("base", data["base"], str)
    if "ignore" in data:
        cfg.ignore = _check_str_list("ignore", data["ignore"])
    if "jobs" in data:
        cfg.jobs = _check_type("jobs", data["jobs"], int)
    if "phases" in data:
        table = _table("phases", data["phases"], {"enabled"})
        if "enabled" in table:
            cfg.phases_enabled = _check_phases("phases.enabled", table["enabled"])
    if "conventions" in data:
        table = _table("conventions", data["conventions"], {"paths"})
        if "paths" in table:
            cfg.conventions_paths = _check_str_list("conventions.paths", table["paths"])
    if "agent" in data:
        table = _table("agent", data["agent"], {"max_annotations"})
        if "max_annotations" in table:
            cfg.max_annotations = _check_type("agent.max_annotations", table["max_annotations"], int)
    for section in _SECTION_CLASSES:
        if section in data:
            _apply_section(getattr(cfg, section), section, data[section])
    if "tests" in data:
        cfg.tests = _parse_tests(data["tests"])


def _normalize_root(root: str) -> str:
    """Repo-relative POSIX form; the repo root is ``""``."""
    path = root.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = path.strip("/") if path != "/" else ""
    return "" if path == "." else path


def _test_key(raw: str) -> str:
    """Normalize a ``[tests]`` key: ``<path>`` or ``<path>:<language>``."""
    path, sep, language = raw.rpartition(":")
    if not sep or "/" in language:
        return _normalize_root(raw)
    if language not in get_args(Language):
        raise ConfigError(f"tests: unknown language '{language}' in '{raw}'")
    return f"{_normalize_root(path)}:{language}"


def _parse_tests(raw: Any) -> dict[str, TestOverride]:
    if not isinstance(raw, dict):
        raise ConfigError("tests: expected a table")
    allowed = set(_OVERRIDE_TYPES)
    result: dict[str, TestOverride] = {}
    for root, table in raw.items():
        name = f"tests.{root}"
        override = TestOverride()
        for key, value in _table(name, table, allowed).items():
            if key == "files":
                value = _check_str_list(f"{name}.{key}", value)
            else:
                _check_type(f"{name}.{key}", value, str)
            setattr(override, key, value)
        key = _test_key(root)
        if key in result:
            raise ConfigError(f"tests: duplicate root {key!r} (from {root!r})")
        result[key] = override
    return result


_OVERRIDE_TYPES = {"command": str, "build": str, "files": list, "python": str}


def _parse_env(var: str, raw: str, expected: type) -> Any:
    if expected is bool:
        lowered = raw.strip().lower()
        if lowered not in ("true", "false"):
            raise ConfigError(f"{var}: expected true or false, got {raw!r}")
        return lowered == "true"
    if expected is int:
        try:
            return int(raw.strip())
        except ValueError:
            raise ConfigError(f"{var}: expected an integer, got {raw!r}") from None
    return raw


def _env_fields() -> list[tuple[str, str | None, str, type]]:
    """(env var, section or None for top level, attribute, type) per scalar env override."""
    entries: list[tuple[str, str | None, str, type]] = [
        ("CODEMATE_BASE", None, "base", str),
        ("CODEMATE_JOBS", None, "jobs", int),
        ("CODEMATE_AGENT_MAX_ANNOTATIONS", None, "max_annotations", int),
    ]
    for section, cls in _SECTION_CLASSES.items():
        for name, typ in _field_types(cls).items():
            entries.append((f"CODEMATE_{section.upper()}_{name.upper()}", section, name, typ))
    return entries


def _apply_env(cfg: Config, env: Mapping[str, str]) -> None:
    for var, section, attr, typ in _env_fields():
        if var in env:
            target = cfg if section is None else getattr(cfg, section)
            setattr(target, attr, _parse_env(var, env[var], typ))


def _apply_cli(cfg: Config, cli: Mapping[str, Any]) -> None:
    if cli.get("base") is not None:
        cfg.base = cli["base"]
    if cli.get("jobs") is not None:
        cfg.jobs = cli["jobs"]
    if cli.get("phases") is not None:
        cfg.phases_enabled = _check_phases("phases", cli["phases"])


def load_config(repo: Path, cli: Mapping[str, Any], env: Mapping[str, str]) -> Config:
    """Resolve configuration with precedence CLI > env > codemate.toml > defaults."""
    cfg = Config()
    _apply_file(cfg, _read_file(repo))
    _apply_env(cfg, env)
    _apply_cli(cfg, cli)
    if cfg.jobs is not None and cfg.jobs < 1:
        raise ConfigError(f"jobs: expected 1 or more, got {cfg.jobs}")
    try:
        re.compile(cfg.mutation.class_string_pattern)
    except re.error as exc:
        raise ConfigError(f"mutation.class_string_pattern: invalid regular expression: {exc}") from exc
    return cfg
