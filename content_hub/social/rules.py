"""social.rules — the Social Calendar domain rules.

Everything here is specific to the social workflow (file naming, the Drive folder
layout, the calendar-row -> media-job mapping). Blog and email get their own
sibling rules modules. Pure/deterministic (no I/O) so it's unit-testable offline.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import specs
from ..core.config import REPO_ROOT


# --- filesystem + Drive roots ----------------------------------------------
def calendar_dir() -> Path:
    """Where local calendar .xlsx working copies live. Override with CALENDAR_DIR."""
    return Path(os.environ.get("CALENDAR_DIR") or REPO_ROOT)


def social_calendar_root_id() -> str | None:
    """Drive folder id of the evergreen 'Social Calendar' root (holds the calendars)."""
    return os.environ.get("SOCIAL_CALENDAR_ROOT_ID")


def social_calendar_mock_root_id() -> str | None:
    """Optional Drive folder id used as the root for --mock rehearsal uploads, so
    placeholder files never land in (or overwrite) the production calendar folders.
    If unset, mock uploads go to a '_mock rehearsal' subfolder under the calendar folder."""
    return os.environ.get("SOCIAL_CALENDAR_MOCK_ROOT_ID")


# --- calendar naming -------------------------------------------------------
CALENDAR_PREFIX = "Ghedee_Social_Calendar"


def calendar_filename(calendar_id: str, version: int) -> str:
    return f"{CALENDAR_PREFIX}_{calendar_id}_v{version}.xlsx"


# Ghedee_Social_Calendar_<id>_v<n>.xlsx  ->  (id, n)
_FILENAME_RE = re.compile(
    rf"^{re.escape(CALENDAR_PREFIX)}_(?P<id>.+)_v(?P<v>\d+)\.xlsx$", re.IGNORECASE
)


def parse_calendar_filename(name: str) -> tuple[str, int] | None:
    m = _FILENAME_RE.match(name)
    if not m:
        return None
    return m.group("id"), int(m.group("v"))


def calendar_folder(calendar_id: str) -> str:
    """The Drive subfolder (under the Social Calendar root) that holds this calendar.
    The folder is named by the Calendar ID verbatim — a quarter (``Q3_2026``), a date
    range, or a single day are all just folder names, with no derivation."""
    return calendar_id.strip()


# --- Drive asset structure (Ghedee Social Drive asset-structure doc) --------
SUBFOLDER_DOCS = "00_Calendar & Docs"
SUBFOLDER_WIAH_VIDEOS = ["01_Wiah Videos"]  # Wiah's recorded clips (copied, never generated)
SUBFOLDER_IMAGES = ["02_AI Visuals", "Images"]
SUBFOLDER_VIDEO = ["02_AI Visuals", "Video"]
SUBFOLDER_CAROUSELS = ["03_Carousels"]  # <group> is appended


# --- domain rules: calendar row -> media job -------------------------------
# Visual Type strings as they appear in the sheet's "Visual Type" column.
VT_IMAGE = "AI text-to-image"
VT_VIDEO = "AI text-to-video"
VT_CAROUSEL = "AI text-to-carousel"  # Format 'Carousel' rows use this Visual Type
VT_RECORDED = "Recorded video of Wiah"  # out of scope for generation


@dataclass(frozen=True)
class VisualPlan:
    """The resolved generation shape for one calendar row."""

    kind: str          # "image" | "video" | "carousel"
    aspect_ratio: str  # "1:1" | "3:4" | "16:9" ...
    generate: bool     # False for recorded / unrecognised -> skip, don't error
    reason: str = ""   # why it was skipped (when generate is False)
    recorded: bool = False  # Wiah's own clip: never AI-generated, only copied from a
    #                         Selected Asset into 01_Wiah Videos (kind stays "video")


def plan_visual(visual_type: str | None, fmt: str | None,
                platform: str | None = None) -> VisualPlan:
    """Resolve a row's Visual Type + Format (+ Platform) into what (and how) to generate.

    Rules (Social Calendar Cowork prompt, MEDIA GENERATION section):
      - AI text-to-carousel (Format 'Carousel') -> 4:5 carousel (multi-slide).
      - AI text-to-video -> single video; Format 'Reel' is vertical 9:16. A non-Reel
        'Post' video is 9:16 on Instagram/TikTok (neither has a landscape feed video)
        and 16:9 on Facebook — the one platform with a native landscape feed video.
      - AI text-to-image  -> 1:1 single image.
      - Recorded video of Wiah -> a video that is never AI-generated: it's copied
        from the Created Asset column into 01_Wiah Videos (kind 'video', recorded).
      - anything else -> skip (not generated here).

    The target aspect ratio is sourced from ``social.specs`` (the canonical per-platform,
    per-post-type table), so generation and the audit can never disagree. ``platform`` is
    optional and defaults to a legacy-preserving generic (non-Reel video -> 16:9) when
    blank/unrecognized. Visual Type is the primary key; the legacy 'AI text-to-image' +
    Format 'Carousel' combination is still accepted as a carousel for backward compatibility.
    """
    vt = (visual_type or "").strip()
    f = (fmt or "").strip().lower()
    is_reel = f == "reel"
    if vt == VT_CAROUSEL or (vt == VT_IMAGE and f == "carousel"):
        # 4:5 is Instagram's tallest feed/carousel ratio (also a valid TikTok Photo Mode
        # ratio). gpt-image-2 renders it natively (1024x1280), so no crop is needed.
        return VisualPlan(kind="carousel",
                          aspect_ratio=specs.target_aspect(platform, "carousel", is_reel),
                          generate=True)
    if vt == VT_VIDEO:
        return VisualPlan(kind="video",
                          aspect_ratio=specs.target_aspect(platform, "video", is_reel),
                          generate=True)
    if vt == VT_IMAGE:
        return VisualPlan(kind="image",
                          aspect_ratio=specs.target_aspect(platform, "image", is_reel),
                          generate=True)
    if vt == VT_RECORDED:
        # Not AI-generated (generate=False), but a real video asset when a Selected
        # Asset is provided — the calendar reader gates it on that link.
        return VisualPlan(kind="video", aspect_ratio="9:16", generate=False,
                          recorded=True,
                          reason="recorded clip — awaiting a Selected Asset (no film yet)")
    return VisualPlan(kind="skip", aspect_ratio="", generate=False,
                      reason=f"unrecognised Visual Type {vt!r}")


PLATFORM_SHORT = {"instagram": "IG", "tiktok": "TT", "facebook": "FB"}


def platform_short(platform: str | None) -> str:
    """Short platform code for the filename stem, read from the Platform column.

    The Row ID is never parsed. It is an opaque key — its `IG-014` spelling is
    for humans reading the sheet, while Platform is the validated column that
    already drives the specs, so deriving the code from the ID as well would be
    two sources of truth free to disagree.

    The filename's platform segment is cosmetic in any case: the Drive existence
    check keys on the `{RowID}_` prefix alone, so a code that resolves
    differently than it once did never orphans an already-generated asset.
    """
    return PLATFORM_SHORT.get(specs.norm_platform(platform), "GEN")


# --- Row ID allocation ------------------------------------------------------
# A Row ID is a label the hub hands out, never something a caller composes:
# '<PLAT>-<NNN>', a platform code plus a zero-padded per-platform counter.
ROW_ID_DIGITS = 3
_ROW_ID_RE = re.compile(r"^([A-Za-z]+)-(\d+)$")


def parse_row_id(row_id: str | None) -> tuple[str, int] | None:
    """'IG-014' -> ('IG', 14). None for anything not in the allocated form — which is
    how a legacy id like '07-27-IG-01' stays untouched and out of the counter."""
    m = _ROW_ID_RE.match(str(row_id or "").strip())
    return (m.group(1).upper(), int(m.group(2))) if m else None


def next_row_id(platform: str | None, taken) -> str:
    """The next free Row ID for ``platform``, given every id already in the calendar.

    Counts per platform and never reuses a number: it resumes above the highest
    allocated id for that code, then steps past anything already present (a legacy id
    that happens to collide, say). ``taken`` is matched case-insensitively.
    """
    code = platform_short(platform)
    used = {str(t).strip().lower() for t in taken}
    highest = 0
    for rid in taken:
        parsed = parse_row_id(rid)
        if parsed and parsed[0] == code:
            highest = max(highest, parsed[1])
    n = highest + 1
    while f"{code}-{n:0{ROW_ID_DIGITS}d}".lower() in used:
        n += 1
    return f"{code}-{n:0{ROW_ID_DIGITS}d}"


# --- the Asset Slug: a row's filename stem, tracked in the sheet -----------
# Letters, digits, '-' and '_', starting on an alphanumeric. Dots are deliberately
# excluded: the Drive existence check looks for "{slug}." so that it matches any
# extension, and that is only unambiguous while no slug can itself contain a dot.
_ASSET_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
ASSET_SLUG_MAX = 120  # Drive's limit is far higher; this keeps names workable


def asset_slug(row_id: str, platform: str | None, text: str) -> str:
    """The default Asset Slug for a row: ``{RowID}_{PLAT}_{Headline-Slug}``.

    e.g. ('IG-014', 'Instagram', 'The Universal Law of Creation')
         -> 'IG-014_IG_Universal-Law-Creation'

    Only a starting point: the slug is authored in the sheet, and once a row's asset
    exists on Drive the stored value — not this derivation — is what identifies it. So
    editing the headline afterwards never renames or orphans anything.

    Guaranteed to satisfy ``slug_error``: the Row ID is human-authored and may hold
    spaces or accents that are not filename-safe, so each component is cleaned and any
    component that cleans away to nothing is dropped rather than left as a stray '_'.
    """
    parts = [_slug_part(row_id), platform_short(platform), slugify(text)]
    return "_".join(p for p in parts if p)


def unique_slug(base: str, taken) -> str:
    """``base``, or the first free ``base-2`` / ``base-3`` … — two rows must never share
    a slug, since they would generate to the same Drive filename and overwrite one
    another. ``taken`` is matched case-insensitively."""
    used = {str(t).strip().lower() for t in taken}
    if base.lower() not in used:
        return base
    n = 2
    while f"{base}-{n}".lower() in used:
        n += 1
    return f"{base}-{n}"


def _slug_part(text: str) -> str:
    """One filename-safe slug component: runs of anything else collapse to '-'."""
    return _SLUG_RE.sub("-", str(text or "")).strip("-")


def slug_error(slug: str | None) -> str | None:
    """Why ``slug`` can't serve as a filename stem, or None when it's usable.

    Uniqueness is NOT checked here (it needs the whole calendar); edit_ops does that.
    """
    s = (slug or "").strip()
    if not s:
        return "Asset Slug is empty"
    if len(s) > ASSET_SLUG_MAX:
        return f"Asset Slug is {len(s)} characters; the limit is {ASSET_SLUG_MAX}"
    if not _ASSET_SLUG_RE.match(s):
        return (f"Asset Slug {s!r} must start with a letter or digit and use only "
                "letters, digits, '-' and '_' (it becomes a filename)")
    return None


_SLUG_RE = re.compile(r"[^A-Za-z0-9]+")


def slugify(text: str, max_words: int = 3) -> str:
    """Filename-safe short slug from a hook/pillar, e.g. 'The Universal Law of
    Creation' -> 'Universal-Law-Creation'. Purely cosmetic — the Row ID is the
    stable key the existence check keys on, so editing the hook never orphans
    an already-generated file."""
    words = [w for w in _SLUG_RE.split(text or "") if w]
    stop = {"the", "a", "an", "of", "and", "to", "for"}
    kept = [w for w in words if w.lower() not in stop][:max_words] or words[:max_words]
    return "-".join(kept) or "asset"
