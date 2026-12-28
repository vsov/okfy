"""okfy_query over dated concepts: exclude_type keeps dated entries out
of topic lookups, period_from/period_to keep the entries whose period
overlaps a window, and sort orders hits by period_start."""
import pytest

from okfy import frontmatter
from okfy.bundle import Bundle
from okfy.index import build_index, period_value
from okfy.init import init_bundle
from okfy.query import filter_pool, query
from okfy_mcp import handlers
from okfy_mcp.resolve import Target

PLAN = """---
type: ExtractionPlan
title: Test plan
archetype: decision-support
archetype_version: 1
types:
  note: topic pages
  meeting: one note per meeting
segments: []
---

Plan.
"""


def _topic(title: str, body: str) -> str:
    return (f"---\ntype: note\ntitle: {title}\n"
            f"description: About {title}.\n---\n\n{body}\n")


def _entry(title: str, start: str, end: str, kind: str, body: str) -> str:
    return (f"---\ntype: meeting\ntitle: {title}\n"
            f"description: Notes of {start} to {end}.\n"
            f"tags: [{kind}]\n"
            f"period_start: {start}\nperiod_end: {end}\n---\n\n{body}\n")


@pytest.fixture
def root(tmp_path, monkeypatch):
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "okfy test")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "test@example.invalid")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# A\n", encoding="utf-8")
    root = init_bundle(tmp_path / "b", corpus)
    purpose = root / "meta/purpose.md"
    meta, body = frontmatter.parse(purpose.read_text(encoding="utf-8"))
    meta["direct"] = {"types": ["note", "meeting"]}
    purpose.write_text(frontmatter.serialize(meta, body), encoding="utf-8")
    (root / "meta/extraction-plan.md").write_text(PLAN, encoding="utf-8")
    folder = root / "meetings/2026-12"
    folder.mkdir(parents=True)
    (root / "notes").mkdir()
    (root / "notes/garden.md").write_text(
        _topic("Garden", "The garden plan: tomatoes and beans."), encoding="utf-8")
    (folder / "20261215t080000z--20261215t120000z-planning.md").write_text(
        _entry("Morning planning", "2026-12-15T08:00:00Z", "2026-12-15T12:00:00Z",
               "planning", "Talked about the garden and seeds."), encoding="utf-8")
    (folder / "20261216t141502z--20261216t183000z-review.md").write_text(
        _entry("Afternoon review", "2026-12-16T14:15:02Z", "2026-12-16T18:30:00Z",
               "review", "The garden beds were dug."), encoding="utf-8")
    (folder / "20261216t220000z--20261217t020000z-late.md").write_text(
        _entry("Late session", "2026-12-17T00:00:00+02:00", "2026-12-17T04:00:00+02:00",
               "late", "Garden watering schedule."), encoding="utf-8")
    return root


def _ids(out: dict) -> list[str]:
    return [h["id"] for h in out["results"]]


FIRST = "meetings/2026-12/20261215t080000z--20261215t120000z-planning"
SECOND = "meetings/2026-12/20261216t141502z--20261216t183000z-review"
THIRD = "meetings/2026-12/20261216t220000z--20261217t020000z-late"


def test_period_values_are_utc_strings():
    assert period_value("2026-12-17T00:00:00+02:00") == "2026-12-16T22:00:00Z"
    assert period_value("2026-12-16") == "2026-12-16T00:00:00Z"
    assert period_value("not a date") is None
    assert period_value(None) is None


def test_index_carries_period_only_on_dated_concepts(root):
    idx = build_index(Bundle(root))
    by_id = {c["id"]: c for c in idx["concepts"]}
    assert by_id[SECOND]["period_start"] == "2026-12-16T14:15:02Z"
    assert by_id[THIRD]["period_start"] == "2026-12-16T22:00:00Z"
    assert "period_start" not in by_id["notes/garden"]
    assert "period_end" not in by_id["notes/garden"]


