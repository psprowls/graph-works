"""Apply launch material to a Claude command line: the pure half (seam 2, the wrapper's use).

Three small functions and no I/O. `merge_settings` lays a loadout's settings over the settings Orca
passed; `take_settings_argument` pulls Orca's `--settings` out of an argument list (Claude uses only the
last one, so a second flag would silently drop Orca's); `insert_arguments` adds arguments before any `--`.

Nothing here quotes a value in an error: a settings value can be a secret, so failures are a fixed
sentence (`SettingsArgumentError`) or `None` (`parse_settings_object`), never parser text.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence

SETTINGS_FLAG = "--settings"
END_OF_OPTIONS = "--"
#: The settings key whose lists (events, each a list of matcher entries) are kept from both sides.
HOOKS_KEY = "hooks"


class SettingsArgumentError(ValueError):
    """An argument list whose `--settings` flag cannot be read. The message is fixed text."""


def merge_settings(base: Mapping[str, object], overlay: Mapping[str, object]) -> dict[str, object]:
    """`overlay` laid over `base`, as a new object; neither input changes.

    Objects merge key by key; on any other clash the overlay wins. Under `hooks`, the lists of both sides
    are kept (base entries first), so Orca's hooks and the loadout's both run.
    """
    return _merge(base, overlay, hooks=False)


def _merge(base: Mapping[str, object], overlay: Mapping[str, object], *, hooks: bool) -> dict[str, object]:
    merged: dict[str, object] = {key: copy.deepcopy(value) for key, value in base.items()}
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = _merge(current, value, hooks=hooks or key == HOOKS_KEY)
        elif hooks and isinstance(current, list) and isinstance(value, list):
            merged[key] = [*current, *copy.deepcopy(value)]
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def take_settings_argument(argv: Sequence[str]) -> tuple[list[str], str | None]:
    """`argv` without its `--settings` flags (either form, before any `--`), and the last value given.

    Raises `SettingsArgumentError` when a `--settings` flag has no value.
    """
    rest: list[str] = []
    value: str | None = None
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == END_OF_OPTIONS:
            rest.extend(argv[index:])
            break
        if item == SETTINGS_FLAG:
            if index + 1 >= len(argv):
                raise SettingsArgumentError("--settings has no value")
            value = argv[index + 1]
            index += 2
        elif item.startswith(SETTINGS_FLAG + "="):
            value = item[len(SETTINGS_FLAG) + 1 :]
            index += 1
        else:
            rest.append(item)
            index += 1
    return rest, value


def insert_arguments(argv: Sequence[str], extra: Sequence[str]) -> list[str]:
    """`argv` with `extra` placed before the first `--`, or at the end when there is none."""
    arguments = list(argv)
    position = arguments.index(END_OF_OPTIONS) if END_OF_OPTIONS in arguments else len(arguments)
    return [*arguments[:position], *extra, *arguments[position:]]


def parse_settings_object(text: str) -> dict[str, object] | None:
    """The JSON object in `text`, or `None` when it is not valid JSON or not an object. Never raises."""
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


__all__ = [
    "SettingsArgumentError",
    "insert_arguments",
    "merge_settings",
    "parse_settings_object",
    "take_settings_argument",
]
