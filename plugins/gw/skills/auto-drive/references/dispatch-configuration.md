# Dispatch configuration and worker preferences

The manifest's `workflow_config` names the workflow file, a shared YAML document
holding `workflow:` (including the auto-drive limits in `workflow.auto_drive`) and
`pipeline:`. Its optional `.local` sibling overlays it and appends rules after shared rules. Core owns resolution;
auto-drive consumes `gw work orchestrate --json` fields and provenance directly.
See the repository's [complete dispatch guide](../../../../../packages/gw-kernel/docs/dispatch-rules.md)
for attribute vocabulary, YAML examples, init/ignore behavior and manual cutover.
The same document's `pipeline.path` and `pipeline.artifacts` blocks set which
stages an item walks and each stage's artifact file; see the guide's Pipeline
path and Stage artifacts sections.

A rule may also name a loadout (`loadout: <name>`, or `loadout: null` to clear one). Its agent, model and effort are base values that later fields override. Four fold rules: a matching loadout applies only the values it sets, resetting model and effort first when its agent differs; later rules override single fields and keep the loadout; only the last loadout counts, so a later `loadout` or `loadout: null` behaves as if the earlier one were never written; and a later rule that changes `agent` away from the loadout's agent clears it and resets model and effort. A rule setting both `loadout` and a different `agent`, or naming a missing or broken loadout, fails config load.

A Claude worker gets a loadout's plugins, skills, output style, context scripts, `env` and raw settings only when `gw-claude` is Orca's Claude command. That is a one-time setup a human does by hand (Orca, Settings, Agents, Claude, Command: the absolute path of `gw-claude`); gw never changes Orca's settings and cannot check beforehand that it was done. The kernel's [dispatch guide](../../../../../packages/gw-kernel/docs/dispatch-rules.md) has the steps under "Setting up `gw-claude` as Orca's Claude command".

Report the selected agent/model/reasoning effort and loadout, including defaults and reset origins (a value a loadout supplied has provenance reason `loadout`). Attended workflow reports these preferences for the planned stage; it does not reconfigure the currently running agent. Work-item `effort` is an estimate, and Python `roles.*` controls a separate model pool.

`gw work dispatch` encodes the full original profile and the computed placement (`--worktree path:<worktree>`) before task-create, then launches from the saved task spec; `launch-worker.py decode` reads a saved spec back. The `GW_LAUNCH_V1` envelope is shared with `workflow-orca`. Models and effort are opaque; omit both for agent defaults. Effort without a model is refused. Permissions remain the selected agent's existing settings.

Dispatch reports whether a worker really got its loadout, in the result's `loadout` (`outcome`, `detail`, `warnings`; absent when the dispatch has no loadout). `applied`: the launch wrapper `gw-claude` left a receipt for this attempt's note and terminal that records success, or the worker gets no note by design (Codex, the workspace root, an unreachable worktree) and the warnings name each dropped part. `unconfirmed`: no receipt arrived (`gw-claude` is probably not set as Orca's Claude command), the wrapper recorded a failure (its reason is the detail), or the probe was skipped (`not checked`). Neither word stops, retries or changes the exit code of the dispatch; report `unconfirmed` and its detail to the human and carry on.

Compare both requested and effective receipts. Missing proof or an ambiguous start requires recovery inspection with task/dispatch IDs, never a duplicate start. After restart, retain the original preferences despite rule edits. A retry is `gw work dispatch <key> --retry-of <dispatch_id>`, which verifies the item's computed worktree without refreshing it and relaunches the same Task there. A retry keeps the loadout its attempt started with (its launch snapshot, under a new note token), even if the loadout file changed since; a reroute is a fresh launch that reads the file again, its `--model` and `--effort` win over the loadout's, and an `--agent` other than the loadout's drops the loadout and says so in the dispatch notes. There is no `--loadout` option. Never allocate another worktree merely because output is missing. `worker_done` owns settlement; terminal access is optional.
