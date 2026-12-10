import csv
import re
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Location, LocationKind
from app.seeds.locations import (
    AIRPORTS_CSV,
    STATIONS_CSV,
    LocationsCsvError,
    load_airports,
    load_stations,
    seed_locations,
)

HEADER = "code,name,city,country,timezone,provider_code\n"
AIRPORT_FIRST_ROW = "DME,Домодедово,Москва,RU,Europe/Moscow,\n"
STATION_FIRST_ROW = "MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s2006004\n"

LOADERS: list[tuple[Path, Callable[[], list[dict[str, str]]]]] = [
    (AIRPORTS_CSV, load_airports),
    (STATIONS_CSV, load_stations),
]


@pytest.mark.parametrize(("path", "loader"), LOADERS)
def test_csv_has_unique_codes(path: Path, loader: Callable[[], list[dict[str, str]]]) -> None:
    with path.open(encoding="utf-8", newline="") as f:
        codes = [row["code"] for row in csv.DictReader(f)]
    assert codes
    assert len(codes) == len(set(codes))
    assert len(loader()) == len(codes)


@pytest.mark.parametrize(("path", "loader"), LOADERS)
def test_csv_timezones_are_valid(path: Path, loader: Callable[[], list[dict[str, str]]]) -> None:
    rows = loader()
    assert rows
    for row in rows:
        ZoneInfo(row["timezone"])


def test_airports_have_empty_provider_code() -> None:
    rows = load_airports()
    assert rows
    assert all(row["provider_code"] == "" for row in rows)


def test_stations_have_yandex_provider_code() -> None:
    rows = load_stations()
    assert rows
    assert all(re.fullmatch(r"s\d{5,10}", row["provider_code"]) for row in rows)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("svo,Шереметьево,Москва,RU,Europe/Moscow,", "строка 3"),
        ("SVOO,Шереметьево,Москва,RU,Europe/Moscow,", "строка 3"),
        ("SVO,Шереметьево,Москва,RUS,Europe/Moscow,", "строка 3"),
        ("SVO,Шереметьево,Москва,RU,Europe/Nowhere,", "строка 3"),
        ("DME,Домодедово,Москва,RU,Europe/Moscow,", "дубль"),
    ],
)
def test_invalid_airport_csv_reports_line_number(tmp_path: Path, line: str, expected: str) -> None:
    path = tmp_path / "airports.csv"
    path.write_text(HEADER + AIRPORT_FIRST_ROW + line + "\n", encoding="utf-8")
    with pytest.raises(LocationsCsvError, match=expected):
        load_airports(path)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("mow-len,Ленинградский вокзал,Москва,RU,Europe/Moscow,s2006004", "строка 3"),
        ("MOW_LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s2006004", "строка 3"),
        ("MOW-LENNN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s2006004", "строка 3"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RUS,Europe/Moscow,s2006004", "строка 3"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Nowhere,s2006004", "строка 3"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,", "provider_code"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,x2006004", "provider_code"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s1234", "provider_code"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s200600400000", "provider_code"),
        ("MOW-LEN,Ленинградский вокзал,Москва,RU,Europe/Moscow,s2006004", "дубль"),
    ],
)
def test_invalid_station_csv_reports_line_number(tmp_path: Path, line: str, expected: str) -> None:
    path = tmp_path / "stations.csv"
    path.write_text(HEADER + STATION_FIRST_ROW + line + "\n", encoding="utf-8")
    with pytest.raises(LocationsCsvError, match=expected):
        load_stations(path)


async def test_seed_is_idempotent(db_session: AsyncSession) -> None:
    airports = load_airports()
    stations = load_stations()
    expected = len(airports) + len(stations)

    async def snapshot() -> list[tuple[LocationKind, str, str, str, str | None]]:
        result = await db_session.execute(
            select(
                Location.kind,
                Location.code,
                Location.name,
                Location.timezone,
                Location.provider_code,
            ).order_by(Location.kind, Location.code)
        )
        return [(kind, code, name, tz, provider) for kind, code, name, tz, provider in result.all()]

    first = await seed_locations(db_session)
    before = await snapshot()
    second = await seed_locations(db_session)
    after = await snapshot()

    assert first == second == expected
    assert before == after
    assert len(after) == expected
    for kind, expected_count in (
        (LocationKind.AIRPORT, len(airports)),
        (LocationKind.STATION, len(stations)),
    ):
        count = await db_session.scalar(
            select(func.count()).select_from(Location).where(Location.kind == kind)
        )
        assert count == expected_count
    providers = {
        code: provider for kind, code, _, _, provider in after if kind is LocationKind.STATION
    }
    assert providers == {row["code"]: row["provider_code"] for row in stations}
    assert all(
        provider is None for kind, _, _, _, provider in after if kind is LocationKind.AIRPORT
    )


@pytest.mark.parametrize(
    ("kind", "code"),
    [(LocationKind.AIRPORT, "SVO"), (LocationKind.STATION, "MOW-LEN")],
)
async def test_seed_restores_changed_rows(
    db_session: AsyncSession, kind: LocationKind, code: str
) -> None:
    location = (
        await db_session.execute(
            select(Location).where(Location.kind == kind, Location.code == code)
        )
    ).scalar_one()
    original = location.name
    location.name = "Изменено"
    await db_session.flush()

    await seed_locations(db_session)
    await db_session.refresh(location)

    assert location.name == original


async def test_seed_restores_changed_provider_code(db_session: AsyncSession) -> None:
    location = (
        await db_session.execute(
            select(Location).where(
                Location.kind == LocationKind.STATION, Location.code == "MOW-LEN"
            )
        )
    ).scalar_one()
    assert location.provider_code == "s2006004"
    location.provider_code = "s9999999"
    await db_session.flush()

    await seed_locations(db_session)
    await db_session.refresh(location)

    assert location.provider_code == "s2006004"
