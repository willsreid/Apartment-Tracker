"""Apartment Tracker — full web app (Vercel).

Server-rendered Flask app with the complete feature set. The phone runs OCR
(Tesseract.js) and posts the recognized text plus a downscaled image; this
server extracts fields, geocodes, dedupes, stores, and renders the full UI.
"""
import base64
import csv
import hmac
import io
import os
import re
import time
from datetime import timedelta
from urllib.parse import quote_plus, urlsplit

from flask import (Flask, Response, flash, jsonify, redirect, render_template,
                   request, session, url_for)
from sqlalchemy import or_
from werkzeug.middleware.proxy_fix import ProxyFix

from config import DEFAULT_SETTINGS
from models import (AMENITY_OPTIONS, LAUNDRY_TYPES, PARKING_TYPES, PRIORITIES,
                    STATUSES, UTILITY_OPTIONS, ActivityLog, Listing, Setting, db)
from dedupe import normalize_address
from extract import extract_fields, clean_name
import enrich
import geocode


def _database_uri():
    # Prefer the non-pooling (direct) URL: simplest + most reliable for a
    # low-traffic SQLAlchemy app (avoids pgbouncer/prepared-statement issues).
    for key in ("POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL"):
        url = os.environ.get(key, "").strip()
        if url:
            if url.startswith("postgresql://"):
                return "postgresql+psycopg://" + url[len("postgresql://"):]
            if url.startswith("postgres://"):
                return "postgresql+psycopg://" + url[len("postgres://"):]
            return url
    if os.environ.get("VERCEL"):
        return "sqlite:////tmp/data.db"
    return "sqlite:///./data.db"


app = Flask(__name__, instance_path="/tmp")
app.config["SQLALCHEMY_DATABASE_URI"] = _database_uri()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"timeout": 30}}
app.config["SECRET_KEY"] = os.environ.get(
    "APARTMENT_TRACKER_SECRET", "apartment-tracker-dev-secret"
)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("VERCEL"))
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
db.init_app(app)

PASSWORD = os.environ.get("APARTMENT_TRACKER_PASSWORD", "")

with app.app_context():
    try:
        db.create_all()
    except Exception as exc:
        print(f"[db] create_all failed (continuing): {exc}", flush=True)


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


# --- settings ---------------------------------------------------------------

def get_setting(key, default=""):
    s = db.session.get(Setting, key)
    return s.value if s else default


def set_setting(key, value):
    s = db.session.get(Setting, key)
    if s:
        s.value = value
    else:
        db.session.add(Setting(key=key, value=value))
    db.session.commit()


def get_settings():
    out = dict(DEFAULT_SETTINGS)
    for s in Setting.query.all():
        out[s.key] = s.value
    return out


# --- helpers ----------------------------------------------------------------

def to_int(v, default=None):
    try:
        v = str(v).strip()
        if v == "":
            return default
        return int(float(v))
    except (ValueError, TypeError):
        return default


def to_float(v, default=None):
    try:
        v = str(v).strip()
        if v == "":
            return default
        return float(v)
    except (ValueError, TypeError):
        return default


def _city_state(address):
    m = re.search(
        r",\s*([^,\d][^,]*?),\s*([A-Za-z]{2})\b(?:\s+\d{5}(?:-\d{4})?)?\s*$",
        (address or "").strip(),
    )
    if m:
        return m.group(1).strip(), m.group(2).strip().upper()
    return "", ""


def _zillow_link(address):
    """Fallback link: a targeted Google search for this address on Zillow."""
    if not address:
        return ""
    return "https://www.google.com/search?q=" + quote_plus(f"{address} site:zillow.com")


