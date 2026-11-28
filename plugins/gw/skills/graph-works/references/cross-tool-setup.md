# Cross-Tool Setup

The graph-works plugin is tool-agnostic. The **scripts** are pure Python stdlib and run anywhere. Only the **schema loader file** (the file the tool reads to understand conventions) differs per tool.

## How different CLIs discover wiki-level instructions

| Tool | Loader file (inside the wiki) | Notes |
|---|---|---|
| Claude Code | `<workspace>/CLAUDE.md` | Loaded automatically when CC starts in the wiki dir |
| Codex CLI (OpenAI) | `<workspace>/AGENTS.md` | Loaded at session start |
| Cursor (new) | `<workspace>/AGENTS.md` | Modern Cursor reads `AGENTS.md` |
| Cursor (`.cursorrules`) | `<workspace>/.cursorrules` | Cursor versions that read `.cursorrules` |
| Google Antigravity | `<workspace>/AGENTS.md` | Standard `AGENTS.md` convention |
| OpenCode / Pi | `<workspace>/AGENTS.md` | Same convention |
| Gemini CLI | `<workspace>/AGENTS.md` | Same convention |
| Aider | `CONVENTIONS.md` or `.aider.conf.yml` | Point Aider at `AGENTS.md` with `--read` (`CLAUDE.md` is only an `@AGENTS.md` pointer) |

`<workspace>` is the graph-works workspace directory (default `<repo>/.works`; workspace path resolved via `gw`). The OKF bundle lives at `<workspace>/okf/`, alongside the control plane `.gw/` and its gitignored `.gw/cache/` and `.gw/worktrees/`.

`gw bootstrap` writes **both** for you: `<workspace>/AGENTS.md` carries the workspace conventions, and `<workspace>/CLAUDE.md` is the one line `@AGENTS.md`, so Claude Code reads the same file. Re-running `gw bootstrap` regenerates the `## Workspace Conventions` section of `AGENTS.md` from the installed gw; your own notes go above that heading, where gw never writes. The detail `AGENTS.md` links to lives in `<workspace>/.gw/conventions/`.

## Two context files — the repo's and the workspace's

Monorepos usually have a root `CLAUDE.md` at the repo root (build commands, package conventions, style rules). When you initialize a graph-works *inside* the repo, there's now a **second** context file at `<workspace>/AGENTS.md` (loaded by Claude Code through the `<workspace>/CLAUDE.md` pointer).

Both are active when Claude Code runs from the repo root: CC loads all `CLAUDE.md` files up the tree. They don't conflict because they describe different things:

- **Root `CLAUDE.md`** — how to build, lint, test; package naming conventions; style rules
- **Workspace `AGENTS.md`** — how the wiki is structured, ingest/scan/lint workflows, page categories

Leave `<workspace>/CLAUDE.md` as the pointer: `gw bootstrap` rewrites it.

## Multi-tool workspace

`gw bootstrap` creates the workspace, its OKF bundle, `AGENTS.md` and its `CLAUDE.md` pointer. Tools that read `AGENTS.md` need nothing more. Only a tool outside that convention needs a link, for example older Cursor:

```bash
cd <workspace>
ln -sf AGENTS.md .cursorrules
```

## Per-tool quickstart

### Claude Code

```bash
cd <repo>             # /gw:onboard resolves the workspace via gw
claude
> /gw:onboard            # if the workspace isn't initialized
> /gw:scan          # detect packages
> /gw:ingest ~/Downloads/auth-migration.md
> /gw:query "which packages depend on common-context-node-ts?"
```

### Codex CLI

Codex reads `AGENTS.md` automatically. Then natural language:

```bash
cd <repo>/.works
codex
> scan the monorepo and update package pages
> ingest ~/Downloads/auth-migration.md into the wiki
> query: which packages depend on common-context-node-ts?
```

Codex doesn't have slash commands, but the schema file teaches it the workflows — natural-language triggers work.

### Cursor

```bash
cd <repo>/.works
cursor .
```

Open Cursor chat. Cursor auto-reads `AGENTS.md`. Same questions.

### Antigravity / OpenCode / Pi / Gemini CLI

Same as Codex — `AGENTS.md` in the wiki root, natural language.

## Running the scripts directly (any tool)

The scripts don't care which tool calls them. Run from a shell any time:

```bash
# from anywhere — workspace and repo discovered automatically via gw
gw scan --json
gw wiki lint
```

Handy aliases:

```bash
alias graph-works-scan='gw scan'
alias graph-works-lint='gw wiki lint'
alias graph-works-search='gw query'
```

## MCP exposure (future)

The wiki can be exposed as an MCP tool so any MCP-capable client can query it. Planned — see `engineering/mcp-design` for the pattern.
