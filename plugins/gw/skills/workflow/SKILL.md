---
name: workflow
description: Use when driving a work item through its development pipeline — runs `gw work next` to compute the stage, dispatches the stage skill (brainstorming, reconciling-spec, epic-design, systematic-debugging, writing-plans, planning-epics, subagent-driven-development, test-driven-development, finishing-a-development-branch), verifies the artifact, and advances the item with `gw work advance`. One stage per invocation; clear context between stages. Pass `--descend` to auto-continue into the next actionable child leaf when an epic is waiting on children.
---

# Work Item Workflow

Dispatch one pipeline stage for a work item, then advance it. The CLI owns every
decision (routing, transitions, validation); this skill only relays.

**One stage per invocation, by design.** Never chain stages in a session — each
stage gets a fresh context window. The work item plus its owned `references/` artifacts are the
durable state between sessions; nothing depends on conversation memory.

**Invariant:** a work item's canonical path — and its
`<workspace>/okf/<work-path>/` owned directory — always exists before any spec
or plan is written. `gw work file` creates the owned directory at filing time. Brainstorming's auto-file mode enforces this
for standalone invocations; every stage dispatched from this pipeline assumes
it already holds.

The workspace doc-routing hook injects the resolved absolute workspace path into your context — use it if present when you see `<workspace>` mentioned in a command or instruction.

## Steps

**gw verbs commit their own workspace writes.** Every `gw work` verb this skill runs
commits exactly what it wrote; this skill never runs `git commit` in the workspace's
`main` checkout.

### 1. Resolve & report

Run `gw next <work-path> --json`.

`gw next` is `gw work next`. When the item has a usable dispatch and `workflow.guidance.enabled` is `true` (the default is `false`), it also assembles **guidance** for the stage about to run. At plan and execute only, it selects up to three live claims or ADR decisions about the item's repository, the ones whose text best matches the item's own text (its title, description, tags, type and `affects`, then its design; at execute also the file paths its plan names in backticks; the plan stands in when there is no design). An entry that names stages in `phase` is considered only at those stages, and an entry sharing no words with the item's text is never admitted, so fewer than three may be sent. When `workflow.guidance.judge` is also `true` (the default is `false`; turning it on is consent to send the item's text and the repository's claims to TypeSafe's Jev model through Vercel AI Gateway), plan and execute instead ask that hosted judge to score every candidate and admit those scoring at least 0.65, highest first, up to eight; when the judge cannot run (no `AI_GATEWAY_API_KEY` in the environment, a timeout, an error) the offline top three are sent with one `judge skipped: …` or `judge failed (…)` warning, and the next run in that stage tries the judge again. With no design and no plan nothing is selected, and design and finish select nothing. Then, at every stage, every answered decision that binds the item: from its own ledger and its ancestors' ledgers, each decision that has no `affects` or whose `affects` names the item (an entry ending in the item's own name). The nearest Epic or Release ancestor's ledger is sent only at finish, because the Epic brief in carried context carries it at design, plan and execute; other items' ledgers are never sent. These decisions are neither ranked, capped nor cut; past 4,000 tokens one warning says so. The packet lists the ledger decisions first, under `## Decisions that apply to this item` with one heading per ledger, then the selected claims and ADR decisions as one flat list in rank order under `## Selected claims and decisions`, opened by a sentence saying whether they were judged for relevance; a section with no entries is left out. At plan and execute the selection is computed once per stage, kept under the workspace cache, and reused by every later run in that stage while the item's own text, design and plan, the selection mode and the selector version are unchanged, even when the wiki changes; the ledger decisions are rebuilt every run. Pass `--refresh-guidance` to select again. The JSON always carries five keys: `guidance` (admitted entries in packet order, ledger decisions first, each `{path, id, kind, why, tokens, score}`; `tokens` is `null` when tokens could not be counted, in which case guidance is still sent with one warning, and `score` is the judge's 0 to 1 relevance, `null` on every entry the judge did not admit, so on every ledger decision and every text-match entry), `guidance_warnings` (degradations such as no repository resolved for the item, no design or plan text to match, or an unavailable claims index), `guidance_file`, `guidance_judged` (`null` when selection did not run, `false` when it ran and no judge's result was used, `true` only when one was), and `guidance_reused` (`null` when selection did not run, `true` when the stage's kept selection was reused, `false` when it was computed this run). `--file` defaults to `auto`, which writes `references/guidance-<phase>.md` under the item's owned directory; pass a filesystem path to write elsewhere, or `--file ""` to skip the write. The file is written only when at least one entry was admitted and its content changed; otherwise `guidance_file` is `null`, and an empty packet removes a stale file at the default path. Blocked items, gates and terminal items assemble nothing. With guidance off, the five keys are still present (`guidance: []`, `guidance_file: null`, `guidance_judged: null`, `guidance_reused: null`, one `guidance off (workflow.guidance.enabled)` warning), and `--file` and `--refresh-guidance` do nothing.

