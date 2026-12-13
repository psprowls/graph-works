"""Per-field rules of a loadout's frontmatter, as findings.

Only the form of a value is checked, never whether it exists: a plugin need not be
installed, a model name is opaque. Nothing here raises for a content reason.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from loadouts_io.findings import Finding, error

PLUGIN_DIRS_VARIABLE = "CLAUDE_CODE_PLUGIN_DIRS"

#: Fields whose value is opaque or plain text: checked only for being a string.
STRING_FIELDS: tuple[str, ...] = (
    "model",
    "effort",
    "output_style",
    "initial_prompt",
    "permission_mode",
    "label",
    "description",
    "icon",
    "color",
)
#: Fields that must be a plain YAML list of strings.
LIST_FIELDS: tuple[str, ...] = ("plugins", "disable_plugins", "disable_skills", "context_scripts")

#: The fields a `replace` entry may name: the list fields and `env`.
REPLACEABLE_FIELDS: tuple[str, ...] = (*LIST_FIELDS, "env")

#: Per agent, the fields its launch cannot honour. The one list both the load-time finding and
#: the renderer read, so the two cannot disagree.
UNSUPPORTED_FIELDS: Mapping[str, tuple[str, ...]] = {
    "codex": (
        "output_style",
        "plugins",
        "disable_plugins",
        "disable_skills",
        "context_scripts",
        "permission_mode",
        "settings",
    ),
}


def unsupported_fields(agent: str | None, values: Mapping[str, object]) -> tuple[str, ...]:
    """The fields in `values` that are set and that `agent` cannot honour, in list order."""
    return tuple(name for name in UNSUPPORTED_FIELDS.get(agent or "", ()) if is_set(values.get(name)))


def is_set(value: object) -> bool:
    """Whether a field value counts as set: present, and not an empty list or mapping."""
    return value is not None and value != [] and value != {}


def unsupported_message(agent: str, name: str, inherited_from: str | None = None) -> str:
    """The warning for a field `agent` cannot honour; `inherited_from` names the parent that sets it."""
    if inherited_from:
        return f"`{name}` is inherited from {inherited_from!r}, but {agent} cannot honour it; it is dropped at launch"
    return f"`{name}` is set, but {agent} cannot honour it; it is dropped at launch"


_REF = re.compile(r"[^@\s/\\]+@[^@\s/\\]+")


@dataclass(frozen=True, slots=True)
class PluginEntry:
    """One accepted `plugins` entry: how it was written and, for a path, where it points.

    `path` is `None` for a `name@marketplace` ref. For a path it is absolute and
    lexically normalised: a relative path is resolved against the folder of the
    loadout file that declares it. The filesystem is never consulted.
    """

    kind: Literal["ref", "path"]
    value: str
    path: Path | None = None


def classify_plugin(value: object, declared_in: Path) -> PluginEntry | None:
    """The entry for `value`, or `None` when it is neither a ref nor a path."""
    if not isinstance(value, str) or not value.strip():
        return None
    if _REF.fullmatch(value):
        return PluginEntry("ref", value)
    if "/" in value or "\\" in value or value.startswith((".", "~")):
        return PluginEntry("path", value, _resolve(Path(value).expanduser(), declared_in.parent))
    return None


def _resolve(path: Path, folder: Path) -> Path:
    full = path if path.is_absolute() else folder / path
    parts: list[str] = []
    for part in full.parts[1:] if full.anchor else full.parts:
        if part == ".":
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return Path(full.anchor, *parts)


def check_fields(data: Mapping[object, object], file: Path) -> tuple[tuple[Finding, ...], tuple[PluginEntry, ...]]:
    """Findings for the per-field rules, and the accepted `plugins` entries."""
    findings: list[Finding] = []
    plugins: list[PluginEntry] = []

    for name in STRING_FIELDS:
        if data.get(name) is not None and not isinstance(data[name], str):
            findings.append(error(f"`{name}` must be a string", file))

    for name in LIST_FIELDS:
        value = data.get(name)
        if value is None:
            continue
        if not isinstance(value, list):
            findings.append(error(f"`{name}` must be a plain YAML list", file))
            continue
        for item in value:
            if name == "plugins":
                entry = classify_plugin(item, file)
                if entry is None:
                    message = f"`plugins` entry {item!r} is neither a name@marketplace ref nor a path"
                    findings.append(error(message, file))
                else:
                    plugins.append(entry)
            elif not isinstance(item, str):
                findings.append(error(f"`{name}` entries must be strings, not {item!r}", file))

    extends = data.get("extends")
    if extends is not None and (not isinstance(extends, str) or not extends.strip()):
        findings.append(error("`extends` must be a loadout name", file))

    replace = data.get("replace")
    if replace is not None:
        if not isinstance(replace, list):
            findings.append(error("`replace` must be a list of field names", file))
        else:
            for item in replace:
                if not isinstance(item, str) or item not in REPLACEABLE_FIELDS:
                    allowed = ", ".join(REPLACEABLE_FIELDS)
                    findings.append(error(f"`replace` entry {item!r} is not a list field or `env` ({allowed})", file))

    env = data.get("env")
    if env is not None:
        if not isinstance(env, dict):
            findings.append(error("`env` must be a mapping of names to values", file))
        else:
            for key, value in env.items():
                if not isinstance(key, str) or not _is_json_scalar(value) or value is None:
                    findings.append(error(f"`env` entry {key!r} must map a name to a string, number or boolean", file))
            if PLUGIN_DIRS_VARIABLE in env:
                findings.append(error(f"`env` may not set {PLUGIN_DIRS_VARIABLE}; use `plugins` paths", file))

    settings = data.get("settings")
    if settings is not None:
        if not isinstance(settings, dict):
            findings.append(error("`settings` must be a mapping", file))
        else:
            if not _is_json_native(settings):
                kinds = "string keys, and strings, numbers, booleans, null, lists and mappings"
                findings.append(error(f"`settings` must hold only JSON values: {kinds}", file))
            if _sets_plugin_dirs(settings):
                findings.append(error(f"`settings` may not set {PLUGIN_DIRS_VARIABLE}; use `plugins` paths", file))

    return tuple(findings), tuple(plugins)


def _is_json_scalar(value: object) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, str | bool | int)


def _is_json_native(value: object) -> bool:
    """Whether `value` is made only of JSON data: string keys, scalars, lists and mappings."""
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_native(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_is_json_native(item) for item in value)
    return _is_json_scalar(value)


def _sets_plugin_dirs(value: object) -> bool:
    if isinstance(value, dict):
        return any(key == PLUGIN_DIRS_VARIABLE or _sets_plugin_dirs(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_sets_plugin_dirs(item) for item in value)
    return False
