"""Rebuild the offline place and state lookup data from the pinned Census releases."""

import csv
import gzip
import hashlib
import io
import json
import struct
import urllib.request
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
PLACES_URL = (
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/"
    "2025_Gazetteer/2025_Gaz_place_national.zip"
)
STATES_URL = "https://www2.census.gov/geo/tiger/GENZ2025/shp/cb_2025_us_state_500k.zip"
PLACES_SHA256 = "49644173a453469d9bd77fb7a493b027f87567e209edaf2078aac7543ac2ee29"
STATES_SHA256 = "9cbfe171dad1555e11770c981d8f4db9e687a65c86f5bdae684eeb487e2e9b80"
TERRITORIES = {"AS", "GU", "MP", "PR", "VI"}


def download(url, expected_sha256):
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ValueError(f"Unexpected Census archive checksum {digest} for {url}")
    print(digest, url)
    return ZipFile(io.BytesIO(data))


def dbf_rows(data):
    count, header_length, row_length = struct.unpack_from("<IHH", data, 4)
    columns = []
    row_offset = 1
    for offset in range(32, header_length - 1, 32):
        field = data[offset:offset + 32]
        name = field[:11].split(b"\x00", 1)[0].decode("ascii")
        width = field[16]
        columns.append((name, row_offset, width))
        row_offset += width
    for i in range(count):
        start = header_length + row_length * i
        row = data[start:start + row_length]
        yield {
            name: row[offset:offset + width].decode("utf-8").strip()
            for name, offset, width in columns
        }


def boxes(points):
    longitudes, latitudes = zip(*points)
    return [min(longitudes), min(latitudes), max(longitudes), max(latitudes)]


def shp_shapes(data):
    offset = 100
    while offset < len(data):
        length = struct.unpack_from(">I", data, offset + 4)[0] * 2
        shape = data[offset + 8:offset + 8 + length]
        shape_type, = struct.unpack_from("<I", shape)
        if shape_type != 5:
            raise ValueError(f"Expected polygon shapefile, got shape type {shape_type}")
        num_parts, num_points = struct.unpack_from("<II", shape, 36)
        starts = list(struct.unpack_from(f"<{num_parts}I", shape, 44)) + [num_points]
        coordinates = struct.iter_unpack("<dd", shape[44 + 4 * num_parts:])
        points = [(round(x, 6), round(y, 6)) for x, y in coordinates]
        rings = [
            [*boxes(points[start:end]), points[start:end]]
            for start, end in zip(starts, starts[1:])
        ]
        yield [*boxes(points), rings]
        offset += 8 + length


def state_data():
    z = download(STATES_URL, STATES_SHA256)
    rows = dbf_rows(z.read(next(name for name in z.namelist() if name.endswith(".dbf"))))
    shapes = shp_shapes(z.read(next(name for name in z.namelist() if name.endswith(".shp"))))
    records = [
        (row["STUSPS"], row["NAME"], shape)
        for row, shape in zip(rows, shapes, strict=True) if row["STUSPS"] not in TERRITORIES
    ]
    if len(records) != 51:
        raise ValueError(f"Expected 50 states and DC, got {len(records)}")
    return (
        {code: name for code, name, _ in sorted(records)},
        {code: shape for code, _, shape in sorted(records)},
    )


def place_data(states):
    z = download(PLACES_URL, PLACES_SHA256)
    text = z.read(next(name for name in z.namelist() if name.endswith(".txt")))
    try:
        decoded = text.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = text.decode("latin-1")
    rows = (
        {key.strip(): value.strip() for key, value in row.items()}
        for row in csv.DictReader(io.StringIO(decoded), delimiter="|")
    )
    places = sorted(
        (row["USPS"], row["NAME"], float(row["INTPTLAT"]), float(row["INTPTLONG"]))
        for row in rows if row["USPS"] in states
    )
    if len(places) < 20_000:
        raise ValueError(f"Expected nationwide Census places, received only {len(places)}")
    return places


def write_asset(name, value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (HERE / name).write_bytes(gzip.compress(encoded, mtime=0))


if __name__ == "__main__":
    states, boundaries = state_data()
    places = place_data(states)
    write_asset("states.json.gz", boundaries)
    write_asset("places.json.gz", [states, places])
    print(f"Wrote {len(places)} places and {len(states)} state/DC boundaries.")
