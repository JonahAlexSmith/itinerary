"""A simple trip planner / itinerary app.

Trips have a date range; each day holds an ordered list of places.
Places link to Google Maps, and the app shows the distance between
consecutive stops and from where you're staying that night.
"""

import json
import math
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from datetime import date, timedelta

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,
                   send_from_directory, url_for)
from markupsafe import Markup, escape

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config["DATABASE"] = os.environ.get(
    "ITINERARY_DB", os.path.join(app.root_path, "itinerary.db")
)

USER_AGENT = "simple-trip-planner/1.0"
MAX_TRIP_DAYS = 120

# key -> (label, icon)
CATEGORIES = {
    "accommodation": ("Accommodation", "🛏️"),
    "sightseeing": ("Sightseeing", "📸"),
    "activity": ("Activity", "🎟️"),
    "food": ("Food & drink", "🍽️"),
    "transport": ("Transport", "🚆"),
    "other": ("Other", "📍"),
}

# One colour per day, cycled, for the map and the day headers.
DAY_COLOURS = [
    "#e4572e", "#2e86ab", "#3bb273", "#a23b72", "#f18f01",
    "#6c5ce7", "#00a6a6", "#c44536", "#4f6d7a", "#8a6d3b",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS trips (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date   TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id    INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    day        TEXT,               -- ISO date, NULL = unscheduled
    position   INTEGER NOT NULL DEFAULT 0,
    title      TEXT NOT NULL,
    category   TEXT NOT NULL DEFAULT 'other',
    start_time TEXT,
    maps_url   TEXT,
    address    TEXT,
    lat        REAL,
    lng        REAL,
    nights     INTEGER,            -- accommodation only
    notes      TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_trip_day ON items(trip_id, day, position);
CREATE TABLE IF NOT EXISTS todos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id    INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,      -- ISO date the to-do belongs to
    position   INTEGER NOT NULL DEFAULT 0,
    text       TEXT NOT NULL,
    done       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_todos_trip_day ON todos(trip_id, day, position);
CREATE TABLE IF NOT EXISTS day_plans (
    trip_id    INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,      -- ISO date
    start_time TEXT,               -- HH:MM the day starts (leaving last night's place)
    PRIMARY KEY (trip_id, day)
);
"""

# Columns added after the first release: (table, column, type). init_db adds any missing.
MIGRATIONS = [
    ("items", "duration_minutes", "INTEGER"),  # time spent at the place
    ("items", "travel_minutes", "INTEGER"),    # set by hand: travel time to get here
]


# --------------------------------------------------------------------------- db

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with sqlite3.connect(app.config["DATABASE"]) as db:
        db.executescript(SCHEMA)
        for table, column, kind in MIGRATIONS:
            existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def get_trip(trip_id):
    trip = get_db().execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
    if trip is None:
        abort(404)
    return trip


def get_item(item_id):
    item = get_db().execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        abort(404)
    return item


def get_todo(todo_id):
    todo = get_db().execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    if todo is None:
        abort(404)
    return todo


# -------------------------------------------------------------------- locations

_NUM = r"(-?\d{1,3}(?:\.\d+)?)"
_COORD_PATTERNS = [
    # Exact place pin, e.g. .../data=!3m1!4b1!4m6!3m5!...!3d48.8583701!4d2.2944813
    re.compile(r"!3d" + _NUM + r"!4d" + _NUM),
    # ?q=48.85,2.29  ?query=  ?ll=  ?destination=
    re.compile(r"[?&](?:q|query|ll|destination|center)=" + _NUM + r"(?:,|%2C)\s*(?:\+)?" + _NUM),
    # Map viewport, e.g. /@48.8583701,2.2944813,17z
    re.compile(r"@" + _NUM + r"," + _NUM),
]


def _valid(lat, lng):
    return -90 <= lat <= 90 and -180 <= lng <= 180


def coords_from_url(url):
    for pattern in _COORD_PATTERNS:
        match = pattern.search(url)
        if match:
            lat, lng = float(match.group(1)), float(match.group(2))
            if _valid(lat, lng):
                return lat, lng
    return None


def place_name_from_url(url):
    """The human-readable place name in a Google Maps link, if there is one."""
    parsed = urllib.parse.urlparse(url)
    match = re.search(r"/maps/place/([^/]+)", parsed.path)
    if match:
        return urllib.parse.unquote_plus(match.group(1)).strip()
    query = urllib.parse.parse_qs(parsed.query)
    for key in ("q", "query", "destination"):
        if key in query and not coords_from_url(f"?q={query[key][0]}"):
            return query[key][0].strip()
    return None


def expand_short_url(url):
    """Follow maps.app.goo.gl / goo.gl redirects to the full Google Maps URL."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if not (host.endswith("goo.gl") or host == "g.co"):
        return url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as resp:
            final = resp.geturl()
    except Exception:
        return url
    # EU cookie-consent interstitial keeps the real URL in ?continue=
    parsed = urllib.parse.urlparse(final)
    if parsed.netloc.startswith("consent."):
        cont = urllib.parse.parse_qs(parsed.query).get("continue")
        if cont:
            final = cont[0]
    return final


def geocode(query):
    """Look up an address with OpenStreetMap's Nominatim (no API key needed)."""
    if not query:
        return None
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {"q": query, "format": "json", "limit": 1}
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as resp:
            results = json.load(resp)
    except Exception:
        return None
    if results:
        return float(results[0]["lat"]), float(results[0]["lon"])
    return None


_trip_centre_cache = {}


def trip_centre(name):
    """Where to centre an empty trip's map: look up the trip name (cached)."""
    if name not in _trip_centre_cache:
        _trip_centre_cache[name] = geocode(name)
    return _trip_centre_cache[name]


def google_search_url(query):
    return "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(query)


def resolve_location(maps_url, address):
    """Work out (lat, lng, maps_url, place_name) from a link and/or an address."""
    coords = place_name = None
    if maps_url:
        expanded = expand_short_url(maps_url)
        coords = coords_from_url(expanded)
        place_name = place_name_from_url(expanded)
        if coords is None:
            coords = geocode(address) or geocode(place_name)
    elif address:
        coords = geocode(address)
        maps_url = google_search_url(address)
    lat, lng = coords if coords else (None, None)
    return lat, lng, maps_url, place_name


GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()


def search_places(query, near=None, limit=5):
    """Search for places. Uses the Google Places API when GOOGLE_MAPS_API_KEY is set,
    otherwise OpenStreetMap Nominatim. `near` is an optional (lat, lng) to bias results.
    Returns a list of {name, address, lat, lng, maps_url, rating, type, source}."""
    query = (query or "").strip()
    if not query:
        return []
    limit = max(1, min(int(limit), 10))
    if GOOGLE_MAPS_API_KEY:
        body = {"textQuery": query, "maxResultCount": limit}
        if near:
            body["locationBias"] = {"circle": {
                "center": {"latitude": near[0], "longitude": near[1]}, "radius": 50000.0}}
        req = urllib.request.Request(
            "https://places.googleapis.com/v1/places:searchText",
            data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": GOOGLE_MAPS_API_KEY,
                "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location,"
                                    "places.googleMapsUri,places.rating,places.primaryTypeDisplayName",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            places = json.load(resp).get("places", [])
        return [{
            "name": p.get("displayName", {}).get("text"),
            "address": p.get("formattedAddress"),
            "lat": p["location"]["latitude"],
            "lng": p["location"]["longitude"],
            "maps_url": p.get("googleMapsUri"),
            "rating": p.get("rating"),
            "type": p.get("primaryTypeDisplayName", {}).get("text"),
            "source": "google",
        } for p in places if "location" in p]

    params = {"q": query, "format": "json", "limit": limit, "addressdetails": 0}
    if near:
        d = 0.5  # ~50 km box, preferred but not required
        params["viewbox"] = f"{near[1]-d},{near[0]+d},{near[1]+d},{near[0]-d}"
    req = urllib.request.Request(
        "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params),
        headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=10) as resp:
        results = json.load(resp)
    out = []
    for r in results:
        name, _, rest = (r.get("display_name") or "").partition(", ")
        out.append({
            "name": r.get("name") or name,
            "address": rest or None,
            "lat": float(r["lat"]),
            "lng": float(r["lon"]),
            "maps_url": google_search_url(f"{r.get('name') or name} {r['lat']},{r['lon']}"),
            "rating": None,
            "type": (r.get("type") or "").replace("_", " ") or None,
            "source": "openstreetmap",
        })
    return out


def trip_bias_point(trip_id):
    """A point to bias searches toward: the middle of the trip's places, or its name."""
    rows = get_db().execute(
        "SELECT AVG(lat), AVG(lng) FROM items WHERE trip_id = ? AND lat IS NOT NULL", (trip_id,)
    ).fetchone()
    if rows[0] is not None:
        return rows[0], rows[1]
    trip = get_db().execute("SELECT name FROM trips WHERE id = ?", (trip_id,)).fetchone()
    return trip_centre(trip["name"]) if trip else None


# -------------------------------------------------------------------- distances

def haversine_km(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(h))


# Rough driving speeds by how far into the trip you are: the first few km are town
# streets, longer trips are mostly highway. Each tier is (km in this tier, km/h).
DRIVE_TIERS = ((10, 30), (30, 50), (60, 70), (math.inf, 100))
ROAD_FACTOR = 1.25  # roads aren't straight lines
WALK_MAX_KM = 3


def estimate_travel(km):
    """Estimated minutes and mode ("walk" or "drive") for a straight-line distance."""
    road_km = km * ROAD_FACTOR
    if road_km <= WALK_MAX_KM:
        return max(1, round(road_km / 4.8 * 60)), "walk"
    mins, left = 5.0, road_km  # 5 min to park / get going
    for tier_km, speed in DRIVE_TIERS:
        step = min(left, tier_km)
        mins += step / speed * 60
        left -= step
        if left <= 0:
            break
    return round(mins), "drive"


def fmt_minutes(mins):
    """90 -> '1 h 30 min', 45 -> '45 min', 120 -> '2 h'."""
    mins = int(round(mins))
    h, m = divmod(mins, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m} min" if m else f"{h} h"


def describe_distance(km):
    """Straight-line distance plus a rough travel-time guess."""
    text = f"{km * 1000:.0f} m" if km < 1 else f"{km:.1f} km"
    mins, mode = estimate_travel(km)
    return {"km": km, "text": text, "mins": mins, "mode": mode,
            "eta": f"~{fmt_minutes(mins)} {mode}"}


# ------------------------------------------------------------------- clock times

def parse_clock(value):
    """'08:30' -> 510 minutes after midnight, or None."""
    if not value:
        return None
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value))
    if not match:
        return None
    h, m = int(match.group(1)), int(match.group(2))
    return h * 60 + m if h < 24 and m < 60 else None


def fmt_clock(mins):
    """510 -> '08:30'; past midnight gets a '+1'."""
    if mins is None:
        return None
    mins = int(round(mins))
    day, rest = divmod(mins, 24 * 60)
    text = f"{rest // 60:02d}:{rest % 60:02d}"
    return text + (f" (+{day})" if day else "")


_DURATION_RE = re.compile(
    r"^\s*(?:(?P<h>\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hours?))?\s*(?:(?P<m>\d+)\s*(?:m|min|mins|minutes?)?)?\s*$",
    re.I)


def parse_duration(value):
    """Minutes from '90', '90 min', '1h', '1h30', '1h 30m', '1.5h' or '1:30'.
    Returns (minutes or None if blank, error or None)."""
    text = ("" if value is None else str(value)).strip()
    if not text:
        return None, None
    clock = re.fullmatch(r"(\d+):(\d{2})", text)
    if clock:
        mins = int(clock.group(1)) * 60 + int(clock.group(2))
    else:
        match = _DURATION_RE.match(text)
        if not match or not (match.group("h") or match.group("m")):
            return None, f"Couldn't read “{text}” as a length of time. Try 90, 1h30 or 1:30."
        mins = round(float(match.group("h") or 0) * 60) + int(match.group("m") or 0)
    if mins > 24 * 60:
        return None, "Times longer than 24 hours aren't supported."
    return mins, None


def directions_url(points, mode=None):
    """Google Maps directions through one or more lat/lng points."""
    path = "/".join(f"{p[0]:.6f},{p[1]:.6f}" for p in points)
    url = f"https://www.google.com/maps/dir/{path}"
    if mode:
        url += {"walking": "/data=!4m2!4m1!3e2", "driving": "/data=!4m2!4m1!3e0"}[mode]
    return url


def has_coords(item):
    return item["lat"] is not None and item["lng"] is not None


def point(item):
    return (item["lat"], item["lng"])


# ------------------------------------------------------------------ day builder

def trip_days(trip):
    start = date.fromisoformat(trip["start_date"])
    end = date.fromisoformat(trip["end_date"])
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def build_itinerary(trip):
    items = get_db().execute(
        "SELECT * FROM items WHERE trip_id = ? ORDER BY day, position, id", (trip["id"],)
    ).fetchall()
    days = trip_days(trip)
    day_isos = {d.isoformat() for d in days}

    by_day = {d.isoformat(): [] for d in days}
    unscheduled = []
    for item in items:
        if item["day"] in day_isos:
            by_day[item["day"]].append(item)
        else:
            unscheduled.append(item)

    todos_by_day = {iso: [] for iso in day_isos}
    stray_todos = []  # on dates no longer in the trip (after the dates changed)
    for todo in get_db().execute(
        "SELECT * FROM todos WHERE trip_id = ? ORDER BY day, position, id", (trip["id"],)
    ):
        todos_by_day.get(todo["day"], stray_todos).append(todo)

    day_starts = {r["day"]: r["start_time"] for r in get_db().execute(
        "SELECT day, start_time FROM day_plans WHERE trip_id = ?", (trip["id"],))}

    stays = [i for i in items if i["category"] == "accommodation" and i["day"] in day_isos]

    def stay_on(d):
        """(where you sleep tonight, which night, total nights) and where you check out."""
        staying = checkout = None
        for acc in stays:
            check_in = date.fromisoformat(acc["day"])
            nights = acc["nights"] or 1
            check_out = check_in + timedelta(days=nights)
            if check_in <= d < check_out:
                staying = (acc, (d - check_in).days + 1, nights)
            elif d == check_out:
                checkout = acc
        return staying, checkout

    map_points = []
    out_days = []
    for idx, d in enumerate(days):
        iso = d.isoformat()
        colour = DAY_COLOURS[idx % len(DAY_COLOURS)]
        staying, checkout = stay_on(d)
        base = staying[0] if staying else checkout
        base_pt = point(base) if base is not None and has_coords(base) else None

        # The day's route runs from where you slept last night to where you sleep tonight.
        # (On a check-in day tonight's place is usually one of the day's stops already.)
        last_night = stay_on(d - timedelta(days=1))[0]
        start_pt = point(last_night[0]) if last_night and has_coords(last_night[0]) else None
        end_pt = point(staying[0]) if staying and has_coords(staying[0]) else None
        day_ids = {item["id"] for item in by_day[iso]}
        if staying and staying[0]["id"] in day_ids:
            end_pt = None

        rows, prev, total_km, stop_no = [], None, 0.0, 0
        route = [start_pt] if start_pt else []
        # Where the day's travel starts from: last night's place, until the first stop.
        prev_pt = start_pt
        prev_label = last_night[0]["title"] if start_pt else None
        for item in by_day[iso]:
            row = {"item": item, "leg": None, "from_base": None, "stop": None,
                   "travel": None, "sched": None}
            if has_coords(item):
                stop_no += 1
                row["stop"] = stop_no
                if prev_pt is not None and prev_pt != point(item):
                    leg = describe_distance(haversine_km(prev_pt, point(item)))
                    leg["url"] = directions_url([prev_pt, point(item)])
                    leg["from"] = prev_label if prev is None else None
                    row["leg"] = leg
                    if prev is not None:
                        total_km += leg["km"]
                if base_pt and base["id"] != item["id"]:
                    row["from_base"] = describe_distance(haversine_km(base_pt, point(item)))
                if not route or route[-1] != point(item):
                    route.append(point(item))
                map_points.append({
                    "lat": item["lat"], "lng": item["lng"], "title": item["title"],
                    "day": idx, "stop": stop_no, "colour": colour,
                    "icon": CATEGORIES.get(item["category"], CATEGORIES["other"])[1],
                    "id": item["id"],
                })
                prev, prev_pt, prev_label = item, point(item), item["title"]
            # Travel time to get here: set by hand, else estimated from the distance.
            if item["travel_minutes"] is not None:
                row["travel"] = {"mins": item["travel_minutes"], "source": "manual"}
            elif row["leg"]:
                row["travel"] = {"mins": row["leg"]["mins"], "source": "estimate",
                                 "mode": row["leg"]["mode"]}
            rows.append(row)
        if end_pt and (not route or route[-1] != end_pt):
            route.append(end_pt)

        # Back to tonight's place at the end of the day (when it isn't one of today's stops).
        return_leg = None
        if end_pt and prev_pt and prev_pt != end_pt and prev is not None:
            return_leg = describe_distance(haversine_km(prev_pt, end_pt))
            return_leg["to"] = staying[0]["title"]

        schedule = build_schedule(day_starts.get(iso), rows, return_leg)

        out_days.append({
            "iso": iso,
            "date": d,
            "number": idx + 1,
            "colour": colour,
            "rows": rows,
            "staying": staying,
            "checkout": checkout if (checkout and (not staying or staying[0]["id"] != checkout["id"])) else None,
            "total": describe_distance(total_km) if total_km else None,
            "route_url": directions_url(route) if len(route) >= 2 else None,
            "todos": todos_by_day[iso],
            "todos_done": sum(1 for t in todos_by_day[iso] if t["done"]),
            "start_time": day_starts.get(iso),
            "schedule": schedule,
            "return_leg": return_leg,
        })

    return out_days, unscheduled, map_points, stray_todos


def build_schedule(day_start, rows, return_leg):
    """Work out arrive/leave times for each row (sets row["sched"]) and a day summary.

    The day starts at day_start (HH:MM). Each stop adds its travel time, then its
    duration. A stop with its own start_time is a fixed appointment: you arrive then
    (we note any spare time, or how late you'd be). Without a day start, timing begins
    at the first stop with a fixed time."""
    clock = parse_clock(day_start)
    travel_total = 0
    missing_durations = 0
    for row in rows:
        item = row["item"]
        travel = row["travel"]["mins"] if row["travel"] else 0
        travel_total += travel
        fixed = parse_clock(item["start_time"])
        sched = {"arrive": None, "leave": None, "late": 0, "spare": 0, "fixed": fixed is not None}
        eta = clock + travel if clock is not None else None
        if fixed is not None:
            if eta is not None:
                # Times are compared within the day; a fixed time earlier than when you
                # could get there means you'd be late.
                sched["late"] = max(0, eta - fixed)
                sched["spare"] = max(0, fixed - eta)
            arrive = fixed if not sched["late"] else eta
        else:
            arrive = eta
        sched["arrive"] = arrive
        overnight = item["category"] == "accommodation" and item["nights"]
        duration = item["duration_minutes"]
        if arrive is not None:
            if duration:
                sched["leave"] = arrive + duration
            elif not overnight:
                missing_durations += 1
            clock = sched["leave"] if sched["leave"] is not None else arrive
        row["sched"] = sched

    end = clock
    back = None
    if return_leg:
        travel_total += return_leg["mins"]
        if clock is not None:
            back = clock + return_leg["mins"]
            end = back
    begin = parse_clock(day_start)
    if begin is None:  # no day start: timing begins at the first fixed time
        begin = next((r["sched"]["arrive"] for r in rows if r["sched"]["arrive"] is not None), None)
    return {
        "timed": begin is not None,
        "start": day_start,
        "begin": begin,
        "end": end,
        "back": back,
        "travel_minutes": travel_total,
        "missing_durations": missing_durations,
        "late_stops": sum(1 for r in rows if r["sched"]["late"]),
    }


# ----------------------------------------------------------------------- helpers

@app.context_processor
def inject_globals():
    return {"google_search": bool(GOOGLE_MAPS_API_KEY)}


@app.template_filter("cat_icon")
def cat_icon(key):
    return CATEGORIES.get(key, CATEGORIES["other"])[1]


@app.template_filter("cat_label")
def cat_label(key):
    return CATEGORIES.get(key, CATEGORIES["other"])[0]


@app.template_filter("clock")
def clock_filter(mins):
    return fmt_clock(mins) or ""


@app.template_filter("minutes")
def minutes_filter(mins):
    return "" if mins is None else fmt_minutes(mins)


@app.template_filter("dur_input")
def dur_input_filter(value):
    """Show stored minutes in the form as e.g. '1h 30m'; leave typed text alone."""
    if value is None or value == "":
        return ""
    if isinstance(value, int):
        h, m = divmod(value, 60)
        return f"{h}h {m}m" if h and m else (f"{h}h" if h else f"{m}m")
    return value


DOCUMENTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "documents")
_LINK_RE = re.compile(r"(https?://[^\s<>\"']+|/documents/[^\s<>\"']+)")


@app.get("/documents/<path:name>")
def document(name):
    """Files saved in documents/ (booking confirmations, tickets), linked from notes."""
    return send_from_directory(DOCUMENTS_DIR, name)


@app.template_filter("linkify")
def linkify(text):
    """Escape text and turn web links and /documents/... paths into clickable links."""
    out = []
    for i, part in enumerate(_LINK_RE.split(text or "")):
        if i % 2:
            trail = re.search(r"[.,;:)]+$", part)  # keep sentence punctuation out of the link
            url, tail = (part[:trail.start()], trail.group()) if trail else (part, "")
            label = os.path.basename(url) if url.startswith("/documents/") else url
            out.append(Markup('<a href="{0}" target="_blank" rel="noopener">{1}</a>{2}').format(url, label, tail))
        else:
            out.append(escape(part))
    return Markup("").join(out)


@app.template_filter("nice_date")
def nice_date(value, fmt="%a %-d %b"):
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return value.strftime(fmt)


def parse_trip_form(form):
    name = form.get("name", "").strip()
    try:
        start = date.fromisoformat(form.get("start_date", ""))
        end = date.fromisoformat(form.get("end_date", ""))
    except ValueError:
        return None, "Please pick a start and end date."
    if not name:
        return None, "Give your trip a name."
    if end < start:
        return None, "The end date is before the start date."
    if (end - start).days + 1 > MAX_TRIP_DAYS:
        return None, f"Trips are limited to {MAX_TRIP_DAYS} days."
    return (name, start.isoformat(), end.isoformat()), None


def next_position(trip_id, day):
    row = get_db().execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM items WHERE trip_id = ? AND day IS ?",
        (trip_id, day),
    ).fetchone()
    return row[0]


