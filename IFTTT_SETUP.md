# Predictive Navigation — IFTTT Setup Guide

This app learns where you drive based on the time and day of week, then automatically
launches Google Maps navigation whenever you leave home.

---

## How it works

```
You leave home
     │
     ▼
IFTTT "You exit area (Home)"
     │
     ▼  POST /webhook/left-home
Backend predicts destination from trip history
     │
     ▼  POST to IFTTT Maker Webhook
IFTTT sends rich notification with Maps link  ──▶  Tap to navigate
     │
     ▼ (background)
When you arrive, IFTTT "You enter area (Work/Gym/…)"
     │
     ▼  POST /webhook/arrived
Backend records trip → improves future predictions
```

---

## 1. Run the backend

```bash
pip install -r requirements.txt

# Required
export IFTTT_KEY="your_ifttt_webhooks_key"

# Optional but recommended
export WEBHOOK_SECRET="pick_a_random_string"

# Optional overrides
export IFTTT_EVENT="navigate"   # default
export PORT=5000                # default
export DB_PATH="trips.db"       # default

python app.py
```

To expose it publicly (IFTTT must reach it), use **ngrok**, **Cloudflare Tunnel**,
or deploy to Railway / Render / Fly.io:

```bash
# Quick local test with ngrok
ngrok http 5000
# Copy the https://xxxx.ngrok.io URL — use it as YOUR_SERVER_URL below
```

---

## 2. Add your known destinations

Before IFTTT can log arrivals, tell the app where you regularly go.
Run these once (replace address/coords with real values):

```bash
BASE="https://YOUR_SERVER_URL"

curl -X POST $BASE/destinations \
  -H "Content-Type: application/json" \
  -d '{"name":"Work","address":"123 Main St, Springfield, IL 62701","lat":39.7817,"lng":-89.6501}'

curl -X POST $BASE/destinations \
  -H "Content-Type: application/json" \
  -d '{"name":"Gym","address":"456 Fitness Ave, Springfield, IL 62702","lat":39.7900,"lng":-89.6450}'

curl -X POST $BASE/destinations \
  -H "Content-Type: application/json" \
  -d '{"name":"Grocery Store","address":"789 Market Rd, Springfield, IL 62703"}'
```

---

## 3. IFTTT Applet A — Detect departure from home

**Trigger:** Location → **You exit an area**
- Area: your home address, ~200 m radius

**Action:** Webhooks → **Make a web request**
- URL: `https://YOUR_SERVER_URL/webhook/left-home`
- Method: `POST`
- Content Type: `application/json`
- Body:
  ```json
  {"hour": "{{OccurredAt | date: '%H'}}"}
  ```
- (If you set WEBHOOK_SECRET) add header `X-Webhook-Secret: your_secret`

---

## 4. IFTTT Applet B — Receive navigation trigger

**Trigger:** Webhooks → **Receive a web request**
- Event name: `navigate`  *(must match IFTTT_EVENT env var)*

**Action:** Notifications → **Send a rich notification**
- Title: `Navigate to {{Value1}}`
- Message: `{{Value3}}`
- Link URL: `{{Value2}}`   ← tapping opens Google Maps driving directions

> **Tip:** On iPhone you can use the **iOS Shortcuts** action instead —
> trigger a shortcut that calls `maps://` with the destination. On Android
> use the **Android Device** → **Launch Google Maps Navigation** action
> (set destination to `{{Value3}}`).

---

## 5. IFTTT Applet C — Record arrival (repeat for each destination)

Create one applet **per known destination**:

**Trigger:** Location → **You enter an area**
- Area: the destination address, ~150 m radius

**Action:** Webhooks → **Make a web request**
- URL: `https://YOUR_SERVER_URL/webhook/arrived`
- Method: `POST`
- Content Type: `application/json`
- Body:
  ```json
  {"destination": "Work"}
  ```
  *(replace "Work" with the exact name you used in step 2)*
- (If you set WEBHOOK_SECRET) add header `X-Webhook-Secret: your_secret`

---

## 6. Useful API endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Liveness check |
| GET | `/destinations` | List saved destinations |
| POST | `/destinations` | Add a destination |
| DELETE | `/destinations/<id>` | Remove a destination |
| GET | `/trips` | Last 200 recorded trips |
| GET | `/predict?dow=0&hour=9` | Test prediction (dow: 0=Mon…6=Sun) |

---

## 7. How predictions improve over time

The predictor uses a **±2-hour time window** around your current time on the
same day of the week. After about **2–3 weeks** of commuting the predictions
become reliable. Until then it falls back to the most common destination for
the current day regardless of time.

---

## Environment variables summary

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `IFTTT_KEY` | **Yes** | — | Webhooks key from ifttt.com/maker_webhooks |
| `IFTTT_EVENT` | No | `navigate` | Event name for applet B |
| `WEBHOOK_SECRET` | No | *(none)* | Shared secret for request auth |
| `DB_PATH` | No | `trips.db` | SQLite database file path |
| `PORT` | No | `5000` | HTTP port |
