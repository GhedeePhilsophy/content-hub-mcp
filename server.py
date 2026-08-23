#!/usr/bin/env python3
"""server.py — Content Hub MCP server.

Backs the Ghedee Content Hub Cowork workflow. Phase 1 exposes the Social Calendar
tools only (Blog Posts and Emails are planned). Runs over stdio: all human-readable
progress is written to stderr, and stdout is reserved for the MCP protocol.

Run locally (after `pip install -r requirements.txt`):
    python server.py

Every tool takes ``mode`` = 'dry-run' | 'mock' | 'live':
    dry-run  plan only — no Drive, no API, nothing written.
    mock     placeholder files; uploads + write-back routed to a SAFE mock
             destination and a *.mock.xlsx copy. Production is never touched.
    live     the real run (spends credits, writes to Drive + the working sheet).
"""

from __future__ import annotations

import sys

# Eager, deliberate: openpyxl pulls in numpy's C extension, and loading that DLL
# lazily from inside a tool call — i.e. on the running event loop — deadlocks on
# Windows/py3.14, hanging the server forever (the client sees a request timeout).
# Importing it here loads it during startup instead. Do not make this lazy.
import openpyxl  # noqa: F401

from mcp.server.fastmcp import FastMCP

from content_hub.core import config
from content_hub import social

config.load_dotenv()

mcp = FastMCP("ghedee-content-hub")


def _emit(msg: str, *, err: bool = False) -> None:
    # stdout is the MCP channel; progress must go to stderr.
    print(msg, file=sys.stderr)


@mcp.tool()
def social_generate_media(calendar_id: str, mode: str = "dry-run",
                          only: str | None = None,
                          image_model: str | None = None,
                          video_model: str | None = None,
                          video_duration: int | None = None) -> dict:
    """Generate the missing AI visuals for the LIVING Google Sheet's Draft rows, upload
    them to Google Drive, and write each Drive link / cost / model / notes back INTO THE
    LIVING SHEET in place (live mode) — no download/re-upload, so concurrent human edits
    aren't clobbered.

    Only rows with Status=Draft and Visual Type 'AI text-to-image' / 'AI text-to-video'
    are generated; a row is SKIPPED if its asset is already on Drive (delete the Drive
    file to force a regeneration). 'Recorded video of Wiah' rows are never generated.
    A failed row is marked 'Failed' in its asset-link cell with the reason in Notes.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        mode: 'dry-run' (plan + cost only, sheet untouched), 'mock' (safe rehearsal to a
            mock Drive dest + a local *.mock.xlsx), or 'live' (writes the live sheet).
        only: optionally limit to 'image' or 'video'.
        video_model / image_model: override the model for this run only (e.g. video
            'veo-3.1-fast-generate-preview', image 'gpt-image-2'); the model actually used
            is written to the sheet.
        video_duration: target video length in seconds; Veo chains extensions past 8s (to 30).

    Returns a per-row summary, links, costs, and (live) the count of cells updated.
    """
    return social.generate_media(calendar_id, mode=mode, only=only,
                                 image_model=image_model, video_model=video_model,
                                 video_duration=video_duration, emit=_emit)


@mcp.tool()
def social_audit_calendar(calendar_id: str, mode: str = "dry-run",
                          statuses: list[str] | None = None) -> dict:
    """Audit the LIVING Google Sheet's posts for compliance with the current per-platform,
    per-post-type standards (Instagram / Facebook / TikTok × Image Post / Video Post / Reel /
    Carousel). For each row it classifies the post type, downloads the real Drive asset and
    measures its ASPECT RATIO, RESOLUTION, and FILE SIZE, and checks the CAPTION length +
    hashtag count + fold — reporting PASS / WARN / FAIL per check against the canonical
    standards table (see content_hub/social/specs.py, verified periodically).

    Read-only w.r.t. assets: nothing is generated, moved, deleted, re-permissioned, or billed.
    Platform/format mismatches (e.g. a 16:9 video aimed at TikTok, a single image on TikTok,
    an Instagram feed video that will publish as a Reel) are reported as findings, not errors.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        mode: 'dry-run' (classify + caption checks only; assets NOT downloaded, sheet
            untouched), 'mock' (full read-only inspection — downloads + measures — but does
            NOT write to the sheet), or 'live' (inspect AND write each row's verdict into the
            'Audit Results' column). No credits are spent in any mode.
        statuses: optionally restrict to these statuses (e.g. ['Approved'] to check a round
            before export); omit to audit every row.

    Returns a summary tally (pass/warn/fail/n/a) and per-row findings (resolved post type,
    measured values, per-check verdicts + reasons, and any platform/format validity notes).
    """
    return social.audit_calendar(calendar_id, mode=mode,
                                 statuses=tuple(statuses) if statuses else None, emit=_emit)


