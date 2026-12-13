"""Apartment Tracker — Vercel web app.

A single Flask app (one serverless function) with Postgres storage. The phone
runs OCR (Tesseract.js) and posts the recognized text plus a downscaled image;
this server extracts the fields, geocodes, dedupes and stores the listing.
"""
import base64
import csv
import hmac
import io
import os
import re
from datetime import timedelta
from urllib.parse import urlsplit

from flask import (Flask, Response, jsonify, redirect, render_template,
                   request, session, url_for)
from sqlalchemy import or_
from werkzeug.middleware.proxy_fix import ProxyFix

from dedupe import normalize_address
from extract import extract_fields
import geocode
from models import PRIORITIES, STATUSES, Listing, db


def _database_uri():
    for key in ("DATABASE_URL", "POSTGRES_URL_NON_POOLING", "POSTGRES_URL"):
        url = os.environ.get(key, "").strip()
        if url:
            if url.startswith("postgresql://"):
                return "postgresql+psycopg://" + url[len("postgresql://"):]
            if url.startswith("postgres://"):
                return "postgresql+psycopg://" + url[len("postgres://"):]
            return url
    # No Postgres configured. On Vercel the filesystem is read-only except
    # /tmp, so put the ephemeral SQLite file there instead of crashing.
    if os.environ.get("VERCEL"):
        return "sqlite:////tmp/data.db"
    return "sqlite:///./data.db"


# instance_path is /tmp because Vercel's filesystem is read-only and
# Flask-SQLAlchemy tries to mkdir the instance folder during init_app().
app = Flask(__name__, instance_path="/tmp")
app.config["SQLALCHEMY_DATABASE_URI"] = _database_uri()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"timeout": 30}}
app.config["SECRET_KEY"] = os.environ.get(
    "APARTMENT_TRACKER_SECRET", "apartment-tracker-dev-secret"
)
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024  # one downscaled image/req
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("VERCEL"))
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
db.init_app(app)

PASSWORD = os.environ.get("APARTMENT_TRACKER_PASSWORD", "")

_has_postgres = bool(
    os.environ.get("DATABASE_URL")
    or os.environ.get("POSTGRES_URL_NON_POOLING")
    or os.environ.get("POSTGRES_URL")
)
EPHEMERAL = bool(os.environ.get("VERCEL")) and not _has_postgres

with app.app_context():
    try:
        db.create_all()
    except Exception as exc:  # keep the app importable if the DB is unreachable
        print(f"[db] create_all failed (continuing): {exc}", flush=True)


# --- helpers ----------------------------------------------------------------

