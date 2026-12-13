# graph-works

A uv workspace for the graph-works tooling packages. The root is a workspace
root only — it is not itself distributable. One plugin tree sits alongside it,
not a workspace member and not Python: `plugins/gw`, the first-party Claude
Code plugin this repo publishes and the one Claude Code installs and loads
(name `gw`).

## Members

- [`packages/okf-io`](packages/okf-io) — read, derive from, and write back OKF
  v0.2 concept documents. Band 1: the spec, nothing else.
- [`packages/okf-ext`](packages/okf-ext) — beyond-spec capabilities over any
  bundle. Band 2: extends `okf-io`, never modifies it. Tags, schema
  validation, table read/splice, render correctness, bundle health and search
  today; budgeted context assembly later.
- [`packages/config-io`](packages/config-io) — schema-driven, git-like scoped
  configuration over YAML: precedence resolution, validated writes, JSON
  projection.
- [`packages/plugin-fork-io`](packages/plugin-fork-io) — standalone,
  provenance-preserving management for forked agent skills.
- [`packages/loadouts-io`](packages/loadouts-io) — loadouts: a folder of agent
  launch profiles with shared and local layers, read into a listing with
  findings as data.
- [`packages/models-io`](packages/models-io) — guarded Bedrock and Vercel AI
  Gateway model constructors, chat and embeddings: an access-denied taxonomy,
  content normalization, and caller-supplied credentials.
- [`packages/subagents-io`](packages/subagents-io) — a bounded async fan-out
  pool for role-bound model dispatch: per-item failure isolation, a JSONL
  trace record per invocation, and opt-in USD cost accounting.
- [`packages/code-graph-io`](packages/code-graph-io) — code-graph core for the
  graph-works ecosystem: SQLite store, tree-sitter-backed source parsing,
  manifest scanning, and read-only queries.
- [`packages/workflow-local`](packages/workflow-local) — a subprocess
  `DispatchBackend` for `subagents-io`: a durable per-session ledger, JSONL
  event and reply files, and a reaper that settles a silent child.
- [`packages/workflow-orca`](packages/workflow-orca) — the Orca
  `DispatchBackend` for `subagents-io`: launch, enumerate, supervise and
  resume workers on an Orca Run.
- [`packages/code-wiki-okf`](packages/code-wiki-okf) — generates and updates a
  standalone OKF v0.2 bundle from the shared code graph.
- [`packages/doc-wiki-okf`](packages/doc-wiki-okf) — the documentation-wiki
  lane over OKF v0.2: source reading, ingest briefs, and proposals.
- [`packages/work-tracker-okf`](packages/work-tracker-okf) — work-item
  tracking as an OKF v0.2 lane: declarations, vocabulary, and the item view.
- [`packages/gw-kernel`](packages/gw-kernel) — what a workspace
  is: discovery, the layout object, the manifest, and init. Band 3: the one
  package that knows what a workspace is.
- [`packages/gw-cli`](packages/gw-cli) — `gw`, the
  graph-works CLI: a thin Typer interface over `gw-kernel` (ADR-0013).

Each package carries its own `README.md` and an `AGENTS.md` (reached from a
`CLAUDE.md` that just `@`-imports it) with its module layout and gotchas. The
root [`AGENTS.md`](AGENTS.md) covers what spans packages.

### Package naming

The suffix is a band, and a permission:

| Suffix | Band | What it may couple to |
|---|---|---|
| `-io` | 1, foundation | stdlib and declared third party only — never a sibling package, never a workspace path; `os` only where a package's own boundary test names a narrow, tested exemption |
| `-okf` | 2, OKF-aware | band 1 plus the OKF document model |
| `gw-kernel` | 3, application | everything below it; exactly one package knows what a workspace is |
| `workflow-<backend>` | beside band 1 | **vendor and system coupling lives here** — one package per backend, `workflow-orca` beside `workflow-local` |

`workflow-<backend>` exists so the band-1 seam can ship with a real
implementation without the foundation carving out an exemption to hold it.

## Platform

| Channel | Supported | How to check |
|---|---|---|
| macOS, Linux | yes | `gw util platform` |
| Windows via WSL | yes (WSL is Linux) | `gw util platform` |
| Native Windows (`python.exe`, Git Bash, PowerShell) | committed, not yet | `gw util platform` |

The full manual verification protocol for native Windows is
[`docs/windows-verification.md`](docs/windows-verification.md) — 34 checkpoints
across six groups, each with an exact command and an exact expected output.
There is no CI on that platform (ADR-0010), so a recorded run of that protocol is
the whole of the native-Windows signal.

This table is coarse and slow-moving on purpose. The per-capability truth —
durability tier, dispatch backend, file lock, process control — is *derived
at runtime* by `gw util platform`, not restated here, so it cannot drift out
of sync with what the machinery actually reports.