def _float_or_none(value):
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def save_item_from_form(trip, form, existing=None):
    """Create or update an item. Returns (item_id, error, warning)."""
    title = form.get("title", "").strip()
    category = form.get("category", "other")
    if category not in CATEGORIES:
        category = "other"
    day = form.get("day") or None
    if day and day not in {d.isoformat() for d in trip_days(trip)}:
        day = None
    start_time = form.get("start_time", "").strip() or None
    if start_time and parse_clock(start_time) is None:
        return None, "Give the time as HH:MM, e.g. 09:30.", None
    if start_time:
        start_time = fmt_clock(parse_clock(start_time))
    duration_minutes, error = parse_duration(form.get("duration_minutes"))
    if error:
        return None, f"Duration: {error}", None
    travel_minutes, error = parse_duration(form.get("travel_minutes"))
    if error:
        return None, f"Travel time: {error}", None
    maps_url = form.get("maps_url", "").strip() or None
    address = form.get("address", "").strip() or None
    notes = form.get("notes", "").strip() or None
    nights = None
    if category == "accommodation":
        try:
            nights = max(1, int(form.get("nights") or 1))
        except ValueError:
            nights = 1

    lat, lng = _float_or_none(form.get("lat")), _float_or_none(form.get("lng"))
    manual = lat is not None and lng is not None and _valid(lat, lng)

    location_changed = existing is None or (
        maps_url != existing["maps_url"] or address != existing["address"]
    )
    # The edit form pre-fills the old coordinates; if the link/address changed but the
    # coordinates were left alone, look the new location up instead of keeping the old pin.
    if (manual and existing is not None and location_changed
            and (lat, lng) == (existing["lat"], existing["lng"])):
        manual = False
    place_name = None
    if manual:
        if not maps_url:
            maps_url = google_search_url(f"{lat},{lng}")
    elif maps_url or address:
        if location_changed or not has_coords(existing):
            lat, lng, maps_url, place_name = resolve_location(maps_url, address)
        else:
            lat, lng = existing["lat"], existing["lng"]
    else:
        lat = lng = None

    title = title or place_name or address
    if not title:
        return None, "Add a name, or paste a Google Maps link.", None

    db = get_db()
    if existing is None:
        cur = db.execute(
            """INSERT INTO items (trip_id, day, position, title, category, start_time,
                                  maps_url, address, lat, lng, nights, notes,
                                  duration_minutes, travel_minutes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (trip["id"], day, next_position(trip["id"], day), title, category,
             start_time, maps_url, address, lat, lng, nights, notes,
             duration_minutes, travel_minutes),
        )
        item_id = cur.lastrowid
    else:
        position = existing["position"]
        if day != existing["day"]:
            position = next_position(trip["id"], day)
        db.execute(
            """UPDATE items SET day=?, position=?, title=?, category=?, start_time=?,
                                maps_url=?, address=?, lat=?, lng=?, nights=?, notes=?,
                                duration_minutes=?, travel_minutes=?
               WHERE id=?""",
            (day, position, title, category, start_time, maps_url, address,
             lat, lng, nights, notes, duration_minutes, travel_minutes, existing["id"]),
        )
        item_id = existing["id"]
    db.commit()

    warning = None
    if (maps_url or address) and lat is None:
        warning = (f"Saved “{title}”, but couldn't find its location, so distances "
                   "won't show. Try a full Google Maps link or enter coordinates.")
    return item_id, None, warning


# ------------------------------------------------------------------------ routes

@app.route("/")
def index():
    trips = get_db().execute(
        """SELECT t.*, COUNT(i.id) AS item_count
           FROM trips t LEFT JOIN items i ON i.trip_id = t.id
           GROUP BY t.id ORDER BY t.start_date"""
    ).fetchall()
    return render_template("index.html", trips=trips, today=date.today())


@app.post("/trips")
def create_trip():
    values, error = parse_trip_form(request.form)
    if error:
        flash(error, "error")
        return redirect(url_for("index"))
    db = get_db()
    cur = db.execute(
        "INSERT INTO trips (name, start_date, end_date) VALUES (?, ?, ?)", values
    )
    db.commit()
    return redirect(url_for("view_trip", trip_id=cur.lastrowid))


@app.get("/trips/<int:trip_id>")
def view_trip(trip_id):
    trip = get_trip(trip_id)
    days, unscheduled, map_points, stray_todos = build_itinerary(trip)
    return render_template(
        "trip.html", trip=trip, days=days, unscheduled=unscheduled,
        stray_todos=stray_todos, map_points=map_points, categories=CATEGORIES,
        centre=None if map_points else trip_centre(trip["name"]),
    )


# ------------------------------------------------------------------- export

def _print_context(trip, screen):
    days, unscheduled, _, _ = build_itinerary(trip)
    # The PDF footer goes into a CSS string, so keep only characters that are safe there.
    raw = (f"{trip['name']} · {nice_date(trip['start_date'], '%-d %b')} – "
           f"{nice_date(trip['end_date'], '%-d %b %Y')}")
    footer = re.sub(r'["\\<>]', "", raw).replace("&", "and")
    return dict(trip=trip, days=days, unscheduled=unscheduled, screen=screen, footer=footer,
                exported=date.today().strftime("%-d %B %Y"))


@app.get("/trips/<int:trip_id>/print")
def print_trip(trip_id):
    """A printable page of the whole itinerary (the browser can print it to PDF)."""
    return render_template("print.html", **_print_context(get_trip(trip_id), screen=True))


@app.get("/trips/<int:trip_id>/export.pdf")
def export_pdf(trip_id):
    """The itinerary as a PDF download (needs WeasyPrint; see shell.nix)."""
    trip = get_trip(trip_id)
    try:
        from weasyprint import HTML
    except ImportError:
        flash("PDF export needs WeasyPrint. Restart the app with the updated shell.nix "
              "(or pip install weasyprint). Meanwhile, print this page to PDF.", "warn")
        return redirect(url_for("print_trip", trip_id=trip_id))
    html = render_template("print.html", **_print_context(trip, screen=False))
    pdf = HTML(string=html, base_url=request.host_url).write_pdf()
    filename = re.sub(r"[^A-Za-z0-9._-]+", "-", trip["name"]).strip("-") or "trip"
    return app.response_class(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{filename}-itinerary.pdf"'})


@app.post("/trips/<int:trip_id>/edit")
def edit_trip(trip_id):
    get_trip(trip_id)
    values, error = parse_trip_form(request.form)
    if error:
        flash(error, "error")
    else:
        db = get_db()
        db.execute(
            "UPDATE trips SET name=?, start_date=?, end_date=? WHERE id=?",
            (*values, trip_id),
        )
        db.commit()
        flash("Trip updated. Places on days outside the new dates are now unscheduled.", "ok")
    return redirect(url_for("view_trip", trip_id=trip_id))


@app.post("/trips/<int:trip_id>/delete")
def delete_trip(trip_id):
    trip = get_trip(trip_id)
    db = get_db()
    db.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    db.commit()
    flash(f"Deleted “{trip['name']}”.", "ok")
    return redirect(url_for("index"))


def _in_panel():
    """True when the trip page's side panel (over the map) asked for the form."""
    return request.args.get("panel") == "1" or request.headers.get("X-Panel") == "1"


def _item_form_response(trip, item, form):
    """Show the place form: just the form for the panel, or the full page."""
    template = "_item_form.html" if _in_panel() else "item_form.html"
    return render_template(template, trip=trip, item=item, form=form,
                           days=trip_days(trip), categories=CATEGORIES)


def _item_saved_response(trip, item_id, error, warning, item=None):
    """After a form POST. Panel requests get JSON (or the form again, with the error)."""
    if _in_panel():
        if error:
            return render_template("_item_form.html", trip=trip, item=item, form=request.form,
                                   days=trip_days(trip), categories=CATEGORIES, error=error), 422
        return jsonify({"ok": True, "item_id": item_id, "warning": warning})
    if warning:
        flash(warning, "warn")
    if error:
        flash(error, "error")
        return _item_form_response(trip, item, request.form)
    return redirect(url_for("view_trip", trip_id=trip["id"], _anchor=f"item-{item_id}"))


@app.route("/trips/<int:trip_id>/items/new", methods=["GET", "POST"])
def new_item(trip_id):
    trip = get_trip(trip_id)
    if request.method == "POST":
        item_id, error, warning = save_item_from_form(trip, request.form)
        return _item_saved_response(trip, item_id, error, warning)
    form = {"day": request.args.get("day", ""), "category": request.args.get("category", "sightseeing")}
    return _item_form_response(trip, None, form)


@app.route("/items/<int:item_id>/edit", methods=["GET", "POST"])
def edit_item(item_id):
    item = get_item(item_id)
    trip = get_trip(item["trip_id"])
    if request.method == "POST":
        _, error, warning = save_item_from_form(trip, request.form, existing=item)
        return _item_saved_response(trip, item_id, error, warning, item=item)
    form = {k: ("" if item[k] is None else item[k]) for k in item.keys()}
    return _item_form_response(trip, item, form)


@app.post("/items/<int:item_id>/delete")
def delete_item(item_id):
    item = get_item(item_id)
    db = get_db()
    db.execute("DELETE FROM items WHERE id = ?", (item_id,))
    db.commit()
    return redirect(url_for("view_trip", trip_id=item["trip_id"]))


@app.post("/items/<int:item_id>/clear-time")
def clear_item_time(item_id):
    """Remove a place's fixed time, so it's timed from the day's start like other stops."""
    item = get_item(item_id)
    db = get_db()
    db.execute("UPDATE items SET start_time = NULL WHERE id = ?", (item_id,))
    db.commit()
    return redirect(url_for("view_trip", trip_id=item["trip_id"], _anchor=f"item-{item_id}"))


@app.post("/items/<int:item_id>/move")
def move_item(item_id):
    """Move an item up/down within its day, or to another day."""
    item = get_item(item_id)
    trip = get_trip(item["trip_id"])
    db = get_db()
    direction = request.form.get("direction")

    if direction in ("up", "down"):
        siblings = db.execute(
            "SELECT id FROM items WHERE trip_id = ? AND day IS ? ORDER BY position, id",
            (trip["id"], item["day"]),
        ).fetchall()
        ids = [r["id"] for r in siblings]
        i = ids.index(item_id)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for pos, sid in enumerate(ids):
            db.execute("UPDATE items SET position = ? WHERE id = ?", (pos, sid))
        db.commit()
    elif "day" in request.form:
        day = request.form["day"] or None
        if day and day not in {d.isoformat() for d in trip_days(trip)}:
            abort(400)
        db.execute("UPDATE items SET day = ?, position = ? WHERE id = ?",
                   (day, next_position(trip["id"], day), item_id))
        db.commit()
    return redirect(url_for("view_trip", trip_id=trip["id"], _anchor=f"item-{item_id}"))


# ------------------------------------------------------------------------ to-dos

TODO_MAX_LEN = 500


def next_todo_position(trip_id, day):
    return get_db().execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM todos WHERE trip_id = ? AND day = ?",
        (trip_id, day),
    ).fetchone()[0]


