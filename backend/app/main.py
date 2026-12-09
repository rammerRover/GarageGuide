from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException

from app.routes.auth import router as auth_router
from app.routes.health import router as health_router
from app.routes.maintenance_completions import router as maintenance_completions_router
from app.routes.maintenance_schedules import router as maintenance_schedules_router
from app.routes.services import router as services_router
from app.routes.service_parts import router as service_parts_router
from app.routes.vehicles import router as vehicles_router


def create_app() -> FastAPI:
    application = FastAPI(title="GarageGuide")
    application.include_router(health_router, prefix="/api")
    application.include_router(auth_router, prefix="/api")
    application.include_router(vehicles_router, prefix="/api")
    application.include_router(services_router, prefix="/api")
    application.include_router(service_parts_router, prefix="/api")
    application.include_router(maintenance_schedules_router, prefix="/api")
    application.include_router(maintenance_completions_router, prefix="/api")

    @application.middleware("http")
    async def private_vehicle_responses(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/api/vehicles" or request.url.path.startswith("/api/vehicles/"):
            # Include routing-level errors and slash redirects as well as endpoint responses.
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(HTTPException)
    async def safe_http_error(request: Request, error: HTTPException):
        response = await http_exception_handler(request, error)
        if request.url.path == "/api/auth" or request.url.path.startswith("/api/auth/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return application


app = create_app()
