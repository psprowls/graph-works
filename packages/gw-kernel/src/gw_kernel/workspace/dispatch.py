"""Pure validation and cascading resolution for workspace dispatch rules."""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from loadouts_io import ResolvedLoadout
from subagents_io.dispatch import DISPATCH_MODES
from work_tracker_okf.pipeline import ATTRIBUTES as _ATTRIBUTE_VALUES
from work_tracker_okf.pipeline import matches, variant_refusal
from work_tracker_okf.workflow import Dispatch, RouteState

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.pipeline import PACKAGED_PIPELINE, check_skill_name

AttributeValue = str | bool | None
ProfileValue = str | None

ATTRIBUTES: frozenset[str] = frozenset(_ATTRIBUTE_VALUES)
_PROFILE_FIELDS = frozenset({"skill", "mode", "prompt_tail", "agent", "model", "reasoning_effort", "loadout"})
_OPTIONAL_FIELDS = frozenset({"prompt_tail", "model", "reasoning_effort", "loadout"})
_AGENTS = frozenset({"claude", "codex"})


@dataclass(frozen=True, slots=True)
class RuleOrigin:
    source: str
    index: int
    name: str | None


@dataclass(frozen=True, slots=True)
class FieldOrigin:
    """Where one profile value came from. Reason `loadout` means the named loadout supplied it."""

    rule: RuleOrigin
    reason: str
    loadout: str | None = None


@dataclass(frozen=True, slots=True)
class DispatchRule:
    match: Mapping[str, str | bool | tuple[str | bool, ...]]
    fields: Mapping[str, ProfileValue]
    origin: RuleOrigin
    #: The loadout `fields["loadout"]` names, once config load has bound it (`bind_loadouts`).
    #: Not in `repr`: its values hold `env` values.
    loadout: ResolvedLoadout | None = dataclasses.field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DispatchProfile:
    skill: str
    mode: str
    prompt_tail: str | None
    agent: str
    model: str | None
    reasoning_effort: str | None
    #: The loadout whose values are the profile's base, when a rule's loadout is still in force.
    #: Not in `repr`: its values hold `env` values.
    loadout: ResolvedLoadout | None = dataclasses.field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DispatchResolution:
    profile: DispatchProfile
    provenance: Mapping[str, FieldOrigin]


class DispatchProfileError(WorkspaceError):
    """An invalid final profile, with the planner's stable blocker category."""

    def __init__(self, message: str, *, kind: str = "invalid") -> None:
        super().__init__(message)
        self.kind = kind


def dispatch_attributes(state: RouteState, dispatch: Dispatch) -> Mapping[str, AttributeValue]:
    """Project authoritative lifecycle and artifact facts for both consumers."""
    return MappingProxyType(
        {
            "stage": dispatch.stage,
            "type": state.type,
            "effort": state.effort,
            "blast_radius": state.blast_radius,
            "has_spec": state.has_spec_doc,
            "has_plan": state.has_plan_doc,
            # Entry at plan (notably TestGap) starts a first plan, even if a
            # stale-spec observation exists. Reconciliation requires an
            # already-entered plan phase.
            "spec_stale": bool(state.stale_spec) and state.phase == "plan",
        }
    )


def _refuse(source: str, index: int | None, message: str) -> typing.NoReturn:
    location = source if index is None else f"{source}: rule {index}"
    raise WorkspaceError(f"{location}: {message}")


def _constraint(value: object, *, attribute: str, source: str, index: int) -> str | bool | tuple[str | bool, ...]:
    if value is None:
        _refuse(source, index, f"match.{attribute}: null constraints are not allowed")
    values = value if isinstance(value, list) else [value]
    if not values:
        _refuse(source, index, f"match.{attribute}: list must be non-empty")
    if not all(type(item) is type(values[0]) for item in values):
        _refuse(source, index, f"match.{attribute}: list values must be homogeneous")
    allowed = _ATTRIBUTE_VALUES[attribute]
    if allowed is None:
        if not all(type(item) is bool for item in values):
            _refuse(source, index, f"match.{attribute}: expects a boolean or homogeneous boolean list")
    elif not all(isinstance(item, str) and item in allowed for item in values):
        _refuse(source, index, f"match.{attribute}: value must be one of {sorted(allowed)}")
    copied = tuple(typing.cast(str | bool, item) for item in values)
    return copied if isinstance(value, list) else copied[0]