The JSON also always carries `carried_context`: `{"slots": {…}, "warnings": […]}`. It is filled only for a usable dispatch, with one entry per producer slot that applies to the dispatched stage, keyed by slot name, each `{title, lines, data, warnings}`; otherwise `slots` is empty. It never changes routing, and a producer that fails shows up as a slot warning with empty `lines`.

`gw work next` itself may also return
`normalized` — a list of persisted managed-source repairs, each carrying the
canonical item `path`, canonical `source_id` (`design`), and root-absolute
`resource`; `null` means no source was repaired. A `--descend` repair may list
both the requested ancestor and selected leaf. Relay each entry to the user
like any other CLI finding: it
is one of `gw work next`'s writes — the others are the guidance file above and
the derived claims cache under `.gw/cache/claims/` — and it is reported
precisely so it is never silent. All the blocker / terminal / dispatch fields the steps below
read are unchanged from `gw work next`.

Use the selected leaf's `selected_path` for `<work-path>`. After a successful
next resolution, capture `expected-phase` from that leaf's `phase` before any
advance or sizing question. JSON null maps to CLI `none`.
Preserve the captured expectation across retries, including sizing answers.
On phase-mismatch, stop this action and replan; never retry it without a guard.
Do not replace the expectation with a fresh phase to make a stale action pass.

- If `blockers` is non-empty:
  - If a blocker reports a **terminal status** (`resolved`, `wontfix`, or
    `superseded`) or **`phase=done`**, run **Terminal handling** (below): the
    pipeline is finished and the remaining work is ingest.
  - Otherwise report each blocker and **stop** — *except* when `blocker_kinds`
    (parallel to `blockers`) holds `effort-required` or `waiting-on-children`, or is exactly
    `["phase-off-path"]`,
    which the dedicated bullets below handle (a non-null `on_complete` with empty `blockers` is the
    separate **satisfied gate**, also below). Do not improvise around `mitigated`
    items, invalid enums, or unknown paths — these are human decisions.
- If `blocker_kinds` is exactly `["phase-off-path"]`: run
  `gw work advance <work-path> --from <expected-phase>`, then re-run `gw work next`
  and capture the new expectation. This repairs only the phase to the next stage
  on the configured path; it does not complete the skipped stage or dispatch a
  skill. A refusal stops this action. If any other blocker is present, report
  all blockers and stop instead of attempting repair.
- If `blocker_kinds` is exactly `["effort-required"]`: ask the user to size the
  item (xtra-small / small / medium / large / xtra-large). When `path_candidates`
  is non-empty, show each candidate's `stages` beside its `assignment` (the
  attribute values that select it), so the user sees which stages each size
  walks; the workspace's pipeline configuration, not this skill, decides that.
  Then run `gw work advance <work-path> --from <expected-phase> --effort <value>` and re-run `gw work next`.
  The sizing answer uses the expectation captured before asking; a successful
  sizing transition starts a distinct action with a newly resolved expectation.
- If `action.skill` is **null**, `blockers` is empty, and `on_complete` is
  **non-null** — this is a **satisfied gate** (an epic whose children are all
  terminal, or an epic whose finish stage is satisfied). No stage skill runs,
  but the session still needs its own label: run
  `gw work touch-active-work <work-path>` first, stamping the pointer with the
  gate item's own phase before a child's `finish` pointer gets overwritten by
  this session's exit advance. A refusal or "not written" warning here is a
  note to relay, never a reason to stop, same as step 3. Then do not dispatch a
  skill: run `gw work advance <work-path> --from <expected-phase>` directly (step 5) — its own terminal
  check governs what happens next (Terminal handling if the advance lands on
  `phase: done` / `work_status: resolved`, otherwise the step 6 hand-off).
