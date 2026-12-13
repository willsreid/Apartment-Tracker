"""Vercel entrypoint: expose the Flask app as a single serverless function."""
import os
import sys

# Ensure the project root (where app.py lives) is importable.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