@mcp.tool()
def social_create_calendar(calendar_id: str, replace: bool = False) -> dict:
    """Initialise a brand-new Social Calendar (call this to START a new calendar). Creates
    the Google Drive folder tree (the calendar folder + 00_Calendar & Docs, 02_AI Visuals/
    Images + /Video, 03_Carousels) and creates the LIVING Google Sheet as an empty, styled
    header-only shell in 00_Calendar & Docs. Cowork then fills it in directly with
    social_add_rows — there is no local file to hand back.

    calendar_id may be a quarter (e.g. 'Q3_2026'), a date range, or a single day — it is NOT
    required to be a quarter. Whatever it is, it becomes the Drive folder name verbatim.

    Args:
        calendar_id: the new calendar's id (a quarter, a date range, or a single day); this
            is used verbatim as the Drive folder name.
        replace: recreate an empty shell even if a live sheet already exists (trashes the old).

    Returns the folder name and the living sheet name/id/link.
    """
    from content_hub.social import sheet_ops
    return sheet_ops.create(calendar_id, replace=replace, emit=_emit)


@mcp.tool()
def social_build_preview(calendar_id: str, version: int | None = None,
                         no_cache: bool = False, publish: bool = True) -> dict:
    """Build a self-contained HTML review page of a Social Calendar's posts, each
    rendered as a mockup in its platform's chrome (Instagram / Facebook / TikTok),
    grouped by week, plus an Instagram profile-grid view. Reads the LIVING Google Sheet
    (current edits) when no version is given, or a versioned .xlsx snapshot otherwise;
    assets come from Drive, downscaled and inlined. Video posts show the first frame.
    Unless publish is False, the page is uploaded to 00_Calendar & Docs as
    Ghedee_Social_Calendar_<id>_preview.html.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        version: a snapshot version (e.g. 8); omit to read the live sheet.
        no_cache: re-download and re-encode every asset, ignoring the thumbnail cache.
        publish: also upload the HTML next to the calendar on Drive (default True).

    Returns the output path, the Drive link, and post/week/image counts.
    """
    from content_hub.social import preview
    return preview.build_preview(calendar_id, version,
                                 no_cache=no_cache, publish=publish, emit=_emit)


@mcp.tool()
def social_export_calendar(calendar_id: str, target: str = "metricool",
                           statuses: list[str] | None = None,
                           schedule: bool = False, out_path: str | None = None,
                           link_style: str | None = None) -> dict:
    """Write a scheduler's bulk-import file from the LIVING Google Sheet — currently
    Metricool's CSV. Exports only rows whose Status says they're finished (Approved by
    default), resolving each row's Drive asset into a URL the scheduler can actually
    fetch and expanding a carousel's Drive folder into its slides in order. A row with
    no asset, or a carousel whose folder disagrees with its Slides count, is skipped and
    reported in warnings rather than exported broken.

    Posts are written as scheduler DRAFTS unless schedule=True, so an import can never
    auto-publish before a human confirms the media previews resolve.

    The exported media URLs only work while the Drive files stay link-shared; this tool
    never changes Drive permissions. Times are exported exactly as authored in
    Time (PT) — the destination account's timezone must be Pacific.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        target: which scheduler to write for (default 'metricool').
        statuses: statuses to export (default ['Approved']); add 'Draft' to include
            rows Wiah has not approved.
        schedule: import as live scheduled posts instead of drafts (default False).
        out_path: override the output path.
        link_style: Drive URL form for the media columns — 'share' (canonical share
            link), 'download' (direct bytes), 'lh3' (CDN; serves a poster JPEG for
            video, so avoid). Defaults to the target's own.

    Returns the output path, counts by platform and media kind, and any skip warnings.
    """
    from content_hub.social import exporters
    return exporters.export(
        calendar_id, target=target, out_path=out_path,
        statuses=tuple(statuses) if statuses else exporters.DEFAULT_STATUSES,
        schedule=schedule, link_style=link_style)


@mcp.tool()
def social_describe_calendar(calendar_id: str) -> dict:
    """Report the LIVING Google Sheet's SHAPE — its columns and its rows — without changing
    anything. CALL THIS BEFORE social_edit_calendar / social_add_rows when you are not
    certain of the sheet's exact column names or Row IDs: a guessed column name is rejected,
    and because those tools are all-or-nothing a single bad name discards the whole batch.

    Per column it returns the exact header text to pass as 'column', the canonical field, and
    whether it is writable — editable=false means an edit is refused, with 'why' naming the
    guardrail (Status is human-only; Generated Asset Link / Est. Cost / AI Model need
    force=true; the Row ID is allocated by the hub). Constrained columns also carry their
    'allowed_values'. Columns the hub keeps to itself are not listed at all.

    Per row it returns the Row ID (pass it verbatim as 'row_id'), its worksheet row, and the
    row's date / platform / format / visual type / status / headline, plus whether an asset
    link is already present.

    Args:
        calendar_id: e.g. 'Q3_2026'.

    Read-only — there is no 'mode' because nothing is written and nothing is spent.
    """
    from content_hub.social import edit_ops
    return edit_ops.describe(calendar_id, emit=_emit)