- If `action.skill` is **null** and `blocker_kinds` contains `waiting-on-children` —
  the epic's execute gate is unsatisfied. If the invocation carried `--descend`
  (or the user asks to auto-continue), re-run `gw next <work-path> --json --descend`:
  the JSON now describes the next actionable *leaf* in `selected_path`, with
  the chain in `descent.path`. Announce the descent path, then drive the leaf
  through the normal steps — dispatch transition, stage skill, advance — all
  against the leaf path. If the descend itself reports a `--descend:` blocker,
  or no `--descend` was requested, report the blocker, list the open children
  from `child_rollup.open_paths` suggesting `/gw:workflow <child-path>` for
  each, and **stop** (nothing to advance).
- Otherwise announce the dispatch: item title, kind, phase, and the stage skill from `action.skill`. Also report `dispatch.profile`'s selected agent, model, and reasoning effort (`default` for null) and its `loadout` (`none` for null), with their winning entries from `dispatch.provenance`. This is reporting only: an attended workflow cannot change the current session's agent, model, effort, or permissions, and must not present a notice as if it performed a reroute.

### 2. Apply the dispatch transition (when present)

If the JSON carries a non-null `on_dispatch`, apply it mechanically **before**
dispatching: run `gw work advance <work-path> --from <expected-phase>`, supplying any flag named in
`on_dispatch.requires` (e.g. `--owner <handle>` when dispatching execution —
ask the user if no owner is known). Do not special-case stages; the CLI encodes
which transitions happen at dispatch time. After a successful dispatch, use
that transition's resulting phase as the expectation for the stage completion.
Do not refresh it to make a stale retry pass. If dispatch fails or its result
is ambiguous, retain the original expectation for that action and stop to
inspect the result before any retry. When there is no dispatch transition,
stage completion keeps the phase captured in step 1.

**Supervised dispatch.** When the prompt that launched this session carries a
`Dispatch key:` line, a coordinator dispatched it, placed the item's worktree
with `gw work place` and launched this session in it. An attended session (no
`Dispatch key:` line) places the worktree itself, below.

**Placement (attended sessions only).** After the dispatch transition, run `gw work place <work-path> --ensure --json`, or `gw work place <work-path> --start --json` when the stage about to run is `execute` (entered now, or already the phase). `--start` ensures the item's computed worktree exists, refreshes it from its parent branch and records its HEAD as the item's `start_sha`, which the `execute -> finish` gate reads; it is a no-op on a retry. `placement: null` means the item touches only the workspace: it has no code root, every stage runs in the workspace primary checkout, and the stage continues. A refusal stops the stage with its `refusal.detail`; the kinds are `unknown-item`, `git-unavailable`, `parent-unresolved`, `foreign-checkout`, `occupied`, `dirty-worktree`, `refresh-conflict`, `timeout`, `wrong-phase`, `already-started`, `not-finished`, `setup-failed` and `locked-worktree`. For `refresh-conflict`, tell the human to resolve the merge in the named worktree, then rerun `/gw:workflow <work-path>`; never retry it yourself. For `already-started`, the checkout already carries commits past its branch point, so where the stage started can no longer be read: report `refusal.detail` and stop for a human. For every other kind, report and stop. Never work around a refusal: no forcing, no manual removal, no worktree you create yourself. Keep `placement.worktree`, `placement.branch` and `repo.name` for step 3. Under a supervised dispatch (`Dispatch key:` present) skip this step.

### 3. Dispatch the stage skill

**Stamp the active-work pointer first.** Run
`gw work touch-active-work <work-path>` (under a descent, the selected leaf's
path), after step 2's dispatch transition and before the stage skill. It points
`SessionEnd` transcript capture at the phase this session is about to run. The
exit advance at step 5 deliberately leaves the pointer alone, so this session's
transcript is not filed under the next phase. A refusal or a "not written"
warning is a note to relay, never a reason to stop: capture is provenance, not
a gate.

Invoke the stage skill named by `action.skill` via the Skill tool, using the
value **verbatim**, prepending a work-item brief.

`action.skill` is the complete name. A qualified `<plugin>:<skill>` is passed
as-is; a bare name is passed as-is and resolves to a user-level or repo-local
skill. **Never prepend a namespace** — there is no implicit plugin, and
prefixing a qualified name produces a name that resolves to nothing.