def _slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _for_rent_url(listing):
    """Link to Zillow's *for-rent* results for this listing, never the for-sale page.

    Many multi-unit addresses only exist on Zillow as a "Multiple Occupancy"
    property record (``businessFunction: Sell``) that merely carries a Rent
    Zestimate -- there is no standalone for-rent listing.  Linking straight to
    that record drops people on a for-sale page, which is confusing.  Instead we
    point at the ZIP's rental search (scoped to the listing's bedroom count when
    possible); the exact record is offered separately as the Rent Zestimate
    source.
    """
    zipc = (getattr(listing, "zip_code", "") or "").strip()
    city = _slugify(getattr(listing, "city", ""))
    state = _slugify(getattr(listing, "state", "")) or "or"
    if not (re.fullmatch(r"\d{5}", zipc) and city):
        m = re.search(
            r",\s*([A-Za-z .'\-]+?),\s*([A-Za-z]{2})\s+(\d{5})",
            getattr(listing, "address", "") or "",
        )
        if m:
            if not re.fullmatch(r"\d{5}", zipc):
                zipc = m.group(3)
            if not city:
                city = _slugify(m.group(1))
            if not (getattr(listing, "state", "") or "").strip():
                state = _slugify(m.group(2))
    seg = ""
    try:
        beds = getattr(listing, "beds", None)
        if beds is not None and int(beds) in (1, 2):
            seg = f"{int(beds)}-bedroom/"
    except (TypeError, ValueError):
        seg = ""
    if city and zipc:
        return f"https://www.zillow.com/{city}-{state}-{zipc}/rentals/{seg}"
    if city:
        return f"https://www.zillow.com/{city}-{state}/rentals/{seg}"
    return ""


def _find_direct_url(name, address, budget=5):
    """Find the direct Zillow listing URL for a name/address (bounded search)."""
    try:
        return enrich._find_zillow_url(name, address, time.time() + budget)
    except Exception:
        return None


SORT_MAP = {
    "created": Listing.created_at,
    "price": Listing.price,
    "sqft": Listing.sqft,
    "beds": Listing.beds,
    "rating": Listing.rating,
    "name": Listing.name,
    "address": Listing.address,
    "tour": Listing.tour_date,
}


def build_query(args):
    q = Listing.query
    term = (args.get("q") or "").strip()
    if term:
        like = f"%{term}%"
        q = q.filter(or_(
            Listing.address.ilike(like),
            Listing.name.ilike(like),
            Listing.notes.ilike(like),
            Listing.neighborhood.ilike(like),
        ))
    status = args.get("status") or ""
    if status and status != "all":
        q = q.filter(Listing.status == status)
    if args.get("needs_review") == "1":
        q = q.filter(Listing.needs_review.is_(True))
    if args.get("favorite") == "1":
        q = q.filter(Listing.favorite.is_(True))
    min_beds = to_float(args.get("min_beds"))
    if min_beds is not None:
        q = q.filter(Listing.beds >= min_beds)
    min_price = to_int(args.get("min_price"))
    if min_price is not None:
        q = q.filter(Listing.price >= min_price)
    max_price = to_int(args.get("max_price"))
    if max_price is not None:
        q = q.filter(Listing.price <= max_price)
    min_sqft = to_int(args.get("min_sqft"))
    if min_sqft is not None:
        q = q.filter(Listing.sqft >= min_sqft)
    parking = args.get("parking") or ""
    if parking:
        q = q.filter(Listing.parking_type == parking)
    if args.get("pets") == "1":
        q = q.filter(or_(Listing.cats_ok.is_(True), Listing.dogs_ok.is_(True)))
    sort = args.get("sort", "created")
    order = args.get("order", "desc")
    col = SORT_MAP.get(sort, Listing.created_at)
    q = q.order_by(col.asc() if order == "asc" else col.desc())
    return q


def _review_reason(listing):
    reasons = []
    if not listing.address:
        reasons.append("No address detected in screenshot")
    if listing.address and not (listing.latitude and listing.longitude):
        reasons.append("Could not geocode the address")
    return "; ".join(reasons)


