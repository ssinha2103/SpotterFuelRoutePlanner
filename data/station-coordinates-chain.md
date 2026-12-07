# Chain station coordinate sources

The coordinates are from [All The Places](https://www.alltheplaces.xyz/) contributors, using the [2026-11-28-13-32-35 GeoJSON snapshot](https://alltheplaces-data.openaddresses.io/runs/2026-11-28-13-32-35/output.zip). The project publishes its data under the [CC0 1.0 waiver](https://creativecommons.org/publicdomain/zero/1.0/). The attribution here records the source and release.

| Snapshot member | Catalog matches |
| --- | ---: |
| `output/loves_us.geojson` | 518 |
| `output/pilot_flying_j.geojson` | 515 |
| `output/kwik_trip.geojson` | 321 |
| `output/travelcenters_of_america_us.geojson` | 56 |
| **Total** | **1,410** |

Download the four named ZIP members. The archive supports byte-range requests. Check for HTTP 206 and the expected `Content-Range` before reading the offsets so a fallback response does not transfer the full archive. The CSV's `source_url` points to the pinned archive and `source_ref` gives the matching member and store reference.

Match each local OPIS station ID to the same chain, numeric store reference, U.S. state, and normalized city in the published GeoJSON. Normalize case, accents and punctuation and strip leading zeroes from store references. Require one usable local identity and one distinct published point for the resulting key. Skip conflicting aliases, keys linked to multiple OPIS IDs, and missing references or locality fields. Take the coordinates from the published point and the name, city and state from a matching assessment row. All 1,410 points passed the project's state-polygon and source-identity checks across 44 states.

The project also includes ten points checked against official station pages. One matches the chain file with coordinates within one meter. The importer gives the official row precedence, for 1,419 unique priced stations when both files are used. This merge does not locate the remaining input stations. The runtime checks the road geometry and reachability of each recommended stop.

The assessment price file is a separate local input. The bundled tables contain matched station names, localities, and public coordinate evidence. During import, normalized name, city, and state must identify exactly one OPIS station ID in the local price file. The importer skips unmatched or ambiguous points. Prices and OPIS IDs stay in the local input and database. The import runs without sending the attachment to a coordinate provider.
