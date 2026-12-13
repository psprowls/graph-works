"""Render a resolved loadout to launch material (seam 2).

The only place where a loadout field maps to a provider flag or settings key. Dispatch is on
the loadout's `agent`; each agent has one renderer beside the others in `_RENDERERS`. Launch
material has five parts that are never joined here: `args`, `plugin_dirs`, `settings`, `env`
and `warnings`. `settings` stays an object: no `--settings` argument and no file is produced.

Rendering is pure: it reads only the resolved loadout, never a file, the environment or the
clock, so the same resolved loadout always gives the same launch material.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from loadouts_io.fields import unsupported_fields, unsupported_message
from loadouts_io.resolve import ResolvedLoadout

#: The `SessionStart` matcher and timeout (seconds) of every context-script hook entry.
SESSION_START_MATCHER = "startup"
CONTEXT_SCRIPT_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class LaunchMaterial:
    """What a launch needs, in five parts the caller combines for its own launch path."""

    #: Command-line arguments after the agent's executable: flags, then the initial prompt.
    args: tuple[str, ...] = ()
    #: Absolute path of each path plugin, one `--plugin-dir` each, in plugin order.
    plugin_dirs: tuple[str, ...] = ()
    #: One settings object (the keys of a Claude settings file); never written out here.
    settings: dict[str, object] = field(default_factory=dict)
    #: Environment variables to set on the launched process.
    env: dict[str, str] = field(default_factory=dict)
    #: Everything rendering noticed, as plain sentences.
    warnings: tuple[str, ...] = ()


def render_launch(resolved: ResolvedLoadout) -> LaunchMaterial:
    """The launch material for `resolved`, by its agent. Pure; never raises for content."""
    renderer = _RENDERERS.get(resolved.agent)
    if renderer is None:
        return LaunchMaterial(warnings=(f"no launch rendering exists yet for agent {resolved.agent!r}",))
    return renderer(resolved)


def _render_claude(resolved: ResolvedLoadout) -> LaunchMaterial:
    values = resolved.values
    warnings: list[str] = []

    args: list[str] = []
    for flag, key in (("--model", "model"), ("--effort", "effort"), ("--permission-mode", "permission_mode")):
        value = values.get(key)
        if isinstance(value, str):
            args.extend((flag, value))
    _append_prompt(args, values.get("initial_prompt"))

    plugin_dirs: list[str] = []
    enabled: dict[str, object] = {}
    for entry in resolved.plugins:
        if entry.kind == "path" and entry.path is not None:
            directory = str(entry.path)
            if directory not in plugin_dirs:
                plugin_dirs.append(directory)
        elif entry.kind == "ref":
            enabled[entry.value] = True
    for ref in _strings(values.get("disable_plugins")):
        if enabled.get(ref) is True:
            warnings.append(f"plugin {ref!r} is both enabled and disabled; it is disabled")
        enabled[ref] = False

    modelled: dict[str, object] = {}
    output_style = values.get("output_style")
    if isinstance(output_style, str):
        modelled["outputStyle"] = output_style
    if enabled:
        modelled["enabledPlugins"] = enabled
    skills = _strings(values.get("disable_skills"))
    if skills:
        modelled["skillOverrides"] = dict.fromkeys(skills, "off")
    scripts = _strings(values.get("context_scripts"))
    if scripts:
        modelled["hooks"] = {
            "SessionStart": [
                {
                    "matcher": SESSION_START_MATCHER,
                    "hooks": [{"type": "command", "command": script, "timeout": CONTEXT_SCRIPT_TIMEOUT_SECONDS}],
                }
                for script in scripts
            ]
        }
    env = values.get("env")
    if isinstance(env, Mapping) and env:
        modelled["env"] = {str(name): _env_text(value) for name, value in env.items()}

    overlay = values.get("settings")
    settings: dict[str, object] = copy.deepcopy(dict(overlay)) if isinstance(overlay, Mapping) else {}
    _lay_over(settings, modelled, warnings)

    return LaunchMaterial(
        args=tuple(args),
        plugin_dirs=tuple(plugin_dirs),
        settings=settings,
        env={},
        warnings=tuple(warnings),
    )


def _render_codex(resolved: ResolvedLoadout) -> LaunchMaterial:
    """Codex honours model, effort, the initial prompt and `env`; the rest is dropped with a warning."""
    values = resolved.values
    args: list[str] = []
    model = values.get("model")
    if isinstance(model, str):
        args.extend(("--model", model))
    effort = values.get("effort")
    if isinstance(effort, str):
        args.extend(("-c", f"model_reasoning_effort={_toml_string(effort)}"))
    _append_prompt(args, values.get("initial_prompt"))

    env = values.get("env")
    launch_env = {str(name): _env_text(value) for name, value in env.items()} if isinstance(env, Mapping) else {}
    warnings = tuple(unsupported_message("codex", name) for name in unsupported_fields("codex", values))
    return LaunchMaterial(args=tuple(args), env=launch_env, warnings=warnings)


def _lay_over(base: dict[str, object], modelled: Mapping[str, object], warnings: list[str]) -> None:
    """Apply modelled settings over the raw overlay: a clash warns and the modelled value wins.

    A key set by both is a clash. Where both sides hold a mapping the clash is judged one level
    down, so an overlay that adds its own plugin, hook event or env name beside the modelled
    ones keeps them.
    """
    for key, value in modelled.items():
        current = base.get(key)
        if current is None:
            base[key] = value
        elif isinstance(current, dict) and isinstance(value, dict):
            for inner, inner_value in value.items():
                if inner in current:
                    message = f"settings key {key}.{inner} is set by the overlay and by a loadout field"
                    warnings.append(f"{message}; the field wins")
                current[inner] = inner_value
        else:
            warnings.append(f"settings key {key} is set by the overlay and by a loadout field; the field wins")
            base[key] = value


def _append_prompt(args: list[str], prompt: object) -> None:
    """Append the initial prompt as the positional argument; `--` first when it could pass for a flag."""
    if isinstance(prompt, str):
        if prompt.startswith("-"):
            args.append("--")
        args.append(prompt)


_TOML_ESCAPES = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def _toml_string(text: str) -> str:
    """`text` as a TOML basic string: quotes, backslashes and control characters escaped."""
    parts = []
    for char in text:
        if char in _TOML_ESCAPES:
            parts.append(_TOML_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            parts.append(f"\\u{ord(char):04x}")
        else:
            parts.append(char)
    return '"' + "".join(parts) + '"'


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _env_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


_RENDERERS: dict[str, Callable[[ResolvedLoadout], LaunchMaterial]] = {
    "claude": _render_claude,
    "codex": _render_codex,
}

__all__ = ["CONTEXT_SCRIPT_TIMEOUT_SECONDS", "SESSION_START_MATCHER", "LaunchMaterial", "render_launch"]
