# Offline U.S. geography

`places.json.gz` contains 32,058 U.S. Census place names, state codes, and representative latitude/longitude values for the 50 states and Washington, DC. City inputs resolve to representative Census points. Supply explicit coordinates for a specific property or entrance.

`states.json.gz` contains the Census 1:500,000 state and DC boundary polygons. The API uses the polygons to check coordinate inputs. These cartographic polygons generalize shorelines and borders. A location immediately beside a coastline or border may require choosing another nearby routable point. The app's U.S. endpoint scope is the 50 states and DC.

| Asset | U.S. Census Bureau source | SHA-256 of original archive |
| --- | --- | --- |
| Place records | [2025 national places Gazetteer](https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_place_national.zip) | `49644173a453469d9bd77fb7a493b027f87567e209edaf2078aac7543ac2ee29` |
| State polygons | [2025 Cartographic Boundary Files](https://www2.census.gov/geo/tiger/GENZ2025/shp/cb_2025_us_state_500k.zip) | `9cbfe171dad1555e11770c981d8f4db9e687a65c86f5bdae684eeb487e2e9b80` |

The source data are U.S. Census Bureau public-domain materials. The builder removes unsupported territories, trims attribute fields, and rounds polygon vertices to six decimal places. [U.S. Census Bureau data and software terms](https://www.census.gov/about/policies/terms_of_use.html).

Rebuild with `python data/geography/build.py`. Application requests read the bundled files locally.

## Place suggestion ranking

`place-population.json.gz` ranks 2,824 Census places using the [GeoNames cities15000 snapshot](https://download.geonames.org/export/dump/cities15000.zip) fetched December 7, 2026. GeoNames provides this data under the [Creative Commons Attribution 4.0 license](https://creativecommons.org/licenses/by/4.0/). See the [GeoNames data export documentation](https://download.geonames.org/export/dump/readme.txt).

The builder matches U.S. place names and aliases within the same state and within 25 km of the Census point. The Census gazetteer supplies all suggestion labels and coordinates. Population ranks otherwise equal prefix matches, with deterministic ordering where a population is unavailable. The matched values are used only for ordering.

Run `python -m data.geography.build_population [cities15000.zip]` from the repository root to recreate the asset. The optional argument accepts an archived copy of the source, since the GeoNames download URL rolls forward. The builder verifies source SHA-256 `d483f21b7dc62e24ff6b8688652c83eb4f3027b601813dba41ed012356ff7fff`.
