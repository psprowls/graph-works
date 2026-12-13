"""Read a loadouts folder: the name rule, the two layers and each file's frontmatter."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from loadouts_io.extends import extends_findings
from loadouts_io.fields import check_fields, unsupported_fields, unsupported_message
from loadouts_io.findings import Finding, error, warning
from loadouts_io.loadout import KNOWN_AGENTS, KNOWN_FIELDS, Layer, Loadout, LoadoutListing

_NAME = re.compile(r"[a-z0-9-]+")
_LOCAL_SUFFIX = ".local"
_FENCE = "---"


def load_loadouts(directory: Path | str) -> LoadoutListing:
    """Every loadout in `directory`, never raising for a content reason.

    `<name>.md` is the shared layer and `<name>.local.md` the local layer; a
    local file replaces the shared loadout of the same name as a whole file. A
    missing folder is an empty listing.
    """
    folder = Path(directory)
    if not folder.is_dir():
        return LoadoutListing()

    skipped: list[Finding] = []
    layers: dict[Layer, dict[str, Loadout]] = {"shared": {}, "local": {}}
    for path in sorted(folder.iterdir()):
        if path.suffix != ".md" or path.is_dir():
            continue
        stem = path.name.removesuffix(".md")
        layer: Layer = "local" if stem.endswith(_LOCAL_SUFFIX) else "shared"
        name = stem.removesuffix(_LOCAL_SUFFIX) if layer == "local" else stem
        if not _NAME.fullmatch(name):
            skipped.append(
                warning(f"skipped: {name!r} is not a loadout name (lowercase letters, digits and hyphens)", path)
            )
            continue
        layers[layer][name] = _read_loadout(name, layer, path)

    shared, local = layers["shared"], layers["local"]
    merged = {name: replace(item, shadowed=shared.get(name)) for name, item in local.items()}
    merged.update({name: item for name, item in shared.items() if name not in local})
    extra = extends_findings(merged)
    final: dict[str, Loadout] = {}
    for name, item in merged.items():
        shadowed = item.shadowed
        if shadowed is not None:
            shadowed = replace(shadowed, findings=shadowed.findings + extra[shadowed.path])
        final[name] = replace(item, findings=item.findings + extra[item.path], shadowed=shadowed)
    return LoadoutListing(
        loadouts=tuple(final[name] for name in sorted(final)),
        findings=tuple(skipped),
    )


def _read_loadout(name: str, layer: Layer, path: Path) -> Loadout:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        return _failed(name, layer, path, f"cannot read file: {exc.strerror or exc}")
    except UnicodeDecodeError:
        return _failed(name, layer, path, "cannot read file: it is not valid UTF-8")

    split = _split_frontmatter(text)
    if isinstance(split, str):
        return _failed(name, layer, path, f"malformed frontmatter: {split}")
    block, body = split
    try:
        data = YAML(typ="safe", pure=True).load(block)
    except (YAMLError, ValueError) as exc:
        reason = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return _failed(name, layer, path, f"malformed frontmatter: {reason}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return _failed(name, layer, path, "malformed frontmatter: it is not a mapping of fields")

    findings: list[Finding] = []
    for key in data:
        if key not in KNOWN_FIELDS:
            findings.append(error(f"unknown field {str(key)!r}", path))

    agent = data.get("agent")
    if agent is None:
        findings.append(error(f"missing field `agent` (one of {', '.join(KNOWN_AGENTS)})", path))
    elif agent not in KNOWN_AGENTS:
        findings.append(error(f"unknown agent {agent!r} (known: {', '.join(KNOWN_AGENTS)})", path))

    field_findings, plugins = check_fields(data, path)
    findings.extend(field_findings)

    if isinstance(agent, str):
        for field_name in unsupported_fields(agent, data):
            findings.append(warning(unsupported_message(agent, field_name), path))

    if body.strip():
        findings.append(warning("the body is not sent to the agent; put settings in the frontmatter", path))

    return Loadout(
        name=name,
        layer=layer,
        path=path,
        agent=agent if agent in KNOWN_AGENTS else None,
        label=_text(data.get("label")),
        description=_text(data.get("description")),
        icon=_text(data.get("icon")),
        color=_text(data.get("color")),
        fields=MappingProxyType({key: value for key, value in data.items() if key in KNOWN_FIELDS}),
        findings=tuple(findings),
        plugins=plugins,
    )


def validate_loadouts(listing: LoadoutListing) -> tuple[Finding, ...]:
    """Every finding of a listing: skipped files, then each loadout in both layers.

    A local loadout that replaces a shared one hides the shared file from the listing
    but not from validation, so the shared file's findings come first.
    """
    found = list(listing.findings)
    for item in listing.loadouts:
        if item.shadowed is not None:
            found.extend(item.shadowed.findings)
        found.extend(item.findings)
    return tuple(found)


def _failed(name: str, layer: Layer, path: Path, message: str) -> Loadout:
    return Loadout(name=name, layer=layer, path=path, findings=(error(message, path),))


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _split_frontmatter(text: str) -> tuple[str, str] | str:
    """`(frontmatter text, body text)`, or the reason there is no frontmatter."""
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != _FENCE:
        return f"the file does not start with a `{_FENCE}` line"
    for index in range(1, len(lines)):
        if lines[index].rstrip() == _FENCE:
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :])
    return f"the closing `{_FENCE}` line is missing"
