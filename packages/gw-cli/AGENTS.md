# AGENTS.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`gw` — a thin Typer CLI over `gw-kernel` (ADR 2026-08-13-command-modules: all logic stays in core, this package
routes, parses, formats, and traces). Python >=3.12. Tests are pytest.

## Commands

From the repo root (this package resolves its own dependency closure, so it runs under `--package`,
not a bare `uv run`):

```bash
uv run --package gw-cli pytest packages/gw-cli/tests
uv run --package gw-cli mypy --strict --platform linux packages/gw-cli/src
uv run --package gw-cli mypy --strict --platform win32 packages/gw-cli/src
uv run --package gw-cli pytest packages/gw-cli/tests --cov=gw_cli \
    --cov-branch --cov-report=term-missing --cov-fail-under=95
```

These are exactly `just test` / `just types` / `just cov`'s per-package lines for this package (see
root `justfile`); `just check` runs the whole workspace, not just this one. `just types` runs the
`mypy` line twice, once per `--platform` arm.

Subset examples:

```bash
uv run --package gw-cli pytest packages/gw-cli/tests/test_graph_cli.py
uv run --package gw-cli pytest -k "surface or describe_surface"
```

`test_surface_freeze.py` and `test_describe_surface.py` check the CLI tree against
`tests/fixtures/surface.golden.json` — regenerate that fixture deliberately, alongside the command
change that moved it, never as an incidental side effect.

The reference page `docs/reference/gw-cli-surface.md` is generated from the same tree. After a
command change merges, run `gw util surface-page --apply` and commit the page by pathspec;
`gw util surface-page` without `--apply` is the staleness check (exit 1 when stale).

## Architecture

### Command surface

`cli.py` builds the root Typer app (`gw`), wires the `-v/-vv` verbose callback, `version`, `help
[--json]`. The root is a `LazyRootGroup` (`lazy_group.py`): every other root entry is a `RootEntry` in
`ROOT_REGISTRY` (name, kind, first-paragraph help, module, attribute) whose module is imported only when that
command runs. Adding a root command or group means adding a `RootEntry` and nothing in `cli.py`. `gw --help`
renders from registry stubs, so `tests/test_lazy_root_group.py` is what keeps the help text honest; `.commands`
loads everything (the walkers need that). The entries are:

- `graph_cli` — `gw graph build|describe|find|export`, code-graph queries.
- `wiki_cli` — `gw wiki lint|drift|stats|index|archive|proposals|proposal|claims ...`; archive and
  proposal mutation commands route through core's vertical calls, while index and proposal listing
  retain their lower-layer calls. Root-level aliases `gw bootstrap|scan|ingest|query` are `ROOT_REGISTRY`
  entries.