A package `README.md` with no `## Platform` section is platform-neutral —
that silence is itself the claim, not an omission. ADR-0021 ("Windows is
supported via WSL; native Windows is deferred"), rule 3, is the record
behind this commitment.

## Checks

Every recipe below is exactly the command a future CI job will call. No CI
workflow exists yet — enforcement is local, by design (ADR-0010).

| Recipe | What it does |
|---|---|
| `just sync` | `uv sync --all-packages` — provisions every member's own deps, not just the root's |
| `just normalization` | Unicode-normalization check on tracked filenames |
| `just text-io` | implicit text-IO defaults in shipped source — a missing `encoding=` on any text read/write, or a missing `newline=` on any text write |
| `just line-endings` | a tracked file that would check out CRLF under Git for Windows' default `core.autocrlf=true` |
| `just platform-declared` | a package that reaches a POSIX-only module or process primitive with no `## Platform` section declaring it (ADR-0021 rule 3a) |
| `just lint` | `uv run ruff check . && uv run ruff format --check .` |
| `just types` | `uv run mypy --strict`, twice per package — once per `--platform` arm (`linux`, `win32`), 26 invocations total |
| `just contracts` | `uv run lint-imports` — the workspace's band/suffix boundaries plus okf-ext's internal capability boundaries |
| `just test` | `uv run pytest`, plus one run per non-okf-io/okf-ext package under `uv run --package <name>` |
| `just cov` | branch coverage, gated per package (95% for most, 90% for `code-graph-io`) |
| `just test-plugin` | the `gw` plugin's own test suites (bash, plus one `node --test` suite), under `plugins/gw/` |
| `just check` | `sync` + `normalization` + `text-io` + `line-endings` + `platform-declared` + `lint` + `types` + `contracts` + `cov` + `test-plugin` — the full gate |

A coverage failure reports only a global percentage per package; start with
the lowest-covered module and read `term-missing`. Every suite the gate runs
is Python or bash, except the plugin's `tests/pi` extension suite, which
needs `node --test` (Node 23.6+); nothing in the gate needs `npm` any more.

If `just` is not installed, run the commands from the `justfile` directly.

### On Windows, run these from Git Bash

`just`'s default shell is `sh -cu` on every platform, Windows included — it does
not fall back to `cmd.exe`. Git for Windows puts only `C:\Program Files\Git\cmd`
on the Windows `PATH`, and that directory holds `git.exe`, not `sh.exe`. So a
launch from cmd.exe or PowerShell cannot resolve a shell at all, and every recipe
fails identically, before its body runs:

```
error: recipe `sync` could not be run because just could not find the shell `sh`: program not found
```

From **Git Bash** `sh` resolves to `/usr/bin/sh`, so every recipe runs **bare** —
no `--shell` flags, and no `set windows-shell` line in the `justfile`. That the
shell resolves is all this note claims; which recipes are actually *green* on
native Windows is what `docs/windows-verification.md` measures, and the
`## Platform` table above is the standing answer.

This is a fact about which shell you launch from, not a defect in the `justfile`,
which is why nothing here is fixed by editing it. `set windows-shell` would
hardcode an install path that scoop, winget and any custom target directory get
wrong, and it *overrides* shell resolution — so committing it would break the Git
Bash launch that works today on every box where Git lives somewhere else.

A future Windows CI job must therefore set `shell: bash` on the step. ADR-0010
means no such job exists yet; this note is what stops the next person writing one
on the runner's default PowerShell.

### Argument encoding across the Git Bash boundary

Do not pass an argument containing a double quote from Python's `subprocess` into a Git Bash /
MSYS-linked executable (anything under `Git\usr\bin`). Native Windows has no argv array:
`list2cmdline` flattens the list into one command line, escaping each `"` as `\"`, and the MSYS2
runtime re-splits it under different rules. An argument containing whitespace happens to survive;
one without it loses its first quote to a backslash. `MSYS2_ARG_CONV_EXCL` does not help — that
governs path conversion, not re-parsing. Put the quotes in a file the tool reads (`sed -f`), or do
the work in Python. Native binaries — `git.exe`, `node.exe`, `python.exe` — are unaffected. See
work/epic-native-windows-support/children/bug-subprocess-argv-quote-mangling-msys.

## Versioning and release (dormant)

Per ADR-0007, packages version independently with **static** `version` fields —
never `hatch-vcs`. The release machinery is documented here but not wired up:

- Tag scheme: `<pkg>-vX.Y.Z`, e.g. `okf-io-v0.1.0`.
- Pre-1.0 policy: **minor = breaking**, **patch = compatible**.
- Future sibling packages declare real bounds, e.g. `okf-io>=0.1,<0.2`.

No publish workflow exists yet.


Shared pipeline services live in [`gw-pipeline`](packages/gw-pipeline/README.md).
Kernel owns workspace discovery/layout, bundle locks/pending commits and anchors;
pipeline owns the journaled engine and shared finish/placement/guidance services.
Only pipeline transcript capture delegates discovery to kernel. Pipeline source
and tests do not import work/orchestrate/wiki or interface packages.
