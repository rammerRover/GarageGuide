from collections.abc import Callable

import psycopg

from app import database, service_queries
from app.config import Settings
from app.maintenance_completion_schemas import (
    COMPLETION_TARGET_NOT_FOUND, DUPLICATE_COMPLETION_DETAIL, MaintenanceCompletion,
    MaintenanceCompletionCreate, MaintenanceCompletionRemovalResponse, MaintenanceCompletionResponse,
)
from app.maintenance_schedule_queries import require_owned_vehicle
from app.service_schemas import REMOVAL_ERROR, ServiceRemovalRequest
from app.session_queries import AuthenticatedSession
from app.vehicle_queries import VehicleNotFoundError


_DATABASE_FAILURES = (psycopg.OperationalError, psycopg.InterfaceError, psycopg.errors.QueryCanceled)


class CompletionNotFoundError(RuntimeError):
    def __init__(self):
        super().__init__(COMPLETION_TARGET_NOT_FOUND)


class DuplicateCompletionError(RuntimeError):
    def __init__(self):
        super().__init__(DUPLICATE_COMPLETION_DETAIL)


class CompletionUnavailableError(RuntimeError):
    def __init__(self):
        super().__init__("Maintenance completions unavailable. Please try again.")


def _lock_selected_schedules(connection, vehicle_id: int, owner_id: int, schedule_ids: list[int]) -> None:
    rows = connection.execute(
        "SELECT m.id FROM public.maintenance_schedules AS m "
        "JOIN public.vehicles AS v ON v.id = m.vehicle_id "
        "WHERE m.vehicle_id = %s AND v.user_id = %s AND m.id = ANY(%s) "
        "ORDER BY m.id FOR KEY SHARE OF m",
        (vehicle_id, owner_id, schedule_ids),
    ).fetchall()
    if [row[0] for row in rows] != schedule_ids:
        raise CompletionNotFoundError()


def create_maintenance_completions(
    settings: Settings, *, actor: AuthenticatedSession, vehicle_id: int, request: MaintenanceCompletionCreate,
    prepare_response: Callable[[MaintenanceCompletionResponse], None] | None = None,
) -> MaintenanceCompletionResponse:
    owner_id = actor.user.id
    schedule_ids = sorted(request.schedule_ids)
    try:
        with database.connect_database(settings, read_only=False) as connection:
            require_owned_vehicle(connection, vehicle_id, owner_id, lock=True)
            if request.service_record_id is not None:
                service = service_queries.lock_owned_service(connection, actor, vehicle_id, request.service_record_id)
            _lock_selected_schedules(connection, vehicle_id, owner_id, schedule_ids)
            if request.service is not None:
                service = service_queries.insert_owned_service(connection, actor, vehicle_id, request.service)

            rows = connection.execute(
                "INSERT INTO public.maintenance_completions (vehicle_id, schedule_id, service_record_id) "
                "SELECT m.vehicle_id, m.id, s.id FROM public.maintenance_schedules AS m "
                "JOIN public.vehicles AS v ON v.id = m.vehicle_id "
                "JOIN public.service_records AS s ON s.vehicle_id = v.id "
                "WHERE v.id = %s AND v.user_id = %s AND s.id = %s AND m.id = ANY(%s) ORDER BY m.id "
                "ON CONFLICT (schedule_id, service_record_id) DO NOTHING "
                "RETURNING id, schedule_id, service_record_id",
                (vehicle_id, owner_id, service.id, schedule_ids),
            ).fetchall()
            if len(rows) != len(schedule_ids):
                # A duplicate can skip one pair after others have been inserted. Roll them all back.
                raise DuplicateCompletionError()
            completions = [
                MaintenanceCompletion(id=link_id, schedule_id=schedule_id, service_record_id=service_id)
                for link_id, schedule_id, service_id in sorted(rows, key=lambda row: row[1])
            ]
            result = MaintenanceCompletionResponse(service=service, completions=completions)
            result.model_dump(mode="json")
            if prepare_response is not None:
                prepare_response(result)
    except (VehicleNotFoundError, service_queries.ServiceNotFoundError):
        raise CompletionNotFoundError() from None
    except _DATABASE_FAILURES:
        # Commit/close failures can leave a committed write. Never retry.
        raise CompletionUnavailableError() from None
    return result


def remove_maintenance_completion(
    settings: Settings, *, actor: AuthenticatedSession, vehicle_id: int, completion_id: int,
    confirmation: ServiceRemovalRequest,
    prepare_response: Callable[[MaintenanceCompletionRemovalResponse], None] | None = None,
) -> MaintenanceCompletionRemovalResponse:
    if confirmation.confirm_removal is not True:
        raise ValueError(REMOVAL_ERROR)
    owner_id = actor.user.id
    try:
        with database.connect_database(settings, read_only=False) as connection:
            require_owned_vehicle(connection, vehicle_id, owner_id, lock=True)
            pair = connection.execute(
                "SELECT c.schedule_id, c.service_record_id FROM public.maintenance_completions AS c "
                "JOIN public.vehicles AS v ON v.id = c.vehicle_id "
                "WHERE c.id = %s AND c.vehicle_id = %s AND v.user_id = %s",
                (completion_id, vehicle_id, owner_id),
            ).fetchone()
            if pair is None:
                raise CompletionNotFoundError()
            schedule_id, service_id = pair
            service_queries.lock_owned_service(connection, actor, vehicle_id, service_id)
            removed = connection.execute(
                "DELETE FROM public.maintenance_completions AS c USING public.vehicles AS v "
                "WHERE c.id = %s AND c.vehicle_id = %s AND v.id = c.vehicle_id AND v.user_id = %s "
                "AND c.schedule_id = %s AND c.service_record_id = %s RETURNING c.id",
                (completion_id, vehicle_id, owner_id, schedule_id, service_id),
            ).fetchone()
            if removed is None:
                raise CompletionNotFoundError()
            result = MaintenanceCompletionRemovalResponse(id=removed[0])
            result.model_dump(mode="json")
            if prepare_response is not None:
                prepare_response(result)
    except (VehicleNotFoundError, service_queries.ServiceNotFoundError):
        raise CompletionNotFoundError() from None
    except _DATABASE_FAILURES:
        raise CompletionUnavailableError() from None
    return result
