import csv
import hashlib
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase

from stations.catalog import catalog_version, stations_in_bounds
from stations.models import Catalog

PRICE_HEADER = ["OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Rack ID", "Retail Price"]
COORDINATE_HEADER = ["station_id", "station_name", "city", "state", "latitude", "longitude", "source_url"]
PRICE_ROWS = [
    ["DEMO1", "Main Fuel", "101 Main St", "Chicago", "IL", "7", "1.00000001"],
    ["DEMO1", "Main Fuel", "101 Main St", "Chicago", "IL", "7", "1.00000001"],
    ["DEMO1", "Main Fuel", "101 Main St", "Chicago", "IL", "7", "1.00000002"],
    ["UNMAPPED", "No Point", "88 Main St", "Chicago", "IL", "7", "3.500"],
]
COORDINATE_ROWS = [["DEMO1", "main fuel", " Chicago ", "IL", 41.8781, -87.6298, "https://example.com/verified"]]


class CatalogTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prices = Path(tmp.name) / "prices.csv"
        self.coordinates = Path(tmp.name) / "coordinates.csv"
        self.write(self.prices, PRICE_HEADER, PRICE_ROWS)
        self.write(self.coordinates, COORDINATE_HEADER, COORDINATE_ROWS)

    def write(self, path, header, rows):
        with path.open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            writer.writerows(rows)

    def run_import(self):
        output = StringIO()
        call_command("import_stations", prices=self.prices, coordinates=self.coordinates, stdout=output)
        return output.getvalue()

    def test_import_uses_distinct_price_median_and_input_hash(self):
        self.assertIsNone(catalog_version())
        self.run_import()
        catalog = Catalog.objects.get()
        self.assertEqual(catalog.price_sha256, hashlib.sha256(self.prices.read_bytes()).hexdigest())
        self.assertEqual((catalog.source_rows, catalog.priced_stations, catalog.mapped_stations), (4, 2, 1))
        stations = stations_in_bounds(-88, 41, -87, 42)
        self.assertEqual(len(stations), 1)
        self.assertEqual(stations[0].price, Decimal("1.000000015"))
        self.assertEqual(stations[0].name, "Main Fuel")
        self.assertFalse(stations_in_bounds(-110, 41, -100, 42))
        initial_version = catalog_version()
        self.assertIn("already imported", self.run_import())
        self.assertEqual(catalog_version(), initial_version)

    def test_rejected_import_preserves_previous_catalog(self):
        self.run_import()
        initial_version = catalog_version()
        invalid_rows = [COORDINATE_ROWS[0].copy()]
        invalid_rows[0][5] = -112.074
        self.write(self.coordinates, COORDINATE_HEADER, invalid_rows)
        with self.assertRaisesMessage(CommandError, "Coordinate lies outside IL"):
            self.run_import()
        self.assertEqual(catalog_version(), initial_version)
        self.assertEqual(len(stations_in_bounds(-88, 41, -87, 42)), 1)

    def test_wrong_station_name_cannot_join_by_station_id_alone(self):
        wrong_point = COORDINATE_ROWS[0].copy()
        wrong_point[1] = "Other station"
        self.write(self.coordinates, COORDINATE_HEADER, [wrong_point])
        with self.assertRaisesMessage(CommandError, "Coordinate name does not match"):
            self.run_import()
        self.assertIsNone(catalog_version())

    def test_prices_include_california_and_exclude_canadian_provinces(self):
        prices = PRICE_ROWS + [
            ["CAL", "California Fuel", "101 Main St", "Los Angeles", "CA", "7", "3.00"],
            ["ONT", "Canadian Fuel", "23 Main St", "Toronto", "ON", "7", "3.00"],
        ]
        coordinates = COORDINATE_ROWS + [
            ["CAL", "California Fuel", "Los Angeles", "CA", 34.0522, -118.2437, "https://example.com/ca"],
            ["ONT", "Canadian Fuel", "Toronto", "ON", 43.6532, -79.3832, "https://example.com/on"],
        ]
        self.write(self.prices, PRICE_HEADER, prices)
        self.write(self.coordinates, COORDINATE_HEADER, coordinates)
        self.run_import()
        catalog = Catalog.objects.get()
        self.assertEqual((catalog.source_rows, catalog.priced_stations, catalog.mapped_stations), (6, 3, 2))
        self.assertEqual(stations_in_bounds(-119, 33, -117, 35)[0].state, "CA")
        self.assertFalse(stations_in_bounds(-80, 43, -79, 44))

    def test_default_import_merges_both_files_with_reviewed_precedence(self):
        chain = self.coordinates.with_name("chain.csv")
        chain_rows = [
            ["DEMO1", "Main Fuel", "Chicago", "IL", 41.8861, -87.6298, "https://example.com/chain/1"],
            ["UNMAPPED", "No Point", "Chicago", "IL", 41.8785, -87.6308, "https://example.com/chain/2"],
        ]
        reviewed = self.coordinates.with_name("reviewed.csv")
        self.write(reviewed, COORDINATE_HEADER[1:], [row[1:] for row in COORDINATE_ROWS])
        self.write(chain, COORDINATE_HEADER[1:], [row[1:] for row in chain_rows])
        with patch.multiple(
            "stations.management.commands.import_stations",
            BUNDLED_COORDINATES=reviewed,
            BUNDLED_CHAIN_COORDINATES=chain,
        ):
            call_command("import_stations", prices=self.prices, stdout=StringIO())
            points = stations_in_bounds(-88, 41, -87, 42)
            self.assertEqual([(point.id, point.latitude) for point in points], [
                ("DEMO1", 41.8781), ("UNMAPPED", 41.8785),
            ])
            version = catalog_version()
            chain_rows[1][-1] = "https://example.com/chain/updated"
            self.write(chain, COORDINATE_HEADER[1:], [row[1:] for row in chain_rows])
            call_command("import_stations", prices=self.prices, stdout=StringIO())
            self.assertNotEqual(catalog_version(), version)

            self.run_import()
            self.assertEqual(len(stations_in_bounds(-88, 41, -87, 42)), 1)

    def test_bundled_point_skips_ambiguous_price_identities(self):
        self.write(self.prices, PRICE_HEADER, PRICE_ROWS + [
            ["OTHER", "Main-Fuel", "99 Other St", "Chicago", "IL", "7", "3.00"],
        ])
        self.write(self.coordinates, COORDINATE_HEADER[1:], [row[1:] for row in COORDINATE_ROWS])
        with patch.multiple(
            "stations.management.commands.import_stations",
            BUNDLED_COORDINATES=self.coordinates,
            BUNDLED_CHAIN_COORDINATES=self.coordinates.with_name("absent.csv"),
        ):
            with self.assertRaisesMessage(CommandError, "No price records match verified station coordinates"):
                call_command("import_stations", prices=self.prices, stdout=StringIO())
        self.assertIsNone(catalog_version())