- `work_cli` — `gw work ...` (the work-item pipeline verbs, `decision` sub-app, `gate` sub-app (`run|wait|check`), `reconcile-context`, `place [PATH] [--ensure|--start|--remove|--prune]`), plus root-level aliases `gw next` and `gw archive` listed in `ROOT_REGISTRY`. `gw next` is a genuine alias — it reuses `gw work next`'s own callback object rather than a copy (see `util_cli/main.py`'s `work_next_callback()`), so the two can never drift.

  `gw work orchestrate` produces a saved plan; `gw work dispatch KEY --plan FILE|- --run RUN`
  executes one selected entry through core's journal and the `work_cli/orca.py` adapter.
  `gw work reroute KEY --run RUN --reason TEXT` supersedes a settled Task and journals
  optional `--agent`, `--model`, and `--effort` overrides for the next dispatch.

  `gw work wait --run RUN [--ack DELIVERY_ID] [--timeout-s N]` is the coordinator's one wait:
  core's `orchestrate/wait.py` strips heartbeats, self-acks deliveries holding nothing real,
  absorbs duplicate completions and rebinds once on `consumer_fenced`; a real delivery is
  returned unacked, and the next wait's `--ack` acks it.

  `gw work next` has one blocker source the routing table cannot see: a malformed
  configured stage skill. `entry_for()` is called under a `WorkspaceError` guard
  and its message is appended to `blockers[]` with `action` nulled, rather than
  failing the command — the command owns a blockers channel and the workflow skill
  already stops on one. `gw work advance` and `gw work orchestrate` own no such
  channel and keep the `WorkspaceError` → `SCHEMA_MISMATCH` mapping.

  `gw work next --file auto|<path>|""` only parses into core's `GuidanceRequest`
  (`""` → no write); assembly and the write are `run_next`'s, gated by the
  `workflow.guidance.enabled` setting (default false); `run_next` gets
  `os.environ` so the hosted judge (`workflow.guidance.judge`) can read
  `AI_GATEWAY_API_KEY`, the only variable it reads. `--refresh-guidance` only sets
  `GuidanceRequest.refresh`: the stage's kept selection (gw-pipeline's
  `guidance/record`) is computed again and overwritten instead of reused.
  With `--json` the five guidance keys (`guidance`, entries `{path, id, kind,
  why, tokens, score}`; `guidance_warnings`; `guidance_file`;
  `guidance_judged`; `guidance_reused`) are payload data and nothing extra
  reaches stderr; text mode prints one summary line, `guidance: N ledger
  decisions, M selected (not judged|judged[, reused]), T tokens → <file>`
  (`rendering._guidance_summary`), and routes each guidance warning through
  `rendering.warn`.
