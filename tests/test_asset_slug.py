"""Property + unit tests for the Asset Slug: the tracked filename stem that keys the
Drive existence check.

PBT = Partial: the pure pieces only — slug derivation and the filename-safety rules. The
sheet/Drive glue is validated with the CLI harness (`social generate --mode dry-run`).

Run:  pytest tests/test_asset_slug.py
"""

from __future__ import annotations

import pytest
from hypothesis import given, strategies as st

from content_hub.social import rules

PLATFORMS = ["Instagram", "Facebook", "Tiktok", "", None, "Threads"]


# --- derivation ------------------------------------------------------------
def test_asset_slug_has_the_conventional_shape():
    assert rules.asset_slug("IG-014", "Instagram", "The Universal Law of Creation") \
        == "IG-014_IG_Universal-Law-Creation"
    assert rules.asset_slug("TT-021", "Tiktok", "Silence Speaks") == "TT-021_TT_Silence-Speaks"


@given(row_id=st.text(alphabet=st.characters(whitelist_categories=("Lu", "Nd")),
                      min_size=1, max_size=8),
       platform=st.sampled_from(PLATFORMS),
       text=st.text(max_size=40))
def test_derived_slug_is_always_usable(row_id, platform, text):
    """Whatever the headline holds, the derived default must pass its own validator —
    otherwise a blank-celled row could never be generated."""
    assert rules.slug_error(rules.asset_slug(row_id, platform, text)) is None


# --- validation ------------------------------------------------------------
@pytest.mark.parametrize("good", [
    "IG-014_IG_Universal-Law-Creation", "a", "A1", "x_y-z", "TT-021_TT_Silence-Speaks",
])
def test_valid_slugs_are_accepted(good):
    assert rules.slug_error(good) is None


@pytest.mark.parametrize("bad,because", [
    ("", "empty"),
    ("   ", "blank"),
    (None, "missing"),
    ("has space", "spaces aren't filename-safe"),
    ("-leading", "must start alphanumeric"),
    ("_leading", "must start alphanumeric"),
    ("dot.ted", "a dot would break the '{slug}.' existence match"),
    ("sl/ash", "path separator"),
    ("back\\slash", "path separator"),
    ("a" * (rules.ASSET_SLUG_MAX + 1), "too long"),
])
def test_invalid_slugs_are_rejected(bad, because):
    assert rules.slug_error(bad) is not None, because


def test_dots_are_rejected_so_the_existence_match_stays_unambiguous():
    """The check looks for '{slug}.' to match any extension. That is only safe while no
    slug can contain a dot — otherwise 'a.b' would match the file 'a.b.png' AND make
    'a' + '.' a prefix of it."""
    assert rules.slug_error("a.b") is not None


@given(s=st.text(max_size=30))
def test_slug_error_is_total(s):
    rules.slug_error(s)


# --- uniqueness ------------------------------------------------------------
def test_unique_slug_suffixes_only_on_collision():
    assert rules.unique_slug("IG-001_IG_Hook", set()) == "IG-001_IG_Hook"
    assert rules.unique_slug("IG-001_IG_Hook", {"IG-001_IG_Hook"}) == "IG-001_IG_Hook-2"
    assert rules.unique_slug("IG-001_IG_Hook",
                             {"IG-001_IG_Hook", "IG-001_IG_Hook-2"}) == "IG-001_IG_Hook-3"


def test_unique_slug_is_case_insensitive():
    """Drive filenames that differ only in case are the same asset for our purposes."""
    assert rules.unique_slug("IG-001_IG_Hook", {"ig-001_ig_hook"}) == "IG-001_IG_Hook-2"


def test_a_suffixed_slug_is_still_valid():
    assert rules.slug_error(rules.unique_slug("IG-001_IG_Hook", {"IG-001_IG_Hook"})) is None


# --- Row ID allocation -----------------------------------------------------
@pytest.mark.parametrize("row_id,parsed", [
    ("IG-014", ("IG", 14)),
    ("ig-014", ("IG", 14)),
    ("TT-001", ("TT", 1)),
    ("07-27-IG-01", None),      # legacy date-first: not an allocated id
    ("IG_014", None),
    ("", None),
    (None, None),
])
def test_parse_row_id(row_id, parsed):
    assert rules.parse_row_id(row_id) == parsed


def test_next_row_id_counts_per_platform():
    taken = {"IG-001", "IG-002", "TT-001"}
    assert rules.next_row_id("Instagram", taken) == "IG-003"
    assert rules.next_row_id("Tiktok", taken) == "TT-002"
    assert rules.next_row_id("Facebook", taken) == "FB-001"


def test_next_row_id_ignores_legacy_ids():
    """A calendar full of date-first ids starts the counter at 1, not at some parse of them."""
    assert rules.next_row_id("Instagram", {"07-27-IG-01", "08-03-IG-01"}) == "IG-001"


def test_next_row_id_resumes_above_the_highest_not_the_count():
    """Deleting rows must never cause an id to be handed out twice."""
    assert rules.next_row_id("Instagram", {"IG-009"}) == "IG-010"


def test_next_row_id_steps_past_an_occupied_number():
    taken = {"IG-001", "IG-003"}          # highest is 3 -> 4 is free
    assert rules.next_row_id("Instagram", taken) == "IG-004"


def test_next_row_id_is_zero_padded():
    assert rules.next_row_id("Instagram", set()) == "IG-001"


@given(n=st.integers(min_value=0, max_value=50))
def test_allocated_ids_never_repeat(n):
    """Allocate n ids in a row, feeding each back: every one must be distinct and parseable."""
    taken: set[str] = set()
    for _ in range(n):
        rid = rules.next_row_id("Instagram", taken)
        assert rid not in taken
        assert rules.parse_row_id(rid) is not None
        taken.add(rid)
    assert len(taken) == n