def clean_todo_text(text):
    text = " ".join((text or "").split())
    if not text:
        return None, "A to-do needs some text."
    if len(text) > TODO_MAX_LEN:
        return None, f"Keep to-dos under {TODO_MAX_LEN} characters."
    return text, None


def create_todo(trip, day, text, done=False):
    """Returns (todo_id, error)."""
    if day not in {d.isoformat() for d in trip_days(trip)}:
        return None, f"day must be a date between {trip['start_date']} and {trip['end_date']}."
    text, error = clean_todo_text(text)
    if error:
        return None, error
    db = get_db()
    cur = db.execute(
        "INSERT INTO todos (trip_id, day, position, text, done) VALUES (?, ?, ?, ?, ?)",
        (trip["id"], day, next_todo_position(trip["id"], day), text, int(bool(done))),
    )
    db.commit()
    return cur.lastrowid, None


def _todo_anchor(todo_or_day):
    day = todo_or_day if isinstance(todo_or_day, str) else todo_or_day["day"]
    return f"day-{day}"


@app.post("/trips/<int:trip_id>/days/<day>/todos")
def add_todo(trip_id, day):
    trip = get_trip(trip_id)
    _, error = create_todo(trip, day, request.form.get("text"))
    if error:
        flash(error, "error")
    return redirect(url_for("view_trip", trip_id=trip_id, _anchor=_todo_anchor(day)))


