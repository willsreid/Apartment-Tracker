"""Vercel entrypoint for the Apartment Tracker Flask app.

Defensive by design: if importing the app fails for any reason (missing
dependency, bundling issue, etc.) we still export a WSGI app that renders the
traceback, so the error is visible in the browser instead of a generic
"FUNCTION_INVOCATION_FAILED".
"""
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    from app import app  # noqa: E402
except Exception:  # noqa: BLE001
    _traceback = traceback.format_exc()
    print(_traceback, file=sys.stderr, flush=True)

    # Raw WSGI fallback (no Flask/dependency needed) so the real error is
    # always visible instead of a generic FUNCTION_INVOCATION_FAILED.
    def app(environ, start_response):
        body = (
            "<!doctype html><html><body style='font-family:monospace;white-space:pre-wrap'>"
            "<h3>App failed to import:</h3><pre>"
            + _traceback.replace("<", "&lt;").replace(">", "&gt;")
            + "</pre></body></html>"
        ).encode("utf-8")
        start_response(
            "500 Internal Server Error",
            [
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(body))),
            ],
        )
        return [body]
