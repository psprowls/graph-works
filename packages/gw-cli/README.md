# gw-cli

`gw` is a thin Typer CLI over `gw-kernel`: it routes, parses, formats, and traces while
domain decisions stay in the core and wiki packages.

`gw-kernel` is a real, pinned dependency (see `CLAUDE.md` for the package layout and the
D-003 audit note).

## Wiki command surface

Every command accepts `--workspace PATH`. Initialized commands resolve it from the explicit path,
then `GRAPH_WORKS_DIR`, then workspace discovery.

Root commands:

- `gw bootstrap --topic TEXT [--workspace PATH] [--repo-root PATH] [--dry-run] [--json]` initializes a
  workspace. `--repo-root` pins the repository the workspace catalogs; pass it when the workspace lives
  outside that repository, where the `.git` walk-up cannot find it.
- `gw scan [--no-narrate | --emit-worklist | --apply] [--repo NAME [--dry-run]]` runs, emits, or applies a scan handoff. `--repo` structurally scans one declared repository (it needs `--no-narrate`) and leaves every other repository's pages untouched; `--dry-run` plans without writing.
- `gw ingest --source PATH [--json]` ingests one source.
- `gw query --query TEXT [--limit N] [--page ID]` answers a query with citations. `--page` pins one page first, then its matching links (brief backend only).

For stage completion, `gw work advance PATH --from PHASE` checks the item's current phase under
the advance lock before applying a transition. Use `--from none` for an item with no phase yet;
omitting `--from` leaves the current phase unchecked for compatibility with existing callers.
The accepted values are `none`, `design`, `plan`, `execute`, `finish`, and `done`. A stale value
returns `phase-mismatch` without changing the item, artifacts, or active-work pointer. The
`--from` guard only checks the phase and does not make repeated calls without `--from` idempotent.
Separately, completing design or plan requires its canonical artifact to exist as a regular file;
otherwise the command returns `artifact-missing` without advancing the item.

Wiki commands:

- `gw wiki lint [--json]`
- `gw wiki drift [--backend TEXT] [--only TEXT] [--dry-run] [--json]`
- `gw wiki stats [--top N] [--json]`
- `gw wiki index`
- `gw wiki archive [TARGET] [--dry-run]`
- `gw wiki tags inventory [--json]`
- `gw wiki tags draft OUT --as-of YYYY-MM-DD [--floor N] [--ceiling F]`
- `gw wiki tags apply DISPOSITION [--only merge|strip] [--dry-run]`
- `gw wiki tags gate [--json]`
- `gw wiki proposals [--json]`
- `gw wiki proposal file --type TEXT --title TEXT --id TEXT --resource PATH [--description TEXT] [--rationale TEXT] [--evidence TEXT]`
- `gw wiki proposal approve TARGET [--note TEXT] [--dry-run] [--json]`
- `gw wiki proposal reject TARGET [--note TEXT] [--dry-run] [--json]`
- `gw wiki proposal supersede TARGET --by-page PATH [--note TEXT] [--dry-run] [--json]`
- `gw wiki section write PAGE_ID --heading TEXT [--body-file PATH] [--apply] [--json]`
- `gw wiki claims refresh [--force] [--json]`
- `gw wiki claims show URI [--include-superseded] [--json]`
- `gw wiki claims closure WORK_PATH [--include-superseded] [--json]`

Most mutating commands apply by default; `--dry-run` is the preview option. `gw bootstrap --dry-run`
and `gw wiki archive --dry-run` show the plan without applying. `gw wiki drift` inverts this: it
previews by default (use `--no-dry-run` to apply).

`gw wiki section write` is the other exception: it plans unless `--apply` is given, and reads the new body from `--body-file` or stdin.

`gw wiki tags gate` is the narrow, CI-shaped question — it exits non-zero on any tag the
vocabulary does not declare, without running a full lint.

### Scan worklist handoff

Use the emitted JSON to hand per-entity prose tasks to another process. Artifacts always live below
the workspace's `.gw/cache/scan/` directory.

