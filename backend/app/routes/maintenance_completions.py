import logging

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import authentication, maintenance_completion_queries as queries
from app.config import AuthConfigurationError, Settings, get_settings
from app.maintenance_completion_schemas import (
    COMPLETION_ID_ERROR, COMPLETION_TARGET_NOT_FOUND, DUPLICATE_COMPLETION_DETAIL, CompletionId,
    MaintenanceCompletionCreate, MaintenanceCompletionRemovalResponse, MaintenanceCompletionResponse,
)
from app.service_schemas import COST_ERROR, REMOVAL_ERROR, SERVICE_DATE_ERROR, SERVICE_ID_ERROR, ServiceRemovalRequest
from app.session_queries import AuthenticatedSession
from app.vehicle_schemas import READING_ERROR, TEXT_ERROR, VEHICLE_ID_ERROR, VehicleId


logger = logging.getLogger(__name__)
_PATH_ERRORS = {"vehicle_id": VEHICLE_ID_ERROR, "completion_id": COMPLETION_ID_ERROR}
_BODY_ERRORS = {
    "schedule_ids": "Select one or more distinct maintenance schedules.",
    "service_record_id": SERVICE_ID_ERROR,
    "confirm_removal": REMOVAL_ERROR,
    "service": "Provide a new service record.",
}
_SERVICE_ERRORS = {
    "service_date": SERVICE_DATE_ERROR, "service_type": "Choose maintenance, repair, inspection, or diagnostic.",
    "description": TEXT_ERROR, "mileage": READING_ERROR, "operating_hours": READING_ERROR, "cost": COST_ERROR,
    "notes": "Enter valid Unicode characters without NUL.",
}
_TYPES = {
    "missing": "Field required.", "extra_forbidden": "Unexpected fields are not allowed.",
    "json_invalid": "Provide valid JSON.", "model_type": "Provide a JSON object.",
    "model_attributes_type": "Provide a JSON object.",
}


def _validation_response(errors) -> Response:
    details = []
    for error in errors:
        loc, kind = tuple(error["loc"]), error["type"]
        if len(loc) == 2 and loc[0] == "path" and loc[1] in _PATH_ERRORS:
            details.append({"loc": list(loc), "msg": _PATH_ERRORS[loc[1]], "type": "value_error"})
            continue

        location = ["body"]
        message = "Choose one saved service or provide one new service."
        if kind != "extra_forbidden" and len(loc) >= 2 and loc[0] == "body" and loc[1] in _BODY_ERRORS:
            field = loc[1]
            location.append(field)
            message = _BODY_ERRORS[field]
            if field == "service" and len(loc) == 3 and loc[2] in _SERVICE_ERRORS:
                location.append(loc[2])
                message = _SERVICE_ERRORS[loc[2]]
        if kind in _TYPES:
            message = _TYPES[kind]
        else:
            kind = "value_error"
        details.append({"loc": location, "msg": message, "type": kind})
    return JSONResponse(status_code=422, content={"detail": details})


class MaintenanceCompletionRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                return await safe_response(request)
            except Exception:
                logger.error("Maintenance completion request failed unexpectedly")
                return JSONResponse(status_code=500, content={"detail": "Internal server error"})

        async def safe_response(request: Request):
            try:
                settings = await run_in_threadpool(authentication.request_auth_settings, request)
                authentication.require_mutation_policy(request, settings)
                return await handler(request)
            except authentication.AuthenticationFailure as error:
                return JSONResponse(status_code=error.status_code, content={"detail": error.detail}, headers=error.headers)
            except authentication.RequestPolicyError:
                return JSONResponse(status_code=403, content={"detail": "Request not allowed."})
            except AuthConfigurationError:
                return JSONResponse(status_code=503, content={"detail": "Authentication unavailable. Please try again."})
            except RequestValidationError as error:
                return _validation_response(error.errors())
            except queries.CompletionNotFoundError:
                return JSONResponse(status_code=404, content={"detail": COMPLETION_TARGET_NOT_FOUND})
            except queries.DuplicateCompletionError:
                return JSONResponse(status_code=409, content={"detail": DUPLICATE_COMPLETION_DETAIL})
            except queries.CompletionUnavailableError:
                logger.warning("Maintenance completion request unavailable")
                return JSONResponse(status_code=503, content={"detail": "Maintenance completions unavailable. Please try again."})
            except HTTPException as error:
                if error.status_code == 400:
                    return _validation_response([{"type": "json_invalid", "loc": ("body",)}])
                raise

        return safe_handler


router = APIRouter(
    prefix="/vehicles/{vehicle_id}/maintenance-completions", tags=["maintenance completions"],
    route_class=MaintenanceCompletionRoute,
)


def _respond(query, settings, actor, vehicle_id, *, status_code=200, **values) -> Response:
    prepared = None

    def prepare(result):
        nonlocal prepared
        prepared = JSONResponse(status_code=status_code, content=result.model_dump(mode="json"))
        authentication.attach_session_deadline(prepared, actor)

    query(settings, actor=actor, vehicle_id=vehicle_id, prepare_response=prepare, **values)
    if prepared is None:
        raise RuntimeError("Maintenance completion response was not prepared")
    return prepared


@router.post("", status_code=201, response_model=MaintenanceCompletionResponse)
def complete_owned_schedules(
    vehicle_id: VehicleId, completion: MaintenanceCompletionCreate,
    actor: AuthenticatedSession = Depends(authentication.require_authenticated_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return _respond(
        queries.create_maintenance_completions, settings, actor, vehicle_id, status_code=201, request=completion,
    )


@router.delete("/{completion_id}", response_model=MaintenanceCompletionRemovalResponse)
def unlink_owned_completion(
    vehicle_id: VehicleId, completion_id: CompletionId, confirmation: ServiceRemovalRequest,
    actor: AuthenticatedSession = Depends(authentication.require_authenticated_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return _respond(
        queries.remove_maintenance_completion, settings, actor, vehicle_id,
        completion_id=completion_id, confirmation=confirmation,
    )
