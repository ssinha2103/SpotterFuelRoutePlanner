"""Rebuild suggestion ranks from the GeoNames cities15000 snapshot."""

import gzip
import hashlib
import io
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from trips.places import _normalize, _place_names

HERE = Path(__file__).resolve().parent
SOURCE_URL = "https://download.geonames.org/export/dump/cities15000.zip"
SOURCE_SHA256 = "d483f21b7dc62e24ff6b8688652c83eb4f3027b601813dba41ed012356ff7fff"
MAX_MATCH_KM = 25


def source_data():
    if len(sys.argv) > 1:
        data = Path(sys.argv[1]).read_bytes()
    else:
        with urlopen(SOURCE_URL, timeout=30) as response:
            data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SOURCE_SHA256:
        raise ValueError(f"Unexpected GeoNames archive checksum {digest}")
    return data


def geonames_by_place(data, states):
    places = defaultdict(list)
    with ZipFile(io.BytesIO(data)) as archive, archive.open("cities15000.txt") as rows:
        for row in rows:
            fields = row.decode("utf-8").rstrip("\n").split("\t")
            country, state, population = fields[8], fields[10], int(fields[14])
            if country != "US" or state not in states or population <= 0:
                continue
            point = (float(fields[4]), float(fields[5]), population)
            aliases = {_normalize(name) for name in (fields[1], fields[2], *fields[3].split(","))}
            for alias in aliases - {""}:
                places[state, alias].append(point)
    return places


def distance_km(latitude, longitude, point):
    point_latitude, point_longitude, _ = point
    scaled_longitude = (point_longitude - longitude) * math.cos(
        math.radians((latitude + point_latitude) / 2)
    )
    return math.hypot(point_latitude - latitude, scaled_longitude) * 111.2


def build_population():
    with gzip.open(HERE / "places.json.gz", "rt", encoding="utf-8") as file:
        states, census_places = json.load(file)
    geonames_places = geonames_by_place(source_data(), states)
    ranks = []
    for state, census_name, latitude, longitude in census_places:
        canonical, stripped = _place_names(state, census_name)
        aliases = {_normalize(name) for name in (canonical, stripped, census_name)}
        candidates = {
            place for alias in aliases for place in geonames_places.get((state, alias), ())
        }
        if not candidates:
            continue
        point = min(candidates, key=lambda place: (distance_km(latitude, longitude, place), -place[2]))
        if distance_km(latitude, longitude, point) <= MAX_MATCH_KM:
            ranks.append([state, census_name, latitude, longitude, point[2]])
    output = json.dumps(ranks, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (HERE / "place-population.json.gz").write_bytes(gzip.compress(output, mtime=0))
    print(f"Ranked {len(ranks)} Census places from the GeoNames snapshot.")


if __name__ == "__main__":
    build_population()