def _profile_value(field: str, value: object, *, source: str, index: int) -> ProfileValue:
    if value is None:
        if field not in _OPTIONAL_FIELDS:
            _refuse(source, index, f"{field}: null is not allowed")
        return None
    if not isinstance(value, str) or not value.strip():
        _refuse(source, index, f"{field}: expects a non-empty string or null")
    if field == "skill":
        check_skill_name(value, key=f"rule {index}.skill", source=Path(source))
    elif field == "mode" and value not in DISPATCH_MODES:
        _refuse(source, index, f"mode: value must be one of {sorted(DISPATCH_MODES)}")
    elif field == "agent" and value not in _AGENTS:
        _refuse(source, index, f"agent: value must be one of {sorted(_AGENTS)}")
    return value


def parse_rules(raw: object, *, source: str, attributes: frozenset[str]) -> tuple[DispatchRule, ...]:
    """Validate and defensively copy one source's ordered dispatch rules."""
    unknown_attributes = attributes - _ATTRIBUTE_VALUES.keys()
    if unknown_attributes:
        note = "; routing variants are retired — remove `variant`" if "variant" in unknown_attributes else ""
        _refuse(source, None, f"unknown declared attributes: {sorted(unknown_attributes)}{note}")
    if not isinstance(raw, list):
        _refuse(source, None, "pipeline.rules must be a list")
    parsed: list[DispatchRule] = []
    for index, candidate in enumerate(raw):
        if not isinstance(candidate, Mapping):
            _refuse(source, index, "rule must be a mapping")
        unknown = set(candidate) - {"name", "match"} - _PROFILE_FIELDS
        if unknown:
            _refuse(source, index, f"unknown rule keys: {sorted(unknown)}")
        if "match" not in candidate or not isinstance(candidate["match"], Mapping):
            _refuse(source, index, "match is required and must be a mapping")
        name = candidate.get("name")
        if "name" in candidate and (not isinstance(name, str) or not name.strip()):
            _refuse(source, index, "name must be a non-empty string when supplied")
        raw_match = typing.cast(Mapping[object, object], candidate["match"])
        match: dict[str, str | bool | tuple[str | bool, ...]] = {}
        for attribute, value in raw_match.items():
            if attribute == "variant":
                _refuse(source, index, variant_refusal(value))
            if not isinstance(attribute, str) or attribute not in attributes:
                _refuse(source, index, f"unknown or undeclared match attribute {attribute!r}")
            match[attribute] = _constraint(value, attribute=attribute, source=source, index=index)
        fields = {
            field: _profile_value(field, candidate[field], source=source, index=index)
            for field in _PROFILE_FIELDS
            if field in candidate
        }
        if not fields:
            _refuse(source, index, "rule must supply at least one profile field")
        parsed.append(
            DispatchRule(
                match=MappingProxyType(match),
                fields=MappingProxyType(fields),
                origin=RuleOrigin(source, index, name),
            )
        )
    return tuple(parsed)


def loadout_names(rules: tuple[DispatchRule, ...]) -> tuple[str, ...]:
    """Every loadout the rules name, matching or not, in first-named order and without repeats."""
    names: dict[str, None] = {}
    for rule in rules:
        name = rule.fields.get("loadout")
        if name is not None:
            names[name] = None
    return tuple(names)


def bind_loadouts(
    rules: tuple[DispatchRule, ...], resolve: Callable[[str, RuleOrigin], ResolvedLoadout]
) -> tuple[DispatchRule, ...]:
    """Attach each named loadout to its rule. `resolve` raises for a missing or broken loadout.

    A rule that names a loadout and a different `agent` is refused here, because only now is the
    loadout's agent known.
    """
    bound: list[DispatchRule] = []
    for rule in rules:
        name = rule.fields.get("loadout")
        if name is None:
            bound.append(rule)
            continue
        resolved = resolve(name, rule.origin)
        agent = rule.fields.get("agent")
        if agent is not None and agent != resolved.agent:
            _refuse(
                rule.origin.source,
                rule.origin.index,
                f"loadout {name!r} runs {resolved.agent}, but the rule sets agent {agent}; "
                "set one or the other, or the loadout's own agent",
            )
        bound.append(replace(rule, loadout=resolved))
    return tuple(bound)


def rule_matches(
    constraints: Mapping[str, str | bool | tuple[str | bool, ...]],
    attributes: Mapping[str, AttributeValue],
) -> bool:
    """Whether every constraint holds. An attribute that is absent or null never
    matches, and a list constraint matches any one of its values."""
    return matches(constraints, attributes)


