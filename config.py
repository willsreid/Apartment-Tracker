"""Minimal config for the Vercel web app (geocoding user-agent)."""
import os


class Config:
    GEOCODER_USER_AGENT = os.environ.get(
        "APARTMENT_TRACKER_USER_AGENT",
        "apartment-tracker/1.0 (personal use)",
    )
