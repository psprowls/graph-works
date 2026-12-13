"""`extends`: which loadout a loadout extends, and the findings that follow from the graph.

A parent is looked up after layering, so a name means the local file when there is one. The
one exception is a local file that extends its own name: that means the shared loadout the
local file replaces (shadow extends), which is not a cycle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from loadouts_io.fields import UNSUPPORTED_FIELDS, is_set, unsupported_message
from loadouts_io.findings import Finding, error, warning
from loadouts_io.loadout import Loadout


def extends_name(item: Loadout) -> str | None:
    """The name `item` extends, or `None` when it has no well-formed `extends`."""
    value = item.fields.get("extends")
    return value.strip() if isinstance(value, str) and value.strip() else None


def parent_of(item: Loadout, lookup: Callable[[str], Loadout | None]) -> Loadout | None:
    """The loadout `item` extends, or `None` when there is none or it cannot be found."""
    name = extends_name(item)
    if name is None:
        return None
    if name == item.name:
        return item.shadowed if item.layer == "local" else None
    return lookup(name)


def extends_findings(layered: Mapping[str, Loadout]) -> dict[Path, tuple[Finding, ...]]:
    """Findings about `extends` for every file (a shadowed shared file included), by file path.

    `layered` is the listing by name, local files already replacing shared ones. The findings
    are a missing parent, a cycle (on every loadout in it), a shadow extends with nothing to
    shadow, a parent that has errors, and a shared loadout that extends a local-only one.
    """
    nodes: list[Loadout] = []
    for item in layered.values():
        nodes.append(item)
        if item.shadowed is not None:
            nodes.append(item.shadowed)

    parents: dict[Path, Loadout] = {}
    own: dict[Path, list[Finding]] = {node.path: [] for node in nodes}
    structural: set[Path] = set()  # files with a missing parent, a shadow with nothing, or a cycle
    for node in nodes:
        name = extends_name(node)
        if name is None:
            continue
        parent = parent_of(node, layered.get)
        if parent is not None:
            parents[node.path] = parent
        elif name == node.name and node.layer == "local":
            message = f"`extends: {name}` means the shared loadout this file replaces, but there is no shared loadout"
            own[node.path].append(error(message, node.path))
            structural.add(node.path)
        elif name != node.name:
            own[node.path].append(error(f"`extends` names {name!r}, which is not a loadout", node.path))
            structural.add(node.path)

    by_path = {node.path: node for node in nodes}
    for node in nodes:
        cycle = _cycle_from(node, parents)
        if cycle is not None:
            own[node.path].append(error(f"`extends` cycle: {' -> '.join(cycle)}", node.path))
            structural.add(node.path)
        elif extends_name(node) == node.name and node.layer == "shared":
            own[node.path].append(error(f"`extends` cycle: {node.name} -> {node.name}", node.path))
            structural.add(node.path)

    broken: dict[Path, bool] = {}

    def is_broken(node: Loadout) -> bool:
        if node.path in broken:
            return broken[node.path]
        broken[node.path] = True  # a back edge can only come from a cycle, which is an error
        result = (
            node.has_errors
            or node.path in structural
            or (node.path in parents and is_broken(by_path[parents[node.path].path]))
        )
        broken[node.path] = result
        return result

    for node in nodes:
        parent = parents.get(node.path)
        if parent is None:
            continue
        if node.path not in structural and is_broken(parent):
            message = f"its parent {parent.name!r} has errors, so this loadout cannot be resolved"
            own[node.path].append(error(message, node.path))
        if node.layer == "shared" and parent.layer == "local" and parent.shadowed is None:
            message = f"extends {parent.name!r}, which exists only in the local layer, so others cannot resolve it"
            own[node.path].append(warning(message, node.path))

    for node in nodes:
        if node.agent is not None and node.path in parents:
            own[node.path].extend(_inherited_unsupported(node, parents))

    return {path: tuple(found) for path, found in own.items()}


def _inherited_unsupported(node: Loadout, parents: Mapping[Path, Loadout]) -> list[Finding]:
    """Warnings for fields `node`'s agent cannot honour that come only from an ancestor.

    A field `node` sets itself is already warned about on its own file; a field the nearest
    setter replaces (`replace`) does not reach further up.
    """
    agent = node.agent
    assert agent is not None
    found: list[Finding] = []
    pending = [name for name in UNSUPPORTED_FIELDS.get(agent, ()) if not is_set(node.fields.get(name))]
    current = node
    seen = {node.path}
    while pending:
        parent = parents.get(current.path)
        if parent is None or parent.path in seen:
            break
        seen.add(parent.path)
        replaced = current.fields.get("replace")
        pending = [name for name in pending if not (isinstance(replaced, list) and name in replaced)]
        for name in tuple(pending):
            if is_set(parent.fields.get(name)):
                found.append(warning(unsupported_message(agent, name, parent.name), node.path))
                pending.remove(name)
        current = parent
    return found


def _cycle_from(node: Loadout, parents: Mapping[Path, Loadout]) -> list[str] | None:
    """The names around the cycle `node` is part of, or `None` when it is not in one."""
    names = [node.name]
    current = parents.get(node.path)
    while current is not None:
        names.append(current.name)
        if current.path == node.path:
            return names
        if len(names) > len(parents) + 1:
            return None
        current = parents.get(current.path)
    return None
