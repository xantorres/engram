# Architecture

Engram is a small, layered Python package. Each layer has one job and depends
only on the layers beneath it.

```
cli/  mcp/        <- surfaces: a CLI and an MCP server
  |     |
recall/ bridge/   <- selection, ranking, context generation; promotion + review
  |     |
capture/ extract/ <- active remember + transcript harvest; pluggable extractor LLM
  |     |
       core/      <- schema, store, tiers, atomic write+undo, dedup, freshness
```

## Core (`core/`)

- **`schema.py`** defines `Memory` (the `memory.v1` model): one atomic fact plus
  provenance (`source`, `learned_by`, `confidence`, `project`), lifecycle
  (`status`, `last_verified`, `decay`), and the `risk_tier` that governs its
  write.
- **`store.py`** is the `Store` interface and the default `MarkdownStore`, which
  keeps everything as plain Markdown + YAML: a `memory.md` registry, an
  append-only `memory-log.md`, and a `queue/` of items awaiting review.
- **`tiers.py`** is the entire write-safety model: tier 1 auto-appends, tier 3
  edits require confirmation. Sensitive kinds and conflicts are always tier 3.
- **`atomic.py`** writes through a temp file + `os.replace`, snapshots the prior
  content for single-step undo, and appends an audit record.
- **`dedup.py`** decides duplicate vs conflict vs distinct. Facts about one
  subject are separated by the *direction* of their divergence: a restatement
  adds detail on one side, while a substitution leaves each side holding a word
  the other lacks and nothing distinctive shared. Divergent "precision tokens"
  (ids, dates, money) force a conflict at a lower overlap. It also owns the
  anchor test — the longest distinctive non-marker token two facts share — which
  is what proves they are talking about the same thing.
- **`screen.py`** is the capture gate: it turns away trivia, credentials, and
  facts already in the store before anything is written.
- **`supersede.py`** decides when a fact retires one already in recall, on three
  narrow signals: a diverging value, two facts claiming one exclusive role, and
  an explicit removal ("uninstalled", "no longer"). Each is read against the
  clause that makes the claim and needs a shared *subject*, not a shared frame
  word. A removal is read inside its own sentence: in a relative clause ("a
  host that no longer exists") it speaks for the noun phrase that clause
  describes and what follows, not for the words before it. One that opens a
  sentence without naming its subject ("It was removed") speaks for everything
  the sentence before names; after a comma it reaches back for nothing. Quoted
  as code (`@deprecated`) it names a tag and reports nothing gone.
  Capture only ever proposes — promotion applies — and a single fact may
  retire at most `MAX_SUPERSEDES` others; anything larger is held back for
  `health.doctor` to report. Every retirement records its superseder, when and
  why, which is what `review.restore()` reverses.
- **`freshness.py`** parses decay horizons and decides staleness.
- **`gc.py`** is the retention sweep: prune `.bak`, rotate the audit log and
  delete rotated archives past `gc.audit_archive_keep_days`, archive rejected
  and long-stale facts, and re-dedup the promoted set. Without it a store grows
  without bound — undo history outweighs the memory it protects by orders of
  magnitude within weeks.

## Capture (`capture/`, `extract/`)

Two paths feed the same store:

- **Active:** an agent calls `remember(fact, kind)`; it lands as a pending
  candidate.
- **Passive harvest:** a per-harness reader flattens a session transcript to
  text, and the configured extractor (any OpenAI-compatible endpoint) returns
  candidate facts as strict JSON.

Harvested candidates pass a staging filter before they are stored: near
duplicates (against the store and the same batch) and trivia (bare paths,
identifier echoes, very short facts) are dropped, and each surviving fact is
attributed to its source project (`harness:<harness>:<project>`), so identical
fact text from different repos stays distinct.

The extractor is pluggable and local-first by default (LM Studio / Ollama).

## Bridge (`bridge/`)

`promote.plan()` reads pending candidates, dedups them against promoted
memories, classifies risk, and routes each: low-risk to the log, sensitive or
conflicting to the review queue. An optional `[bridge] kind_allowlist` widens
the auto-append path to chosen kinds (conflicts still queue); without it,
routing falls back to the tier model alone. `promote.apply()` does nothing
unless `autopromote` is on, so the bridge ships dark and is `--dry-run` by
default. `review.approve()` is a tier-3 write and is refused without explicit
confirm, and is where a proposed supersession is finally applied — the one point
a human has said the newcomer is true. `review.forget()` reverses a promotion:
the fact is marked rejected through the same atomic path, leaving an audit entry
and a working undo token. `review.restore()` reverses a retirement, clearing the
supersession fields and dropping the envelope that explained it.

## Recall (`recall/`)

`rank()` returns promoted, fresh memories ordered by relevance, optionally
narrowed to one project — a scoped recall keeps unscoped facts too, so a project
context still carries the user's universal preferences. `context.py` renders a
delimited memory block that can be refreshed in place inside an `AGENTS.md` or
`CLAUDE.md` file.

`refresh.py` rewrites those blocks whenever promoted state changes, so a
materialized block cannot drift behind the live MCP resource. See
[RECALL.md](RECALL.md) for which surface is computed and which is cached.

## Surfaces (`cli/`, `mcp/`)

The CLI and the FastMCP server are thin shells over the layers above. The MCP
server exposes just `remember` and `recall` as tools, plus `memory://recall` as
a resource, so any MCP client shares one store with a minimal context footprint.
Review and promotion stay CLI-only, since approving a sensitive memory is a
human action, not an agent's.
