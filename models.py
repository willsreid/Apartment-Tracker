"""SQLAlchemy model for the Vercel web app.

Images are stored as JPEG bytes (downscaled on the phone) so the whole app can
live in a single Postgres database — no object-storage service needed.
"""
from datetime import datetime

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

STATUSES = [
    "watchlist", "interested", "tour_scheduled", "toured",
    "applied", "offer", "leased", "rejected", "archived",
]
PRIORITIES = ["low", "medium", "high"]


class Listing(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(200), default="")
    address = db.Column(db.String(300), default="")
    address_normalized = db.Column(db.String(300), index=True)
    city = db.Column(db.String(100), default="Portland")
    state = db.Column(db.String(2), default="OR")
    zip_code = db.Column(db.String(10), default="")

    price = db.Column(db.Integer)
    beds = db.Column(db.Float)
    baths = db.Column(db.Float)
    sqft = db.Column(db.Integer)
    zillow_url = db.Column(db.String(600), default="")

    source_image = db.Column(db.LargeBinary)   # JPEG bytes (downscaled)
    thumb_image = db.Column(db.LargeBinary)    # JPEG bytes (small)

    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    neighborhood = db.Column(db.String(200), default="")

    status = db.Column(db.String(30), default="watchlist")
    rating = db.Column(db.Integer)
    priority = db.Column(db.String(10), default="medium")
    favorite = db.Column(db.Boolean, default=False)

    notes = db.Column(db.Text, default="")
    needs_review = db.Column(db.Boolean, default=False)
    review_reason = db.Column(db.String(300), default="")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow,
                           onupdate=datetime.utcnow)

    def to_dict(self):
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
            "latitude": self.latitude,
            "longitude": self.longitude,
            "neighborhood": self.neighborhood,
            "status": self.status,
            "rating": self.rating,
            "priority": self.priority,
            "favorite": self.favorite,
            "notes": self.notes,
            "needs_review": self.needs_review,
            "review_reason": self.review_reason,
            "has_image": bool(self.source_image),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