@app.post("/todos/<int:todo_id>/toggle")
def toggle_todo(todo_id):
    todo = get_todo(todo_id)
    db = get_db()
    db.execute("UPDATE todos SET done = ? WHERE id = ?", (0 if todo["done"] else 1, todo_id))
    db.commit()
    if request.accept_mimetypes.best == "application/json":
        return jsonify(todo_to_dict(get_todo(todo_id)))
    return redirect(url_for("view_trip", trip_id=todo["trip_id"], _anchor=_todo_anchor(todo)))


@app.post("/todos/<int:todo_id>/edit")
def edit_todo(todo_id):
    todo = get_todo(todo_id)
    text, error = clean_todo_text(request.form.get("text"))
    if error:
        flash(error, "error")
    else:
        db = get_db()
        db.execute("UPDATE todos SET text = ? WHERE id = ?", (text, todo_id))
        db.commit()
    return redirect(url_for("view_trip", trip_id=todo["trip_id"], _anchor=_todo_anchor(todo)))


@app.post("/todos/<int:todo_id>/move")
def move_todo(todo_id):
    """Move a to-do to another day of its trip."""
    todo = get_todo(todo_id)
    trip = get_trip(todo["trip_id"])
    day = request.form.get("day", "")
    if day not in {d.isoformat() for d in trip_days(trip)}:
        abort(400)
    db = get_db()
    db.execute("UPDATE todos SET day = ?, position = ? WHERE id = ?",
               (day, next_todo_position(trip["id"], day), todo_id))
    db.commit()
    return redirect(url_for("view_trip", trip_id=trip["id"], _anchor=_todo_anchor(day)))


