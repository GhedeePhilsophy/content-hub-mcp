# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# AI-DLC Project Rules
See full development lifecycle guidelines in: ./aws-aidlc-rules/aws-aidlc-rules/core-workflow.md

## What this is

An MCP server (FastMCP over **stdio**) backing the **Content Hub** Cowork workflows for The Ghedee Centre. Three content types are planned (Blog Posts, Social Calendar, Emails); **only the Social Calendar workflow is built** — everything under `content_hub/social/`.

The canonical calendar is a **living Google Sheet** (`Ghedee_Social_Calendar_<id>`) that the team edits in place. The tools read and write that sheet directly over the Sheets API — there is **no local `.xlsx` round-trip**. See [README.md](README.md) for the full workflow narrative, the Drive folder layout, and the per-tool guardrails; this file is the orientation, the README is the reference.

## Commands

```powershell
python -m venv .venv && .venv\Scripts\Activate.ps1     # PowerShell
pip install -r requirements.txt
cp .env.example .env      # fill OPENAI_API_KEY (+ GEMINI_API_KEY for video) + SOCIAL_CALENDAR_ROOT_ID

python -m content_hub.cli auth      # one-time interactive Google OAuth → caches token.json
python server.py                    # run the MCP server over stdio

# CLI harness — same operations the MCP tools call, for manual dry/mock/live testing:
python -m content_hub.cli social create Q3_2026
python -m content_hub.cli social describe Q3_2026    # columns + rows; read-only, no mode
python -m content_hub.cli social get Q3_2026 --statuses "Awaiting Asset" --limit 5   # full cells
python -m content_hub.cli social add Q3_2026 @rows.json --mode dry-run
python -m content_hub.cli social edit Q3_2026 '[{"row_id":"IG-014","column":"Caption","value":"…"}]' --mode live
python -m content_hub.cli social generate Q3_2026 --mode dry-run    # dry-run | mock | live
python -m content_hub.cli social audit Q3_2026 --mode mock          # asset+caption compliance audit
python -m content_hub.cli social preview Q3_2026
python -m content_hub.cli social export Q3_2026 --target metricool  # or --target publer
```

Dev/test deps (property tests for the pure specs/audit logic) are separate:
`pip install -r requirements-dev.txt && pytest tests/`.

There is **no test suite** and no lint/build config — validate changes by running the CLI harness in `--mode dry-run` (plans + costs, touches nothing) or `--mode mock` (safe rehearsal to a mock Drive destination).

## The three modes (every tool + CLI command)

Every operation takes `mode`:
- **`dry-run`** — plan only. No Drive, no API/credits, nothing written.
- **`mock`** — placeholder files; uploads + write-back routed to a SAFE mock destination (`SOCIAL_CALENDAR_MOCK_ROOT_ID`, or a `_mock rehearsal` subfolder). Production is never touched.
- **`live`** — the real run: spends credits, writes to Drive + the living sheet.

`social_edit_calendar` / `social_add_rows` have no `mock` (nothing is generated or spent, so `dry-run` is already the safe preview). `social_describe_calendar` and `social_get_rows` have no `mode` at all — they only read: `describe` gives the sheet's **shape** (columns + rows) so a caller composes edits against the real header row instead of guessing; `get_rows` gives the **content** (every cell value, filtered + paged) so a rewrite is an informed change rather than a blind overwrite.

`social_audit_calendar` spends **nothing** in any mode (it only reads assets): `dry-run` classifies + checks captions without downloading; `mock` does the full read-only inspection (downloads + measures) but writes nothing; `live` also writes each row's verdict to **Audit Status** (PASS/WARN/FAIL, colour-coded green/yellow/red via a dropdown + conditional formatting) and the reasons to **Audit Note** (blank when PASS). It checks asset aspect/resolution/file-size/**video-duration**, caption length/hashtags/**links/placement/duplicates**, row **readiness** (Approved-but-not-ready), asset **link-sharing**, and duplicate assets. Reusing one asset across posts is **allowed** — it is only flagged when the sharers are on the **same platform** (the same feed would show it twice) or their **Visual Types disagree on the media kind** (an image post and a video post cannot share one file). The audit only *reports* — it never regenerates, moves, deletes, or re-permissions an asset.

## Architecture

The **common thread** across the planned content types — generate AI media, push to a Drive folder, pull back for Cowork — lives in `content_hub/core/` and is **content-agnostic**. Each content type is its own package on top; `social/` is the only one so far.