- `repo_cli` — `gw repo add|restore|advance`, reference repositories in the `repositories/` lane (routes to `gw_wiki.repositories`); it injects a structural rescan into `run_repo_advance`.
- `config_cli` — `gw config get|list|set|unset|sync|hooks enable|disable`, the sole programmatic
  writer for catalog keys: `workspace.yaml` for manifest keys, the workflow file `workflow_config`
  names for `workflow.*` keys. `set` asks the kernel's `guidance_setting.set_notices` for notices on the
  key just set (the consent wording, and a no-effect note, when `workflow.guidance.judge` turns on) and
  prints them to stderr, or as the `--json` payload's `notices` array (empty for every other key);
  `unset workflow.guidance` removes the refused old scalar through `remove_old_guidance_setting`.
  `set`/`unset --local` write the gitignored, per-machine overlay
  instead (`workspace.local.yaml`, or the workflow file's `.local` sibling for `workflow.*`). `set`/`unset` refresh `.gw/cache/config.json`
  automatically; `sync` is the manual refresh after a hand edit.
- `agent_config_cli` — `gw agent-config show`, a read-only report over core's agent configuration
  model. It injects home, environment, and platform; JSON is projected by `gw-wire`.
- `loadout_cli` — `gw loadout list`, `gw loadout show` and `gw loadout validate`, a lazy root group over the loadouts folder. Each verb resolves the workspace, calls one `gw_kernel.workspace.loadouts` function and renders (`main.py` one function per verb, `rendering.py` one section per verb); logic, including the rendering warnings `show` prints, is the kernel adapter's and `loadouts-io`'s, and JSON is `gw_wire.loadout`'s (which masks `env` values). `show` also takes `--model`, `--effort` and `--prompt` overrides (`--prompt ""` means start with no prompt; `--initial-prompt` is not an option); `validate` exits non-zero when any finding is an error. `launch` (`launching.py` holds the steps `resume` shares: `require_terminal`, `resolve_for_launch`, `require_program`, `start_agent`, `become`) refuses without a terminal before writing anything, resolves and writes the snapshot, finds the first program for the loadout's agent on `PATH` (`claude` never `gw-claude`), then for `claude` writes the private settings file (`gw_kernel.workspace.launch_settings`, keyed by the snapshot hash, only when settings are non-empty), prints warnings to stderr and becomes the agent with `loadouts_io.join_launch`'s arguments; for `codex` (`start_codex`) it writes no settings file, passes no Claude flag and starts `codex` with the loadout's `env` laid over the caller's environment (`env=` on `start`), the unsupported fields being warnings; unlike `gw-claude`, any failure starts nothing. `launch --dry-run [--json]` (`launching.preview_launch`, which `--worktree` and `resume --dry-run` reuse: its `folder` argument is where a new terminal would open) uses the kernel's no-write `run_loadout_preview_launch`, needs no terminal and no program on `PATH`, names the agent by its bare name, and shows the arguments a real launch passes (the settings path comes from `launch_settings_path`, which writes nothing) with every `env` value, the settings object's included, as `<set>` (`gw_wire.loadout.loadout_launch_preview_payload`); `--json` without `--dry-run` or `--worktree` is a usage error. `launch --worktree <folder> [--focus]` (`orca_tab.py`, which `resume --worktree` reuses: `existing_folder`, `require_orca`, `tab_command`, `snapshot_launch_command`, `tab_title`, `open_tab` with its Orca-error mapping in `failure_message`) needs no terminal: it refuses a folder that does not exist or is not a folder, and an absent `orca`, before writing anything, writes the snapshot, then opens a background tab through `workflow_orca`'s `OrcaCliPort.terminal_create` (imported lazily) running `gw loadout launch <name> --snapshot <full hash> --workspace <root>` and prints the handle (`--json`: `gw_wire.loadout.loadout_tab_payload`); `--focus` without `--worktree` is a usage error. The hidden `--snapshot` option is what that tab runs: it reads the snapshot strictly (`launching.launch_from_snapshot`, never the loadout file), takes no override, `--dry-run`, `--worktree` or `--json`, applies the terminal check, then starts like a launch. Orca not installed, not running (`runtime_unavailable`) and not knowing the folder (`selector_not_found`) each have their own message. The tab's command is shell-quoted by `shlex.join` (`subprocess.list2cmdline` on Windows) and holds no prompt or `env` value. Its tests (`test_loadout_launch_worktree.py`, with the stand-in `orca` of `orca_stand_in.py`, and `test_loadout_orca_tab_in_process.py`) cover it. `resume <name|hash> [<conversation>]` (`resuming.py`: `select_snapshot` finds what the text names through the kernel's `run_loadout_find_snapshot`, `resume_launch` renders it with `loadouts_io.render_resume`; then `launching.start_agent(..., announce_resume=False)` or `launching.preview_resolution`, which a later `resume --worktree` reuses) takes no `--model`/`--effort`, refuses `--prompt` without a conversation, never sends the loadout's initial prompt, and keeps the terminal check, settings file, program and exit code of `launch`; `launch` itself prints `gw loadout resume <unique_prefix>` after the warnings. `resume --worktree <folder> [--focus]` opens a background tab (`orca_tab.open_resume_tab`) running `gw loadout resume <full hash> [<conversation>] --workspace <root> [--prompt-file <file>]`, so the tab reopens exactly the chosen snapshot and a full hash is refused when it is missing; a `--prompt` is never in that command: `gw_kernel.workspace.launch_prompts` saves it in an owner-only file under `<cache>/loadouts/prompts/` (a subfolder snapshot scans never read), the hidden `--prompt-file` (`resuming.take_prompt`) reads it once and deletes it before the agent starts, a missing, unreadable or foreign file starts nothing, and `open_resume_tab` deletes the file when the tab cannot be opened; `--dry-run` writes no prompt file. Tests: `test_loadout_resume_worktree.py` (process) and `test_loadout_resume_worktree_in_process.py`. Its tests (`test_loadout_launch.py`, `test_loadout_resume.py`) run `gw` on a pseudo-terminal (`pty_run.py`) in front of recording stand-ins; build such a process's environment with `pty_run.clean_environment`, which drops `ORCA_*`, `CLAUDE*` and `GRAPH_WORKS*`.
- `util_cli` — diagnostics: `gw util describe-surface [--json]`, `surface-page [--apply]`, `platform`, `line-endings`, `log`, `read-index`, `tokens`, `trace`.

