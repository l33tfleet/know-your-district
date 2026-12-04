"""WO425 (step 2 of #262): a cited places line under every brief title.

Pins the decisions the work order states: the loader rejects a crosswalk it cannot trust,
three known districts' sentences, "part of" exactly where at most half of a place's
residents live in the district (docs/data.md, `part of` threshold), every brief renders
the line with correct Hawaiian spelling, its full citation shows on screen only, and the
longest line still prints on one Letter page.
"""

import csv
import re
from collections.abc import Callable, Iterator
from html import unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Page
from pydantic import ValidationError

from app import district_places
from app.district_places import (
    MAPPING_PATH,
    PlaceShare,
    load_places,
    places_line,
    places_markup,
    places_source,
)
from app.main import app
from etl.boundaries import DISTRICT_COUNTS
from scripts.readability_corpus import hard_blocks, rendered_blocks
from tests.regressions.test_wo122_browser_checks import (
    ROOT,
    base_url,
    browser,
    open_page,
    page,
    spelling_problems,
)
from tests.regressions.test_wo143_integration import pdf_pages

__all__ = ["base_url", "browser", "page"]
TABLE = "tl_2020_15_tabblock20"
KNOWN = {
    "house:15:043:2022": "Includes Makakilo and part of Kapolei.",
    "house:15:022:2022": "Includes part of Urban Honolulu.",
    "senate:15:001:2022": "Includes Hilo, Pepeʻekeo, Pāpaʻikou, Wainaku and Paukaʻa.",
}
STAND_INS = ("'", chr(0x2018), chr(0x2019), "`")
PLACES_P = re.compile(r'<p class="places-line">(.*?)</p>', re.S)
SOURCE_SPAN = re.compile(r'<span class="places-source">(.*?)</span>', re.S)


def text(fragment: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", fragment)).split())


# --- the loader -------------------------------------------------------------------------


def test_published_crosswalk_covers_all_76_districts() -> None:
    places = load_places()
    assert len(places) == sum(DISTRICT_COUNTS.values()) == 76
    assert all(places.values())


@pytest.mark.parametrize(("district", "line"), KNOWN.items())
def test_three_known_districts_lines(district: str, line: str) -> None:
    assert places_line(load_places()[district]) == line


def test_part_of_exactly_where_at_most_half_live_in_the_district() -> None:
    places = load_places()
    for district, rows in places.items():
        line = places_line(rows)
        for row in rows:
            part = 2 * row.intersection_pop <= row.place_pop
            assert (row.qualifier == "part") is part, (district, row.name)
            assert (f"part of {row.name}" in line) is part, (district, line)
            assert row.name in line


def test_places_ordered_by_residents_in_the_district_then_name() -> None:
    for rows in load_places().values():
        keys = [(-r.intersection_pop, r.name) for r in rows]
        assert keys == sorted(keys)


def test_markup_wraps_each_name_and_escapes_it() -> None:
    rows = load_places()["house:15:043:2022"]
    markup = str(places_markup(rows))
    assert markup.count('<code class="place-name" data-field="geography">') == 2
    assert text(markup) == KNOWN["house:15:043:2022"]
    evil = rows[0].model_copy(update={"name": "<b>Makakilo</b>"})
    assert "<b>" not in str(places_markup([evil]))


def test_source_names_table_field_vintage_plan_and_no_margin() -> None:
    source = text(str(places_source(load_places()["house:15:043:2022"])))
    for words in ("U.S. Census Bureau", TABLE, "POP20", "2020", "2022 plan", "no margin of error"):
        assert words in source, words


# Each check gets its own mutation; every one must fail with its own field or message.
Mutation = Callable[[list[dict[str, str]]], list[dict[str, str]]]


def _set(index: int, **values: str) -> Mutation:
    def apply(rows: list[dict[str, str]]) -> list[dict[str, str]]:
        rows[index] = rows[index] | values
        return rows

    return apply


def _drop_district(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if r["district"] != rows[0]["district"]]


def _extra_district(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [*rows, rows[0] | {"district": "house:15:099:2022"}]


def _duplicate(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [*rows, dict(rows[0])]


def _extra_column(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r | {"note": "x"} for r in rows]


def _published() -> list[dict[str, str]]:
    with MAPPING_PATH.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def _first(name: str) -> int:
    """Index of the first published row for this place."""
    return next(i for i, r in enumerate(_published()) if r["name"] == name)


def _write(path: Path, rows: list[dict[str, str]]) -> Path:
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (_drop_district, "district set mismatch"),
        (_extra_district, "district set mismatch"),
        (_duplicate, "duplicate district/place"),
        (_set(0, intersection_pop="99999999"), "more residents than the place"),
        # Makakilo: every resident lives in House 43, so it cannot be "part of".
        (_set(_first("Makakilo"), qualifier="part"), "qualifier contradicts the counts"),
        (_set(_first("Hilo"), qualifier="most"), "qualifier contradicts the counts"),
        (_set(_first("Honokaʻa"), name="Honoka'a"), "ʻokina"),
        (_set(_first("Honokaʻa"), name=f"Honoka{chr(0x2018)}a"), "ʻokina"),
        (_set(_first("Honokaʻa"), name=f"Honoka{chr(0x2019)}a"), "ʻokina"),
        (_set(_first("Honokaʻa"), name="Honoka`a"), "ʻokina"),
        (_set(1, plan="2012"), "one source"),
        (_set(1, pop_vintage="2010"), "one source"),
        (_set(1, block_source="https://example.invalid/other.zip"), "one source"),
    ],
)
def test_loader_rejects_untrustworthy_crosswalk(
    tmp_path: Path, mutate: Mutation, error: str
) -> None:
    path = _write(tmp_path / "places.tsv", mutate(_published()))
    with pytest.raises(ValueError, match=error):
        load_places(path)


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"place_geoid": "0614650"}, "place_geoid"),
        ({"place_geoid": "15146"}, "place_geoid"),
        ({"name": ""}, "name"),
        ({"intersection_pop": "0"}, "intersection_pop"),
        ({"place_pop": "0"}, "place_pop"),
        ({"share": "0"}, "share"),
        ({"share": "1.5"}, "share"),
        ({"qualifier": "all"}, "qualifier"),
    ],
)
def test_schema_rejects_bad_fields(tmp_path: Path, values: dict[str, str], field: str) -> None:
    path = _write(tmp_path / "places.tsv", _set(0, **values)(_published()))
    with pytest.raises(ValidationError) as caught:
        load_places(path)
    assert [e["loc"] for e in caught.value.errors()] == [(field,)]


