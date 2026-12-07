import csv
import hashlib
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from io import StringIO
from math import isfinite
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from stations.catalog import CATALOG_ID, PRICE_SCALE
from stations.models import Catalog, FuelStation
from trips.places import coordinates_in_state, is_us_state

PRICE_COLUMNS = {
    "OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Retail Price"
}
COORDINATE_COLUMNS = {
    "station_id", "station_name", "city", "state", "latitude", "longitude", "source_url"
}
DATA_DIR = Path(__file__).resolve().parents[3] / "data"
BUNDLED_COORDINATES = DATA_DIR / "station-coordinates.csv"
BUNDLED_CHAIN_COORDINATES = DATA_DIR / "station-coordinates-chain.csv"
PIPELINE_VERSION = "us-state-distinct-median-identity-match-v4"


def identity(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def station_key(name: str, city: str, state: str) -> tuple[str, str, str]:
    return identity(name), identity(city), identity(state)


def bundled_station_ids(groups, coordinates):
    ids_by_key = defaultdict(set)
    for station_id, quotes in groups.items():
        for row, _ in quotes:
            key = station_key(row["Truckstop Name"], row["City"], row["State"])
            ids_by_key[key].add(station_id)

    resolved = []
    for point in coordinates:
        key = station_key(point["station_name"], point["city"], point["state"])
        candidates = ids_by_key.get(key, set())
        if len(candidates) == 1:
            resolved.append({**point, "station_id": next(iter(candidates))})
    return resolved


def read_csv(content: bytes, required: set[str], label: str) -> list[dict[str, str]]:
    reader = csv.DictReader(StringIO(content.decode("utf-8-sig"), newline=""))
    missing = required.difference(reader.fieldnames or [])
    if missing:
        raise CommandError(f"{label} is missing columns: {', '.join(sorted(missing))}")
    rows = []
    for line, row in enumerate(reader, 2):
        if None in row or any(row[column] is None for column in required):
            raise CommandError(f"{label} contains a malformed row at line {line}")
        rows.append({key: (value or "").strip() for key, value in row.items()})
    return rows


def price_records(rows: list[dict[str, str]]) -> dict[str, list[tuple[dict, Decimal]]]:
    groups = defaultdict(list)
    for line, row in enumerate(rows, 2):
        if not is_us_state(row["State"].upper()):
            continue
        station_id = row["OPIS Truckstop ID"]
        if not station_id or not all(row[key] for key in ("Truckstop Name", "City", "State")):
            raise CommandError(f"Invalid station identity on price row {line}")
        try:
            price = Decimal(row["Retail Price"])
        except InvalidOperation as exc:
            raise CommandError(f"Invalid retail price on line {line}") from exc
        if (
            not price.is_finite() or not Decimal(0) < price < Decimal(1000)
            or price.as_tuple().exponent < -8
        ):
            raise CommandError(f"Invalid retail price on line {line}")
        groups[station_id].append((row, price))
    return groups


def mapped_stations(
    groups: dict[str, list[tuple[dict, Decimal]]], coordinates: list[dict[str, str]]
) -> list[FuelStation]:
    result = []
    seen = set()
    for line, point in enumerate(coordinates, 2):
        station_id = point["station_id"]
        if not station_id or station_id in seen:
            raise CommandError(f"Missing or duplicate station ID on coordinate row {line}")
        seen.add(station_id)

        try:
            latitude = float(point["latitude"])
            longitude = float(point["longitude"])
            source = urlsplit(point["source_url"])
        except ValueError as exc:
            raise CommandError(f"Invalid provenance on coordinate row {line}") from exc
        if (
            not (isfinite(latitude) and -90 <= latitude <= 90)
            or not (isfinite(longitude) and -180 <= longitude <= 180)
            or source.scheme not in {"http", "https"}
            or not source.hostname
            or not all(point[key] for key in ("station_name", "city", "state"))
        ):
            raise CommandError(f"Invalid provenance on coordinate row {line}")

        source_rows = groups.get(station_id)
        if source_rows is None:
            continue
        city = identity(point["city"])
        state = identity(point["state"])
        if any(
            identity(row["City"]) != city or identity(row["State"]) != state
            for row, _ in source_rows
        ):
            raise CommandError(f"Coordinate city/state conflicts with source rows for station {station_id}")
        aliases = [
            row for row, _ in source_rows
            if identity(row["Truckstop Name"]) == identity(point["station_name"])
        ]
        if not aliases:
            raise CommandError(f"Coordinate name does not match a source alias for station {station_id}")
        source_row = min(aliases, key=lambda row: (row["Truckstop Name"], row["Address"]))
        state_code = source_row["State"].upper()
        if not coordinates_in_state(latitude, longitude, state_code):
            raise CommandError(f"Coordinate lies outside {state_code} for station {station_id}")
        prices = sorted({price for _, price in source_rows})
        result.append(FuelStation(
            id=station_id,
            name=source_row["Truckstop Name"],
            address=source_row["Address"],
            city=source_row["City"],
            state=state_code,
            latitude=latitude,
            longitude=longitude,
            price_nanos=int(median(prices) * PRICE_SCALE),
            source_url=point["source_url"],
            source_ref=point.get("source_ref", ""),
        ))
    return result


class Command(BaseCommand):
    help = "Atomically import the supplied fuel prices and independently verified station points."

    def add_arguments(self, parser):
        parser.add_argument("--prices", type=Path, required=True)
        parser.add_argument("--coordinates", type=Path)

    def handle(self, *args, **options):
        try:
            price_bytes = Path(options["prices"]).read_bytes()
            if options["coordinates"] is not None:
                sources = [Path(options["coordinates"])]
            else:
                sources = [BUNDLED_COORDINATES]
                if BUNDLED_CHAIN_COORDINATES.is_file():
                    sources.append(BUNDLED_CHAIN_COORDINATES)
            coordinate_files = [path.read_bytes() for path in sources]
            price_sha = hashlib.sha256(price_bytes).hexdigest()
            checksums = [hashlib.sha256(content).hexdigest() for content in coordinate_files]
            coordinates_sha = checksums[0] if len(checksums) == 1 else hashlib.sha256(
                ":".join(checksums).encode("ascii")
            ).hexdigest()
            version = hashlib.sha256(
                f"{PIPELINE_VERSION}:{price_sha}:{coordinates_sha}".encode("ascii")
            ).hexdigest()
            if Catalog.objects.filter(pk=CATALOG_ID, version=version).exists():
                self.stdout.write(f"Catalog {version} already imported.")
                return
            price_rows = read_csv(price_bytes, PRICE_COLUMNS, "Price CSV")
            groups = price_records(price_rows)
            coordinate_columns = COORDINATE_COLUMNS
            if options["coordinates"] is None:
                coordinate_columns = COORDINATE_COLUMNS - {"station_id"}
            points = read_csv(coordinate_files[0], coordinate_columns, sources[0].name)
            if len(coordinate_files) > 1:
                chain_points = read_csv(coordinate_files[1], coordinate_columns, sources[1].name)
            else:
                chain_points = []
            if options["coordinates"] is None:
                points = bundled_station_ids(groups, points)
                chain_points = bundled_station_ids(groups, chain_points)
            reviewed_ids = {point["station_id"] for point in points}
            points.extend(point for point in chain_points if point["station_id"] not in reviewed_ids)
            stations = mapped_stations(groups, points)
        except (OSError, UnicodeError, csv.Error) as exc:
            raise CommandError(str(exc)) from exc

        if not stations:
            raise CommandError("No price records match verified station coordinates.")
        with transaction.atomic():
            Catalog.objects.update_or_create(pk=CATALOG_ID, defaults={
                "version": version,
                "price_sha256": price_sha,
                "coordinates_sha256": coordinates_sha,
                "source_rows": len(price_rows),
                "priced_stations": len(groups),
                "mapped_stations": len(stations),
            })
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations)

        self.stdout.write(self.style.SUCCESS(
            f"Catalog {version}: {len(price_rows)} rows, {len(groups)} priced stations, "
            f"{len(stations)} verified station coordinates, {len(groups) - len(stations)} unmapped."
        ))
