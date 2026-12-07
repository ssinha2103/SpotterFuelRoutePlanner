from django.db import models


class Catalog(models.Model):
    id = models.CharField(max_length=12, primary_key=True)
    version = models.CharField(max_length=64)
    price_sha256 = models.CharField(max_length=64)
    coordinates_sha256 = models.CharField(max_length=64)
    source_rows = models.PositiveIntegerField()
    priced_stations = models.PositiveIntegerField()
    mapped_stations = models.PositiveIntegerField()


class FuelStation(models.Model):
    id = models.CharField(max_length=24, primary_key=True)
    name = models.CharField(max_length=240)
    address = models.CharField(max_length=240)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2)
    latitude = models.FloatField()
    longitude = models.FloatField()
    price_nanos = models.PositiveBigIntegerField()
    source_url = models.URLField(max_length=500)
    source_ref = models.CharField(max_length=180, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["longitude", "latitude"], name="station_lon_lat_idx")
        ]
