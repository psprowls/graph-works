---
name: ingest
description: Use when the user says "ingest this", "add this spec/article/PR to the wiki", or invokes /gw:ingest <path> (a file, or a finished top-level work item's canonical path, which ingests the whole tree into one Source). Reads a source file from any path, proposes TL;DR and key claims, identifies which code entities and pages will be touched, flags contradictions with wiki or code, proposes ADRs when decisions are captured, and — after user confirmation — writes the source summary, links the relevant code entities via root-absolute markdown links, updates explanation/reference/ADR pages, regenerates the index, and logs the ingest.
---

# Ingest a source into the wiki

Ingest a new source (spec, PR, article, ticket, transcript) into the Code Wiki.

The flow: `gw ingest --source <path> --json` returns a brief (title guess, preview, suggested summary path, entity match) and writes nothing → read the source → discuss TL;DR and key claims with you → write a source summary → link relevant code entities via root-absolute markdown links and update explanation/reference/ADR pages → propose an ADR if the source captures a decision → flag contradictions → update `index.md` → append to `log.md`.

A typical ingest touches **5-15 vault pages**. You're in the loop.

## Usage

```
/gw:ingest <path>          # Claude Code
$ingest <path>                      # Codex
/gw:ingest ~/Downloads/auth-migration.md
/gw:ingest ~/Downloads/2026-04-react-19-blog.md
/gw:ingest ~/Downloads/842-healthkit-retry.md
/gw:ingest ~/Downloads/2026-04-arch-review.md
/gw:ingest work/feature-ingest-whole-work-item   # a finished work item: see Work-item mode
```

## Dispatch

Prefer running this skill's body in a forked sub-agent with the tool set
`Read, Write, Edit, Bash, Grep, Glob`. A typical ingest touches 5–15 vault
pages and reads the source in full; its output would flood a caller's context
if run inline.

On a harness without sub-agent dispatch, run it inline in the current
context — the body below is written to work either way.

## Role

You integrate a new source (spec, PR, article, ticket, transcript) into the `<workspace>/okf/` layer — writing a source summary, linking the relevant code entities via root-absolute markdown links, and updating explanation/reference/ADR pages — never editing entity pages (the scanner owns them); proposing ADRs for decisions; flagging contradictions with the code; updating the index and log. Spawned per-ingest.

## Inputs

- Path to a source file. Any filesystem path, or repo-relative for an in-repo doc (e.g. `docs/architecture.md`) passed directly to `/gw:ingest`.
- Or a work item's canonical path (`work/<item>`, with or without `okf/` and `.md`), which enters [Work-item mode](#work-item-mode).
- The current state of `<workspace>/okf/` (especially `index.md`)
- The repo's code (for contradiction checks)
- The workspace's `AGENTS.md` (and `.gw/conventions/frontmatter.md`) and `.gw/schema/Source.schema.json`

## Source kinds

`gw ingest` classifies the source kind from its content, not from a folder path. `source_kind` is a closed enum — see `.gw/schema/Source.schema.json` for the authoritative list: `spec`, `article`, `ticket`, `skill`, `doc`, `transcript`, `code-review`, `work-item`. (`skill` classifies but has no guidance-page flow of its own; it ingests like any other source.)

| Source kind | Typical touches |
|---|---|
| `spec` | Entity links + `docs/explanations/`/`docs/reference/` pages, or an ADR |
| `article` | Explanation or reference pages |
| `ticket` | Source summary; light entity touches |
| `transcript` | ADRs + entity links for relevant packages |
| `code-review` | Entity links for every package the review touched |
| `doc` | An in-repo `.md`, ingested by repo-relative path |
| `work-item` | A finished top-level work item's whole tree, ingested by [Work-item mode](#work-item-mode): explanation and reference pages, ADRs for late decisions, proposals for deferred work |

## Work-item mode

`/gw:ingest <work-path>` ingests a finished top-level work item and every descendant into one Source page. The goal is what the specs alone cannot say: what was actually built, decided along the way, deferred or dropped. A Source that only restates the specs has failed even if it is well formed.

### W1. Enter the mode

Run `gw work ingest-brief <arg> --json` first, for any argument. It writes nothing and exits 0 even on a refusal.

- `refusal` is `unknown-item` and `path` is `null`: the argument is not a work item. Leave this mode and run the [single-file workflow](#workflow) below.
- `refusal` is `unknown-item` and `path` is set: the argument is shaped like a work item but names none, live or archived (the brief already resolves an archive-free `work/<item>`, the form an `origin` uses, to `work/_archive/<item>`). Report `detail` and stop; never fall through to the single-file flow.
- `refusal` is `not-top-level`, `not-terminal`, `descendants-open` or `nothing-resolved`: report `refusal` and `detail`, plus `root` (for `not-top-level`, the item to ingest instead) or `open_paths` (for `descendants-open`), and stop. Never ingest a child on its own.
- `refusal` is `null`: continue. The payload carries `requested`, `path`, `root`, `origin`, `existing_source`, `merge_mode`, `suggested_summary_path` (never a page other than `existing_source`: when a legacy page already holds the plain path, the brief suffixes the slug `-2`, `-3`, …), `word_counts` (keyed by bundle-relative file path) and `manifest`. Each `manifest` node has `path`, `page`, `type`, `title`, `work_status`, `phase`, `archived`, `artifacts` (each `{source_id, resource}`) and `children`, recursively. The artifacts are the authored set only (`decisions`, `design`, `plan`, `execute-results`, `execute-coverage`, `finish-results`, `finish-receipt`); transcripts, guidance, asks, dispatch JSON and indexes are deliberately absent. Do not go looking for them.

### W2. Digest each item

- **A tree of one** (no `children`): read the item's `page` and each listed artifact directly.
- **A tree with children**: dispatch one sub-agent per manifest node, root included, all in parallel. Each reads only its node's `page` and listed artifacts and returns a digest in this outline, every line ending with the root-absolute path it came from (the artifact's `resource`, e.g. `(/work/<item>/references/00-decisions.md)`):
  - `Intended` — what the design and plan said would be built.
  - `Built` — what the execute results, coverage and finish results and receipt show was built, including where it differs from the intent.
  - `Decided (ledger ids)` — each decision with its ledger id (`D-003`) and the stage it was made in.
  - `Deferred or dropped` — unchecked coverage rows, `Deferred to finish` entries, follow-ups named in the page's Notes / log or the receipts, and the item's own `wontfix` / `superseded` status with its reason.
  - `Operational facts` — commands, config keys and file layouts as they landed.
- **No sub-agents on this harness**: digest the nodes sequentially and keep only each finished digest in context, not the artifacts it was drawn from.

### W3. Synthesize

Synthesize across the digests under exactly these five headings:

1. **Drift between intent and result** — where the spec said X and the results, coverage or receipt show Y; the claim states Y and notes the change.
2. **Decisions made after design** — ledger entries made in plan, execute or finish; each is an ADR candidate.
3. **Scope dropped or deferred** — recorded as "not built, and why".
4. **The cross-child picture** — for a tree with children, how the pieces fit, which no single child spec states; the strongest source of new Explanation pages.
5. **Shipped operational facts** — candidates for Reference and How-to pages.

Spot-check every drift claim against the code, as for any ingest; the code wins.

For each item under heading 3, check whether an open work item already covers it: the item's own Notes / log and its receipts usually name filed follow-ups; otherwise search `work/` by title and `affects`. If one does, the Source names its path. If none does, it becomes a proposed work item. A child that was deliberately closed `wontfix` is recorded as dropped scope and never re-proposed.

### W4. Discuss (user in the loop)

Present everything the single-file [step 3](#3-discuss-user-in-the-loop) requires (title, TL;DR, key claims, drain ledger, touched pages, contradictions, ADR candidates, and the REQUIRED **New pages** list), plus:

- **Proposed work items** — one bullet per uncovered deferred or dropped piece of work: kind (`Bug`, `TechDebt`, `TestGap`, `Feature` or `Spike`), title, one-line summary, `affects`. If none, state "Proposed work items: none."

**One confirmation covers all of it. Wait for it before writing.**

### W5. Write

Follow the single-file steps 4 to 11 and 13, with these differences:

- **Source page** at the brief's `suggested_summary_path`, with `source_kind: work-item`, `source_path:` the root's page in place (the brief's `manifest.page`), and `origin:` the brief's `origin` verbatim. Skip step 12: nothing is copied to `sources/references/`.
- **Entity links** (step 5): the work-item brief has no `entity_match`, so set `entity_uri:` to the primary entity linked under `## Touches`, or `null` when none stands out.
- **Key claims** are a flat numbered list. Tag each claim with its heading in bold (e.g. `1. **Drift between intent and result.** …`) rather than nesting claims under sub-headings, so the `drain:` ledger's ordinals stay well defined.
- **Every claim cites** the artifact it came from with a root-absolute link (`/work/<item>/references/03-execute-results.md`), per iron rule 6.
- **Proposed work items** the user confirmed are filed to the proposals ledger, one each, and never created directly:

  ```bash
  gw wiki proposal file --type <Bug|TechDebt|TestGap|Feature|Spike> --title "<proposal title>" \
    --id "<source-stem>" --resource "<source-page>" \
    --rationale "<why, and the affects paths>" --evidence "<claim>"
  ```

  Each proposal is identified by its `--type` and `--title` (the target page they name), so give every proposal its own title. `--id` and `--resource` are the citation of this ingest's Source, the same on every proposal it files: `<source-page>` is the Source page written above (the brief's `suggested_summary_path`, or `existing_source` in merge mode) and `<source-stem>` is that path's file stem.

  `/gw:proposals` later promotes an accepted one into a work item. This mode never runs `gw work file`. A work-type proposal writes no `drain:` entry: the claim it came from stays pending until a curated page lands it or the user drops it, so the W4 drain ledger says which. Declined proposals are simply not filed.
- **Merge mode** (`merge_mode: true`, i.e. `existing_source` is set): append a dated `## Re-ingest <date>` section to `existing_source` rather than writing a new page. A legacy Source whose `origin` is the root's design file is never a merge target; the brief already leaves `existing_source` null for it, and a new `work-item` Source is written beside it.

## Workflow

The single-file flow. Follow `../graph-works/references/ingest-workflow.md`. Summary:

### 1. Prep
```bash
gw ingest --source <path> --json
```

Returns these fields on `DocumentBrief` — `source_path`, `title`, `source_kind`, `slug`, `preview`, `word_count`, `binary`, `suggested_summary_path`, `merge_mode`, `entity_match` (`{uri, entity_filename}`), and `state_gate` (`{allowed, reason, head_commit}`, or `null` when no repo git state applies) — and writes nothing. (Workspace and repo are resolved by `gw`. Works for any filesystem path, staged or in-repo.)

### 2. Read the source
Use Read directly. PDF support for `.pdf`; vision for images. For a source read from inside the repo (`source_kind: doc`), the brief's `state_gate` object says whether the working tree was clean on the tracked branch at ingest time — use `state_gate.allowed`/`state_gate.reason` if you need to tell the user why drift-sensitive claims should be treated cautiously; there is no frontmatter field to stamp with it (see step 4).

### 3. Discuss (user in the loop)
Before writing:
- Title, authors, date, source kind
- 2-3 sentence TL;DR
- Key claims (3-7 bullets)
- **Drain ledger** — for each key claim, the curated entry it will land as
  (`/adrs/<page>.md#D<n>`, `/docs/explanations/<page>.md#C<n>`) or the reason it is
  dropped (`history`, `evidence`, `duplicate`, `superseded`)
- **Which code entities and pages you'll touch** — bulleted root-absolute markdown links
- **Any contradictions** — with other wiki pages OR with current code (spot-check the files the source mentions)
- Whether this source captures a decision worth an ADR
- **New pages** — REQUIRED enumeration: every NEW page this ingest would create
  (explanation/reference stubs, ADRs), one bullet each, e.g.
  `- NEW docs/explanations/<slug>.md — <one-line justification>`. If none, state
  "New pages: none." Your single confirmation covers exactly this list — never
  create a page that was not enumerated.

**Wait for confirmation before writing.**

If the user declines specific pages from the list, do not drop them — file each
declined page to the proposals ledger instead:

```bash
gw wiki proposal file --type <TypeName> --title "<title>" \
  --id "<YYYY-MM>-<slug>" --resource "sources/<YYYY-MM>-<slug>.md" \
  --rationale "<why>" --evidence "<claim>" [--evidence "<claim>" ...]
```

### 4. Write the source summary
`<workspace>/okf/sources/<YYYY-MM>-<slug>.md`. Required frontmatter per `.gw/schema/Source.schema.json`: `type: Source`, `title`, `description`, `source_path`. Also set `source_kind` (the classification — see below) and the `ingested` date. For every kind but `work-item`, `source_path` records the copy destination `sources/references/<YYYY-MM>-<slug>.<ext>` (step 12 copies the file there) — there is no in-repo-doc exception — and `origin:` frontmatter is the resolved absolute path of the original source file; this is what the autonomous pipeline stamps, and what future re-ingest duplicate-detection relies on. A `work-item` Source differs: its `source_path` is the root item's page in place (the brief's `manifest.page`) and its `origin` is the brief's `origin` — see [Work-item mode](#work-item-mode).

Also write a `drain:` ledger covering every top-level item under `## Key claims`,
numbered from 1 by position:

```yaml
drain:
  - claim: 1
    landed: [/adrs/2026-09-13-some-decision.md#D1]
  - claim: 2
    landed: [/docs/explanations/some-topic.md#C3, /adrs/2026-09-13-some-decision.md#D2]
  - claim: 3
    dropped: history
```

`landed` lists the root-absolute `<page>.md#<entry id>` of each `decisions:` /
`claims:` entry step 6 or 7 writes from this claim. `dropped` is one of `history`
(what happened, not what is true), `evidence` (supports another claim),
`duplicate` (restates another claim or an existing entry), `superseded` (no longer
true). Leave an item out only on purpose: it stays pending, and `gw wiki lint`
reports the Source as `sources.undrained`.

`source_kind` is a closed enum: `spec`, `article`, `ticket`, `skill`, `doc`, `transcript`, `code-review`, `work-item`. `work-item` is never classified by `gw ingest`; only [Work-item mode](#work-item-mode) sets it. `gw ingest` classifies from the source's content, not from a folder path. For in-repo docs and loose files, classify from the document's content; default to `doc` for in-repo docs. A PR or review-style source classifies as `code-review`.

Required section headings per `.gw/sections/Source.yaml`: `## TL;DR`, `## Key claims`, `## Touches`, `## Evidence / rationale`, `## Surprises / contradictions`, `## Decisions triggered`, `## Where it's cited in this wiki`. Additional sections are allowed.

Merge mode (page exists, per the brief's `merge_mode: true`): append a dated `## Re-ingest <date>` section at the bottom rather than overwriting the original summary.

### 5. Link the code entities (never edit entity pages)
For each code entity (package, app, dependency) the source touches, add a root-absolute markdown link — `[<name>](/code-graph/<repo>/entities/<kind-folder>/<name>.md)` — under the source summary's `## Touches` section. Entity pages are scanner-owned — **do not edit them**. The scanner regenerates each entity's reciprocal reference from these forward-links on the next `/gw:scan`. Set the source page's `entity_uri:` frontmatter to the primary/canonical entity's URI from `entity_match.uri` in the brief (or `null` if none).

### 6. Update explanation / reference / dependency pages
For each cross-cutting idea the source mentions: update the relevant `docs/explanations/` page's claims (why-shaped syntheses and reusable patterns both live there) or the relevant `docs/reference/` page's facts (what-is-true-of-a-thing), add a citation, or create a stub page in the appropriate Diátaxis lane — see `.gw/conventions/bundle.md`'s lane table for the full set (`docs/explanations/`, `docs/reference/`, `docs/how-tos/`, `docs/tutorials/`). Dependency pages are graph-derived at `code-graph/<repo>/entities/dependencies/<ecosystem>/*` and are scanner-owned — never hand-edited.

Every ADR, Explanation, Reference or HowTo page you create or update carries `about:`
(the scanner URIs of the entities step 5 linked that the page is about — copy each
verbatim from the `resource:` of that entity's code-graph page, or `repo:<org>/<repo>`
copied from the repository's own `code-graph/<repo>.md` page for a process page), and
an explanation carries `claims:`: add a `C<n>` entry for each claim this source adds
and revise any entry it changes. Entry rules are in
`skills/graph-works/references/page-formats.md` → **Curated-page claims**. Every
page that gains a `decisions:` or `claims:` entry from this source also gets a
`sources[]` entry `{id: <source stem>, resource: /sources/<YYYY-MM>-<slug>.md}` if
it lacks one, and a bullet under the Source's `## Where it's cited in this wiki`.
Lint reports a landed ref on a page that does not cite the Source as
`sources.drain-uncited`.

### 7. Capture ADRs for decisions
If the source proposes or documents a decision, the ADR must have appeared in
step 3's "New pages" list — consent comes from that single confirmation, not a
separate ask here. If confirmed: name it `adrs/<decision_date>-<slug>.md` (ADRs are
dated, never numbered), use the ADR template, link both ways. If the user declined it,
file it to the ledger via `gw wiki proposal file` (see step 3) instead of dropping it.

The new ADR carries `about:` (from the entities step 5 linked that the page is about) and `decisions:`, with 1–5
`D<n>` entries drawn from its `## Decision` section, one sentence each. The rules are in
`page-formats.md` → **Curated-page claims**. Lint reports a missing field at error.

### 8. Flag contradictions
Two kinds:
- **Vault↔vault** — add `> ⚠️ Contradiction:` callouts to both pages
- **Vault↔code** — note the code path and the conflicting vault claim

### 9. Update explanation/reference pages (optional)
If the source shifts a high-level synthesis, revise the relevant `docs/explanations/` or `docs/reference/` page and append a dated note under an additional section (e.g. `## Changelog`) — `additional_sections: true` on both schemas permits this. Don't rewrite history; append.

### 10. Update index
Command-layer ingest/scan flows update indexes automatically. If you edited wiki pages by hand, reconcile with `gw wiki index` rather than editing `index.md` yourself.

### 11. Log
Run `gw util log --op ingest --title "<title>" --detail "<touched pages and notable contradictions>"`
in the intended workspace. It appends a `- **ingest** <title> — <detail>` list item
under the day's `## YYYY-MM-DD` heading in `log.md`.

### 12. Copy the source material
The CLI's `claude_code` backend (the default) computes a brief and writes nothing — under it, you perform this copy yourself: copy the source material to `<workspace>/okf/sources/references/<YYYY-MM>-<slug>.<ext>` (Bash `cp`, or the Write tool for text). The original file, wherever it lives, is never moved or edited. If a copy already exists at that destination, replace it (re-ingest semantics; old versions are recoverable via workspace git). The source page's `source_path` frontmatter (step 4) must equal this copy destination. A `work-item` Source skips this step entirely, and its `source_path` is the root item's page instead: every artifact it cites is already bundle content and stays where it is.

### 13. Report
Bulleted markdown links to every touched page, plus contradictions flagged, ADRs
created, and the drain ledger (landed / dropped / pending counts).

## Rules

- The source may be any filesystem path — there is no staging layer it must live inside
- Source file contents are never edited — the ingestor copies the material to `<workspace>/okf/sources/references/`, leaving the original untouched (a `work-item` Source copies nothing; it cites the tree's artifacts in place)
- If a summary page exists, enters **merge mode** (appends a re-ingest section)
- **Links are root-absolute markdown links, not wikilinks.** `okf_io.LinkGraph` parses markdown links (`[text](/path.md)`) and cannot see a `[[wikilink]]` at all — see the workspace `AGENTS.md`'s iron rule 2.
- **In-repo docs are also read-only.** The doc lives in the repo and the LLM never edits it through this skill — the canonical version stays where it is.
- **Code is the source of truth.** Vault↔code contradictions get flagged; vault gets updated, not code.
- **Discuss before writing.**
- **Minimum 3 file touches per ingest** (source summary + index + log).
- **Cite aggressively.** Every claim on an explanation/reference page links to a source page or a code path.
- **Entity pages are scanner-owned.** Add root-absolute markdown links under `## Touches` on the source page; never edit entity pages.
- **Flag contradictions** on both sides.
- **Propose ADRs** for captured decisions — don't just bury them in a source summary.
- **Auto-discovery is `.md` only.** Direct `/gw:ingest <path>` works for any format `gw ingest` understands.

## Red flags

Stop and ask before proceeding if:
- The source is somewhere unexpected — not a readable file or directory the user named
- The source appears to duplicate an existing source exactly
- Ingesting would require deleting existing vault pages
- You detect >5 contradictions with the code (likely major drift — worth a separate conversation)

## Reference

→ `../graph-works/SKILL.md`
→ `../graph-works/references/ingest-workflow.md`
