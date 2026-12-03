"""Public ASGI entry point for the SCPS simulation API."""

from src.api import create_app

app = create_app()

__all__ = ["app", "create_app"]