```console
$ gw scan --emit-worklist --workspace .works
{
  "worklist_path": ".works/.gw/cache/scan/worklist.json",
  "briefs_dir": ".works/.gw/cache/scan/briefs",
  "results_dir": ".works/.gw/cache/scan/results",
  "short_head": "abc1234",
  "entities_written": [],
  "entities_created": [],
  "entities_updated": [],
  "entities_deleted": [],
  "entity_errors": []
}

$ # Write one result JSON per task into .works/.gw/cache/scan/results/.
$ gw scan --apply --results-dir .works/.gw/cache/scan/results --short-head abc1234 --workspace .works
{
  "narrated": 1,
  "sections_filled": 2,
  "stamped": 1,
  "entity_errors": []
}
```

### Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Completed, including an idempotent no-op or successful fallback. |
| 1 | Refusal, incomplete write, entity error, lint failure, or operational failure. |
| 2 | Stale scan handoff: `--short-head` differs from the emitted worklist. |
| 3 | An initialized command could not find a workspace manifest. |
| 4 | The emitted scan worklist has an unsupported schema version. |
| 5 | A required repository could not be resolved. |

## Utility commands

- `gw util platform [--probe] [--workspace PATH] [--json]` reports the
  platform, durability tier, dispatch backend, file lock and process control
  — each derived from the machinery that owns it, with `unavailable` as a
  derived property rather than a maintained list. `--probe` also runs
  liveness checks and requires a workspace (via `--workspace` or discovery);
  without it the command is a pure declaration and needs no workspace.

  ```console
  $ gw util platform
  platform: darwin
  python: 3.12.13

  durability-tier: posix-strong (available)
    guarantee: an exclusive lock is held across the whole read-mutate-write cycle
    ...
  unavailable: none
  ```

- `gw util describe-surface [--json]` describes every command in the `gw`
  tree — the machine-readable surface freeze used to catch an undocumented or
  accidentally-renamed command.

- `gw util surface-page [--apply] [--workspace PATH] [--json]` reconciles the
  generated sections of `docs/reference/gw-cli-surface.md` (global options,
  top-level commands, command reference) against the live command tree.
  Without `--apply` it only reports and exits 1 when the page is stale; with
  it, it rewrites the page, leaving the hand-written prose untouched. It does
  not commit.

- `gw util line-endings [--fix] [--workspace PATH] [--json]` detects (and,
  with `--fix`, repairs) CRLF reaccumulation in the bundle. `.gitattributes`
  declares every tracked bundle member LF-in-worktree, but git enforces that
  only at checkout — nothing enforces it on write, and `git status` cannot
  see a violation because it compares normalised content. The default
  invocation reports every non-binary member whose on-disk bytes contain
  CRLF, with a count per file, and exits non-zero if any are found; `--fix`
  rewrites each to LF in place and exits zero.

- `gw util read-index [--verify | --rebuild] [--workspace PATH] [--json]`
  inspects the persisted read index without creating or reconciling it.
  `--verify` reconciles then re-hashes stored files and exits 2 on drift;
  `--rebuild` discards and rebuilds the disposable cache. Bare inspection
  exits zero and reports missing or unreadable databases in the output.
  The backend field describes configuration preference.

## Testing

    uv run --package gw-cli pytest packages/gw-cli/tests -v
    uv run --package gw-cli mypy --strict --platform linux packages/gw-cli/src
    uv run --package gw-cli mypy --strict --platform win32 packages/gw-cli/src

## Configuration

`gw config` is the sole programmatic writer for `workspace.yaml` catalog keys:

    gw config get <key> [--workspace PATH] [--json]
    gw config list [--workspace PATH] [--json]
    gw config set <key> <value> [--workspace PATH] [--json]
    gw config unset <key> [--workspace PATH] [--json]
    gw config sync [--workspace PATH] [--json]
    gw config hooks enable transcript [--repo PATH] [--json]
    gw config hooks disable transcript [--repo PATH] [--json]

