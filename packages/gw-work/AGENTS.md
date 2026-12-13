# AGENTS.md — gw-work

Band 3 application slice. Permitted dependencies: gw-kernel, gw-pipeline and declared lower packages.
Forbidden edges: gw-orchestrate, gw-wiki and interfaces.
See the [root band table](../../AGENTS.md) and the root `pyproject.toml` contracts
"The application band is a tree of five slices beneath the interfaces" and
"Pipeline consumers never import the wiki slice".

Application slice over resolved kernel primitives. May import the declared `gw_pipeline` dependency; no other sibling slice or interface runtime imports, kernel facade imports, workspace discovery, environment root lookup or direct workspace manifest reads. Runtime dependencies are the declarations in pyproject.toml.

## Modules

- `commands`: work filing, routing, display reads, lint, indexes, decision ledgers and path mutations. `NextResult.loadout` (`run_next`) is what a dispatched worker would get of the loadout in force (`LoadoutDispatch`, decided with `decide_loadout_dispatch` as the orchestrate plan decides it); it is `None` when no loadout is in force, and the wire omits the key then.
- `place`: `run_place`, item and repository resolution for `gw work place` over the gw-pipeline engine.
- `carried`, `epic_brief`: inherited epic guidance.
- `ingest_brief`: the read-only whole-item ingest brief (`run_ingest_brief`) and the eligibility decision (`refusal_for`) the ingest queue in `commands` shares; composes `work_tracker_okf.manifest` with `doc_wiki_okf.sources`.
- `reconcile`, `obligations`: artifact and obligation operations.
- `path_report`, `affecting`, `ahead_behind`, `artifact_bodies`: path, target and body projections.
- `archive.commands`: archival plans and execution.

## Tests

`work/` and `archive/` own the moved vertical tests. `kernel_seams/` owns integration cases invoking work with kernel services. `wiki_seams/` owns the cross-work cases that drive work commands beside wiki lint and repository operations, through the dev-only `gw-wiki` dependency (D-007): gw-wiki sits below gw-work in the slice tree. The reparent regression counters import `scripts/` and live in `tests/guards/gw-work/`. Tests never import `gw_orchestrate`, import `gw_wiki` only under `wiki_seams/`, and never import kernel test paths; `gw_wire` projections of work results are tested in gw-wire's `tests/work_seams/`. Six installed kernel fixtures are re-exported from root conftest. Local repository support lives in `gitrepo.py` and `workspace_fixture.py`.

`test_work_boundaries.py` scans source and tests, including ancestor aliases, relative imports and TYPE_CHECKING bodies. Run `just check-pkg gw-work` for both mypy arms and the unchanged 95% branch floor.
