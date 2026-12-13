# AGENTS.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this package is

`loadouts-io` is Band 1 of the graph-works layering: it reads a folder of loadout files (agent launch profiles) into a `LoadoutListing`, resolves one loadout through its `extends` chain, renders the result to launch material and keeps a resolved loadout as a plain-data snapshot. It imports the standard library and `ruamel.yaml` only (frontmatter read in safe mode; a loadout file is not an OKF concept, so `okf-io` is not used), never a workspace sibling (`tests/test_boundaries.py`, plus the root band-1 independence contract), and never resolves a workspace: the loadouts directory is an argument.

The design is `okf/work/epic-loadouts/children/feature-loadout-core/references/01-design.md` in the knowledge base.

## Module layout

- `findings.py` -- `Finding(severity, message, file)`; `Severity` is `"error" | "warning"`, as data (the `okf-io` pattern).
- `loadout.py` -- `Loadout` (frozen: `name`, `layer`, `path`, `agent`, display fields, `fields`, `findings`, `plugins`, `shadowed`, `local_only`), `LoadoutListing` (`loadouts`, folder-level `findings`, `get(name)`), `KNOWN_FIELDS` and `KNOWN_AGENTS`.
- `fields.py` -- the per-field rules as findings (`check_fields`): string fields, list fields (`LIST_FIELDS`, defined here once), `env`, `settings`, `extends`, `replace`; `PluginEntry` and `classify_plugin` (a `name@marketplace` ref or a path resolved against the declaring file's folder); `UNSUPPORTED_FIELDS` per agent, read by both the load-time finding and the renderer.
- `extends.py` -- `extends_findings` (missing parent, cycle, shadow extends with nothing to shadow, broken parent, shared loadout extending a local-only one, inherited fields an agent cannot honour) and `parent_of`.
- `load.py` -- `load_loadouts(directory)`: the folder walk, name rule, layer fold and per-file frontmatter read; `validate_loadouts(listing)`: every finding of a listing, skipped files first.
- `resolve.py` -- `resolve_loadout(directory, name, overrides=None) -> Resolution` (`resolved` or the failing `findings`; never raises for content). `ResolvedLoadout` holds `values`, `sources` (field to `Source`), `entry_sources` (list fields and `env`: entry to `Source`), `plugins` (the final resolved `PluginEntry` list), `findings`, `content_hash`. `Source(kind, file, layer, parent)` with kind `file`, `parent` or `override`. `Overrides` is exactly `model`, `effort`, `initial_prompt`.
- `render.py` -- `render_launch(resolved) -> LaunchMaterial` (`args`, `plugin_dirs`, `settings`, `env`, `warnings`, never joined here). Pure: it reads only the resolved loadout. One renderer per agent; the only place a loadout field maps to a provider flag or settings key. `render_resume(resolved, conversation, prompt)` expresses a resumed session: the same material minus the initial prompt, with Claude `--resume [conversation]` (flags first, `prompt_args` the optional next message) or Codex's `resume` subcommand (conversation and prompt positional); a prompt without a conversation is ignored.
- `snapshot.py` -- `snapshot_data(resolved)` (JSON-native plain form, keys are every `ResolvedLoadout` field plus `version`), `restore_snapshot(data)` (never raises; `None` means not usable) and `is_content_hash`. A new `ResolvedLoadout` field must be added to both, or `tests/test_snapshot.py` fails.

- `launch_arguments.py` -- the pure half of applying launch material to a Claude command line: `merge_settings(base, overlay)` (objects merge key by key, overlay wins, lists under `hooks` kept from both), `take_settings_argument(argv)` (removes every `--settings` in either form before a `--`, returns the last value; `SettingsArgumentError` has a fixed message), `insert_arguments(argv, extra)` (before the first `--`), `loadout_arguments(plugin_dirs, settings_path)` (one `--plugin-dir` each, then `--settings` unless the path is `None`) and `join_launch(material, settings_path)` (those flags inserted at `len(args) - len(prompt_args)`, so before the prompt and any guarding `--`) and `parse_settings_object(text)` (`None`, never an exception, so no parser text that could quote a value).

## Gotchas

- **Content hash** = SHA-256 of `canonical_form(values)`: ASCII JSON, sorted keys, `,`/`:` separators, `{"env": [sorted env names], "values": {every resolved value but env}}`. No paths, sources, layer or name enter it, so it is host-independent; `env` values are left out on purpose (the hash reaches the journal).
- **Nothing raises for a content reason.** A loadout with errors is still listed, carrying its findings; `agent` is `None` when it is missing or unknown. A missing or non-directory folder is an empty listing.
- **Values are JSON-native.** `settings` must hold only string keys and strings, numbers, booleans, null, lists and mappings, and an `env` value must be a string, number or boolean (never null): anything else is an error finding at load time, so resolving, hashing, the snapshot round trip and the wire projection never meet a YAML date or a non-string key.
- `extends` and `replace` are not values of a resolved loadout: resolution acts on them (parent values first, a `replace`d field dropped before the file's own is laid over) and records the parent in each `Source`.
- `Loadout.fields` holds every known frontmatter field exactly as read; the field rules in `fields.py` judge them.
- A local file replaces the shared loadout of the same name as a whole file; the replaced one is kept on `Loadout.shadowed` (the target of shadow `extends`). Nothing is merged at load time.
- A skipped file (an invalid name) is a warning on `LoadoutListing.findings`, not on any loadout.
- The display fields are `None` unless the value is a string; a non-string display value is an error finding.
- An initial prompt that starts with `-` is rendered after a `--` argument for both agents, an empty initial prompt (from a file or an override) renders no positional argument and no `--`, `LaunchMaterial.prompt_args` holds that trailing positional tail (`("go",)`, `("--", "-x")` or `()`) so a joiner can put flags before it, and the Codex effort is written as an escaped TOML basic string.

## Commands

This package runs under `uv run --package loadouts-io`, not a bare `uv run` (the root `testpaths` covers okf-io/okf-ext only):

```bash
uv run --package loadouts-io mypy --strict --platform linux packages/loadouts-io/src
uv run --package loadouts-io mypy --strict --platform win32 packages/loadouts-io/src
uv run --package loadouts-io pytest packages/loadouts-io/tests
uv run --package loadouts-io pytest packages/loadouts-io/tests --cov=loadouts_io --cov-branch --cov-report=term-missing --cov-fail-under=95
```

Or `just check-pkg loadouts-io`.