def _geocode_and_enrich(listing, budget=30.0, refresh=False, meta=None):
    """Fill geocode + best-effort Zillow data. Returns True if anything changed.

    When ``refresh`` is True, auto-filled fields are overwritten with freshly
    resolved values (used by the explicit "Refresh details" action); otherwise
    only blank fields are filled so manual edits are never clobbered on upload.
    ``meta`` (a dict), if given, is filled with extra info (unit note, range,
    estimate flag) for callers that want to report what was found.
    """
    changed = False
    if listing.address and not (listing.latitude and listing.longitude):
        geo = geocode.geocode(listing.address)
        if geo:
            listing.latitude = geo["lat"]
            listing.longitude = geo["lng"]
            listing.neighborhood = geo.get("neighborhood") or listing.neighborhood
            changed = True

    # Clean OCR junk from an existing (possibly garbled) name.
    if listing.name:
        cleaned = clean_name(listing.name)
        if cleaned != listing.name:
            listing.name = cleaned
            changed = True

    try:
        enriched = enrich.enrich(listing.name, listing.address, budget=budget) or {}
    except Exception:
        enriched = {}
    if meta is not None:
        meta.update(enriched)

    if enriched.get("zillow_url"):
        if listing.zillow_url != enriched["zillow_url"]:
            listing.zillow_url = enriched["zillow_url"]
            changed = True
    elif listing.address and not listing.zillow_url:
        listing.zillow_url = _zillow_link(listing.address)
        changed = True

    # Prefer a clean, name-like enriched name (never a bare address/number).
    nm = enriched.get("name")
    if nm and not re.search(r"\d", nm) and nm != listing.name:
        listing.name = nm
        changed = True

    for key, attr in (("price", "price"), ("beds", "beds"),
                      ("baths", "baths"), ("sqft", "sqft")):
        val = enriched.get(key)
        if val is not None and (refresh or getattr(listing, attr) is None):
            setattr(listing, attr, to_int(val) if key in ("price", "sqft") else to_float(val))
            changed = True
    return changed


# --- context / markers / filters -------------------------------------------

@app.context_processor
def inject_globals():
    return {
        "STATUSES": STATUSES,
        "PRIORITIES": PRIORITIES,
        "PARKING_TYPES": PARKING_TYPES,
        "LAUNDRY_TYPES": LAUNDRY_TYPES,
        "UTILITY_OPTIONS": UTILITY_OPTIONS,
        "AMENITY_OPTIONS": AMENITY_OPTIONS,
        "settings": get_settings(),
        "review_count": Listing.query.filter(Listing.needs_review.is_(True)).count(),
        "listing_count": Listing.query.count(),
        "auth_enabled": bool(PASSWORD),
        "for_rent_url": _for_rent_url,
    }


def _get_listing(id):
    return db.session.get(Listing, id)


def _markers():
    out = []
    for l in Listing.query.all():
        if l.latitude is not None and l.longitude is not None:
            out.append({
                "id": l.id,
                "lat": l.latitude,
                "lng": l.longitude,
                "name": l.name or l.address,
                "address": l.address,
                "price": l.price,
                "beds": l.beds,
                "baths": l.baths,
                "sqft": l.sqft,
                "status": l.status,
                "needs_review": l.needs_review,
            })
    return out


@app.template_filter("money")
def _money(v):
    return "—" if v is None else f"${int(v):,}"


@app.template_filter("num")
def _num(v):
    return "—" if v is None else str(v)


@app.template_filter("fnum")
def _fnum(v):
    if v is None:
        return "—"
    return f"{float(v):g}"


# --- pages -----------------------------------------------------------------

@app.route("/")
def index():
    listings = build_query(request.args).all()
    return render_template("index.html", listings=listings, args=request.args)


@app.route("/map")
def map_view():
    return render_template("map.html", markers=_markers())


@app.route("/hybrid")
def hybrid_view():
    return render_template("hybrid.html", markers=_markers(),
                           listings=build_query(request.args).all())


