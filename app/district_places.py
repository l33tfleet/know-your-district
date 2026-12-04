"""Validated, committed district/Census-place crosswalk (#427); no runtime network access.

Rows come from `data/district_places.tsv`, built by `etl/` from 2020 Census blocks. The
listing and `part of` thresholds are stated once, in docs/data.md; this loader only checks
that each row's qualifier agrees with its whole-number counts.
"""

import csv
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from markupsafe import Markup, escape
from pydantic import BaseModel, ConfigDict, Field

from app.copy import section_copy
from etl.boundaries import expected_fact_keys

MAPPING_PATH = Path(__file__).resolve().parents[1] / "data/district_places.tsv"
# What gets typed for the ʻokina (U+02BB): apostrophe, left and right quotes, grave accent.
OKINA_STAND_INS = ("'", chr(0x2018), chr(0x2019), "`")


class PlaceShare(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    district: str
    place_geoid: str = Field(pattern=r"^15\d{5}$")
    name: str = Field(min_length=1)
    intersection_pop: int = Field(gt=0)
    place_pop: int = Field(gt=0)
    share: float = Field(gt=0, le=1, allow_inf_nan=False)
    qualifier: Literal["most", "part"]
    block_source: str
    place_source: str
    pop_vintage: str
    plan: str
    method: str
    retrieved_on: str


def _check(row: PlaceShare) -> None:
    if row.intersection_pop > row.place_pop:
        raise ValueError(f"more residents than the place: {row.district} {row.name}")
    # More than half is `most`; exactly half is `part` (docs/data.md). Whole numbers only.
    if row.qualifier != ("most" if 2 * row.intersection_pop > row.place_pop else "part"):
        raise ValueError(f"qualifier contradicts the counts: {row.district} {row.name}")
    if any(mark in row.name for mark in OKINA_STAND_INS):
        raise ValueError(f"use the ʻokina (U+02BB), not a stand-in: {row.name!r}")


def load_places(path: Path | None = None) -> dict[str, list[PlaceShare]]:
    """Rows per district, most residents in the district first, then by name.

    Rejects a partial or extra district set, duplicate pairs, counts that contradict the
    qualifier, ʻokina stand-ins, and a file that mixes sources, vintages or plans."""
    result: dict[str, list[PlaceShare]] = {}
    sources: set[tuple[str, str, str]] = set()
    with (MAPPING_PATH if path is None else path).open(encoding="utf-8", newline="") as stream:
        for record in csv.DictReader(stream, delimiter="\t"):
            row = PlaceShare.model_validate(record)
            _check(row)
            group = result.setdefault(row.district, [])
            if any(r.place_geoid == row.place_geoid for r in group):
                raise ValueError(f"duplicate district/place: {row.district} {row.place_geoid}")
            group.append(row)
            sources.add((row.block_source, row.pop_vintage, row.plan))
    expected = expected_fact_keys()
    if result.keys() != expected:
        raise ValueError(
            f"district set mismatch: missing={sorted(expected - result.keys())}, extra={sorted(result.keys() - expected)}"
        )
    if len(sources) != 1:
        raise ValueError(f"the file must have one source, vintage and plan: {sorted(sources)}")
    return {
        d: sorted(rows, key=lambda r: (-r.intersection_pop, r.name)) for d, rows in result.items()
    }


@cache
def published_places() -> dict[str, list[PlaceShare]]:
    """The committed crosswalk, read and checked once per process."""
    return load_places()


def _compose(
    rows: Sequence[PlaceShare], lift: Callable[[str], str], name: Callable[[str], str]
) -> str:
    """One sentence from the headline copy; `lift` escapes copy text, `name` renders a name."""
    wording = section_copy("headline")

    def say(key: str) -> str:
        return lift(wording[key])

    items = [
        say("places_part").format(name=name(r.name)) if r.qualifier == "part" else name(r.name)
        for r in rows
    ]
    joined = (
        say("places_join").join(items[:-1]) + say("places_last") + items[-1]
        if len(items) > 1
        else items[0]
    )
    return say("places_line").format(places=joined)


def places_line(rows: Sequence[PlaceShare]) -> str:
    """Plain sentence, e.g. "Includes Makakilo and part of Kapolei."."""
    return _compose(rows, str, str)


def places_markup(rows: Sequence[PlaceShare]) -> Markup:
    """The same sentence, escaped, with each place name marked as a geography field."""
    tag = Markup('<code class="place-name" data-field="geography">{}</code>')
    return Markup(_compose(rows, escape, tag.format))


def places_source(rows: Sequence[PlaceShare]) -> Markup:
    """Full citation: publisher, table ID, field, vintage, geography, plan, no margin."""
    row = rows[0]
    # The block file's name is the Census table ID, e.g. tl_2020_15_tabblock20.
    table = Markup('<code data-field="table_id">{}</code>').format(
        Path(urlparse(row.block_source).path).stem
    )
    return Markup(escape(section_copy("headline")["places_source"])).format(
        table=table,
        # TIGER/Line names the block population field after the census year: 2020 → POP20.
        field=f"POP{row.pop_vintage[-2:]}",
        vintage=row.pop_vintage,
        plan=row.plan,
    )
