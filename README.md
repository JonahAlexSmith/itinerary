# Trip planner

A simple, uncluttered itinerary planner: days on the left and a map on the right.

- **Places:** search for a place, or paste a Google Maps link. The name and location are filled in for you. Adding or editing a place opens a panel over the map.
- **Days:** places are organised by day and can be reordered, sorted by time, or kept as "ideas" until they're on a day.
- **Accommodation:** has its own label, spans multiple nights, and shows as "Staying at…" on each day.
- **To-dos:** each day has a checklist for bookings, tickets and reminders. Tick items off as you go.
- **Timetable:** give a day a start time and each place a time spent there, and every stop gets arrive/leave times. Places with a fixed time (bookings) stay put, and you're warned if you'd be late. Travel times can be set by hand from Google Maps, replacing the rough estimate.
- **Export:** **⤓ Export PDF** downloads the whole itinerary as a readable PDF: an overview, then each day's timetable, notes and to-do checklist. **Print view** shows the same page in the browser.
- **Distances:** shows the distance and a rough walk/drive time between consecutive stops and from your accommodation, with Google Maps directions links.
- **MCP server and JSON API:** let Claude Code or scripts edit your trips (`mcp_server.py`, `API.md`).
- **Storage:** everything is stored in SQLite (`itinerary.db`).

## Run

```sh
# NixOS
nix-shell --run "python3 app.py"

# anywhere else
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 app.py
```

Open http://localhost:5000.

### Google Maps search (optional)

Without a key, place search uses OpenStreetMap. To search Google Maps instead, enable the **Places API (New)** in Google Cloud, create an API key, and start the app with it:

```sh
GOOGLE_MAPS_API_KEY=... nix-shell --run "python3 app.py"
```

## Claude

- **In the terminal:** run `claude` in this folder and approve the `itinerary` MCP server from `.mcp.json`. Then ask things like "rebalance my Melbourne days so each one stays in one area". The MCP server works on the database directly, so the web app doesn't need to be running.
- **Elsewhere:** `claude mcp add itinerary -- python3 /path/to/mcp_server.py`

## Notes

- Short `maps.app.goo.gl` links are expanded by fetching them. Links without coordinates fall back to an address lookup on OpenStreetMap.
- Distances are straight-line, and travel times are rough estimates unless you set them by hand. Use the directions links for real routes.
- The map uses OpenStreetMap tiles, so no API key is needed.
- There's no login, so run it on your own machine only.
