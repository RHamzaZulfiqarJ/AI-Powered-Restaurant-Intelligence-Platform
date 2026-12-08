"""REST API over the pipeline's live state and the history database (Module 3.3).

``create_app`` builds the FastAPI application. Routes only *read*: live state and
health from the running ``CameraService`` objects (thread-safe snapshots) and history
from read-only SQLite connections (WAL: readers never block the pipeline's writer).
"""

from restaurant_ai.api.app import create_app
from restaurant_ai.api.context import ApiContext

__all__ = ["ApiContext", "create_app"]