```
server.py                thin FastMCP tools (one per social_* operation), stdio
content_hub/
  core/                  ← content-agnostic primitives, reused by every workflow
    config.py            env / Google creds / paths / brand + model defaults
    media.py             generate images (OpenAI gpt-image-2) + video (Google Veo); cost table
    drive.py             push to a Drive folder / pull latest / exists-check
    sheets.py            Sheets API read/write
    google_auth.py       OAuth "as you" (credentials.json → token.json)
    textcard.py          on-image text overlay for carousel slides
  social/                ← workflow #1 (blog/ and email/ would be siblings)
    rules.py             calendar naming, id→folder, Drive layout; plan_visual (aspect via specs)
    specs.py             canonical per-platform × per-post-type standards (aspect/resolution/
                         file-size/caption/hashtag caps); single source of truth for BOTH
                         generation (plan_visual) and the audit — dated + sourced
    calendar.py          read sheet → jobs; write link/cost back
    workflow.py          orchestrator: generate → push → writeback
    sheet_ops.py         create the living sheet shell
    edit_ops.py          in-place cell edits + bulk row appends (schema-aware guardrails);
                         describe() reports the sheet's columns/rows (look before you write);
                         get_rows() reads rows back in full (filtered + paged)
    audit.py             compliance audit: measure real assets + captions vs specs; write
                         PASS/WARN/FAIL to Audit Status (colour-coded) + reasons to Audit Note (live)
    preview.py           the self-contained HTML review page + the IG/FB/TikTok feed
                         simulators (built browser-side by CLONING the review feed's media
                         nodes, so every asset is inlined exactly once — see below)
    exporters/           scheduler bulk-import files (registry: metricool, publer)
  cli.py                 manual dry/mock/live harness for the same operations
tests/                   property tests (pytest+hypothesis) for the pure specs/audit logic
```

**Adding a workflow** = a new package (e.g. `blog/`) that parses its own input format and defines its own Drive layout, reusing `core.media` + `core.drive` + `core.sheets`. **Adding a scheduler export** = a module in `exporters/` exposing `NAME`, `EXTENSION`, and `write(posts, out, **opts)`; it receives fully-resolved `Post` objects and never touches Drive or the sheet.

## Non-negotiable invariants

- **stdout is the MCP protocol channel.** The `core` engine must never write to stdout and never call `sys.exit`. All human-readable progress goes to **stderr** (tools pass an `emit` callback); tools return structured dicts.
- **`Asset Slug` is the asset's key, the Row ID is the sheet's.** The Drive existence check matches a file named exactly `{Asset Slug}.{ext}` (carousel: a folder named exactly `{Asset Slug}`). The name is **tracked in the sheet**, not derived at run time, so editing a headline or a Row ID never orphans a generated file. One asset = one file: **no `_v1` suffix** (`core.media` has no revision series — nothing ever used it). **Idempotency:** deleting the Drive file (or a carousel's folder) is how you request a regeneration.
- **Identity is allocated by the hub, never by a caller.** `add_rows` assigns each new row the next free `<PLAT>-<NNN>` Row ID (`IG-014`, `TT-021`) and **returns it** — supplying one is an error, so a recognised `Platform` is required per row; `edit` refuses to change it. The Row ID is a label with nothing time-bound or format-bound in it (date lives in `Date`, Reel-ness in `Format`) and **no code parses one** — legacy date-first ids (`27JUL-IG-01`) still work as keys, and don't rename those rows. The **Asset Slug is invisible to callers**: `add_rows` derives it, `generate` writes it back when blank, and it is stripped from `describe` and `get_rows` (`HIDDEN_FIELDS`) and refused by `edit` (`INTERNAL_FIELDS`).
- **Schema-aware guardrails** (this is why `edit`/`add` are tools, not a raw Sheets connector): `Status` is never editable (approval is a human-only decision in the sheet); new rows default to `Draft`; the machine-owned columns (Generated Asset Link / Est. Cost / AI Model) are written only by `generate` and are `force`-gated in `edit`, refused in `add`; Platform / Format / Visual Type are validated against allowed values. A whole batch is validated first — if any edit is invalid, **nothing** is written.
- **Kind + aspect ratio derive from `Visual Type`**, not from `Format` alone (see the table in README.md). `Recorded video of Wiah` rows are never AI-generated.
- **The preview page is ONE self-contained file, and assets are inlined exactly once.** The
  IG/FB/TikTok simulators emit **no image bytes**: each surface is built in the browser by
  `cloneNode`-ing a media element already in the review feed (a clone copies the `src`
  string, not the data). Rendering a new surface server-side would multiply a ~9 MB page.
  For the same reason the old "IG Grid" view was removed — it emitted a second, 340px
  encoding of every Instagram asset; it is now the simulator's Profile tab.
- **Export URL form depends on the scheduler** — whether it *fetches* bytes or *parses* a Drive share link. Metricool fetches (needs `download` style); Publer resolves share links. See the Drive media-URL table in README.md before touching `exporters/`. Exported assets must stay link-shared; the exporter never changes Drive permissions.

## Config & secrets

`config.py` reads `.env` (minimal built-in loader, no dependency) and resolves `REPO_ROOT` as the folder holding the `content_hub` package. Images use **OpenAI `gpt-image-2`** (`OPENAI_API_KEY`), video uses **Google Veo** (`GEMINI_API_KEY`) — a run only needs the key(s) for what it generates. Google rotates Veo `-preview` model names; on a video model-not-found error, update `DEFAULT_VIDEO_MODEL` in `core/config.py`. **Never commit** `credentials.json`, `token.json`, or `.env`.
