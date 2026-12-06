"""MCP server exposing the trip planner as tools for Claude Code (or any MCP client).

It runs the app's JSON API in-process (via Flask's test client), so it shares
all validation, location lookup and distance logic with the web UI and reads
and writes the same SQLite database. The web server doesn't need to be running.

    claude mcp add itinerary -- python3 /path/to/mcp_server.py
"""

import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.mcpserver import MCPServer  # noqa: E402

import app as itinerary  # noqa: E402


mcp = MCPServer(
    name="itinerary",
    instructions=(
        "Tools for the user's trip planner. Trips have days (YYYY-MM-DD); each day has an "
        "ordered list of places. Accommodation is a place with category 'accommodation' on "
        "its check-in day with a number of nights. Each day also has a to-do checklist "
        "(add_todo, update_todo, delete_todo). Always call get_trip before changing a "
        "trip so you know the ids and current order. Prefer giving a Google Maps link, an "
        "accurate address, or lat/lng (search_places finds them) so distances work."
    ),
)
_client = itinerary.app.test_client()


class ToolError(Exception):
    pass


def _call(method, path, body=None):
    resp = _client.open(path, method=method, json=body)
    data = resp.get_json(silent=True)
    if resp.status_code >= 400:
        raise ToolError((data or {}).get("error") or f"HTTP {resp.status_code}")
    return data


def _drop_none(**kwargs):
    return {k: v for k, v in kwargs.items() if v is not None}


@mcp.tool()
def list_trips() -> list:
    """List all trips (id, name, start_date, end_date)."""
    return _call("GET", "/api/trips")


@mcp.tool()
def get_trip(trip_id: int) -> dict:
    """Full itinerary for a trip: each day with its places in order, where the user is
    staying each night, distances between consecutive stops and from the accommodation,
    the day's to-do checklist, its start time and timetable (each item's 'schedule' has
    arrive/leave times and travel minutes), and the unscheduled 'ideas' list."""
    return _call("GET", f"/api/trips/{trip_id}")


@mcp.tool()
def create_trip(name: str, start_date: str, end_date: str) -> dict:
    """Create a trip. Dates are YYYY-MM-DD (inclusive)."""
    return _call("POST", "/api/trips", {"name": name, "start_date": start_date, "end_date": end_date})


@mcp.tool()
def update_trip(trip_id: int, name: str | None = None, start_date: str | None = None,
                end_date: str | None = None) -> dict:
    """Rename a trip or change its dates. Places on days outside the new range become unscheduled."""
    return _call("PATCH", f"/api/trips/{trip_id}",
                 _drop_none(name=name, start_date=start_date, end_date=end_date))


@mcp.tool()
def delete_trip(trip_id: int) -> dict:
    """Delete a trip and everything in it. Only do this when the user explicitly asks."""
    return _call("DELETE", f"/api/trips/{trip_id}")


@mcp.tool()
def add_place(
    trip_id: int,
    title: str | None = None,
    category: str = "sightseeing",
    day: str | None = None,
    start_time: str | None = None,
    maps_url: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    nights: int | None = None,
    notes: str | None = None,
    position: int | None = None,
    duration_minutes: int | None = None,
    travel_minutes: int | None = None,
) -> dict:
    """Add a place to a trip.

    category: accommodation, sightseeing, activity, food, transport or other.
    day: YYYY-MM-DD within the trip, or omit to add it to the unscheduled ideas list.
    start_time: HH:MM. nights: accommodation only.
    Location: give maps_url (any Google Maps link), address, or lat+lng. The title can be
    omitted when maps_url is a /maps/place/... link.
    position: 0-based slot within the day (default: end).
    duration_minutes: how long you spend there (drives the day's timetable).
    travel_minutes: travel time to get here from the previous stop, set by hand; omit to
    estimate it from the distance. start_time makes the place a fixed appointment.
    If the response has a 'warning', the location couldn't be resolved.
    """
    return _call("POST", f"/api/trips/{trip_id}/items", _drop_none(
        title=title, category=category, day=day, start_time=start_time, maps_url=maps_url,
        address=address, lat=lat, lng=lng, nights=nights, notes=notes, position=position,
        duration_minutes=duration_minutes, travel_minutes=travel_minutes))


