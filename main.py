"""Vercel's native Flask entry point.

Keep the application and route definitions in app.py; this module exposes the
Flask application to the Flask framework adapter without rewriting request paths.
"""

from app import app
