# AGENTS.md — gw-wire

The interface band's shared projection layer. Band: interface (above
`gw-kernel`, beside `gw-cli` and
`gw-serve`). Depends on `gw-kernel`, `config-io`,
`doc-wiki-okf` and `okf-ext` for their result types only.

## Modules

| Module | Holds |
|---|---|
| `work` | `gw work` projections (`next_payload`, `advance_payload`, `item_payload`, …) plus `next_blockers` and the private fragments they share. Loadout keys: `loadout` on `next_payload` (`NextResult.loadout`, present only when a loadout is in force: name, content hash, dropped parts, warnings), on each `orchestrate_payload` dispatch (null when none), on `dispatch_payload`'s result (`applied` or `unconfirmed`, detail, warnings) and, inside a dispatch profile, as the loadout name with provenance reason `loadout`; never an `env` value. |
| `wiki` | bootstrap, scan, ingest, query, lint, drift, stats, proposal, tag and `page_payload` projections. |
| `config` | `resolved_payload`, `resolved_list_payload`, `hooks_payload`, `projection_payload`. |
| `errors` | `REASONS` and `error_envelope()` — the refusal envelope both interfaces emit. |
| `outcome` | `Verdict`, `Outcome`, `classify()` — the one outcome classifier both interfaces map. |
| `util` | `log_payload`, `log_read_payload`, `platform_payload`, `surface_page_payload`, `tokens_payload`, `line_endings_payload`. |
| `repo` | `repo_add_payload`, `repo_restore_payload`, `repo_advance_payload`. |
| `loadout` | `loadout_list_payload`, `loadout_show_payload`, `resolved_loadout_payload`, `source_payload`, `finding_payload`, `launch_material_payload`, `loadout_resolve_payload`, `loadout_resolve_refusal_payload`, `loadout_launch_preview_payload` (a launch dry run: program, arguments, settings and process `env` with every value masked as `<set>`, warnings, hash, folder) — a loadouts listing, a resolution (resolved loadout or failing findings), a source and a loadout finding; one section per verb. |
| `identity` | `version_payload` — an interface's own name and version (`gw version --json`). |
| `events` | Identity-only change-event and sequenced batch projections for SSE. |
| `jsonable` | `jsonable()`, the `default=str` rule applied before encoding. |

## The contract

Every public `*_payload` returns only `dict` (str keys), `list`, `str`,
`int`, `float`, `bool` and `None`: `json.dumps(p)` needs no `default=` and
round-trips equal except for IEEE NaN's inherent `NaN != NaN` behavior. NaN is
preserved to keep existing encoded bytes compatible; contract tests compare it
with a NaN-aware equality rule. `tests/test_contract.py` enforces the contract
over an enumerated list of every projection.

`jsonable()` gives primitive mapping keys the same string spellings as the
standard encoder. Distinct input keys that collide after conversion cannot be
preserved by a plain `dict`; the helper refuses those mappings rather than
silently losing an entry.

## Adding a projection

1. Write it in the module for its command group, key by key — never
   `dataclasses.asdict` (a core field added would silently widen every
   interface's output).
2. Add `"<module>.<name>"` to `EXPECTED` in `tests/test_contract.py`.
3. Add at least one sample to `tests/samples_<module>.py`, covering each
   `None`/non-`None` branch.

## Gotchas

- **No encoding here.** No `json` import (the boundary test forbids it). The
  CLI's indent and any canonical encoding (C7) belong to the interface.
- **`config` mirrors `asdict` by hand.** Its key order is `asdict`'s field
  order; `tests/test_config.py` pins the field lists of `Resolved`,
  `ConfigEntry` and `HooksResult`, so a field added upstream fails there first.
- **No re-export in the CLI.** Callers import from here directly.
- Changing any projection's output changes `gw --json` bytes; the CLI's
  `tests/fixtures/json/*.golden.json` will catch it.