Every workspace-backed sub-app command takes `--workspace PATH` and calls
`workspace_resolution.resolve_workspace()` first (D-002): explicit path -> `GRAPH_WORKS_DIR` env -> cwd git walk-up, all via
`gw_kernel.workspace.discovery.resolve()`. A refusal there goes through `errors.exit_error()` and
exits `exit_codes.NOT_INITIALIZED`: `Error: ...` on stderr, or under `--json` a `workspace` envelope
on stdout — precedence and discovery logic live in core, never here.
`gw agent-config show --project PATH` is the deliberate read-only exception: it bypasses workspace
resolution and reports that one directory directly. Click/Typer parse-time failures (for example,
missing required arguments and unknown flags) stay native parser errors in human mode; under
`--json` `cli.run()` turns them into a `usage` envelope (see below).

### `exit_codes.py` — the one numbering, CLI-wide (ADR 2026-08-13-command-modules rule 1)

Re-exports `code_graph_io.exit_codes` by explicit name (not `from x import *`), so every sub-app
imports from inside this package and `test_exit_codes.py` can pin the identity. Every sub-app maps
its own typed result onto the closest-fitting code here rather than inventing a second numbering:
missing workspace -> `NOT_INITIALIZED`, unresolved slug/entity match -> `AMBIGUOUS`, stale routing
checkout -> `STALE`, uncaught error -> `GENERIC`.

### Error-message convention — one shared writer (D-026)

The CLI-wide human convention is `Error: <message>` on stderr. `errors.echo_error()` owns the
prefix and restyles core's leading lowercase `error: `; `errors.exit_error()` adds the exit
code and optional exception cause. Under `--json`, `exit_error()` writes the refusal envelope
(below) to stdout instead — unless the command already emitted its document — and nothing to
stderr; with no `reason=`, `errors.default_reason()` maps the exit code (`NOT_INITIALIZED` and
`SCHEMA_MISMATCH` → `workspace`, `NOT_IN_GIT_REPO` → `not-a-repo`, `AMBIGUOUS` → `unresolved`,
`2` → `usage`, anything else → `refused`). In human mode `graph_cli._emit()` uses the writer alone
because its result owns the exit code; under `--json` it hands the error to `exit_error()` with that
code. All other error exits delegate to `exit_error()`, including
`work_cli.rendering.fail()`.
`wiki_cli/errors.py` remains a re-export shim. JSON messages retain their original text.

### The `--json` refusal envelope — every failure (D-004/D-007)

Under `--json`, every failure still exits non-zero, but prints this one structured document
(`gw_wire.errors.error_envelope`) on stdout before it does: `exit_error()` refusals, a missing
workspace, Click usage errors, aborts and uncaught exceptions alike. There is no second error shape:

```json
{
  "error": {
    "command": "work archive",
    "reason": "refused",
    "message": "archive refused; nothing was applied",
    "exit_code": 1,
    "payload": { "...the verb payload the CLI already computed, or null..." },
    "warnings": ["...present only when diagnostics were collected before the refusal..."]
  }
}
```

`work_cli/rendering.py`'s `fail()` remains the single choke point every `gw work` exit site routes
through (65 call sites as of D-004), and `errors.fail()` is its CLI-wide twin; both take a required `reason=` from a closed vocabulary
(`refused`, `incomplete-apply`, `conflict`, `incomplete`, `usage`, `workspace`, `unresolved`,
`not-a-repo`, `io`; `internal` is reserved for `cli.run()`) and an optional `payload=` — the verb payload already computed for a
post-payload refusal, `None` for a pre-payload failure (an argument-parse or workspace-resolution
error, where no payload was ever built). `"error" in doc` is the discriminator: no success
projection in `gw_wire` carries a top-level `error` key or is a single-key object, so a
refusal document can never be misread as a result.