`set` and `unset` refresh `.gw/cache/config.json` automatically. `sync` is the manual refresh after a
hand edit. Hook commands update only `.claude/settings.local.json`; their merge/remove behavior lives
in `gw_kernel.hooks`.

The interactive legacy `config init` wizard is intentionally absent. Guided onboarding belongs to
the graph-works plugin and composes the individual commands above.

## Dispatch configuration

`gw work next <path> --json` exposes the resolved `dispatch.profile` and
per-field provenance; orchestration dispatches expose the equivalent fields.
Human output explains agent/model/effort and resets. `gw config sync` refreshes
all shared/local dispatch inputs. Retired-key `gw config unset [--local]` is
removal-only and defers sync until cleanup is complete. See the
[dispatch guide](../gw-kernel/docs/dispatch-rules.md) for YAML examples
and the explicit cutover procedure; no command translates old routing choices.

`gw work next` (and `gw next`) also always requests guidance assembly for a
usable dispatch (it runs only while `workflow.guidance.enabled` is true): the JSON always
carries five keys, `guidance` (admitted entries in packet order, ledger
decisions first, as `{path, id, kind, why, tokens, score}`; `score` is the
judge's 0 to 1 relevance on an entry it admitted, whose `why` is `judged`, and
null otherwise), `guidance_warnings`, `guidance_file`,
`guidance_judged` (null when selection did not run, false when it ran with no
judge, true when a judge's result was used) and `guidance_reused` (null when
selection did not run, true when the selection came from the stage's kept
record, false when it was computed this run). Text mode prints one
`guidance: N ledger decisions, M selected (not judged|judged[, reused]), T tokens → <file>`
line, leaving out a kind with no entries and the token figure when tokens
could not be counted (or `guidance: none`). `--file` defaults to `auto`
(`references/guidance-<phase>.md` under the item's owned directory); pass a
path to write elsewhere, or `--file ""` to skip the write. The file is written
only when its content changed; when the packet is empty, a stale file at the
`auto` path is removed (an explicit path never is). Guidance warnings never change the exit code.

Two workflow-file settings drive guidance, both bools and both `false` by
default: `workflow.guidance.enabled` turns it on, and `workflow.guidance.judge`
makes plan and execute ask the hosted judge (TypeSafe's Jev through Vercel AI
Gateway, billed to `AI_GATEWAY_API_KEY`, which `gw work next` reads from its
own environment) to score every candidate, admitting up to eight scoring at
least 0.65. When the judge cannot run, the offline top three are sent with one
warning (`judge skipped: …` for a missing key, `judge failed (<reason>)` for a
timeout or error). The old `workflow.guidance: on|off` scalar is refused with
an error naming the new keys; `gw config unset workflow.guidance [--local]`
removes it. `gw config set workflow.guidance.judge true` prints the consent
wording (gw-kernel's `JUDGE_CONSENT`) to stderr, plus a note when guidance is
still off; under `--json`, `gw config set` carries those as a `notices` array,
empty for every other key.

At plan and execute a stage's selection is computed once and kept under
`<cache_dir>/guidance/records/<item path>/<phase>.json`; every later run in
that stage, dry runs and `--file ""` runs included, reuses it while the stage
query (title, description, tags, type, `affects`, design, plan), the selection
mode and the selector version are unchanged. The ledger decisions are rebuilt
every run. `--refresh-guidance` selects again and overwrites the record; it
does nothing at design or finish, or while guidance is off. Every selection
computed, never a reuse, appends one line to `<cache_dir>/guidance/log.jsonl`.

## Loadouts: launch and resume

`gw loadout launch <name>` starts the loadout's agent (Claude or Codex) in this terminal and folder. Every launch saves a snapshot of the loadout as it resolved (values, plugins, settings, model, effort), keyed by its content hash, and prints to standard error, after any warnings and before the agent starts, the command that reopens the session: `gw loadout resume <start of the hash>` (at least 8 characters, and only as many more as it takes to match one snapshot at that moment). `--model`, `--effort` and `--prompt` override the loadout for this launch (`--prompt ""` starts with no prompt). `--dry-run [--json]` shows the program, arguments, settings (every `env` value as `<set>`) and warnings the launch would use, writes and starts nothing, and needs neither a terminal nor the agent on `PATH`. `--worktree <folder> [--focus] [--json]` instead opens the session in a new Orca terminal in that existing folder (`.` for here; no worktree is created), in the background unless `--focus` switches to it, and prints the terminal's handle (`--json` prints it as JSON); `--focus` needs `--worktree`, and `--json` needs `--dry-run` or `--worktree`.

`gw loadout resume <loadout or hash> [<conversation>] [--prompt TEXT] [--dry-run] [--json]` reopens a past conversation with the plugins, settings, model and effort it was launched with, even after the loadout file has changed. A loadout name uses its most recently saved snapshot, whoever launched it, and prints its hash and when it was saved; a hash, or the start of one (8 or more characters) that matches only one snapshot, picks that snapshot, and a start that matches several is refused with the matches listed. A name wins over a hash. With no snapshot, a name resolves the current loadout file, saves a snapshot and warns; a hash is refused and nothing starts. With a conversation the agent goes straight to it; without one the agent's own picker opens (Claude `--resume`, Codex `resume`). gw keeps no list of conversations. A conversation that starts with `-` is refused (usage error, exit 2) before anything is written or started, because the agent would read it as an option. The loadout's own initial prompt is never sent; `--prompt` is sent as the next message and needs a conversation. `--model` and `--effort` are not accepted. `--dry-run` shows the command and writes nothing. With `--worktree <folder> [--focus] [--json]` it reopens the conversation in a new Orca terminal in that existing folder, on exactly the snapshot chosen; a `--prompt` is handed to the terminal in a private, owner-only file in the workspace cache that the new session reads once and deletes before the agent starts (it never appears in a command given to Orca, and is deleted if the terminal cannot be opened); `--dry-run` writes no such file.

Known limits:

- A name means the latest launch of that loadout, not the launch that started a particular conversation; use the hash to pin one.
- Orca resuming a terminal tab by itself restarts the agent without the loadout's plugins, settings, model and effort; `gw loadout resume` is the way back to them.
- Claude's picker lists the conversations of the current folder, so run `gw loadout resume` from the folder the session was started in.
- Two launches that differ only in an `env` value share a hash, and the later one's values are kept.
- Nothing prunes old snapshots or settings files from the cache.

## Platform

The CLI supports POSIX and Windows. `gw agent-config show` injects the current
POSIX user ID to resolve Claude's ownership-sensitive local settings location;
Windows uses Claude's starting-directory location and does not call `os.getuid`.
Run `gw util platform` for the live per-capability platform report.

`gw-claude` (a second console command, not a `gw` verb) is the one platform difference in launching: on POSIX it replaces its own process with `claude` (`os.execv`); on Windows a process cannot replace itself, so it runs `claude` as a child and passes on its exit code. It imports only the standard library until it has found a workspace, and any failure starts `claude` with the original arguments. `gw_cli/__init__.py` must stay free of imports, because a console script imports its module's parent packages before its own code runs.

`gw loadout launch` and `gw loadout resume` share that process handling: on POSIX it replaces `gw` with `claude` (or `codex`, with the loadout's `env` laid over the environment); on Windows it runs the agent as a child and passes on its exit code. It needs a terminal on standard input and output, and refuses (naming `--worktree` and `--dry-run`) before writing anything when it has none. Unlike `gw-claude`, any failure is an error and nothing starts. With `--worktree <folder>` it needs no terminal: it opens the session in a new Orca terminal in that existing folder instead, and the command typed into that terminal (shell-quoted with POSIX rules, so Windows shells are a known limit) needs `gw` on the terminal's `PATH`.
