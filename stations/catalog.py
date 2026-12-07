from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q

from stations.models import Catalog, FuelStation

CATALOG_ID = "active"
PRICE_SCALE = Decimal("1000000000")


@dataclass(frozen=True, slots=True)
class Station:
    id: str
    name: str
    address: str
    city: str
    state: str
    latitude: float
    longitude: float
    price: Decimal


def catalog_version() -> str | None:
    return (
        Catalog.objects.filter(pk=CATALOG_ID, mapped_stations__gt=0)
        .values_list("version", flat=True)
        .first()
    )


def stations_in_bounds(
    west: float, south: float, east: float, north: float
) -> list[Station]:
    latitude = Q(latitude__gte=south, latitude__lte=north)
    if west <= east:
        longitude = Q(longitude__gte=west, longitude__lte=east)
    else:
        longitude = Q(longitude__gte=west) | Q(longitude__lte=east)
    rows = FuelStation.objects.filter(latitude, longitude).order_by("id").values_list(
        "id", "name", "address", "city", "state", "latitude", "longitude", "price_nanos"
    )
    return [Station(*row[:-1], Decimal(row[-1]) / PRICE_SCALE) for row in rows]