def test_schema_rejects_an_extra_column(tmp_path: Path) -> None:
    path = _write(tmp_path / "places.tsv", _extra_column(_published()))
    with pytest.raises(ValidationError) as caught:
        load_places(path)
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


def test_exactly_half_is_part_not_most(tmp_path: Path) -> None:
    rows = _published()
    index = _first("Makakilo")
    rows[index] |= {"intersection_pop": "500", "place_pop": "1000", "share": "0.500000"}
    with pytest.raises(ValueError, match="qualifier contradicts the counts"):
        load_places(_write(tmp_path / "most.tsv", rows))
    rows[index] |= {"qualifier": "part"}
    places = load_places(_write(tmp_path / "part.tsv", rows))
    assert places["house:15:043:2022"][-1].name == "Makakilo"
    assert "part of Makakilo" in places_line(places["house:15:043:2022"])


def test_place_share_is_frozen() -> None:
    row = load_places()["house:15:043:2022"][0]
    assert isinstance(row, PlaceShare)
    with pytest.raises(ValidationError):
        row.name = "Kapolei"  # pyright: ignore[reportAttributeAccessIssue] -- proving frozen


# --- every rendered brief ----------------------------------------------------------------


@pytest.fixture(scope="module")
def briefs() -> dict[str, str]:
    with TestClient(app) as client:
        return {
            f"{c}:15:{n:03}:2022": client.get(f"/brief/{c}/{n}").text
            for c, count in DISTRICT_COUNTS.items()
            for n in range(1, count + 1)
        }


def test_every_brief_renders_its_places_line(briefs: dict[str, str]) -> None:
    places = load_places()
    assert len(briefs) == 76
    for district, html in briefs.items():
        found = PLACES_P.findall(html)
        assert len(found) == 1, district
        line = text(SOURCE_SPAN.sub("", found[0]))
        assert line == places_line(places[district]), district
        assert not any(s in line for s in STAND_INS), district
        assert spelling_problems(line) == [], district
        source = SOURCE_SPAN.findall(found[0])
        assert len(source) == 1 and TABLE in text(source[0]), district
        assert html.count("boundary-source") == 1, district
        assert "screen-only" not in found[0], district


def test_known_lines_render_under_the_title(briefs: dict[str, str]) -> None:
    for district, line in KNOWN.items():
        html = briefs[district]
        assert html.index("</h1>") < html.index('class="places-line"') < html.index("vintage-line")
        assert line in text(SOURCE_SPAN.sub("", PLACES_P.findall(html)[0]))