def test_exclude_type_keeps_topic_pages_only(root):
    out = query(Bundle(root), "garden", exclude_type="meeting")
    assert _ids(out) == ["notes/garden"]
    out = query(Bundle(root), "garden", exclude_type=["meeting", "note"])
    assert _ids(out) == []


def test_period_window_overlap(root):
    b = Bundle(root)
    # A bare date covers the whole day; THIRD starts 22:00Z on the 16th.
    out = query(b, "garden", period_from="2026-12-16", period_to="2026-12-16")
    assert sorted(_ids(out)) == sorted([SECOND, THIRD])
    # Overlap, not containment: a window inside the SECOND period still finds it.
    out = query(b, "garden", period_from="2026-12-16T15:00:00Z",
                period_to="2026-12-16T16:00:00Z")
    assert _ids(out) == [SECOND]
    # One open bound.
    out = query(b, "garden", period_to="2026-12-15T23:59:59Z")
    assert _ids(out) == [FIRST]
    # Undated topic pages never match a period filter.
    assert "notes/garden" not in _ids(query(b, "garden", period_from="2000-01-01"))


def test_sort_by_period(root):
    b = Bundle(root)
    out = query(b, "garden", sort="period")
    assert _ids(out) == [FIRST, SECOND, THIRD, "notes/garden"]
    assert out["results"][0]["period_start"] == "2026-12-15T08:00:00Z"
    out = query(b, "garden", sort="period_desc")
    assert _ids(out) == [THIRD, SECOND, FIRST, "notes/garden"]


def test_bad_bounds_and_sort_are_refused(root):
    b = Bundle(root)
    with pytest.raises(ValueError, match="E_QUERY_PERIOD"):
        query(b, "garden", period_from="yesterday")
    with pytest.raises(ValueError, match="E_QUERY_PERIOD"):
        query(b, "garden", sort="newest")


def test_defaults_leave_the_pool_unchanged(root):
    idx = build_index(Bundle(root))
    assert filter_pool(idx) == filter_pool(idx, exclude_type=None,
                                           period_from=None, period_to=None)


def test_mcp_handler_passes_filters_through(root):
    t = Target(root)
    out = handlers.h_query(t, "garden", exclude_type=["meeting"])
    assert [h["id"] for h in out["results"]] == ["notes/garden"]
    out = handlers.h_query(t, "garden", period_from="2026-12-15",
                           period_to="2026-12-15", sort="period")
    assert [h["id"] for h in out["results"]] == [FIRST]
    out = handlers.h_query(t, "tomatoes", exclude_type=["note"])
    assert out["results"] == [] and out["empty_reason"] == "filtered-out"
    refused = handlers.safe_call(handlers.h_query, t, "garden", period_from="soon")
    assert refused["error"] == "E_QUERY_PERIOD"


def test_hits_carry_size_and_verification(root):
    page = root / "notes/garden.md"
    meta, body = frontmatter.parse(page.read_text(encoding="utf-8"))
    meta["verified_at"] = "2026-12-16"
    meta["expires"] = "2027-03-01T00:00:00+02:00"
    page.write_text(frontmatter.serialize(meta, body), encoding="utf-8")
    out = query(Bundle(root), "garden")
    hit = next(h for h in out["results"] if h["id"] == "notes/garden")
    assert hit["bytes"] == page.stat().st_size
    assert hit["verified_at"] == "2026-12-16T00:00:00Z"
    assert hit["expires"] == "2027-02-28T22:00:00Z"
    entry = next(h for h in out["results"] if h["id"] == FIRST)
    assert entry["bytes"] > 0
    assert "verified_at" not in entry and "expires" not in entry


def test_hit_facts_leave_unparsable_values_as_written(root):
    page = root / "notes/garden.md"
    meta, body = frontmatter.parse(page.read_text(encoding="utf-8"))
    meta["expires"] = "when the beds are dug"
    page.write_text(frontmatter.serialize(meta, body), encoding="utf-8")
    hit = next(h for h in query(Bundle(root), "garden")["results"]
               if h["id"] == "notes/garden")
    assert hit["expires"] == "when the beds are dug"