@app.route("/listing/<int:id>")
def listing_detail(id):
    l = _get_listing(id)
    if l is None:
        return ("Listing not found", 404)
    activity = (ActivityLog.query.filter_by(listing_id=id)
                .order_by(ActivityLog.timestamp.desc()).all())
    return render_template("listing.html", l=l, activity=activity)


@app.route("/review")
def review_view():
    listings = (Listing.query.filter(Listing.needs_review.is_(True))
                .order_by(Listing.created_at.desc()).all())
    return render_template("review.html", listings=listings)


@app.route("/compare")
def compare_view():
    ids = (request.args.get("ids") or "").split(",")
    listings = []
    for i in ids:
        i = i.strip()
        if i.isdigit():
            l = _get_listing(int(i))
            if l:
                listings.append(l)
    return render_template("compare.html", listings=listings)


@app.route("/dashboard")
def dashboard_view():
    listings = Listing.query.all()
    total = len(listings)
    by_status = {s: 0 for s in STATUSES}
    for l in listings:
        by_status[l.status] = by_status.get(l.status, 0) + 1
    prices = [l.price for l in listings if l.price]
    avg_price = int(sum(prices) / len(prices)) if prices else None
    min_price = min(prices) if prices else None
    max_price = max(prices) if prices else None
    geocoded = sum(1 for l in listings if l.latitude is not None)
    needs_review = sum(1 for l in listings if l.needs_review)
    return render_template(
        "dashboard.html", total=total, by_status=by_status,
        avg_price=avg_price, min_price=min_price, max_price=max_price,
        geocoded=geocoded, needs_review=needs_review,
    )


@app.route("/settings")
def settings_view():
    return render_template("settings.html")


@app.route("/image/<int:id>")
def image_view(id):
    l = _get_listing(id)
    if not l or not l.source_image:
        return "", 404
    return Response(l.source_image, mimetype="image/jpeg",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.route("/thumb/<int:id>")
def thumb_view(id):
    l = _get_listing(id)
    if l and l.thumbnail:
        return Response(l.thumbnail, mimetype="image/jpeg",
                        headers={"Cache-Control": "public, max-age=3600"})
    if l and l.source_image:
        return Response(l.source_image, mimetype="image/jpeg")
    return "", 404


@app.route("/export.csv")
def export_csv():
    listings = Listing.query.order_by(Listing.created_at.desc()).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "id", "name", "address", "city", "state", "zip", "price", "beds",
        "baths", "sqft", "zillow_url", "status", "rating", "priority",
        "favorite", "parking_type", "parking_fee", "laundry", "cats_ok",
        "dogs_ok", "breed_restrictions", "pet_deposit", "pet_fee", "pet_rent",
        "utilities", "amenities", "application_fee", "security_deposit",
        "first_last_month", "move_in_fee", "admin_fee", "holding_fee",
        "amenity_fee", "neighborhood", "latitude", "longitude", "tour_date",
        "lease_length", "available_date", "notes", "tags", "needs_review",
    ])
    for l in listings:
        w.writerow([
            l.id, l.name, l.address, l.city, l.state, l.zip_code, l.price,
            l.beds, l.baths, l.sqft, l.zillow_url, l.status, l.rating,
            l.priority, l.favorite, l.parking_type, l.parking_fee, l.laundry,
            l.cats_ok, l.dogs_ok, l.breed_restrictions, l.pet_deposit, l.pet_fee,
            l.pet_rent, "|".join(l.utilities_included or []),
            "|".join(l.amenities or []), l.application_fee, l.security_deposit,
            l.first_last_month, l.move_in_fee, l.admin_fee, l.holding_fee,
            l.amenity_fee, l.neighborhood, l.latitude, l.longitude, l.tour_date,
            l.lease_length, l.available_date, l.notes, "|".join(l.tags or []),
            l.needs_review,
        ])
    return Response(
        buf.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=listings.csv"},
    )


