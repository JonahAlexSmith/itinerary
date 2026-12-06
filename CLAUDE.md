# Trip planner

Flask + SQLite app. Files:
- `app.py`: the web UI, JSON API (`/api`), and place search
- `mcp_server.py`: MCP tools
- `templates/` (`_item_form.html` is the place form, shown in the panel over the map and on its own page), `print.html` (the PDF/print layout), `static/style.css`, `static/item_form.js`
- `itinerary.db`: the data

## Editing the user's itinerary

Use the `itinerary` MCP tools (configured in `.mcp.json`). Don't edit `itinerary.db` directly.
- Start with `list_trips`/`get_trip` to get ids, the current order and distances.
- Use `search_places` (pass `trip_id` to bias results nearby) to find real places with coordinates, then `add_place` with `maps_url` + `lat`/`lng`.
- Use `update_place`, `reorder_day` and `delete_place` for changes. Check responses for a `warning` (location not found).
- Accommodation is a place with `category: "accommodation"` on the check-in day, with `nights`.
- Timing: `set_day_start` sets when a day starts; places take `duration_minutes`, and `travel_minutes` overrides the distance-based travel estimate. `start_time` on a place means a fixed booking. `get_trip` returns each stop's `schedule`.
- Each day has a to-do checklist: `add_todo`, `update_todo` (tick off, reword, move day), `delete_todo`.
- Keep days geographically sensible, using `distance_from_previous` and `total_km`.
- Ask before deleting a trip or several places.

If the MCP tools aren't available, the same operations exist as HTTP endpoints. `API.md` documents them, and they need the app running (`curl -s localhost:5000/api`).

## Developing

- Run with `nix-shell --run "python3 app.py"` (debug server on :5000).
- PDF export (`/trips/<id>/export.pdf`) uses WeasyPrint from `shell.nix`; `/trips/<id>/print` is the same page as HTML.
- There's no test suite. Smoke-test with Flask's `app.test_client()` against a throwaway DB (`ITINERARY_DB=/tmp/x.db`).