**Preflight — confirm the skill resolves.** Before invoking, check that the
name you are about to invoke — `action.skill`, used verbatim — appears in
this harness's available-skills listing. If it does not, **stop** and report
that name, and, when it is qualified (`<plugin>:<skill>`), the plugin that is
missing. Do not substitute a similar skill, and do not perform the stage
yourself. This applies to bare and qualified names alike: a bare name is a
valid configured value, so checking only qualified ones would leave exactly
that case unguarded.

**Auto-drive relay override.** If `action.skill`'s **last segment** — the part
after the colon in a qualified `superpowers:finishing-a-development-branch` — is
`finishing-a-development-branch`, **and** the dispatch prompt that launched
this session contains an `Auto-drive context:` line, dispatch
`gw:finishing-relay` instead of the configured skill —
the merge target is already embedded in that same line, so no extra
forwarding is needed beyond the standard work-item brief below. This
override needs no STOP line: `finishing-relay` doesn't self-chain into
another stage, same as the stock skill it replaces.

- title, kind, summary, `affects`, and effort from the item's frontmatter
- links to the canonical `design` and `plan` entries in `sources[]` so the
  stage starts from durable artifacts, not from memory
- when `artifact.path` is set: "Write your output document to
  `<artifact.path>` — this overrides the skill's default location."