@mcp.tool()
def update_place(
    item_id: int,
    title: str | None = None,
    category: str | None = None,
    day: str | None = None,
    start_time: str | None = None,
    maps_url: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    nights: int | None = None,
    notes: str | None = None,
    position: int | None = None,
    duration_minutes: int | None = None,
    travel_minutes: int | None = None,
    clear: list[str] | None = None,
) -> dict:
    """Change a place. Only the arguments you pass change. To blank a field, name it in
    `clear` (e.g. ["start_time", "notes"]); clearing "day" moves the place to unscheduled
    ideas. To move to another day pass day=YYYY-MM-DD (and optionally position).
    duration_minutes: time spent there. travel_minutes: travel time to get here, set by
    hand (clear it to go back to the distance-based estimate)."""
    body = _drop_none(title=title, category=category, day=day, start_time=start_time,
                      maps_url=maps_url, address=address, lat=lat, lng=lng, nights=nights,
                      notes=notes, position=position, duration_minutes=duration_minutes,
                      travel_minutes=travel_minutes)
    for field in clear or []:
        body[field] = None
    return _call("PATCH", f"/api/items/{item_id}", body)


@mcp.tool()
def delete_place(item_id: int) -> dict:
    """Remove a place from its trip."""
    return _call("DELETE", f"/api/items/{item_id}")


@mcp.tool()
def reorder_day(trip_id: int, day: str, item_ids: list[int]) -> dict:
    """Set the order of places on a day (YYYY-MM-DD, or "unscheduled"). Places listed
    from other days move onto this day; unlisted places already there go after them.
    Returns the updated trip."""
    return _call("PUT", f"/api/trips/{trip_id}/days/{day}/order", {"item_ids": item_ids})


@mcp.tool()
def set_day_start(trip_id: int, day: str, start_time: str | None = None) -> dict:
    """Set when a day starts (HH:MM, when you leave last night's place), or clear it with
    no start_time. With a start time and each place's duration_minutes, get_trip gives
    every stop an arrive/leave time. Returns the updated trip."""
    return _call("PUT", f"/api/trips/{trip_id}/days/{day}", {"start_time": start_time})


@mcp.tool()
def add_todo(trip_id: int, day: str, text: str, done: bool = False,
             position: int | None = None) -> dict:
    """Add a to-do to a day's checklist (e.g. "Book Penguin Parade tickets").
    day: YYYY-MM-DD within the trip; put a to-do on the day it's about.
    position: 0-based slot in that day's list (default: end)."""
    return _call("POST", f"/api/trips/{trip_id}/todos",
                 _drop_none(day=day, text=text, done=done, position=position))


@mcp.tool()
def update_todo(todo_id: int, text: str | None = None, done: bool | None = None,
                day: str | None = None, position: int | None = None) -> dict:
    """Change a to-do: tick it off (done=true), reword it, or move it to another day.
    Only the arguments you pass change."""
    return _call("PATCH", f"/api/todos/{todo_id}",
                 _drop_none(text=text, done=done, day=day, position=position))


@mcp.tool()
def delete_todo(todo_id: int) -> dict:
    """Remove a to-do."""
    return _call("DELETE", f"/api/todos/{todo_id}")


@mcp.tool()
def distance(from_item_id: int, to_item_id: int) -> dict:
    """Straight-line distance and rough travel-time estimate between two places."""
    return _call("POST", "/api/distance", {"from": from_item_id, "to": to_item_id})


@mcp.tool()
def search_places(query: str, trip_id: int | None = None, limit: int = 5) -> dict:
    """Search for places (restaurants, sights, hotels, addresses). Uses Google Maps
    (Places API) when the app has a GOOGLE_MAPS_API_KEY, otherwise OpenStreetMap.
    Pass trip_id to prefer results near that trip. Each result has name, address,
    lat, lng, maps_url (and rating with Google); pass maps_url plus lat/lng to add_place."""
    params = {"q": query, "limit": limit}
    if trip_id is not None:
        params["trip_id"] = trip_id
    return _call("GET", "/api/search?" + urllib.parse.urlencode(params))


if __name__ == "__main__":
    mcp.run("stdio")
