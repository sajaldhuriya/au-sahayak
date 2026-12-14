from app.api.admin_routes import router as admin_router
from app.api.chat_routes import router as chat_router
from app.api.telemetry_routes import router as telemetry_router

__all__ = ["chat_router", "admin_router", "telemetry_router"]