@app.post("/todos/<int:todo_id>/delete")
def delete_todo(todo_id):
    todo = get_todo(todo_id)
    db = get_db()
    db.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
    db.commit()
    return redirect(url_for("view_trip", trip_id=todo["trip_id"], _anchor=_todo_anchor(todo)))


# --------------------------------------------------------------- day start times

def set_day_start(trip, day, start_time):
    """Set (or clear, with None/'') when a day starts. Returns an error or None."""
    if day not in {d.isoformat() for d in trip_days(trip)}:
        return f"day must be a date between {trip['start_date']} and {trip['end_date']}."
    start_time = (start_time or "").strip() or None
    if start_time is not None:
        mins = parse_clock(start_time)
        if mins is None:
            return "Give the start time as HH:MM, e.g. 08:00."
        start_time = fmt_clock(mins)
    db = get_db()
    db.execute("INSERT INTO day_plans (trip_id, day, start_time) VALUES (?, ?, ?) "
               "ON CONFLICT(trip_id, day) DO UPDATE SET start_time = excluded.start_time",
               (trip["id"], day, start_time))
    db.commit()
    return None


@app.post("/trips/<int:trip_id>/days/<day>/start")
def day_start(trip_id, day):
    trip = get_trip(trip_id)
    value = "" if request.form.get("clear") else request.form.get("start_time")
    error = set_day_start(trip, day, value)
    if request.accept_mimetypes.best == "application/json":
        if error:
            return jsonify({"error": error}), 400
        return jsonify({"ok": True})
    if error:
        flash(error, "error")
    return redirect(url_for("view_trip", trip_id=trip_id, _anchor=f"day-{day}"))