def test_every_places_line_reads_at_grade_8(briefs: dict[str, str]) -> None:
    failed = [
        (district, block.text)
        for district, html in briefs.items()
        for fragment in PLACES_P.findall(html)
        for block, _ in hard_blocks(rendered_blocks(f"<p>{fragment}</p>", district))
    ]
    assert failed == []


# --- the browser and the printout ---------------------------------------------------------


@pytest.fixture
def real_facts(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KYD_FACTS_DB", str(ROOT / "data/facts.db"))
    yield


def test_house_43_screen_and_print(page: Page, base_url: str, real_facts: None) -> None:
    open_page(page, base_url + "/brief/house/43", 1440)
    line = page.locator(".places-line")
    assert line.count() == 1 and line.is_visible()
    assert KNOWN["house:15:043:2022"] in line.inner_text()
    source = page.locator(".places-source")
    assert source.is_visible() and TABLE in source.inner_text()
    assert page.locator(".boundary-source").count() == 1
    evidence = Path("/tmp/wo425-print")
    evidence.mkdir(exist_ok=True)
    page.locator(".brief-headline").screenshot(path=str(evidence / "house-43.png"))
    page.emulate_media(media="print")
    assert line.is_visible()
    assert not source.is_visible()


# Letter at 96 px per inch, inside the site's 0.25 in @page margins.
LETTER_CONTENT = (768, 1008)
# Senate 8 ?v=b is left out: it was already over Letter on main before this change, and
# the work order asks for its overflow in the PR rather than cutting names (#425).
PRINTS = [
    (path, variant)
    for path in ("/brief/senate/8", "/brief/house/22", "/brief/senate/5")
    for variant in ("", "?v=a", "?v=b")
    if (path, variant) != ("/brief/senate/8", "?v=b")
]


@pytest.mark.parametrize(("path", "variant"), PRINTS)
def test_longest_places_line_still_prints_one_letter_page(
    page: Page, base_url: str, real_facts: None, path: str, variant: str
) -> None:
    """Senate 8 has the longest line (24 places); the page count is the evidence."""
    open_page(page, base_url + path + variant, 1440)
    assert page.locator(".places-line .place-name").count() >= 1
    page.add_style_tag(content=".brief, .site-footer { letter-spacing: 0.04em; }")
    evidence = Path("/tmp/wo425-print")
    evidence.mkdir(exist_ok=True)
    suffix = re.sub(r"\W", "", variant) or "default"
    name = "-".join(path.rsplit("/", 2)[1:]) + f"-{suffix}.pdf"
    page.pdf(path=str(evidence / name), prefer_css_page_size=True)
    pages = pdf_pages(page)
    page.emulate_media(media="print")
    width, height = LETTER_CONTENT
    page.set_viewport_size({"width": width, "height": height})
    overflow = page.evaluate("document.body.scrollHeight") - height
    print(f"{path}{variant}: {pages} page(s), overflow {overflow}px")
    assert pages == 1, f"{path}{variant}: {pages} pages, {overflow}px over Letter"


# --- the citation follows its record --------------------------------------------------------

OTHER_TABLE = "tl_2030_15_tabblock30"
OTHER_SOURCE = f"https://www2.census.gov/geo/tiger/TIGER2030/TABBLOCK30/{OTHER_TABLE}.zip"
OTHER_WORDS = (OTHER_TABLE, "2030 Census", "POP30", "2032 plan")


def _other_record(tmp_path: Path) -> Path:
    """A valid crosswalk from a different block file, census year and plan."""
    other = {"block_source": OTHER_SOURCE, "pop_vintage": "2030", "plan": "2032"}
    return _write(tmp_path / "other.tsv", [r | other for r in _published()])


def test_citation_follows_a_second_record(tmp_path: Path) -> None:
    rows = load_places(_other_record(tmp_path))["house:15:043:2022"]
    source = text(str(places_source(rows)))
    for words in OTHER_WORDS:
        assert words in source, words
    for stale in (TABLE, "2020", "POP20", "2022 plan"):
        assert stale not in source, stale


def test_rendered_citation_follows_a_second_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(district_places, "MAPPING_PATH", _other_record(tmp_path))
    district_places.published_places.cache_clear()
    try:
        with TestClient(app) as client:
            html = client.get("/brief/house/43").text
    finally:
        district_places.published_places.cache_clear()
    source = text(SOURCE_SPAN.findall(PLACES_P.findall(html)[0])[0])
    for words in OTHER_WORDS:
        assert words in source, words
    assert TABLE not in source and "2022 plan" not in source
