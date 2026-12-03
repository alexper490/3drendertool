"""Local web API (FastAPI). `sole2cad serve` runs it on 127.0.0.1 only."""

from .app import create_app

__all__ = ["create_app"]
