"""WSGI entry point for production servers (gunicorn)."""

from __future__ import annotations

from .app import create_production_app

app = create_production_app()
