#!/usr/bin/env python3
"""cli — manual test harness for the Content Hub workflows.

Run the exact operations the MCP server exposes, from a terminal, so you can walk
each one through dry-run -> mock -> live before the server is deployed. Commands
are namespaced by workflow — ``<workflow> <operation>`` here mirrors the
``<workflow>_<operation>`` MCP tool name. Social is the only workflow so far;
blog and email register the same way later.

  python -m content_hub.cli auth                                    # one-time Drive consent
  python -m content_hub.cli social create   Q3_2026
  python -m content_hub.cli social add      Q3_2026 @rows.json --mode dry-run
  python -m content_hub.cli social edit     Q3_2026 @edits.json --mode live
  python -m content_hub.cli social generate Q3_2026 --mode dry-run
  python -m content_hub.cli social generate Q3_2026 --mode mock
  python -m content_hub.cli social generate Q3_2026 --mode live
  python -m content_hub.cli social export   Q3_2026 --target metricool

Everything lives on the LIVING Google Sheet — there is no local .xlsx round-trip.

Modes:
  dry-run  plan only. No Drive, no API, nothing written.
  mock     placeholder files; uploads + write-back go to a SAFE mock destination
           and a *.mock.xlsx copy. Production assets are never touched. (generate only.)
  live     the real thing (spends credits, writes to Drive + the working sheet).
"""

from __future__ import annotations

import argparse
import json
import sys

from .core import config
from . import social
from .social import exporters, preview, sheet_ops


def _print_result(res: dict) -> None:
    print(json.dumps(res, indent=2, ensure_ascii=False))


def _csv_arg(value: str | None) -> list[str] | None:
    """Split a comma-separated CLI filter into a list, or None when the flag was omitted
    (None means 'no filter' — an empty list would read as 'match nothing')."""
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()] or None


def _load_json_arg(value: str):
    """Parse a JSON CLI argument that is either inline JSON or ``@path`` to a .json file
    (used by `add`/`edit` for their list-of-dicts payloads)."""
    from pathlib import Path
    # utf-8-sig: tolerate the BOM a Windows editor (Notepad, PowerShell's Out-File) puts
    # at the head of a .json file; it decodes plain UTF-8 unchanged.
    text = Path(value[1:]).read_text(encoding="utf-8-sig") if value.startswith("@") else value
    return json.loads(text)


# --- auth (content-agnostic Drive consent) ---------------------------------
def _register_auth(workflows) -> None:
    p = workflows.add_parser(
        "auth", help="One-time Google Drive browser consent; caches token.json.")
    p.set_defaults(func=_do_auth)


def _do_auth(_args) -> dict:
    """Run the interactive OAuth flow once so headless runs (server, mock, live)
    can reuse the cached token."""
    from .core.drive import DriveClient
    DriveClient(config.credentials_path(), config.token_path(), allow_interactive=True)
    return {"action": "authorised", "token": str(config.token_path())}


