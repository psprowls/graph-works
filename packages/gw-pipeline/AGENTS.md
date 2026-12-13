# AGENTS.md — gw-pipeline

Band 3 application slice. Permitted dependencies: gw-kernel and declared foundation and OKF packages.
Forbidden edges: gw-orchestrate, gw-work, gw-wiki and interfaces.
See the [root band table](../../AGENTS.md) and the root `pyproject.toml` contracts
"The application band is a tree of five slices beneath the interfaces" and
"Pipeline consumers never import the wiki slice".

Application slice over resolved kernel paths. Imports are stdlib, this package, defining `gw_kernel` modules and the declared lower dependencies: work-tracker-okf, okf-io, okf-ext, tokens-io and config-io. The code graph is not an edge. Never import kernel facade APIs, sibling slices (`gw_work`, `gw_orchestrate`, `gw_wiki`) or interfaces, including in tests and TYPE_CHECKING bodies. There is no sibling dev dependency. The package root exports no APIs; import each defining module.

## Module ownership

- `placement`: the pure branch/worktree/parent function and owner chain, plus the PlacementNotifier seam; `place`: the git engine behind `gw work place`.
- `placement_resolve`: an item's placement in one repository, for finish, the gate and cleanup.

- `transactions`: journaled engine, executor lock, differential counted-multiset
  validation, same-lock baseline capture and anchored delegators. Preserve C3:
  tier/capability wrappers resolve transaction-global names at call time so
  monkeypatches of transactions._TIERS/os/platform continue to control the engine.
- `mutate`: the mutation owner over `transactions.apply_mutation` — `mutate` (planner, may re-plan) and `apply_proposal` (fixed plan), with the one bounded lost-race retry.
- `finish`, `execute_return`, `landed`: finish evidence and return journals. Cleanup is not here: it runs through `gw work place --remove` against the computed placement.
- `gate_config`, `decision_owner`: repository gate settings and owner locks.
- `repo_context`: repository observations; `members`: bundle-member confinement.
- `guidance/selection`: pure, no IO — claim candidates, the stage query and the BM25 ranking that admits the top three (`Selection`); `guidance/assembly`, `guidance/render`: guidance assembly (reads the design and plan documents through `sources[]` and the claims index, calls selection) and rendering, in two streams, `ledger` then `selected`, the packet's two sections; `guidance/ledger`: the ledger rule guidance and `gw_work.epic_brief` share — the nearest covered epic, the stages the Epic brief covers (`EPIC_BRIEF_STAGES`), which answered decisions apply to an item, and the binding ledger decisions guidance sends; affecting overlap remains `gw_kernel.guidance.closure`.
- `guidance/record`: one guidance packet per stage. At plan and execute the selected half (`assembly.SelectedHalf`: admitted entries with everything the packet shows, and `judged`) is kept in a record at `<cache_dir>/guidance/records/<item path>/<phase>.json`, written atomically (temp file, then replace), and reused while its key matches: the sha256 of the stage query, the mode (`offline`, or `judged` while the judge setting is on, when only a judged record is reused) and `GUIDANCE_SELECTOR_VERSION`. Wiki content, the claims index and ledgers never invalidate it; the ledger section is rebuilt every run. **Bump `GUIDANCE_SELECTOR_VERSION` by hand** whenever selection or admission changes (cap, floor, scorer, pinned judge version), as `CLAIMS_SCHEMA_VERSION` is bumped for the claims index; otherwise old selections stay in use. A missing record recomputes silently; a malformed one (`RecordError`) recomputes with one warning. Every computation, never a reuse, appends one line to `<cache_dir>/guidance/log.jsonl`; nothing prunes records or the log. `assemble_guidance` takes `records_dir`, `log_path` and `refresh` as resolved arguments.
- `guidance/judge`: the opt-in hosted judge (`workflow.guidance.judge`). At plan and execute, once selection has run with at least one candidate, `assembly` asks Jev (`JUDGE_MODEL`, pinned) to score every candidate, zero text-match ones included, and admits those scoring at least `JUDGE_FLOOR` (0.65), highest first, ties by offline rank, up to `JUDGE_CAP` (8); each carries its score and `why` `judged`. Request building, splitting (about `JUDGE_CHUNK_TOKENS` estimated tokens per request, sent in parallel), parsing and admission are pure; the network goes through an injected **sender** (`Sender`; the default, `post`, is stdlib `urllib`, looked up at call time so tests replace it). One `JUDGE_TIMEOUT` (5 s) covers the whole judge; a timeout, connection error, 429 or 5xx is retried once with the time left, everything else fails at once, and any request still failing fails the whole judge (no partly judged packet). A failed or skipped judge (no key) sends the offline top three with one warning, is logged, and is not kept. The pipeline never reads `os.environ`: `assembly.JudgeRequest` carries the caller's mapping, of which only `AI_GATEWAY_API_KEY` is read. **The prompt is frozen with the floor**: `RULE`, `DOING` and `QUESTION` are verbatim from the hosted-judge prototype; changing any of them or `JUDGE_MODEL` means re-measuring 0.65 against the relevance set and bumping `GUIDANCE_SELECTOR_VERSION`, which a test pins beside the model.
- `transcript_capture`: the only production discovery exemption. It delegates to
  `gw_kernel.workspace.discovery.resolve`; it never reads workspace.yaml or
  implements another root resolver. No other production module may use discovery,
  environment root lookup or direct manifest reads.

Bundle locks/pending commits, anchors, commits, provenance, pipeline definitions,
dispatch configuration, hooks/hatch build and work schemas stay kernel-owned.
Pipeline imports those primitives; kernel never imports pipeline.

## Test support and checks

Tests re-export installed `gw_kernel.testing` fixtures and use generic kernel
support. `testing.forced_tier` patches engine globals; `testing.finish_repos`
supplies finish-specific scenarios. These installed helpers are test-only;
production modules never import them. Never import another package test tree or
conftest. Scratch fixture authorship through kernel init APIs, injected test roots
and authored manifests is allowed; it grants no production discovery exemption.

`test_pipeline_boundaries.py` scans source and tests, grouped/ancestor/aliased
imports, discovery and direct manifest reads. Its all-package walks live in `tests/guards/gw-pipeline/test_pipeline_boundaries.py`, and kernel's shared source-path guards (`tests/guards/gw-kernel/`) also scan this root; `just test-guards` runs both. Run `just check-pkg gw-pipeline` for both mypy arms and the
unchanged 95% branch floor. Version is static 0.1.0; Python >=3.12.