@app.post("/trips/<int:trip_id>/days/<day>/sort")
def sort_day(trip_id, day):
    """Re-order a day by start time; untimed items keep their order at the end."""
    get_trip(trip_id)
    db = get_db()
    rows = db.execute(
        "SELECT id, start_time FROM items WHERE trip_id = ? AND day = ? ORDER BY position, id",
        (trip_id, day),
    ).fetchall()
    ordered = sorted(rows, key=lambda r: (r["start_time"] is None, r["start_time"] or ""))
    for pos, r in enumerate(ordered):
        db.execute("UPDATE items SET position = ? WHERE id = ?", (pos, r["id"]))
    db.commit()
    return redirect(url_for("view_trip", trip_id=trip_id, _anchor=f"day-{day}"))


# --------------------------------------------------------------------------- API
#
# JSON API under /api, so scripts (or Claude Code) can read and change trips.
# See API.md for the full reference.

ITEM_FIELDS = ("title", "category", "day", "start_time", "maps_url", "address",
               "lat", "lng", "nights", "notes", "duration_minutes", "travel_minutes")


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


@app.errorhandler(ApiError)
def handle_api_error(err):
    return jsonify({"error": err.message}), err.status


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Not found"}), 404
    return err


def api_json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON object with Content-Type: application/json.")
    return data


def _form_value(value):
    """Turn a JSON value into what the HTML-form code expects (strings, '' = empty)."""
    return "" if value is None else str(value)


def item_to_dict(item):
    data = {k: item[k] for k in item.keys()}
    data["category_label"] = cat_label(item["category"])
    return data


def todo_to_dict(todo):
    return {"id": todo["id"], "trip_id": todo["trip_id"], "day": todo["day"],
            "position": todo["position"], "text": todo["text"], "done": bool(todo["done"])}


def _sched_to_dict(row):
    sched, travel = row["sched"], row["travel"]
    return {
        "travel_minutes": travel["mins"] if travel else None,
        "travel_source": travel["source"] if travel else None,  # manual | estimate
        "arrive": fmt_clock(sched["arrive"]),
        "leave": fmt_clock(sched["leave"]),
        "fixed_time": sched["fixed"],
        "late_minutes": sched["late"],
        "spare_minutes": sched["spare"],
    }