def _int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _float(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _decode_b64(value):
    if not value:
        return None
    if isinstance(value, str):
        if value.startswith("data:"):
            value = value.split(",", 1)[1]
        try:
            return base64.b64decode(value)
        except Exception:
            return None
    return None


def _review_reason(address, geo):
    reasons = []
    if not address:
        reasons.append("No address detected in screenshot")
    if address and not geo:
        reasons.append("Could not geocode the address")
    return "; ".join(reasons)


def _city_state(address):
    """Pull ('City', 'ST') from the tail of an address like '... , Portland, OR 97217'."""
    m = re.search(
        r",\s*([^,\d][^,]*?),\s*([A-Za-z]{2})\b(?:\s+\d{5}(?:-\d{4})?)?\s*$",
        (address or "").strip(),
    )
    if m:
        return m.group(1).strip(), m.group(2).strip().upper()
    return "", ""


# --- auth ------------------------------------------------------------------

def _safe_next(target):
    if not target:
        return ""
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or "\\" in target:
        return ""
    if not parts.path.startswith("/") or parts.path.startswith("//"):
        return ""
    return target


@app.before_request
def _require_login():
    if not PASSWORD:
        return None
    if request.endpoint in ("login", "healthz", "static"):
        return None
    if session.get("authed"):
        return None
    nxt = request.full_path if request.query_string else request.path
    return redirect(url_for("login", next=nxt))


@app.route("/login", methods=["GET", "POST"])
def login():
    if not PASSWORD:
        return redirect(url_for("index"))
    error = ""
    nxt = request.values.get("next", "")
    if request.method == "POST":
        supplied = request.form.get("password", "")
        if hmac.compare_digest(supplied.encode("utf-8"), PASSWORD.encode("utf-8")):
            session["authed"] = True
            session.permanent = True
            return redirect(_safe_next(nxt) or url_for("index"))
        error = "Incorrect password."
    return render_template("login.html", error=error, next=nxt)


@app.route("/logout")
def logout():
    session.pop("authed", None)
    return redirect(url_for("login"))


@app.route("/healthz")
def healthz():
    return {"ok": True}


# --- pages -----------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html", auth_enabled=bool(PASSWORD), ephemeral=EPHEMERAL)


@app.route("/upload")
def upload_view():
    return render_template("upload.html", auth_enabled=bool(PASSWORD))


@app.route("/listing/<int:id>")
def detail_view(id):
    listing = db.session.get(Listing, id)
    if not listing:
        return "Not found", 404
    return render_template(
        "detail.html",
        listing=listing,
        statuses=STATUSES,
        priorities=PRIORITIES,
        auth_enabled=bool(PASSWORD),
    )


# --- API -------------------------------------------------------------------

@app.route("/api/listings", methods=["GET"])
def api_listings():
    q = (request.args.get("q") or "").strip()
    status = (request.args.get("status") or "").strip()
    review = request.args.get("review", "")
    min_price = _int(request.args.get("min_price"))
    max_price = _int(request.args.get("max_price"))
    min_beds = _float(request.args.get("min_beds"))
    min_sqft = _int(request.args.get("min_sqft"))

    query = Listing.query
    if q:
        like = f"%{q}%"
        query = query.filter(or_(
            Listing.address.ilike(like),
            Listing.name.ilike(like),
        ))
    if status:
        query = query.filter(Listing.status == status)
    if review == "1":
        query = query.filter(Listing.needs_review.is_(True))
    if min_price is not None:
        query = query.filter(Listing.price >= min_price)
    if max_price is not None:
        query = query.filter(Listing.price <= max_price)
    if min_beds is not None:
        query = query.filter(Listing.beds >= min_beds)
    if min_sqft is not None:
        query = query.filter(Listing.sqft >= min_sqft)

    rows = query.order_by(Listing.created_at.desc(), Listing.id.desc()).all()
    return jsonify([r.to_dict() for r in rows])


@app.route("/api/listings/<int:id>", methods=["GET"])
def api_listing(id):
    listing = db.session.get(Listing, id)
    if not listing:
        return jsonify(ok=False, error="not found"), 404
    return jsonify(listing.to_dict())


@app.route("/api/listings", methods=["POST"])
def api_create_listing():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    fields = extract_fields(text) if text else {}

    name = (data.get("name") or fields.get("name") or "").strip()
    address = (data.get("address") or fields.get("address") or "").strip()
    price = data.get("price") if data.get("price") is not None else fields.get("price")
    beds = data.get("beds") if data.get("beds") is not None else fields.get("beds")
    baths = data.get("baths") if data.get("baths") is not None else fields.get("baths")
    sqft = data.get("sqft") if data.get("sqft") is not None else fields.get("sqft")
    zillow_url = (data.get("zillow_url") or fields.get("zillow_url") or "").strip()

    norm = normalize_address(address)
    if norm:
        existing = Listing.query.filter_by(address_normalized=norm).first()
        if existing:
            return jsonify({
                "status": "duplicate",
                "id": existing.id,
                "name": existing.name,
                "address": existing.address,
            })

    city, state = _city_state(address)
    geo = geocode.geocode(address) if address else None
    listing = Listing(
        name=name,
        address=address,
        address_normalized=norm,
        city=city,
        state=state,
        price=_int(price),
        beds=_float(beds),
        baths=_float(baths),
        sqft=_int(sqft),
        zillow_url=zillow_url,
        source_image=_decode_b64(data.get("image_b64")),
        thumb_image=_decode_b64(data.get("thumb_b64")),
        latitude=geo["lat"] if geo else None,
        longitude=geo["lng"] if geo else None,
        neighborhood=geo["neighborhood"] if geo else "",
        needs_review=bool(not address or (address and not geo)),
        review_reason=_review_reason(address, geo),
    )
    db.session.add(listing)
    db.session.commit()
    return jsonify({
        "status": "added",
        "id": listing.id,
        "name": listing.name,
        "address": listing.address,
    })


@app.route("/api/listings/<int:id>", methods=["PATCH"])
def api_update_listing(id):
    listing = db.session.get(Listing, id)
    if not listing:
        return jsonify(ok=False, error="not found"), 404
    data = request.get_json(silent=True) or {}

    for key in ("name", "address", "city", "state", "zip_code", "zillow_url",
                "notes", "status", "priority", "neighborhood", "review_reason"):
        if key in data:
            value = data[key]
            setattr(listing, key, value if not isinstance(value, str) else (value or ""))
    for key in ("price", "sqft", "rating"):
        if key in data:
            setattr(listing, key, _int(data[key]))
    for key in ("beds", "baths"):
        if key in data:
            setattr(listing, key, _float(data[key]))
    if "favorite" in data:
        listing.favorite = bool(data["favorite"])
    if "needs_review" in data:
        listing.needs_review = bool(data["needs_review"])

    if "address" in data and listing.address:
        listing.address_normalized = normalize_address(listing.address)
        geo = geocode.geocode(listing.address)
        if geo:
            listing.latitude = geo["lat"]
            listing.longitude = geo["lng"]
            listing.neighborhood = geo["neighborhood"]

    db.session.commit()
    return jsonify(ok=True, listing=listing.to_dict())


@app.route("/api/listings/<int:id>", methods=["DELETE"])
def api_delete_listing(id):
    listing = db.session.get(Listing, id)
    if listing:
        db.session.delete(listing)
        db.session.commit()
    return jsonify(ok=True)


@app.route("/api/refetch", methods=["POST"])
def api_refetch():
    """Re-geocode every listing missing coordinates and refresh review flags."""
    rows = Listing.query.all()
    updated = 0
    for listing in rows:
        if listing.address and not (listing.latitude and listing.longitude):
            geo = geocode.geocode(listing.address)
            if geo:
                listing.latitude = geo["lat"]
                listing.longitude = geo["lng"]
                listing.neighborhood = geo.get("neighborhood") or listing.neighborhood
                updated += 1
        has_coords = bool(listing.latitude and listing.longitude)
        reason = _review_reason(listing.address, has_coords)
        listing.review_reason = reason
        listing.needs_review = bool(reason)
    db.session.commit()
    return jsonify(ok=True, updated=updated, total=len(rows))


@app.route("/api/export")
def api_export():
    rows = Listing.query.order_by(Listing.created_at.desc()).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "id", "name", "address", "city", "state", "zip", "price", "beds",
        "baths", "sqft", "url", "lat", "lng", "neighborhood", "status",
        "rating", "priority", "favorite", "notes", "needs_review",
    ])
    for r in rows:
        writer.writerow([
            r.id, r.name, r.address, r.city, r.state, r.zip_code, r.price,
            r.beds, r.baths, r.sqft, r.zillow_url, r.latitude, r.longitude,
            r.neighborhood, r.status, r.rating, r.priority, r.favorite,
            r.notes, r.needs_review,
        ])
    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=listings.csv"},
    )


@app.route("/image/<int:id>")
def image_view(id):
    listing = db.session.get(Listing, id)
    if not listing or not listing.source_image:
        return "", 404
    return Response(listing.source_image, mimetype="image/jpeg",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.route("/thumb/<int:id>")
def thumb_view(id):
    listing = db.session.get(Listing, id)
    if listing and listing.thumb_image:
        return Response(listing.thumb_image, mimetype="image/jpeg",
                        headers={"Cache-Control": "public, max-age=3600"})
    if listing and listing.source_image:
        return Response(listing.source_image, mimetype="image/jpeg")
    return "", 404


@app.route("/favicon.ico")
def favicon():
    return "", 204