# --- actions ----------------------------------------------------------------

@app.route("/listing/<int:id>", methods=["POST"])
def listing_save(id):
    l = _get_listing(id)
    if l is None:
        return ("Listing not found", 404)
    f = request.form
    l.name = f.get("name", "").strip()
    l.address = f.get("address", "").strip()
    l.address_normalized = normalize_address(l.address)
    l.city = f.get("city", "").strip()
    l.state = f.get("state", "").strip().upper()
    l.zip_code = f.get("zip_code", "").strip()
    l.price = to_int(f.get("price"))
    l.beds = to_float(f.get("beds"))
    l.baths = to_float(f.get("baths"))
    l.sqft = to_int(f.get("sqft"))
    l.zillow_url = f.get("zillow_url", "").strip()
    l.status = f.get("status", "watchlist")
    r = to_int(f.get("rating"))
    l.rating = r if r and 1 <= r <= 5 else None
    l.priority = f.get("priority", "medium")
    l.favorite = f.get("favorite") == "on"
    l.parking_type = f.get("parking_type", "")
    l.parking_fee = to_int(f.get("parking_fee"), 0) or 0
    l.laundry = f.get("laundry", "")
    l.cats_ok = f.get("cats_ok") == "on"
    l.dogs_ok = f.get("dogs_ok") == "on"
    l.breed_restrictions = f.get("breed_restrictions", "").strip()
    l.pet_deposit = to_int(f.get("pet_deposit"), 0) or 0
    l.pet_fee = to_int(f.get("pet_fee"), 0) or 0
    l.pet_rent = to_int(f.get("pet_rent"), 0) or 0
    l.utilities_included = f.getlist("utilities_included")
    l.amenities = f.getlist("amenities")
    l.application_fee = to_int(f.get("application_fee"), 0) or 0
    l.security_deposit = to_int(f.get("security_deposit"), 0) or 0
    l.first_last_month = f.get("first_last_month", "").strip()
    l.move_in_fee = to_int(f.get("move_in_fee"), 0) or 0
    l.admin_fee = to_int(f.get("admin_fee"), 0) or 0
    l.holding_fee = to_int(f.get("holding_fee"), 0) or 0
    l.amenity_fee = to_int(f.get("amenity_fee"), 0) or 0
    l.contact_name = f.get("contact_name", "").strip()
    l.contact_phone = f.get("contact_phone", "").strip()
    l.contact_email = f.get("contact_email", "").strip()
    l.contact_website = f.get("contact_website", "").strip()
    l.tour_date = f.get("tour_date", "").strip()
    l.lease_length = f.get("lease_length", "").strip()
    l.available_date = f.get("available_date", "").strip()
    l.notes = f.get("notes", "").strip()
    l.tags = [t.strip() for t in f.get("tags", "").split(",") if t.strip()]
    l.review_reason = _review_reason(l)
    l.needs_review = bool(l.review_reason)
    db.session.commit()
    flash("Listing saved.", "success")
    return redirect(url_for("listing_detail", id=id))


@app.route("/listing/<int:id>/refetch", methods=["POST"])
def listing_refetch(id):
    l = _get_listing(id)
    if l is None:
        return ("Listing not found", 404)
    _geocode_and_enrich(l, budget=45, refresh=True)
    l.review_reason = _review_reason(l)
    l.needs_review = bool(l.review_reason)
    db.session.commit()
    flash("Re-fetched data.", "success")
    return redirect(url_for("listing_detail", id=id))


@app.route("/listing/<int:id>/delete", methods=["POST"])
def listing_delete(id):
    l = _get_listing(id)
    if l:
        db.session.delete(l)
        db.session.commit()
        flash("Listing deleted.", "success")
    return redirect(url_for("index"))