The mechanism is CLI-wide, in `json_output.py`: a `ContextVar` (`_JSON_MODE`, read through
`json_mode()`, plus `_COMMAND_NAME`, read through `command_name()`, for the envelope's `command`
field), set by `json_output.json_option()` — the one `--json` declaration every command must use
instead of hand-writing `typer.Option(False, "--json", ...)`, re-exported as
`rendering.json_option` — and reset by `cli.py`'s root callback before each subcommand's own option
parsing runs. `work_cli.rendering.fail()` asserts rather than defaults when the var was never set,
so a `gw work` command that skips `json_option()` fails loudly in its own test suite instead of
silently never emitting an envelope; `errors.fail()`'s `json_mode=`/`command=` arguments are
deprecated and ignored.

### Under `--json`, stderr carries only `-v`/`-vv` logging

stdout carries exactly one document, and stderr carries no free text a caller would have to separate
from it — without `-v`/`-vv`, a caller may merge the streams with `2>&1`. When `json_option()`'s
callback sees `--json` it starts `stderr_capture`, which points `sys.stderr` and fd 2 (inherited by
child processes) at a temp file until the command ends; `-v`/`-vv` handlers are
retargeted at the real fd 2 and keep logging there. Warnings and notes go through
`json_output.diagnostic()` (`work_cli.rendering.warn` and the provenance guard among its callers),
which collects them while no document is out (an `exit_error()` that comes after the document is already out
keeps its exit code, and its message is written nowhere — deliberately: the payload already carries the
substance, and a second document or stray stderr line would break the one-document contract). `emit()` merges the collected lines, then whatever the
capture caught, into the object document's `warnings` (created last when absent; a line already
there is not repeated); a refusal's `exit_error()` puts them in the envelope's `error.warnings`
instead. With nothing collected the payload is byte-identical, so the JSON goldens never move. A
line nothing could merge (no document, an array document, a diagnostic after the document) is
written to stderr when the command ends: warnings are never dropped. That is why a command whose
projection is an array emits through `json_output.emit_items()` instead: `gw config list --json` and
`gw wiki proposals --json` print `{"items": [...], "warnings": [...]}` (D-003), while the `gw_wire`
projection, and gw-serve's use of it, stay the bare array. `gw version --json` prints `{"cli":
"gw-cli", "version": "…"}` (`gw_wire.identity`) — the identity the plugin's SessionStart hook probes
once per session.

`cli.run()` (the body of the `gw` console script's `main()`) runs Typer in non-standalone mode and covers what no command body can: under `--json` (the recorded mode, or failing that the exact token `--json` before any `--` in argv), a Click usage error becomes a `usage` envelope with Click's exit code, an abort a `refused` envelope (`Aborted!`, exit 1), and an uncaught exception an `internal` envelope (exit 1, traceback in `payload.traceback`), or a traceback on stderr when the command already emitted its document. An interrupt (Ctrl-C, which Typer turns into exit 130) with no document out becomes a `refused` envelope (`Interrupted`, exit 130). In human mode it prints exactly what Typer's standalone mode would and re-raises uncaught exceptions. Each call first resets the JSON mode (`json_output.reset_json_mode()`), so an earlier in-process call cannot leak into a root-level usage error that fires before the root callback. It wraps the invocation in `json_output.deferred_cleanup()`, which owns the end of the command: the command context's close callback then does nothing, so lines collected or captured before a crash or interrupt still land in the envelope's `error.warnings` rather than spilling to stderr as the context closes mid-exception, and on exit `json_output.finish()` flushes what nothing merged and stops `stderr_capture` (which a usage error after `--json`'s callback would otherwise leave running). Without `run()` (an in-process `CliRunner` call) the close callback is the safety net and does the same `finish()`. `gw help --json` failures use the same envelope (reason `usage`, exit 2).

### Formatting — delegate for `graph`, bespoke everywhere else (D-003)

`code_graph_io.render` ships a generic `render()` dispatcher, a `describe_block()` sectioned-spine
builder, and one `format_<kind>` per graph entity kind, built for exactly the `GraphTarget`/
`GraphResult` shape `gw_kernel.graph.commands` returns. `gw graph`'s four verbs
(`build`/`describe`/`find`/`export`) delegate directly to that: each command resolves a `GraphTarget`,
calls one core function, and routes the returned `output`/`error` strings to stdout/stderr before
exiting `result.exit_code` — no behavior beyond routing (ADR 2026-08-13-command-modules rule 5).
Under `--json` (`describe`, `find`) the same routing goes through the JSON machinery: `output`, core's
compact single-line JSON, leaves through `json_output.emit_encoded()` (byte-for-byte unless lines were
collected and the document is an object, then re-encoded compactly with them in `warnings`), and
`error` becomes the refusal envelope on stdout through `exit_error()`, exit code unchanged.

Every `--json` result is a projection from `gw_wire` (`work`, `wiki`, `config`, `util`),
imported directly — never re-exported — and encoded by `json_output.encode` (`indent=2`). The
sub-apps' `rendering.py` modules (`work_cli`, `config_cli`) hold only the emit/exit policy and the
human renderers; `wiki_cli` has none. `tests/test_projection_residue.py` fails if a `*_payload`
function or an inline `json.dumps` of a result reappears here; `tests/test_json_goldens.py` pins
every `--json` output byte for byte (regenerate only with `GW_REGEN_JSON_GOLDENS=1`, and only for a
deliberate shape change).

### Typer-tree introspection — shared by `help --json` and `describe-surface`

`introspection.py` holds one walker (`command_to_help_entry()`) used by both `gw help [PATH]
--json` (single node, `cli.py`) and `gw util describe-surface --json` (every node, groups and
leaves, `util_cli/describe.py`) — one payload shape, so the two views cannot drift apart.
`describe_surface()` sorts entries by `path` for byte-stable output, which is what makes
`tests/fixtures/surface.golden.json` a meaningful fixture rather than a snapshot of incidental
ordering.

**The `typer.core` vs `click` gotcha this workspace's resolved `typer` creates:** `typer.main.
get_command()` here returns `typer._click.core.Command` instances — typer's own internal fork,
*not* `click.core.Command`/`Option`/`Argument`/`Group`. `isinstance(param, click.Option)` silently
returns `False` for every param under this version instead of erroring, which is the dangerous
failure mode — it reports empty option/subcommand lists rather than crashing. `introspection.py`
checks `typer.core.TyperOption`/`TyperArgument`/`TyperGroup` instead (typer's own public re-exports
of the classes `get_command()` actually returns), plus one `typing.cast` where a real
`click.Context` is constructed from typer's command object. Reuse this pattern for any new
command-tree introspection; do not copy `isinstance(x, click.*)` checks from older reference code —
they silently no-op here.

### `--trace` is out of scope for this package (D-024)

`gw_wiki.scan.commands` and `gw_wiki.query.commands` already write JSONL traces
unconditionally to `layout.cache_dir / "traces"`. There is no write-side CLI flag anywhere — `gw
util trace <file>` (`util_cli/trace.py`) is a read-side renderer for whatever JSONL file the caller
points it at; it was never wired to a write-side flag and there is nothing to build here.

### `gw-claude` (`claude_launch.py`) — must never stop Claude from starting (D-006)

A separate console command (`gw-claude = gw_cli.claude_launch:run`), not a `gw` verb and not in `ROOT_REGISTRY`. It stands in front of every Claude worker and chat Orca starts, so: standard library only at module level; `gw_cli/__init__.py` stays import-free (a console script imports parent packages before its own code, so anything imported there runs on every start and can break it); anything that needs gw imports lazily inside `apply_loadout`, the single place where a found workspace is acted on, because `_arguments` falls back to the original arguments on any exception. `find_claude` (a call to `find_program(name, path=None)`) never returns itself, including a `claude` that links to `gw-claude`. `find_program` and `start(program, args, *, replace=None, name="claude", env=None)` are shared with `gw loadout launch`, so they stay standard library only. POSIX replaces the process (`os.execv`, or `os.execve` when `env` is given); Windows runs a child and returns its exit code. Tests (`test_claude_launch.py`) run it as a process against a stand-in `claude` on a controlled `PATH`. `worker_handle` (stdlib) decides whether a start can be a worker's (`ORCA_TERMINAL_HANDLE` set; not `-p`/`--print`/`--version`/help/a subcommand); only then does `apply_loadout` import `claude_loadout.py`, which finds the note (`find_note`, a separate step so a lookup by chat id can be added) and applies it (`apply_note`): render the snapshot named by the note, merge its settings into Orca's last `--settings` (text or file, either flag form), write the private settings file via the kernel, add `--plugin-dir`s, insert before `--`, write the receipt. Failures record a fixed sentence, never exception text, because parser errors can quote a settings value. `test_claude_loadout.py` covers the cases as processes.

### The provenance guard (`provenance.py`)

`warn_if_stale_routing()` warns — through `json_output.diagnostic()`, so on stderr in human mode
and in the document's `warnings` under `--json`, never on stdout — when the running `gw`'s routing
code (`gw_kernel` / `work-tracker-okf`) was loaded from a different checkout than the one the
current working directory belongs to *and* that other checkout's routing sources genuinely differ
by git content (not just "is a different worktree" — that alone would fire on nearly every
invocation and be filtered out as noise). It only fires at call sites that are actually
routing-sensitive — `gw work next`/`advance`/`orchestrate` (and their root aliases) — not globally
from `cli.py`. Every resolution failure (no source checkout found, git not runnable, etc.) degrades
to silence: a guard that guesses is worse than no guard. Kill switch:
`GRAPH_WORKS_PROVENANCE_GUARD=0`, for one call only (`GRAPH_WORKS_PROVENANCE_GUARD=0 gw <args>`) —
never exported into a session, where it leaks into gate runs. The provenance tests clear it
themselves, so an inherited value cannot fail them.

### `gw-kernel` is a real dependency — no deferred-import pattern

`gw-kernel` is a real, `py.typed`, `mypy --strict`-clean workspace member and a pinned
dependency (`gw-kernel>=0.7,<0.8` in `pyproject.toml`, workspace-sourced via
`[tool.uv.sources]`). `workspace_resolution.py` imports it at module level; `provenance.py` imports
it inside `_source_checkout_root()` because only the provenance guard needs it there — that is an
ownership choice, not a fallback for a package that might not exist. Do not reintroduce a
missing-package fallback or `sys.modules` test-injection pattern for a `gw_kernel` import in
this package; tests patch the real `gw_kernel.workspace.discovery.resolve` via
`monkeypatch.setattr` on the module reference `workspace_resolution.py` holds.

### Verbose logging (`logging_config.py`)

`-v`/`-vv` installs stderr-only logging handlers (INFO / DEBUG on the root logger), idempotently —
stdout stays clean so `gw -v scan ... --json | jq` still works. Under `--json` these handlers are
the one thing that still writes to the real stderr: `stderr_capture` retargets them past its
capture. The fan-out trace logger (`subagents_io.pool.trace`) gets its own handler with a bare
`%(message)s` formatter and `propagate=False`, so live per-item completion lines during `gw
scan`/orchestration stay byte-identical to what `gw util trace` renders from the JSONL file
afterward — don't let a future formatter change on the root handler leak a level/name prefix into
that stream.
