import asyncio
import csv
import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import dispose_engine, get_session_factory
from app.models import Location, LocationKind

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
AIRPORTS_CSV = DATA_DIR / "airports.csv"
STATIONS_CSV = DATA_DIR / "stations.csv"

_CODE_RES = {
    LocationKind.AIRPORT: re.compile(r"[A-Z]{3}"),
    LocationKind.STATION: re.compile(r"[A-Z0-9][A-Z0-9-]{1,7}"),
}
_STATION_PROVIDER_CODE_RE = re.compile(r"s\d{5,10}")
_COUNTRY_RE = re.compile(r"[A-Z]{2}")
_COLUMNS = ("code", "name", "city", "country", "timezone", "provider_code")


class LocationsCsvError(ValueError):
    pass


# прежнее имя: сохранено для совместимости тестов и внешних скриптов
AirportsCsvError = LocationsCsvError


def load_locations(path: Path, kind: LocationKind) -> list[dict[str, str]]:
    """Читает и проверяет справочник точек; дубли кодов ищутся в пределах одного файла.

    `provider_code` — необязательный код точки у поставщика: у аэропортов он пустой,
    у вокзалов обязателен и должен иметь вид `s<цифры>` (Яндекс.Расписания).
    """
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    code_re = _CODE_RES[kind]
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or tuple(reader.fieldnames) != _COLUMNS:
            raise LocationsCsvError(f"{path.name}: ожидаются колонки {','.join(_COLUMNS)}")
        for row in reader:
            line = reader.line_num
            values = {column: (row[column] or "").strip() for column in _COLUMNS}
            for column, value in values.items():
                if not value and column != "provider_code":
                    raise LocationsCsvError(f"{path.name}, строка {line}: пустое поле {column}")
            if not code_re.fullmatch(values["code"]):
                raise LocationsCsvError(
                    f"{path.name}, строка {line}: неверный код {values['code']!r}"
                )
            if not _COUNTRY_RE.fullmatch(values["country"]):
                raise LocationsCsvError(
                    f"{path.name}, строка {line}: неверная страна {values['country']!r}"
                )
            if kind is LocationKind.STATION and not _STATION_PROVIDER_CODE_RE.fullmatch(
                values["provider_code"]
            ):
                raise LocationsCsvError(
                    f"{path.name}, строка {line}: неверный provider_code "
                    f"{values['provider_code']!r}"
                )
            try:
                ZoneInfo(values["timezone"])
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise LocationsCsvError(
                    f"{path.name}, строка {line}: неверная таймзона {values['timezone']!r}"
                ) from exc
            if values["code"] in seen:
                raise LocationsCsvError(f"{path.name}, строка {line}: дубль кода {values['code']}")
            seen.add(values["code"])
            rows.append(values)
    return rows


def load_airports(path: Path = AIRPORTS_CSV) -> list[dict[str, str]]:
    return load_locations(path, LocationKind.AIRPORT)


def load_stations(path: Path = STATIONS_CSV) -> list[dict[str, str]]:
    return load_locations(path, LocationKind.STATION)


async def _upsert(session: AsyncSession, rows: list[dict[str, str]], kind: LocationKind) -> None:
    if not rows:
        return
    # пустой provider_code (аэропорты) храним как NULL: колонка описывает только код поставщика
    values = [{**row, "kind": kind, "provider_code": row["provider_code"] or None} for row in rows]
    stmt = insert(Location).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Location.kind, Location.code],
        set_={
            column: stmt.excluded[column]
            for column in ("name", "city", "country", "timezone", "provider_code")
        },
    )
    await session.execute(stmt)


async def seed_locations(session: AsyncSession) -> int:
    """Идемпотентно загружает аэропорты и вокзалы; возвращает общее число строк."""
    airports = load_airports()
    stations = load_stations()
    await _upsert(session, airports, LocationKind.AIRPORT)
    await _upsert(session, stations, LocationKind.STATION)
    await session.commit()
    return len(airports) + len(stations)


async def main() -> None:
    airports = load_airports()
    stations = load_stations()
    try:
        async with get_session_factory()() as session:
            await seed_locations(session)
    finally:
        await dispose_engine()
    print(
        f"Загружено точек: {len(airports) + len(stations)} "
        f"(аэропортов: {len(airports)}, вокзалов: {len(stations)})"
    )


if __name__ == "__main__":
    asyncio.run(main())