def packaged_rules() -> tuple[DispatchRule, ...]:
    """Every packaged rule, in precedence order: every profile field set, origin `packaged`."""
    return tuple(
        DispatchRule(
            match=rule.match,
            fields=MappingProxyType(
                {
                    "skill": rule.skill,
                    "mode": rule.mode,
                    "prompt_tail": rule.prompt_tail,
                    "agent": "claude",
                    "model": None,
                    "reasoning_effort": None,
                }
            ),
            origin=RuleOrigin("packaged", index, rule.name),
        )
        for index, rule in enumerate(PACKAGED_PIPELINE)
    )


def packaged_rules_matching(attributes: Mapping[str, AttributeValue]) -> tuple[DispatchRule, ...]:
    return tuple(rule for rule in packaged_rules() if rule_matches(rule.match, attributes))


def resolve_dispatch(
    attributes: Mapping[str, AttributeValue], *, rules: tuple[DispatchRule, ...]
) -> DispatchResolution:
    """Fold packaged defaults and matching custom rules into one explained profile."""
    packaged = packaged_rules_matching(attributes)
    if not packaged:
        shown = {key: attributes[key] for key in sorted(attributes)}
        raise WorkspaceError(f"no packaged dispatch rule matches attributes {shown}")
    values: dict[str, ProfileValue] = {}
    origins: dict[str, FieldOrigin] = {}
    for rule in packaged:
        for field, value in rule.fields.items():
            values[field] = value
            origins[field] = FieldOrigin(rule.origin, "explicit-null" if value is None else "set")
    matching = [rule for rule in rules if rule_matches(rule.match, attributes)]
    # Only the last loadout counts: every earlier one is skipped, as if never written.
    last = max((i for i, rule in enumerate(matching) if "loadout" in rule.fields), default=None)
    loadout: ResolvedLoadout | None = None
    loadout_origin: FieldOrigin | None = None
    for position, rule in enumerate(matching):
        fields = {field: value for field, value in rule.fields.items() if field != "loadout"}
        if position == last:
            if rule.fields["loadout"] is None:
                loadout, loadout_origin = None, None
            else:
                if rule.loadout is None:
                    where = f"{rule.origin.source}: rule {rule.origin.index}"
                    raise WorkspaceError(f"{where}: loadout {rule.fields['loadout']!r} was not resolved")
                loadout = rule.loadout
                loadout_origin = FieldOrigin(rule.origin, "set", loadout.name)
                if loadout.agent != values["agent"]:
                    for field in ("model", "reasoning_effort"):
                        values[field] = None
                        origins[field] = FieldOrigin(rule.origin, "agent-change")
                supplied: dict[str, str] = {"agent": loadout.agent}
                supplied.update(
                    {
                        field: typing.cast(str, loadout.values[key])
                        for field, key in (("model", "model"), ("reasoning_effort", "effort"))
                        if key in loadout.values
                    }
                )
                for field, value in supplied.items():
                    values[field] = value
                    origins[field] = FieldOrigin(rule.origin, "loadout", loadout.name)
        if "agent" in fields and fields["agent"] != values["agent"]:
            loadout, loadout_origin = None, None
            for field in ("model", "reasoning_effort"):
                values[field] = None
                origins[field] = FieldOrigin(rule.origin, "agent-change")
        for field, value in fields.items():
            values[field] = value
            origins[field] = FieldOrigin(rule.origin, "explicit-null" if value is None else "set")
    if loadout_origin is not None:
        origins["loadout"] = loadout_origin
    if values["reasoning_effort"] is not None and values["model"] is None:
        raise DispatchProfileError("Set a model or clear reasoning_effort.")
    if values["mode"] == "relay" and values["prompt_tail"] is None:
        origin = origins["prompt_tail"].rule
        raise DispatchProfileError(
            f"{origin.source}: rule {origin.index}: relay dispatch requires a prompt_tail",
            kind="relay-untailed",
        )
    profile = DispatchProfile(
        skill=typing.cast(str, values["skill"]),
        mode=typing.cast(str, values["mode"]),
        prompt_tail=values["prompt_tail"],
        agent=typing.cast(str, values["agent"]),
        model=values["model"],
        reasoning_effort=values["reasoning_effort"],
        loadout=loadout,
    )
    return DispatchResolution(profile, MappingProxyType(origins))


__all__ = [
    "ATTRIBUTES",
    "AttributeValue",
    "DispatchProfile",
    "DispatchProfileError",
    "DispatchResolution",
    "DispatchRule",
    "FieldOrigin",
    "ProfileValue",
    "RuleOrigin",
    "bind_loadouts",
    "dispatch_attributes",
    "loadout_names",
    "packaged_rules",
    "packaged_rules_matching",
    "parse_rules",
    "resolve_dispatch",
    "rule_matches",
]