- **Code root.** In an attended session, when step 2 produced a placement, add the line `Code root: <worktree> (branch <branch>, repository <repo>). This is the item's only checkout. cd there before reading or changing code, and run git, tests and gw work gate from there. Never create another worktree and never switch its branch. Write workspace content (artifacts, decisions, work items) to <workspace> as before.` A supervised session already starts in the worktree and its coordinator's prompt carries the same line. Add nothing when `placement` is null.
- when the `gw next` output's `guidance_file` is non-null, add a
  `## Guidance packet` block to the brief pointing the stage skill at the
  packet, substituting `<workspace>` like the other placeholders (the packet's
  links are root-absolute in the bundle, which the agent's code worktree is not):

  ```
  ## Guidance packet
  Guidance for this stage is at: <guidance_file value from gw next's JSON output>
  Links in it start at <workspace>/okf.
  Read it before starting this stage. Its decisions apply to this item; follow its selected entries where they apply.
  ```

  Omit this block entirely when `guidance_file` is null (guidance off via
  `workflow.guidance.enabled: false`, nothing admitted, `--file ""`, or the write failed). Surface any `guidance_warnings` to the user as plain notes; the `guidance off (workflow.guidance.enabled)` warning need not be relayed.
- **Carried context.** For every stage skill — including the finish relay override, since the block comes from the same `gw next` JSON — when any entry in `carried_context.slots` has non-empty `lines`, add, for each such slot in payload order:

  ```
  ## Carried context
  ### <title>
  <each of the slot's lines, verbatim, one per line>
  ```

  The `## Carried context` heading appears once, above the first slot. Omit the block when no slot has non-empty `lines`. Surface every slot warning and every `carried_context.warnings` entry to the user as a plain note. Render slots by their `title` only; this skill never names a slot, so a new producer needs no edit here.
- **Out-of-scope findings.** For every stage, regardless of `action.skill`, add:
  "A defect, debt or test gap outside this item's scope is not fixed in this
  stage and is not left as a follow-up in prose. File it with
  `gw work file --kind Bug|TechDebt|TestGap --title … --summary … --repo <this item's repo> --affects …`;
  choose the matching kind and add `--effort` only when obvious. File at the
  top level. Never pass `--parent-path` naming this item or any ancestor:
  a new child reopens the parent's execute gate (waiting on children), blocking
  otherwise finished work. If an existing open item already covers the finding,
  name its canonical path instead of filing a duplicate. Keep a list of every
  path filed or named this session for the step 6 hand-off."
- **Decision ledger.** For every stage, regardless of `action.skill`, add:
  "A decision settled during this stage goes in the ledger, never only in
  prose. Write to the ledger that owns the decision: for an existing entry,
  that entry's owner (`gw work decision list <owner-path>`); for a new
  question, this item's own. Pass `--decided-by` naming who decided.
  A relayed answer (a human's answer that reached you through a coordinator
  message or ask) that settles a design question:
  `gw work decision add <path> --question … --status answered --answer … --decided-by <human>`.
  Refining an answered entry without reversing it (narrowing it, widening its
  scope, correcting its wording to match what was built):
  `gw work decision amend <owner-path> <D-id> --answer … --note …`, only when a
  human made or confirmed the refinement. Changing an answered decision on
  your own during the stage: do not amend it. File
  `gw work decision add <owner-path> --status assumed --question "Changes D-nnn: …" --answer … --if-wrong … --affects <this item>`,
  and name it in your stage report; a human later answers it and amends or
  supersedes the original. Reversing an answered decision
  is `supersede` or `overturn`, and only on a human's instruction."
  The ledger target keeps each decision's history in one place: an amendment
  or an `assumed` change goes to the ledger owning the entry it touches (an
  epic's, when a child changes an epic decision); a new question goes to this
  item's nearest-owner ledger.
- **Execute-stage tail (step 3).** When the stage just dispatched is
  `execute` — keyed on the stage, not on `action.skill`, which is used verbatim
  and may be any configured skill — append `dispatch.profile.prompt_tail` from
  the `gw work next` JSON that dispatched this stage to the brief, verbatim,
  substituting `{workspace}` with the resolved workspace path, `{path}` with
  `<work-path>`, and `{execute_artifact}` with `artifacts.execute.file`. A `null` tail adds nothing.
  Core's `EXECUTE_TAIL`, or the workspace rule that replaces it, is the only
  author of that text: it carries the coverage report, the `Deferred to finish`
  obligation, the context-hygiene rules and the gate, exactly as a supervised worker receives them. Its
  clause about passing `--report-path` on `worker_done` applies only to an
  Orca-dispatched session. `gw work advance` refuses `no-gate-receipt` without
  a satisfying receipt, and `no-gate-configured` when the repository declares
  no `gate.full`; surface either refusal to the user and never pass
  `--skip-gate` on your own. Unchecked coverage lines need no instruction: the
  `execute -> finish` advance records them as finish obligations, and the
  finish brief's `## Carried context` block lists them.
- **Returned execute.** When `carried_context.slots.execute_return` has lines, the item came back from finish: an existing coverage file is not evidence that execute is done. Implement the returned rows (reading the canonical plan it names) before advancing; the `execute -> finish` advance refuses `return-evidence-missing`, `return-evidence-stale`, `return-evidence-incomplete` or `return-plan-changed` until the returned section is reported against the current plan.
- **Stage directives (riders).** Look `action.skill` up in the rider table
  below, keyed on its **last segment** — the part after the colon in a qualified
  `superpowers:brainstorming`. If a rider exists, open
  `references/brief-riders.md`, find the matching `## Rider: <name>` section, and
  inline its **Rider** block into the brief **verbatim**, under a
  `## Stage directives` heading. A rider is not a summary and not optional: the
  stage skill is stock and cannot be patched, so the rider text *is* the
  behavior. If `action.skill` has no rider, add nothing.

  Substitute `<workspace>` with the resolved absolute workspace path and
  `<work-path>` with the item's canonical path. Where a section documents a
  **Conditional clause**, apply its condition against the item's frontmatter and
  omit the clause when the condition does not hold.

  The STOP lines live in this table too. Omitting one lets the stage skill
  self-chain into the next stage, collapsing two stages into one session.

| Skill | Stage | Carries |
|---|---|---|
| `brainstorming` | design | `--project-dir <workspace>` for the visual companion, never-skip and never-build lines, plus the spec STOP line |
| `systematic-debugging` | design (bug) | A self-sufficient stop before stock Phase 4 (implementation) |
| `writing-plans` | plan | A self-sufficient Execution-Handoff stop |
| `planning-epics` | plan (epic) | Its STOP line |
| `subagent-driven-development` | execute | Positive authorization + mandatory isolation |
| `test-driven-development` | execute | Positive authorization + mandatory isolation |
| `finishing-a-development-branch` | finish | Merge target, on-target confirmation, and explicit outcome report |

  `reconciling-spec`, `epic-design` and `finishing-relay` have no rider — they
  are ours and carry their behavior in their own files. Whether any other stage
  needs a rider is decided by one question, asked of the stock skill: does it
  run past the stage boundary?

The stock skills honor user-preference path overrides; they stay unmodified.

### 4. Verify the artifact

When `artifact.path` is set, check the file exists after the stage completes.
The brief names `artifact.path` and the routing hook points the stock
brainstorming and writing-plans skills at it, so the file should already be
there. If the skill instead wrote elsewhere, move the file to `artifact.path`
and say so.

**Execute-stage coverage (step 4).** For an execute stage, also read the file
at `artifacts.execute.path` (from step 1's `gw work next` JSON) back. Absent →
note it and continue; the obligation is reported, not enforced. Present → show
its lines as-is, and if any line is `- [ ]` (a marker scan, not comprehension)
ask the user whether to stay in `execute` rather than advance; on *stay*, do not
run step 5. The unattended equivalent is `auto-drive` §4.1's Coverage read.

When `carried_context.slots.execute_return` has lines, read the coverage location that block names and verify its current `## Returned scope <id>` section too. Keep the heading and row ids, report every row `- [x]` or `- [ ]` with a one-line justification, and set `Report state: reported`. A missing or older report does not satisfy the return; completion enforces the current returned section even when the original design coverage is fully checked.

### 5. Advance

For a finish dispatch, include the complete `next.finish_targets` list in
both the attended brief and relay brief: `repo.name`, `worktree`, `source_branch`,
`target_branch` and `target_worktree` for every entry. Require test results and an integration
choice for the entire set. The outcome rows below apply only after **every**
target has verified integration evidence and green merged-result checks.
Record that evidence as the workflow-owned finish receipt; missing evidence,
a conflict or a failed check holds the entire stage. Advance exactly once,
never once per repository. Preserve Release date requirements. PR, hold/keep
and discard never resolve. The relay owns its one advance; attended workflow
owns its one advance after the stock finishing skill returns.

For non-finish stages and satisfied gates, run `gw work advance <work-path> --from <expected-phase>`
with whatever flags the stage produced (`--effort` if the command demands it).
A same-phase completion (`--from plan` landing at `plan`) is normal for a plan-stage reconcile: it re-stamps the spec baseline, and the next `gw work next` dispatches writing-plans.
Never pass `--worktree` or `--branch`: placement is computed, not stored.

**Gate refusals.** The `execute -> finish` advance fails closed. It refuses with `no-affects`, `no-repo`, `worktree-missing`, `git-unavailable`, `uncommitted-work`, `range-unreadable`, `no-commits`, `no-affects-touched`, `no-gate-receipt`, `no-gate-configured`, `units-invalid` or `units-command-failed`, and its `refusal.detail` says what is missing. Fix the cause when you can (commit the work, restore the worktree, configure `toolchain.git`, run `gw work gate run <work-path>` and `gw work gate wait <work-path>` for `no-gate-receipt`, configure `repositories.<name>.gate.full` for `no-gate-configured`, repair the repository's `gate.units` manifest command for `units-invalid` / `units-command-failed` (its `refusal.detail` carries the validation message or the command's stderr tail)) and advance again. Only a human may bypass one: in an attended session, show the refusal and ask the user whether to bypass exactly that code; on a yes, run `gw work advance <work-path> --from execute --skip-gate <code> --reason "<their reason>" --actor <their handle>`, which records an answered decision in the ledger. A supervised worker must never pass `--skip-gate`: it sends `worker_done --outcome failed` with subject `gate refused: <code>` and the refusal detail in its body, and stops.

**Returned-scope refusals.** `return-evidence-missing`, `return-evidence-stale`, `return-evidence-incomplete`, `return-plan-changed` and `return-metadata-invalid` are non-bypassable. Fix the report or return again; never `--skip-gate`.

**Schema drift.** Any advance refuses `schema-drift` when the workspace's installed work schemas differ from the packaged ones; its detail names each file. It is not a gate code and `--skip-gate` cannot bypass it. Preview with `gw config sync --schemas --workspace <workspace>`, and apply with `--apply` (add `--force` only after a human reviewed the diff of an edited or unrecorded copy). A supervised worker does not refresh: it sends `worker_done --outcome failed` with subject `advance refused: schema-drift` and the detail in its body.

**Finish outcomes: only a verified integration resolves.** Apply this table
for every item type, using the attended rider's outcome line or relay's result:

| Stage | Outcome | Step 5 does |
|---|---|---|
| Attended finish | `merge` (a successful `gw work integrate` by any strategy, tests green on the merged result) | `gw work advance <work-path> --from finish --resolved-in <merge commit SHA>` |
| Attended finish | `confirm` (commits already on the merge target) | `gw work advance <work-path> --from finish --resolved-in <HEAD SHA>` |
| Attended finish | `pr`, `keep`, `discard`, `none` | **No advance** — stay at `phase: finish` and use step 6's held-item hand-off. |
| `gw:finishing-relay` | Any | **No advance** — relay R5 already settled the item: `merge` advanced; `pr`/`hold`/`discard` held. |

If the attended outcome line is missing or ambiguous, treat it as `none`.
Failing tests, stopping, or making no choice also means `none`. A `merge` or
`confirm` without its verified SHA is incomplete evidence: hold as `none`.
Never infer integration from a PR URL or advance on an inferred integration.

Do not double-advance relay `merge`. To decide whether **Terminal handling**
applies after that outcome, re-run `gw work next <work-path> --json` to check
the resulting state. Every held finish outcome skips Terminal handling and
uses step 6's held-item hand-off.

**Finish cleanup (attended).** After a `merge` or `confirm` advance that
lands the item at `phase: done` / `work_status: resolved`, and before
Terminal handling, run the cleanup plan with this session's cwd and execute
it per `<plugin>/skills/finishing-relay/references/finish-cleanup.md`:

```bash
uv run --package gw-pipeline python <plugin>/skills/finishing-relay/references/finish-receipt.py cleanup <work-path> --workspace <workspace> --runner-cwd "$PWD"
```

Print the `command` of any `deferred` row for the user to run from another directory; never run it from inside the worktree it removes.
Held outcomes run no cleanup. The relay row stays "no advance" and adds nothing here: relay R5
already cleaned up, and the coordinator removed its deferred worktree.

Report lint findings from any advance — they are the item's health check,
not noise. If the command refuses with `refusal.reason` `effort-required`, ask
the user to size
the item as in step 1 — never pick an effort yourself — then retry with the
same captured expectation. A phase-mismatch stops the action for replanning.

If the advance lands the item at `phase: done` and `work_status: resolved`, run
**Terminal handling** (below) instead of the step 6 hand-off.

### 6. Hand off

Before the phase line, list the filed or named finding paths, or say there were none.
A dispatched worker also names every path in its `worker_done --body`.

End with: "Phase advanced to `<phase>`. Clear context (`/clear`) and run
`/gw:workflow <work-path>` to continue."

**Held-item hand-off.** Include the same findings list (or say there were none).
For any no-advance finish outcome, attended or relay,
say instead: "`<work-path>` stays at `phase: finish`
(outcome: `<pr|keep|hold|discard|none>`; merge target: `<merge target>`).
Once the work is integrated into `<merge target>` — for a PR, after it merges —
clear context (`/clear`) and run `/gw:workflow <work-path>`, then choose merge
when off target (a no-op if it already landed), or confirm when already on
target. For a discard, set
`work_status: wontfix` instead."

(For a discard, make that edit by following `references/editing-work-items.md`.)

Use the target resolved by the attended rider or supplied to relay. A later
attended merge may be a no-op if the PR already landed; no PR discovery or
vault-recorded PR URL is required.

(Items that have reached a terminal state are handled by **Terminal handling**
below, not this hand-off.)

### Terminal handling

Include the same findings list (or say there were none) in the terminal hand-off
and, for a dispatched worker, in its `worker_done --body`.

Run this when an item has reached a terminal state — either `gw work advance`
just landed it at `phase: done` / `work_status: resolved` (step 5), or `gw work next`
reported a terminal-status / `phase=done` blocker (step 1). This is post-pipeline
cleanup, not a pipeline stage — run it inline (it does not get its own fresh
context window).

1. **Ingest the whole tree, once, at its root.** A work item's tree is ingested as one Source by `/gw:ingest <work-path>` on its top-level item, so what to do depends on where the item sits and how it ended:
   - **The item has a parent** (its canonical path contains a `/children/` segment): announce "ingest deferred to `<root path>`", where `<root path>` is the canonical path up to the first `/children/`, and do nothing else. This holds for any terminal status; the root's own terminal handling, or `gw work ingest-queue` if the root is resolved some other way, picks the tree up.
   - **The item is top-level and `resolved`**: first check whether the tree is already ingested, because Terminal handling also runs when `gw work next` reports an item that finished earlier. Run `gw work ingest-queue --json`; if no `pending` entry has the item's `path`, the tree is already ingested (by a `work-item` Source, or by a legacy Source of the root's design spec, which the queue also counts as done). Announce "already ingested (`<Source>`)", naming the brief's `existing_source` from `gw work ingest-brief <work-path> --json` (or "a legacy design Source" when that is null), and skip the ingest. Otherwise dispatch the ingest skill (`gw:ingest`) inline with the item's canonical path, as `/gw:ingest <work-path>`. The ingestor reads `gw work ingest-brief`, runs its own confirmation dialog, and writes one `work-item` Source for the item and every descendant; a refusal from the brief (for example `descendants-open`) is reported and the ingest skipped. The Source stays under `sources/` until its key claims drain, and then the drain sweep (`gw wiki archive` with no target) archives it.
   - **The item is top-level and `wontfix` or `superseded`**: announce "no ingest for a discarded item". If `gw work ingest-queue` lists it (at least one descendant resolved), say that a manual `/gw:ingest <work-path>` is available for the resolved part of the tree; do not run it.

2. **Point at archiving; never offer it (any terminal status).** Say that
   `<work-path>` stays in `work/` and can be archived later, from a fresh
   session, with `/gw:archive <work-path>`.
   `/gw:archive` runs `gw work archive`, which also deletes the item's merged branches through `gw work place --prune`.
   This skill never runs `/gw:archive`.

### Detaching a child

When `gw work advance <work-path>` refuses with `refusal.reason` `children-open`, either
finish the children (`gw next <work-path> --descend`) or explicitly move a
complete child subtree with `gw work reparent <child-path> --parent
<new-parent-path>` (or `--top-level` to make it a top-level item). Physical placement is ownership; do not add a hierarchy
field to frontmatter.

### Editing an item by hand

To change an existing item outside the pipeline's own writes — backfill
`affects`, retitle, re-size `effort`, discard as `wontfix`, supersede, repair a
wrong field — read `references/editing-work-items.md` first and follow its
mandatory procedure (`updated:`, `gw work regen-index` when the title, status or
phase changed, then `gw work lint`). There is no `gw work edit` verb.

## Finish receipt verification and recovery

Before presenting the integration choice, state each code target's default strategy. `gw work integrate` performs every code-repository integration and records a receipt whose verification matches its strategy: `ff` proves the target now contains the source commit itself, `merge` proves a merge commit whose parents are the pre-merge target and the source, and `squash` proves a single-parent commit on the pre-merge target whose tree equals Git's merge of the source into it. An integration gw cannot verify (a rebase, a squash made elsewhere, a PR merged upstream) is never forced through. Hold, and route it to the human, who may record it with `gw work accept-integration <work-path> --repo <name> --evidence <sha> --reason "<why>" --by <human> --apply` (attested evidence, marked `accepted`). Workers never run `accept-integration` and never hand-advance.

Resolve `<plugin>` to this installed plugin's absolute directory. Run the helper
with the orchestration runtime available: the commands below work from the source
workspace; from an external checkout add `--project <graph-works source root>`
to `uv run`, or use an installed interpreter containing gw-orchestrate
(or the complete gw CLI runtime). Never assume the worker's current directory is the Graph Works source checkout.

```bash
uv run --package gw-pipeline python <plugin>/skills/finishing-relay/references/finish-receipt.py inspect <work-path> --workspace <workspace>
uv run --package gw-orchestrate python <plugin>/skills/finishing-relay/references/finish-receipt.py record <work-path> --workspace <workspace> --repo <name>
uv run --package gw-pipeline python <plugin>/skills/finishing-relay/references/finish-receipt.py cleanup <work-path> --workspace <workspace> --runner-cwd <cwd>
```

Inspect before any integration. `gw work integrate` records code targets itself.
`record` commits the receipt itself; do not commit the workspace.
`record` derives commit evidence itself; never hand-author completion
claims. Preserve source branches and worktrees until the item resolves: the
cleanup plan, run only after the resolved advance, is the only thing that
ends that preservation.

If a later repository fails, hold the entire finish and report already verified
entries. If a merge succeeded but receipt persistence failed, run `record` again:
it rediscovers the merge commit, fast-forward or squash in the target without another merge.
Inspection returns only currently verified entries; stale entries remain historical
receipt content and block completion until refreshed. A malformed receipt requires
repair, not replacement. No cross-repository atomicity is promised.

Run `inspect` again after recording every target. Only `complete: true` authorizes
the single final advance; use its `resolved_in` verbatim and
`gw work advance <work-path> --from finish --resolved-in <resolved_in>`
(with the required Release date when applicable). An incomplete inspection exits
nonzero and names blockers. No helper mode merges, advances or removes
anything; `cleanup` only prints the plan.