def trip_to_dict(trip, full=False):
    data = {k: trip[k] for k in trip.keys()}
    data["url"] = url_for("view_trip", trip_id=trip["id"], _external=True)
    if not full:
        return data
    days, unscheduled, _, stray_todos = build_itinerary(trip)
    data["days"] = []
    for day in days:
        staying = day["staying"]
        data["days"].append({
            "day": day["iso"],
            "number": day["number"],
            "weekday": day["date"].strftime("%A"),
            "staying_at": None if not staying else {
                "item_id": staying[0]["id"], "title": staying[0]["title"],
                "night": staying[1], "of_nights": staying[2],
            },
            "checking_out_of": None if not day["checkout"] else {
                "item_id": day["checkout"]["id"], "title": day["checkout"]["title"],
            },
            "items": [
                {
                    **item_to_dict(row["item"]),
                    "distance_from_previous": None if not row["leg"] else {
                        "km": round(row["leg"]["km"], 2), "text": row["leg"]["text"],
                        "estimate": row["leg"]["eta"], "directions_url": row["leg"]["url"],
                        **({"from": row["leg"]["from"]} if row["leg"].get("from") else {}),
                    },
                    "schedule": _sched_to_dict(row),
                    "distance_from_accommodation": None if not row["from_base"] else {
                        "km": round(row["from_base"]["km"], 2), "text": row["from_base"]["text"],
                        "estimate": row["from_base"]["eta"],
                    },
                }
                for row in day["rows"]
            ],
            "total_km": round(day["total"]["km"], 2) if day["total"] else 0,
            "route_url": day["route_url"],
            "todos": [todo_to_dict(t) for t in day["todos"]],
            "start_time": day["start_time"],
            "end_time": fmt_clock(day["schedule"]["end"]),
            "back_at_accommodation": None if not day["return_leg"] else {
                "title": day["return_leg"]["to"], "km": round(day["return_leg"]["km"], 2),
                "travel_minutes": day["return_leg"]["mins"],
                "time": fmt_clock(day["schedule"]["back"]),
            },
            "travel_minutes": day["schedule"]["travel_minutes"],
            "stops_missing_duration": day["schedule"]["missing_durations"],
            "late_stops": day["schedule"]["late_stops"],
        })
    data["unscheduled"] = [item_to_dict(i) for i in unscheduled]
    if stray_todos:
        data["todos_outside_trip"] = [todo_to_dict(t) for t in stray_todos]
    return data


@app.get("/api")
def api_index():
    return jsonify({
        "categories": {k: v[0] for k, v in CATEGORIES.items()},
        "endpoints": [
            "GET    /api/trips",
            "POST   /api/trips",
            "GET    /api/trips/<trip_id>",
            "PATCH  /api/trips/<trip_id>",
            "DELETE /api/trips/<trip_id>",
            "POST   /api/trips/<trip_id>/items",
            "GET    /api/items/<item_id>",
            "PATCH  /api/items/<item_id>",
            "DELETE /api/items/<item_id>",
            "PUT    /api/trips/<trip_id>/days/<YYYY-MM-DD>",
            "PUT    /api/trips/<trip_id>/days/<YYYY-MM-DD>/order",
            "POST   /api/trips/<trip_id>/todos",
            "GET    /api/todos/<todo_id>",
            "PATCH  /api/todos/<todo_id>",
            "DELETE /api/todos/<todo_id>",
            "POST   /api/distance",
            "GET    /api/search?q=...&trip_id=...",
        ],
        "docs": "See API.md in the project folder.",
    })


@app.get("/api/trips")
def api_list_trips():
    trips = get_db().execute("SELECT * FROM trips ORDER BY start_date").fetchall()
    return jsonify([trip_to_dict(t) for t in trips])


@app.post("/api/trips")
def api_create_trip():
    data = api_json()
    values, error = parse_trip_form({k: _form_value(data.get(k)) for k in ("name", "start_date", "end_date")})
    if error:
        raise ApiError(error)
    db = get_db()
    cur = db.execute("INSERT INTO trips (name, start_date, end_date) VALUES (?, ?, ?)", values)
    db.commit()
    return jsonify(trip_to_dict(get_trip(cur.lastrowid), full=True)), 201


@app.get("/api/trips/<int:trip_id>")
def api_get_trip(trip_id):
    return jsonify(trip_to_dict(get_trip(trip_id), full=True))


@app.patch("/api/trips/<int:trip_id>")
def api_update_trip(trip_id):
    trip = get_trip(trip_id)
    data = api_json()
    merged = {k: _form_value(data.get(k, trip[k])) for k in ("name", "start_date", "end_date")}
    values, error = parse_trip_form(merged)
    if error:
        raise ApiError(error)
    db = get_db()
    db.execute("UPDATE trips SET name=?, start_date=?, end_date=? WHERE id=?", (*values, trip_id))
    db.commit()
    return jsonify(trip_to_dict(get_trip(trip_id), full=True))


@app.delete("/api/trips/<int:trip_id>")
def api_delete_trip(trip_id):
    get_trip(trip_id)
    db = get_db()
    db.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    db.commit()
    return jsonify({"deleted": trip_id})


def _check_item_payload(trip, data):
    unknown = set(data) - set(ITEM_FIELDS) - {"position"}
    if unknown:
        raise ApiError(f"Unknown field(s): {', '.join(sorted(unknown))}. Allowed: {', '.join(ITEM_FIELDS)}, position.")
    if "category" in data and data["category"] not in CATEGORIES:
        raise ApiError(f"category must be one of: {', '.join(CATEGORIES)}.")
    if data.get("day") and data["day"] not in {d.isoformat() for d in trip_days(trip)}:
        raise ApiError(f"day must be a date between {trip['start_date']} and {trip['end_date']}, or null for unscheduled.")
    for key in ("duration_minutes", "travel_minutes"):
        value = data.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                  or not 0 <= value <= 24 * 60):
            raise ApiError(f"{key} must be a whole number of minutes (0–1440), or null.")


def _apply_position(item_id, position):
    """Move an item to a 0-based position within its day."""
    if position is None:
        return
    db = get_db()
    item = get_item(item_id)
    ids = [r["id"] for r in db.execute(
        "SELECT id FROM items WHERE trip_id = ? AND day IS ? AND id != ? ORDER BY position, id",
        (item["trip_id"], item["day"], item_id),
    )]
    ids.insert(max(0, min(int(position), len(ids))), item_id)
    for pos, sid in enumerate(ids):
        db.execute("UPDATE items SET position = ? WHERE id = ?", (pos, sid))
    db.commit()


def _item_response(item_id, warning, status=200):
    body = item_to_dict(get_item(item_id))
    if warning:
        body["warning"] = warning
    return jsonify(body), status


@app.post("/api/trips/<int:trip_id>/items")
def api_create_item(trip_id):
    trip = get_trip(trip_id)
    data = api_json()
    _check_item_payload(trip, data)
    form = {k: _form_value(data.get(k)) for k in ITEM_FIELDS}
    form["category"] = data.get("category") or "other"
    item_id, error, warning = save_item_from_form(trip, form)
    if error:
        raise ApiError(error)
    _apply_position(item_id, data.get("position"))
    return _item_response(item_id, warning, 201)


@app.get("/api/items/<int:item_id>")
def api_get_item(item_id):
    return jsonify(item_to_dict(get_item(item_id)))


@app.patch("/api/items/<int:item_id>")
def api_update_item(item_id):
    item = get_item(item_id)
    trip = get_trip(item["trip_id"])
    data = api_json()
    _check_item_payload(trip, data)
    merged = {k: item[k] for k in ITEM_FIELDS}
    # A new link/address should be looked up again, not keep the old pin.
    if ("maps_url" in data or "address" in data) and not ("lat" in data or "lng" in data):
        merged["lat"] = merged["lng"] = None
    merged.update({k: v for k, v in data.items() if k in ITEM_FIELDS})
    form = {k: _form_value(v) for k, v in merged.items()}
    _, error, warning = save_item_from_form(trip, form, existing=item)
    if error:
        raise ApiError(error)
    _apply_position(item_id, data.get("position"))
    return _item_response(item_id, warning)