# --- social workflow -------------------------------------------------------
def _register_social(workflows) -> None:
    p = workflows.add_parser("social", help="Social Calendar workflow.")
    ops = p.add_subparsers(dest="operation", required=True)

    g = ops.add_parser("generate", help="Generate AI visuals for the live sheet's Draft "
                       "rows and write links/cost/notes back into it in place.")
    g.add_argument("calendar_id", help="e.g. Q3_2026")
    g.add_argument("--mode", choices=["dry-run", "mock", "live"], default="dry-run")
    g.add_argument("--only", choices=["image", "video"], help="Limit to one media type.")
    g.add_argument("--video-model", help="Override the video model for this run "
                   "(e.g. veo-3.1-fast-generate-preview); the sheet is unchanged.")
    g.add_argument("--image-model", help="Override the image model for this run; "
                   "the sheet is unchanged.")
    g.add_argument("--video-duration", type=int, metavar="SECONDS",
                   help="Target video length in seconds (Veo chains extensions for "
                        ">8s, up to 30); the sheet is unchanged.")
    g.set_defaults(func=lambda a: social.generate_media(
        a.calendar_id, mode=a.mode, only=a.only, image_model=a.image_model,
        video_model=a.video_model, video_duration=a.video_duration))

    au = ops.add_parser("audit", help="Audit posts for asset (aspect/resolution/file-size) + "
                        "caption compliance vs. the current per-platform standards.")
    au.add_argument("calendar_id", help="e.g. Q3_2026")
    au.add_argument("--mode", choices=["dry-run", "mock", "live"], default="dry-run",
                    help="dry-run: classify + caption checks only (no download, no write). "
                         "mock: full read-only inspection, no write. live: inspect + write "
                         "verdicts into Audit Results.")
    au.add_argument("--statuses", default=None,
                    help="Comma-separated statuses to audit (default: all rows). "
                         "e.g. Approved to check a round before export.")
    au.set_defaults(func=lambda a: social.audit_calendar(
        a.calendar_id, mode=a.mode,
        statuses=tuple(s.strip() for s in a.statuses.split(",") if s.strip())
        if a.statuses else None))

    c = ops.add_parser("create", help="Initialise a new calendar: Drive folders + an empty "
                       "living Google Sheet shell (fill it with `add`).")
    c.add_argument("calendar_id", help="A quarter (Q3_2026), a date range, or a single day; "
                   "it is the Drive folder name.")
    c.add_argument("--replace", action="store_true",
                   help="Recreate an empty shell even if a live sheet exists (trashes the old).")
    c.set_defaults(func=lambda a: sheet_ops.create(a.calendar_id, replace=a.replace))

    de = ops.add_parser("describe", help="Show the live sheet's columns (which are editable) "
                        "and its rows (Row ID / status / …). Read-only; no mode.")
    de.add_argument("calendar_id")
    de.set_defaults(func=lambda a: social.describe(a.calendar_id))

    gr = ops.add_parser("get", help="Read rows back in full (every cell value). Filter by "
                        "Row ID / status / platform; paged. Read-only; no mode.")
    gr.add_argument("calendar_id")
    gr.add_argument("--row-ids", help="Comma-separated Row IDs, e.g. TT-021,IG-014.")
    gr.add_argument("--statuses", help="Comma-separated statuses, e.g. 'Awaiting Asset'.")
    gr.add_argument("--platforms", help="Comma-separated platforms, e.g. Instagram,Tiktok.")
    gr.add_argument("--columns", help="Comma-separated columns to return (header or alias); "
                                      "Row ID is always included. Omit for all.")
    gr.add_argument("--limit", type=int, default=25, help="Rows per page (max 200).")
    gr.add_argument("--offset", type=int, default=0, help="Skip this many matching rows.")
    gr.set_defaults(func=lambda a: social.get_rows(
        a.calendar_id, row_ids=_csv_arg(a.row_ids), statuses=_csv_arg(a.statuses),
        platforms=_csv_arg(a.platforms), columns=_csv_arg(a.columns),
        limit=a.limit, offset=a.offset))

    ad = ops.add_parser("add", help="Append new rows to the live sheet in bulk (each row "
                        "is a {header: value} dict; the Row ID is allocated and returned).")
    ad.add_argument("calendar_id")
    ad.add_argument("rows", help="Inline JSON list of row dicts (no Row ID — it is "
                                 "allocated per row), or @path to a .json file.")
    ad.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    ad.set_defaults(func=lambda a: social.add_rows(
        a.calendar_id, _load_json_arg(a.rows), mode=a.mode))

    ed = ops.add_parser("edit", help="Edit cells of existing rows in the live sheet "
                        "(each edit is {row_id, column, value}).")
    ed.add_argument("calendar_id")
    ed.add_argument("edits", help="Inline JSON list of edit dicts, or @path to a .json file.")
    ed.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    ed.add_argument("--force", action="store_true",
                    help="Allow overwriting the machine-owned columns (Generated Asset Link "
                         "/ Est. Cost / AI Model).")
    ed.set_defaults(func=lambda a: social.edit_rows(
        a.calendar_id, _load_json_arg(a.edits), mode=a.mode, force=a.force))

    p2 = ops.add_parser("preview", help="Build a self-contained HTML review page of the posts.")
    p2.add_argument("calendar_id")
    p2.add_argument("version", type=int, nargs="?", default=None,
                    help="Draft version to preview; omit to use the latest on Drive.")
    p2.add_argument("--out", help="Output .html path (default: alongside the calendar).")
    p2.add_argument("--no-cache", action="store_true",
                    help="Re-download and re-encode every asset (ignore the thumbnail cache).")
    p2.add_argument("--no-publish", action="store_true",
                    help="Build locally only; don't upload the HTML to Drive.")
    p2.set_defaults(func=lambda a: preview.build_preview(
        a.calendar_id, a.version, out_path=a.out,
        no_cache=a.no_cache, publish=not a.no_publish))

    x = ops.add_parser("export", help="Write a scheduler's bulk-import file "
                                      "(e.g. a Metricool CSV) from the live sheet.")
    x.add_argument("calendar_id")
    x.add_argument("--target", choices=sorted(exporters.TARGETS),
                   default="metricool", help="Which scheduler to write for.")
    x.add_argument("--out", help="Output path (default: generated/<id>/"
                                 "Ghedee_Social_Calendar_<id>_<target>.csv).")
    x.add_argument("--statuses", default=",".join(exporters.DEFAULT_STATUSES),
                   help="Comma-separated statuses to export (default: Approved). "
                        "Add Draft to include unapproved rows.")
    x.add_argument("--schedule", action="store_true",
                   help="Import as live scheduled posts. Default is to import as "
                        "DRAFTS so nothing can auto-publish.")
    x.add_argument("--template", help="Override the target's built-in column header "
                                      "with a CSV whose first row is the header.")
    x.add_argument("--link-style", choices=sorted(exporters.LINK_STYLES), default=None,
                   help="Drive URL form for the media columns (default: the target's "
                        "own). share=canonical share link, download=direct bytes, "
                        "lh3=CDN (serves a poster JPEG for video — avoid).")
    x.set_defaults(func=lambda a: exporters.export(
        a.calendar_id, target=a.target, out_path=a.out,
        statuses=tuple(s.strip() for s in a.statuses.split(",") if s.strip()),
        schedule=a.schedule, template=a.template, link_style=a.link_style))


def main(argv: list[str] | None = None) -> int:
    # Emit UTF-8 regardless of the console/redirect codepage (Windows defaults to cp1252,
    # which mangles the curly quotes / em-dashes in captions and audit notes).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    config.load_dotenv()
    ap = argparse.ArgumentParser(prog="content_hub.cli",
                                 description="Ghedee Content Hub workflows — manual runner.")
    workflows = ap.add_subparsers(dest="workflow", required=True)
    _register_auth(workflows)
    _register_social(workflows)
    # future: _register_blog(workflows), _register_email(workflows)

    args = ap.parse_args(argv)
    try:
        res = args.func(args)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    _print_result(res)
    return 1 if res.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
