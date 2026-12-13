"""SQLAlchemy models for the Apartment Tracker."""
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# Status workflow a listing moves through.
STATUSES = [
    "watchlist",
    "interested",
    "tour_scheduled",
    "toured",
    "applied",
    "offer",
    "leased",
    "rejected",
    "archived",
]

PRIORITIES = ["low", "medium", "high"]

PARKING_TYPES = ["", "garage", "covered", "offstreet", "street", "assigned", "none"]
LAUNDRY_TYPES = ["", "in_unit", "shared_onsite", "hookups", "none"]

# Labels used by the UI checkboxes; values stored in JSON lists.
UTILITY_OPTIONS = ["water", "sewer", "trash", "gas", "electric", "internet"]
AMENITY_OPTIONS = [
    "pool", "gym", "ac", "heat", "dishwasher", "balcony", "elevator",
    "storage", "bike_storage", "ev_charging", "package_room", "rooftop",
    "courtyard", "doorman", "clubhouse", "hot_tub", "fireplace",
    "walk_in_closet", "hardwood_floors",
]


class Listing(db.Model):
    """A single apartment/rental being tracked."""

    id = db.Column(db.Integer, primary_key=True)

    # Identity ------------------------------------------------------------
    name = db.Column(db.String(200), default="")
    address = db.Column(db.String(300), default="")           # raw, as OCR'd/entered
    address_normalized = db.Column(db.String(300), index=True)  # dedupe key
    city = db.Column(db.String(100), default="Portland")
    state = db.Column(db.String(2), default="OR")
    zip_code = db.Column(db.String(10), default="")

    # Core listing data (auto-filled) -------------------------------------
    price = db.Column(db.Integer)          # monthly rent, whole dollars
    beds = db.Column(db.Float)             # float to allow studios (0/0.5)
    baths = db.Column(db.Float)
    sqft = db.Column(db.Integer)
    zillow_url = db.Column(db.String(600), default="")
    source_image = db.Column(db.LargeBinary)   # JPEG bytes (stored in DB on Vercel)
    thumbnail = db.Column(db.LargeBinary)      # JPEG bytes

    # Geo -----------------------------------------------------------------
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    neighborhood = db.Column(db.String(200), default="")

    # Your ranking --------------------------------------------------------
    status = db.Column(db.String(30), default="watchlist")
    rating = db.Column(db.Integer)          # 1..5
    priority = db.Column(db.String(10), default="medium")
    favorite = db.Column(db.Boolean, default=False)

    # Parking -------------------------------------------------------------
    parking_type = db.Column(db.String(30), default="")
    parking_fee = db.Column(db.Integer, default=0)

    # Laundry -------------------------------------------------------------
    laundry = db.Column(db.String(30), default="")

    # Pets ----------------------------------------------------------------
    cats_ok = db.Column(db.Boolean, default=False)
    dogs_ok = db.Column(db.Boolean, default=False)
    breed_restrictions = db.Column(db.String(300), default="")
    pet_deposit = db.Column(db.Integer, default=0)
    pet_fee = db.Column(db.Integer, default=0)
    pet_rent = db.Column(db.Integer, default=0)

    # Utilities / amenities (JSON lists of option slugs) -------------------
    utilities_included = db.Column(db.JSON, default=list)
    amenities = db.Column(db.JSON, default=list)

    # Fees ----------------------------------------------------------------
    application_fee = db.Column(db.Integer, default=0)
    security_deposit = db.Column(db.Integer, default=0)
    first_last_month = db.Column(db.String(200), default="")
    move_in_fee = db.Column(db.Integer, default=0)
    admin_fee = db.Column(db.Integer, default=0)
    holding_fee = db.Column(db.Integer, default=0)
    amenity_fee = db.Column(db.Integer, default=0)

    # Contact & touring ---------------------------------------------------
    contact_name = db.Column(db.String(200), default="")
    contact_phone = db.Column(db.String(50), default="")
    contact_email = db.Column(db.String(200), default="")
    contact_website = db.Column(db.String(300), default="")
    tour_date = db.Column(db.String(50), default="")
    lease_length = db.Column(db.String(100), default="")
    available_date = db.Column(db.String(50), default="")

    # Notes & tags --------------------------------------------------------
    notes = db.Column(db.Text, default="")
    tags = db.Column(db.JSON, default=list)

    # Review workflow -----------------------------------------------------
    needs_review = db.Column(db.Boolean, default=False)
    review_reason = db.Column(db.String(300), default="")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    activity = db.relationship(
        "ActivityLog", backref="listing", cascade="all, delete-orphan", lazy=True
    )

    def to_dict(self):
        """Serializable representation used by the JSON API and templates."""
        return {
            "id": self.id,
            "name": self.name,
            "address": self.address,
            "city": self.city,
            "state": self.state,
            "zip_code": self.zip_code,
            "price": self.price,
            "beds": self.beds,
            "baths": self.baths,
            "sqft": self.sqft,
            "zillow_url": self.zillow_url,
            "has_image": bool(self.source_image),
            "has_thumb": bool(self.thumbnail),
            "latitude": self.latitude,
            "longitude": self.longitude,
            "neighborhood": self.neighborhood,
            "status": self.status,
            "rating": self.rating,
            "priority": self.priority,
            "favorite": self.favorite,
            "parking_type": self.parking_type,
            "parking_fee": self.parking_fee,
            "laundry": self.laundry,
            "cats_ok": self.cats_ok,
            "dogs_ok": self.dogs_ok,
            "utilities_included": self.utilities_included or [],
            "amenities": self.amenities or [],
            "application_fee": self.application_fee,
            "security_deposit": self.security_deposit,
            "tags": self.tags or [],
            "needs_review": self.needs_review,
            "review_reason": self.review_reason,
            "tour_date": self.tour_date,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ActivityLog(db.Model):
    """Timestamped notes/events on a listing."""

    id = db.Column(db.Integer, primary_key=True)
    listing_id = db.Column(db.Integer, db.ForeignKey("listing.id"), index=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    text = db.Column(db.Text, default="")

    def to_dict(self):
        return {
            "id": self.id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "text": self.text,
        }


class Setting(db.Model):
    """Simple key/value store for app settings (IMAP credentials, etc.)."""

    key = db.Column(db.String(100), primary_key=True)
    value = db.Column(db.Text, default="")