@app.delete("/api/items/<int:item_id>")
def api_delete_item(item_id):
    get_item(item_id)
    db = get_db()
    db.execute("DELETE FROM items WHERE id = ?", (item_id,))
    db.commit()
    return jsonify({"deleted": item_id})


@app.put("/api/trips/<int:trip_id>/days/<day>")
def api_set_day(trip_id, day):
    """Set a day's start time: {"start_time": "08:00"} (null clears it)."""
    trip = get_trip(trip_id)
    data = api_json()
    unknown = set(data) - {"start_time"}
    if unknown:
        raise ApiError(f"Unknown field(s): {', '.join(sorted(unknown))}. Allowed: start_time.")
    value = data.get("start_time")
    if value is not None and not isinstance(value, str):
        raise ApiError("start_time must be \"HH:MM\" or null.")
    error = set_day_start(trip, day, value)
    if error:
        raise ApiError(error)
    return jsonify(trip_to_dict(trip, full=True))


@app.put("/api/trips/<int:trip_id>/days/<day>/order")
def api_order_day(trip_id, day):
    """Set the full order of a day. Items listed here that sit on other days move to this day."""
    trip = get_trip(trip_id)
    data = api_json()
    ids = data.get("item_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        raise ApiError("Send {\"item_ids\": [ ...ids in order... ]}.")
    target = None if day == "unscheduled" else day
    if target and target not in {d.isoformat() for d in trip_days(trip)}:
        raise ApiError("That day isn't part of this trip.")
    db = get_db()
    owned = {r["id"] for r in db.execute("SELECT id FROM items WHERE trip_id = ?", (trip_id,))}
    stray = [i for i in ids if i not in owned]
    if stray:
        raise ApiError(f"Item(s) not in this trip: {stray}")
    remaining = [r["id"] for r in db.execute(
        "SELECT id FROM items WHERE trip_id = ? AND day IS ? ORDER BY position, id", (trip_id, target)
    ) if r["id"] not in ids]
    for pos, item_id in enumerate(ids + remaining):
        db.execute("UPDATE items SET day = ?, position = ? WHERE id = ?", (target, pos, item_id))
    db.commit()
    return jsonify(trip_to_dict(trip, full=True))


TODO_FIELDS = ("day", "text", "done", "position")


def _check_todo_payload(data):
    unknown = set(data) - set(TODO_FIELDS)
    if unknown:
        raise ApiError(f"Unknown field(s): {', '.join(sorted(unknown))}. Allowed: {', '.join(TODO_FIELDS)}.")
    if "done" in data and not isinstance(data["done"], bool):
        raise ApiError("done must be true or false.")
    if "position" in data and data["position"] is not None and not isinstance(data["position"], int):
        raise ApiError("position must be an integer.")


def _apply_todo_position(todo_id, position):
    """Move a to-do to a 0-based position within its day."""
    if position is None:
        return
    db = get_db()
    todo = get_todo(todo_id)
    ids = [r["id"] for r in db.execute(
        "SELECT id FROM todos WHERE trip_id = ? AND day = ? AND id != ? ORDER BY position, id",
        (todo["trip_id"], todo["day"], todo_id),
    )]
    ids.insert(max(0, min(position, len(ids))), todo_id)
    for pos, tid in enumerate(ids):
        db.execute("UPDATE todos SET position = ? WHERE id = ?", (pos, tid))
    db.commit()


@app.post("/api/trips/<int:trip_id>/todos")
def api_create_todo(trip_id):
    trip = get_trip(trip_id)
    data = api_json()
    _check_todo_payload(data)
    todo_id, error = create_todo(trip, data.get("day"), data.get("text"), data.get("done", False))
    if error:
        raise ApiError(error)
    _apply_todo_position(todo_id, data.get("position"))
    return jsonify(todo_to_dict(get_todo(todo_id))), 201


@app.get("/api/todos/<int:todo_id>")
def api_get_todo(todo_id):
    return jsonify(todo_to_dict(get_todo(todo_id)))


@app.patch("/api/todos/<int:todo_id>")
def api_update_todo(todo_id):
    todo = get_todo(todo_id)
    trip = get_trip(todo["trip_id"])
    data = api_json()
    _check_todo_payload(data)
    db = get_db()
    if "text" in data:
        text, error = clean_todo_text(data["text"])
        if error:
            raise ApiError(error)
        db.execute("UPDATE todos SET text = ? WHERE id = ?", (text, todo_id))
    if "done" in data:
        db.execute("UPDATE todos SET done = ? WHERE id = ?", (int(data["done"]), todo_id))
    if "day" in data and data["day"] != todo["day"]:
        if data["day"] not in {d.isoformat() for d in trip_days(trip)}:
            raise ApiError(f"day must be a date between {trip['start_date']} and {trip['end_date']}.")
        db.execute("UPDATE todos SET day = ?, position = ? WHERE id = ?",
                   (data["day"], next_todo_position(trip["id"], data["day"]), todo_id))
    db.commit()
    _apply_todo_position(todo_id, data.get("position"))
    return jsonify(todo_to_dict(get_todo(todo_id)))


@app.delete("/api/todos/<int:todo_id>")
def api_delete_todo(todo_id):
    get_todo(todo_id)
    db = get_db()
    db.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
    db.commit()
    return jsonify({"deleted": todo_id})


@app.get("/api/search")
def api_search():
    """Search places: ?q=...&trip_id=..(bias toward that trip)&limit=5"""
    q = request.args.get("q", "")
    near = None
    if request.args.get("trip_id", "").isdigit():
        near = trip_bias_point(int(request.args["trip_id"]))
    try:
        results = search_places(q, near=near, limit=request.args.get("limit", 5))
    except Exception as exc:  # network / quota problems
        raise ApiError(f"Search failed: {exc}", 502)
    return jsonify({"source": "google" if GOOGLE_MAPS_API_KEY else "openstreetmap",
                    "results": results})


@app.post("/api/distance")
def api_distance():
    """Distance between two items, or two {lat, lng} points."""
    data = api_json()

    def pt(key):
        value = data.get(key)
        if isinstance(value, int):
            item = get_item(value)
            if not has_coords(item):
                raise ApiError(f"Item {value} has no location.")
            return point(item)
        if isinstance(value, dict) and "lat" in value and "lng" in value:
            return float(value["lat"]), float(value["lng"])
        raise ApiError(f"'{key}' must be an item id or {{\"lat\": .., \"lng\": ..}}.")

    a, b = pt("from"), pt("to")
    d = describe_distance(haversine_km(a, b))
    return jsonify({"km": round(d["km"], 2), "text": d["text"], "estimate": d["eta"],
                    "directions_url": directions_url([a, b])})


init_db()

if __name__ == "__main__":
    app.run(debug=True, threaded=True, port=int(os.environ.get("PORT", 5000)))
