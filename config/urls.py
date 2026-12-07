from django.urls import path

from trips import api
from trips.place_api import place_suggestions


urlpatterns = [
    path("", api.index, name="index"),
    path("healthz", api.health, name="health"),
    path("api/v1/places", place_suggestions, name="place-suggestions"),
    path("api/v1/trip-plans", api.trip_plans, name="trip-plans"),
]