@mcp.tool()
def social_get_rows(calendar_id: str, row_ids: list[str] | None = None,
                    statuses: list[str] | None = None,
                    platforms: list[str] | None = None,
                    columns: list[str] | None = None,
                    limit: int = 25, offset: int = 0) -> dict:
    """Read rows of the LIVING Google Sheet back in FULL — every cell value, not the summary
    social_describe_calendar gives. Use it to read a post's real current copy before
    rewriting it (so an edit is an informed change, not a blind overwrite), or to pull a set
    of posts for review.

    Filters combine (AND); omit them all to walk the whole calendar:
      row_ids    exact Row IDs, case-insensitive. Ones that don't exist come back in
                 'not_found' rather than failing the call.
      statuses   e.g. ['Awaiting Asset', 'Draft'] — validated against the allowed statuses.
      platforms  e.g. ['Instagram'] — validated against the allowed platforms.
      columns    restrict the payload to these columns (header text or alias, e.g.
                 ['Caption', 'Prompt']); Row ID is always included. Omit for all columns
                 the hub exposes — internal ones are never returned.

    Captions and prompts are long, so results are PAGED: 'limit' defaults to 25 (max 200),
    'offset' walks the rest; 'total_matched' and 'has_more' tell you what remains. Rows come
    back in sheet order, each as {'row_id', 'row', 'cells': {header: value}}.

    An unknown column name or filter value is an error and NO rows are returned — a
    silently-ignored filter would hand you the wrong rows.

    Args:
        calendar_id: e.g. 'Q3_2026'.

    Read-only — there is no 'mode' because nothing is written and nothing is spent.
    """
    from content_hub.social import edit_ops
    return edit_ops.get_rows(calendar_id, row_ids=row_ids, statuses=statuses,
                             platforms=platforms, columns=columns,
                             limit=limit, offset=offset, emit=_emit)


@mcp.tool()
def social_edit_calendar(calendar_id: str, edits: list[dict], mode: str = "live",
                         force: bool = False) -> dict:
    """Edit cells of EXISTING rows in the LIVING Google Sheet in place — the direct
    alternative to download → modify → upload. Each edit names a row by its Row ID and a
    column by header name (or a known alias); only the named cells are written, so a
    teammate editing other cells at the same time is never clobbered.

    The whole batch is validated first: if ANY edit is invalid, NOTHING is written and the
    errors are returned (no half-applied edits).

    GUARDRAILS: 'Status' is NOT editable — approval is a human-only decision made in the
    sheet. The machine-owned columns (Generated Asset Link / Est. Cost / AI Model) are
    written by generate and are refused unless force=True. Platform / Format / Visual Type
    values are validated against their allowed dropdown values.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        edits: a list of {"row_id": "IG-014", "column": "Caption", "value": "New copy…"}.
            'column' accepts the header text or an alias (e.g. 'Headline' or 'Hook');
            'value' is written as USER_ENTERED (a URL becomes a link, a number stays numeric).
        mode: 'dry-run' previews the resolved cell writes without touching the sheet;
            'live' writes them. (No 'mock' — nothing is generated or spent, so dry-run is
            already the safe preview.)
        force: allow overwriting the machine-owned columns (default False).

    Returns the planned/written changes and any validation errors.
    """
    from content_hub.social import edit_ops
    return edit_ops.edit_rows(calendar_id, edits, mode=mode, force=force, emit=_emit)


@mcp.tool()
def social_add_rows(calendar_id: str, rows: list[dict], mode: str = "live") -> dict:
    """Append NEW rows to the LIVING Google Sheet in bulk — used to seed a fresh calendar
    (or add posts later) without the download/upload round-trip. Each row is a dict of
    column->value keyed by header name or alias. The batch is validated as a whole: if any
    row is invalid, nothing is written.

    DO NOT SUPPLY A ROW ID — it is allocated here and RETURNED TO YOU. Each row is given
    the next free '<PLAT>-<NNN>' for its platform (IG-014, TT-021, FB-005), so a
    recognised Platform is required on every row. Read the Row IDs out of the result;
    they are what social_edit_calendar / social_get_rows address rows by. The id is a
    label with no meaning encoded in it — never parse one, and never compose one.

    GUARDRAILS: new rows default to Status='Draft' (so generate will pick them up); an
    explicit Status may only be a working state (Draft / Awaiting Asset) — an approval state
    is refused. The machine-owned columns (Generated Asset Link / Est. Cost / AI Model) are
    filled by generate and can't be set here. Platform / Format / Visual Type are validated.

    Args:
        calendar_id: e.g. 'Q3_2026'.
        rows: a list of row dicts WITHOUT a Row ID, e.g.
            {"Date": "2026-08-01", "Platform": "Instagram", "Format": "Reel",
             "Headline": "…", "Caption": "…", "Visual Type": "AI text-to-video",
             "Prompt": "…"}.
        mode: 'dry-run' previews the rows, including the Row IDs they would be given,
            without writing; 'live' appends them.

    Returns the appended rows — each with its allocated 'row_id' — and any validation errors.
    """
    from content_hub.social import edit_ops
    return edit_ops.add_rows(calendar_id, rows, mode=mode, emit=_emit)


if __name__ == "__main__":
    mcp.run()
