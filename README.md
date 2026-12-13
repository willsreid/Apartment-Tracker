# Apartment Tracker — Web (Vercel)

A browser-based version of the Apartment Tracker that runs entirely on Vercel.
Your phone reads each screenshot (Tesseract.js), then the app stores the
listing in a free Postgres database and shows everything on a map.

## How it works

- **OCR on the phone** — Safari runs Tesseract.js, so no server OCR or API key.
- **Storage** — one Postgres database (Vercel Postgres / Neon). Images are
  stored as downscaled JPEG bytes inside the database, so there is nothing else
  to configure.
- **Geocoding** — OpenStreetMap Nominatim (free, no key).
- **No automatic Zillow lookup** — Vercel's servers get blocked by Zillow and
  background jobs don't run there. The screenshot itself still supplies
  address / name / price / beds / baths / sqft.

## Deploy to Vercel

1. Push this folder to a **private GitHub repository**.
2. In Vercel: **Add New → Project → Import** that repository.
   - Framework preset: **Other** (it's a Python WSGI app; Vercel auto-detects
     `api/index.py`).
3. Add a database: in your project go to **Storage → Create → Postgres
   (Neon)**. This makes `POSTGRES_URL_NON_POOLING` available automatically.
4. Set environment variables (Settings → Environment Variables):
   - `APARTMENT_TRACKER_PASSWORD` — the password you'll type on your phone.
   - `APARTMENT_TRACKER_SECRET` — generate one with
     `python3 -c "import secrets; print(secrets.token_hex(32))"`.
5. Deploy, then open the Vercel URL, log in, and tap **📷 Upload** on your
   phone. Pick your screenshots and it adds them one by one.

## Run locally (optional)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -c "from app import app; app.run(host='0.0.0.0', port=5051, debug=True)"
```

With no `DATABASE_URL` it uses a local `data.db` (SQLite), so you can try it
without Postgres. Geocoding still needs internet access.

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `DATABASE_URL` / `POSTGRES_URL_NON_POOLING` / `POSTGRES_URL` | on Vercel | Postgres connection string |
| `APARTMENT_TRACKER_PASSWORD` | recommended | App password (leave empty to disable login) |
| `APARTMENT_TRACKER_SECRET` | recommended | Signs session cookies |

## Notes

- This is a fresh app: your previous 14 listings aren't migrated automatically.
  Just re-upload the same screenshots from your phone's Photos — they'll be
  read and added again.
- It's a single-user tool. Keep the password set if it's on the public web.
