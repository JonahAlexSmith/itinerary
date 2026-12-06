# Itinerary API

JSON API served by the app at `http://localhost:5000/api`. No auth (it's meant for local use).
Send bodies as JSON with `Content-Type: application/json`. Errors return `{"error": "..."}` with a 4xx status.

## Trips

| Method | Path | Body |
|---|---|---|
| GET | `/api/trips` | – list trips |
| POST | `/api/trips` | `{"name", "start_date", "end_date"}` (dates `YYYY-MM-DD`) |
| GET | `/api/trips/<id>` | – full itinerary (see below) |
| PATCH | `/api/trips/<id>` | any of `name`, `start_date`, `end_date` |
| DELETE | `/api/trips/<id>` | – deletes trip and its items |

`GET /api/trips/<id>` returns the trip plus:

- `days[]`, one per date: `day`, `number`, `weekday`, `staying_at` (accommodation for that night, with `night`/`of_nights`), `checking_out_of`, `total_km`, `route_url`, and `items[]` in order.
- Each item has its fields plus `distance_from_previous` (`km`, `text`, `estimate`, `directions_url`, and `from` for the first stop, measured from last night's accommodation), `distance_from_accommodation`, and `schedule`: `arrive`, `leave`, `travel_minutes`, `travel_source` (`manual` or `estimate`), `fixed_time`, `late_minutes` and `spare_minutes`.
- Each day also has `start_time`, `end_time`, `travel_minutes` (total), `back_at_accommodation` (the drive back when tonight's place isn't one of the day's stops), `stops_missing_duration` and `late_stops`.
- Each day also has `todos[]`: `id`, `day`, `position`, `text`, `done`.
- `unscheduled[]` lists ideas not on a day yet.
- `todos_outside_trip[]` appears only if to-dos sit on dates no longer in the trip (after the dates changed).

## Items (places)

| Method | Path | Body |
|---|---|---|
| POST | `/api/trips/<id>/items` | item fields (below) |
| GET | `/api/items/<id>` | – |
| PATCH | `/api/items/<id>` | only the fields to change; `null` clears a field |
| DELETE | `/api/items/<id>` | – |

Item fields:

| Field | Notes |
|---|---|
| `title` | Optional if `maps_url` is a `/maps/place/...` link: the place name is used |
| `category` | `accommodation`, `sightseeing`, `activity`, `food`, `transport`, `other` |
| `day` | `YYYY-MM-DD` within the trip, or `null` for unscheduled |
| `start_time` | `HH:MM`. A fixed appointment: the day's timetable keeps it at this time and flags it if you'd arrive late |
| `maps_url` | Any Google Maps link, including `maps.app.goo.gl` short links. Coordinates are read from it |
| `address` | Looked up with OpenStreetMap if the link has no coordinates, or if there's no link |
| `lat`, `lng` | Set the location by hand (overrides lookup) |
| `nights` | Accommodation only: how many nights from `day` (default 1) |
| `notes` | Free text |
| `duration_minutes` | Time spent at the place, in minutes |
| `travel_minutes` | Travel time to get here from the previous stop (or from last night's accommodation), set by hand. `null` means estimate it from the distance |
| `position` | 0-based position within its day (insert/move) |

If a location can't be found, the response has a `warning` and the item is saved without coordinates.

## Day timetable

`PUT /api/trips/<id>/days/<YYYY-MM-DD>` with `{"start_time": "08:00"}` sets when a day starts (`null` clears it).
Each stop then gets arrive/leave times: the previous stop's leave time (or the day start), plus travel time, plus
`duration_minutes`. Without a day start, timing begins at the first stop with a fixed `start_time`.

## Ordering

`PUT /api/trips/<id>/days/<YYYY-MM-DD>/order` with `{"item_ids": [3, 1, 2]}` sets the order of a day.
Listed items from other days move onto this day; unlisted items already on the day go after them.
Use `unscheduled` in place of the date to order the ideas list.

## To-dos

Each day has a checklist: bookings, tickets, things to check.

| Method | Path | Body |
|---|---|---|
| POST | `/api/trips/<id>/todos` | `{"day": "YYYY-MM-DD", "text", "done"?, "position"?}` |
| GET | `/api/todos/<id>` | – |
| PATCH | `/api/todos/<id>` | any of `text`, `done` (true/false), `day` (moves it), `position` |
| DELETE | `/api/todos/<id>` | – |

`day` must be within the trip. `position` is 0-based within the day (default: end).

## Distance

`POST /api/distance` with `{"from": <item_id or {"lat","lng"}>, "to": ...}` returns
`km`, `text`, `estimate`, `directions_url`.

Distances are straight-line (haversine). The `estimate` is a rough walk/drive time: roads are taken as 25% longer than a straight line, and driving speed rises from town speeds for the first few km to 100 km/h on long trips. Set `travel_minutes` on a place to use a real time instead.

## Examples

```sh
curl -s localhost:5000/api/trips
curl -s -X POST localhost:5000/api/trips/1/items -H 'Content-Type: application/json' \
  -d '{"day":"2027-04-02","category":"food","maps_url":"https://maps.app.goo.gl/XXXX","start_time":"19:30"}'
curl -s -X PATCH localhost:5000/api/items/5 -H 'Content-Type: application/json' -d '{"day":"2027-04-03"}'
```

## Search

`GET /api/search?q=<text>&trip_id=<id>&limit=5` searches for places. It uses Google Places when
`GOOGLE_MAPS_API_KEY` is set, otherwise OpenStreetMap. `trip_id` biases results toward that trip.
It returns `{"source", "results": [{name, address, lat, lng, maps_url, rating, type, source}]}`.

## MCP

`mcp_server.py` exposes the same operations as MCP tools: `list_trips`, `get_trip`, `create_trip`,
`update_trip`, `delete_trip`, `add_place`, `update_place`, `delete_place`, `reorder_day`, `set_day_start`, `add_todo`,
`update_todo`, `delete_todo`, `distance` and `search_places`.
