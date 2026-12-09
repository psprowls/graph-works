# AGENTS.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this package is

`tokens-io` is Band 1 of the graph-works layering: one function, `count_tokens(text: str) -> int`, counting tiktoken `o200k_base` tokens with a process-cached encoder. It imports the standard library and `tiktoken` only, never a workspace sibling (`tests/test_boundaries.py`, plus the root band-1 independence contract).

It was split out of `code-graph-io` so the application slices that budget text (gw-kernel's guidance claims, gw-pipeline's guidance assembly, gw-wiki's token update, gw-work's epic brief) need not depend on the code graph to count tokens.

## Commands

This package runs under `uv run --package tokens-io`, not a bare `uv run` (the root `testpaths` covers okf-io/okf-ext only):

```bash
uv run --package tokens-io mypy --strict --platform linux packages/tokens-io/src
uv run --package tokens-io mypy --strict --platform win32 packages/tokens-io/src
uv run --package tokens-io pytest packages/tokens-io/tests
uv run --package tokens-io pytest packages/tokens-io/tests --cov=tokens_io --cov-branch --cov-report=term-missing --cov-fail-under=95
```

Or `just check-pkg tokens-io`.

## Gotchas

- `count_tokens` may fetch the `o200k_base` encoding over the network on first use if tiktoken's cache does not hold it. Callers that must not fail on that (gw-pipeline's guidance assembly, gw-work's epic brief) catch the failure themselves; this package does not.
- Callers bind the name with `from tokens_io import count_tokens`, so tests monkeypatch the caller's module attribute (`assembly.count_tokens`), not this package's.
