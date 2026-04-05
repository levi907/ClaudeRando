"""
Predictive Navigation Backend for IFTTT

Flow:
  1. IFTTT "You exit home area" → POST /webhook/left-home
  2. This app predicts your destination from trip history
  3. Calls IFTTT Maker webhook → opens Google Maps navigation on your phone

Trip history is built automatically:
  - IFTTT "You enter an area" for each known destination → POST /webhook/arrived
"""

import os
import sqlite3
import requests
from datetime import datetime, timezone
from flask import Flask, request, jsonify

app = Flask(__name__)

DB_PATH = os.environ.get("DB_PATH", "trips.db")
IFTTT_KEY = os.environ.get("IFTTT_KEY", "")          # Your IFTTT Webhooks key
IFTTT_EVENT = os.environ.get("IFTTT_EVENT", "navigate")  # IFTTT event name to trigger
SECRET = os.environ.get("WEBHOOK_SECRET", "")        # Optional shared secret for auth

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS destinations (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                name     TEXT NOT NULL UNIQUE,
                address  TEXT NOT NULL,
                lat      REAL,
                lng      REAL
            );

            CREATE TABLE IF NOT EXISTS trips (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                departed_at    TEXT NOT NULL,   -- ISO8601 UTC
                day_of_week    INTEGER NOT NULL, -- 0=Mon … 6=Sun
                hour           INTEGER NOT NULL, -- 0-23 local hour
                destination_id INTEGER REFERENCES destinations(id),
                destination_name TEXT            -- fallback if id unknown
            );
        """)


# ---------------------------------------------------------------------------
# Prediction
# ---------------------------------------------------------------------------

HOUR_WINDOW = 2   # ± hours around current time to consider "same time of day"

def predict_destination(day_of_week: int, hour: int) -> dict | None:
    """Return the most frequently visited destination for this day+time window."""
    low  = (hour - HOUR_WINDOW) % 24
    high = (hour + HOUR_WINDOW) % 24

    with get_db() as db:
        if low <= high:
            rows = db.execute("""
                SELECT d.name, d.address, d.lat, d.lng, COUNT(*) AS freq
                FROM trips t
                JOIN destinations d ON d.id = t.destination_id
                WHERE t.day_of_week = ?
                  AND t.hour BETWEEN ? AND ?
                GROUP BY d.id
                ORDER BY freq DESC
                LIMIT 1
            """, (day_of_week, low, high)).fetchall()
        else:
            # Window wraps midnight
            rows = db.execute("""
                SELECT d.name, d.address, d.lat, d.lng, COUNT(*) AS freq
                FROM trips t
                JOIN destinations d ON d.id = t.destination_id
                WHERE t.day_of_week = ?
                  AND (t.hour >= ? OR t.hour <= ?)
                GROUP BY d.id
                ORDER BY freq DESC
                LIMIT 1
            """, (day_of_week, low, high)).fetchall()

    if not rows:
        # Fallback: ignore time, just use most common for this day
        with get_db() as db:
            rows = db.execute("""
                SELECT d.name, d.address, d.lat, d.lng, COUNT(*) AS freq
                FROM trips t
                JOIN destinations d ON d.id = t.destination_id
                WHERE t.day_of_week = ?
                GROUP BY d.id
                ORDER BY freq DESC
                LIMIT 1
            """, (day_of_week,)).fetchall()

    if not rows:
        return None

    row = rows[0]
    return {"name": row["name"], "address": row["address"], "lat": row["lat"], "lng": row["lng"]}


# ---------------------------------------------------------------------------
# IFTTT trigger
# ---------------------------------------------------------------------------

def trigger_navigation(destination: dict):
    """Call IFTTT Maker Webhooks to open Google Maps navigation."""
    if not IFTTT_KEY:
        app.logger.warning("IFTTT_KEY not set — skipping navigation trigger")
        return False

    # IFTTT action uses Value1=destination name, Value2=maps URL, Value3=address
    maps_url = ""
    if destination.get("lat") and destination.get("lng"):
        maps_url = (
            f"https://www.google.com/maps/dir/?api=1"
            f"&destination={destination['lat']},{destination['lng']}"
            f"&travelmode=driving"
        )
    else:
        maps_url = (
            f"https://www.google.com/maps/dir/?api=1"
            f"&destination={requests.utils.quote(destination['address'])}"
            f"&travelmode=driving"
        )

    payload = {
        "value1": destination["name"],
        "value2": maps_url,
        "value3": destination["address"],
    }

    url = f"https://maker.ifttt.com/trigger/{IFTTT_EVENT}/with/key/{IFTTT_KEY}"
    try:
        resp = requests.post(url, json=payload, timeout=10)
        resp.raise_for_status()
        app.logger.info("Triggered IFTTT event '%s' for %s", IFTTT_EVENT, destination["name"])
        return True
    except requests.RequestException as e:
        app.logger.error("IFTTT trigger failed: %s", e)
        return False


# ---------------------------------------------------------------------------
# Auth helper
# ---------------------------------------------------------------------------

def _check_secret():
    if not SECRET:
        return True
    return request.headers.get("X-Webhook-Secret") == SECRET


# ---------------------------------------------------------------------------
# Webhooks (called by IFTTT)
# ---------------------------------------------------------------------------

@app.post("/webhook/left-home")
def left_home():
    """
    Called by IFTTT when you leave home.
    IFTTT passes an optional JSON body — we only need the timestamp.
    """
    if not _check_secret():
        return jsonify({"error": "Unauthorized"}), 401

    now = datetime.now(timezone.utc)
    local_hour = int(request.json.get("hour", now.hour)) if request.is_json else now.hour
    dow = now.weekday()  # 0=Mon

    dest = predict_destination(dow, local_hour)

    if dest:
        triggered = trigger_navigation(dest)
        return jsonify({
            "predicted": dest["name"],
            "address": dest["address"],
            "ifttt_triggered": triggered,
        })
    else:
        return jsonify({
            "predicted": None,
            "message": "Not enough history yet — keep using the app to build predictions!",
        })


@app.post("/webhook/arrived")
def arrived():
    """
    Called by IFTTT when you enter an area (a known destination).
    Body: {"destination": "<name>"}  (must match a row in destinations table)
    Also records the trip that started at departure time.
    """
    if not _check_secret():
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    dest_name = data.get("destination", "").strip()

    if not dest_name:
        return jsonify({"error": "destination field required"}), 400

    with get_db() as db:
        dest = db.execute(
            "SELECT id FROM destinations WHERE name = ?", (dest_name,)
        ).fetchone()

        if not dest:
            return jsonify({"error": f"Unknown destination '{dest_name}'. Add it via POST /destinations first."}), 404

        now = datetime.now(timezone.utc)
        db.execute("""
            INSERT INTO trips (departed_at, day_of_week, hour, destination_id, destination_name)
            VALUES (?, ?, ?, ?, ?)
        """, (now.isoformat(), now.weekday(), now.hour, dest["id"], dest_name))

    return jsonify({"recorded": dest_name, "at": now.isoformat()})


# ---------------------------------------------------------------------------
# Destination management
# ---------------------------------------------------------------------------

@app.get("/destinations")
def list_destinations():
    with get_db() as db:
        rows = db.execute("SELECT * FROM destinations ORDER BY name").fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/destinations")
def add_destination():
    data = request.get_json(silent=True) or {}
    name    = data.get("name", "").strip()
    address = data.get("address", "").strip()
    lat     = data.get("lat")
    lng     = data.get("lng")

    if not name or not address:
        return jsonify({"error": "name and address are required"}), 400

    with get_db() as db:
        try:
            db.execute(
                "INSERT INTO destinations (name, address, lat, lng) VALUES (?, ?, ?, ?)",
                (name, address, lat, lng)
            )
        except sqlite3.IntegrityError:
            return jsonify({"error": f"Destination '{name}' already exists"}), 409

    return jsonify({"added": name}), 201


@app.delete("/destinations/<int:dest_id>")
def delete_destination(dest_id):
    with get_db() as db:
        db.execute("DELETE FROM destinations WHERE id = ?", (dest_id,))
    return jsonify({"deleted": dest_id})


# ---------------------------------------------------------------------------
# Trip history
# ---------------------------------------------------------------------------

@app.get("/trips")
def list_trips():
    with get_db() as db:
        rows = db.execute("""
            SELECT t.id, t.departed_at, t.day_of_week, t.hour,
                   d.name AS destination, d.address
            FROM trips t
            LEFT JOIN destinations d ON d.id = t.destination_id
            ORDER BY t.departed_at DESC
            LIMIT 200
        """).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/predict")
def test_predict():
    """Test-only endpoint: predict without triggering IFTTT."""
    dow  = int(request.args.get("dow",  datetime.now().weekday()))
    hour = int(request.args.get("hour", datetime.now().hour))
    dest = predict_destination(dow, hour)
    return jsonify(dest or {"message": "No prediction available yet"})


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return jsonify({"status": "ok"})


# ---------------------------------------------------------------------------
# Boot
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