@app.route("/listing/<int:id>/note", methods=["POST"])
def listing_note(id):
    l = _get_listing(id)
    if l is None:
        return ("Listing not found", 404)
    text = (request.form.get("text") or "").strip()
    if text:
        db.session.add(ActivityLog(listing_id=l.id, text=text))
        db.session.commit()
    return redirect(url_for("listing_detail", id=id))


@app.route("/add", methods=["POST"])
def add_listing():
    f = request.form
    name = f.get("name", "").strip()
    address = f.get("address", "").strip()
    if not address:
        flash("Address is required.", "error")
        return redirect(url_for("index"))
    city, state = _city_state(address)
    l = Listing(name=name, address=address, address_normalized=normalize_address(address),
                city=city, state=state, status="watchlist")
    db.session.add(l)
    db.session.commit()
    db.session.add(ActivityLog(listing_id=l.id, text="Added manually"))
    db.session.commit()
    _geocode_and_enrich(l)
    l.review_reason = _review_reason(l)
    l.needs_review = bool(l.review_reason)
    db.session.commit()
    flash("Listing added.", "success")
    return redirect(url_for("listing_detail", id=l.id))


@app.route("/settings", methods=["POST"])
def settings_save():
    f = request.form
    for key in DEFAULT_SETTINGS:
        if key in f:
            set_setting(key, f.get(key, "").strip())
    flash("Settings saved.", "success")
    return redirect(url_for("settings_view"))


@app.route("/api/refetch", methods=["POST"])
def api_refetch():
    rows = Listing.query.filter(Listing.needs_review.is_(True)).all()
    for l in rows:
        _geocode_and_enrich(l, budget=45, refresh=True)
        l.review_reason = _review_reason(l)
        l.needs_review = bool(l.review_reason)
    db.session.commit()
    return jsonify(ok=True, updated=len(rows))


@app.route("/api/listing/<int:id>/refetch", methods=["POST"])
def api_listing_refetch(id):
    """Re-resolve one listing (name, price, beds, baths, sqft, direct URL)."""
    l = _get_listing(id)
    if l is None:
        return jsonify(ok=False, error="not found"), 404
    meta = {}
    _geocode_and_enrich(l, budget=45, refresh=True, meta=meta)
    l.review_reason = _review_reason(l)
    l.needs_review = bool(l.review_reason)
    db.session.commit()
    return jsonify(
        ok=True, id=l.id, name=l.name, price=l.price, beds=l.beds,
        baths=l.baths, sqft=l.sqft, zillow_url=l.zillow_url,
        for_rent_url=_for_rent_url(l),
        note=meta.get("unit_note"),
        price_low=meta.get("price_low"),
        price_high=meta.get("price_high"),
        rent_estimate=bool(meta.get("rent_estimate")),
    )


# --- phone upload (client-side OCR) ----------------------------------------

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


@app.route("/upload")
def upload_view():
    return render_template("upload.html",
                           upload_url=url_for("upload_view", _external=True))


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
    if not zillow_url and address:
        zillow_url = _zillow_link(address)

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
        price=to_int(price),
        beds=to_float(beds),
        baths=to_float(baths),
        sqft=to_int(sqft),
        zillow_url=zillow_url,
        source_image=_decode_b64(data.get("image_b64")),
        thumbnail=_decode_b64(data.get("thumb_b64")),
        latitude=geo["lat"] if geo else None,
        longitude=geo["lng"] if geo else None,
        neighborhood=geo["neighborhood"] if geo else "",
    )
    db.session.add(listing)
    db.session.commit()

    # Resolve/enrich from the listing's own Zillow page (best-effort, bounded).
    try:
        _geocode_and_enrich(listing)
        db.session.commit()
    except Exception:
        db.session.rollback()

    listing.review_reason = _review_reason(listing)
    listing.needs_review = bool(listing.review_reason)
    db.session.commit()
    return jsonify({
        "status": "added",
        "id": listing.id,
        "name": listing.name,
        "address": listing.address,
    })
