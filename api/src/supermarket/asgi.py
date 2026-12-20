"""The ASGI entry point for production: `uvicorn supermarket.asgi:asgi`.

Kept out of `app.py` so that importing `supermarket.app` (tests, tooling) never needs the
environment variables `Settings()` requires.
"""

from supermarket.app import create_app
from supermarket.core.settings import Settings

asgi = create_app(Settings())  # type: ignore[call-arg]
