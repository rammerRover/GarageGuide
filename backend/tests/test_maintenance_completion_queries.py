from decimal import Decimal

import psycopg
import pytest
from pydantic import ValidationError

from app import maintenance_completion_queries as queries
from app.maintenance_completion_schemas import MaintenanceCompletionCreate
from app.service_schemas import ServiceRemovalRequest
from test_service_queries import actor, row, service, settings, transaction


pytestmark = pytest.mark.usefixtures("forbid_database")


@pytest.mark.parametrize("payload", [
    {"schedule_ids": [], "service_record_id": 456},
    {"schedule_ids": [8, 8], "service_record_id": 456},
    {"schedule_ids": [True], "service_record_id": 456},
    {"schedule_ids": ["8"], "service_record_id": 456},
    {"schedule_ids": [2147483648], "service_record_id": 456},
    {"schedule_ids": [8], "service_record_id": False},
    {"schedule_ids": [8]},
    {"schedule_ids": [8], "service_record_id": None},
    {"schedule_ids": [8], "service_record_id": 456, "service": None},
    {"schedule_ids": [8], "service_record_id": 456, "owner_id": 7},
])
def test_completion_request_rejects_invalid_selections(payload):
    with pytest.raises(ValidationError):
        MaintenanceCompletionCreate(**payload)


@pytest.mark.parametrize("saved", [True, False])
def test_create_scopes_and_locks_the_whole_request_before_response_and_commit(
    settings, actor, service, row, transaction, saved,
):
    connection, events, _ = transaction
    connection.execute.return_value.fetchall.side_effect = [
        [(8,), (9,)], [(100, 9, 456), (101, 8, 456)],
    ]
    request = MaintenanceCompletionCreate(
        schedule_ids=[9, 8], **({"service_record_id": 456} if saved else {"service": service}),
    )
    result = queries.create_maintenance_completions(
        settings, actor=actor, vehicle_id=123, request=request,
        prepare_response=lambda value: events.append(("prepare", value.service.id)),
    )
    parent, first, second, insert = [call.args for call in connection.execute.call_args_list]
    assert parent == ("SELECT id FROM public.vehicles WHERE id = %s AND user_id = %s FOR UPDATE", (123, 7))
    schedule = second if saved else first
    service_sql, service_parameters = first if saved else second
    assert "ORDER BY m.id FOR KEY SHARE OF m" in schedule[0]
    assert schedule[1] == (123, 7, [8, 9])
    if saved:
        assert "WHERE s.id = %s AND s.vehicle_id = %s AND v.user_id = %s FOR UPDATE OF s" in service_sql
        assert service_parameters == (456, 123, 7)
    else:
        assert service_sql.startswith("INSERT INTO public.service_records ")
        assert service_parameters[-2:] == (123, 7)
        assert Decimal("0.00") in service_parameters
    assert "ON CONFLICT (schedule_id, service_record_id) DO NOTHING" in insert[0]
    assert insert[1] == (123, 7, 456, [8, 9])
    assert result.model_dump()["completions"] == [
        {"id": 101, "schedule_id": 8, "service_record_id": 456},
        {"id": 100, "schedule_id": 9, "service_record_id": 456},
    ]
    assert events == [("open", False), ("prepare", 456), "commit", "close"]


def test_invalid_schedule_aborts_before_inserting_a_new_service(settings, actor, service, transaction):
    connection, events, _ = transaction
    connection.execute.return_value.fetchall.return_value = [(8,)]
    with pytest.raises(queries.CompletionNotFoundError):
        queries.create_maintenance_completions(
            settings, actor=actor, vehicle_id=123,
            request=MaintenanceCompletionCreate(schedule_ids=[8, 9], service=service),
        )
    assert connection.execute.call_count == 2
    assert events[-2:] == ["rollback", "close"]


def test_a_conflict_after_partial_insert_rolls_back_every_link(settings, actor, transaction):
    connection, events, _ = transaction
    connection.execute.return_value.fetchall.side_effect = [[(8,), (9,)], [(101, 9, 456)]]
    with pytest.raises(queries.DuplicateCompletionError, match="already linked"):
        queries.create_maintenance_completions(
            settings, actor=actor, vehicle_id=123,
            request=MaintenanceCompletionCreate(schedule_ids=[8, 9], service_record_id=456),
            prepare_response=lambda _: pytest.fail("A partially inserted batch must not prepare a response"),
        )
    assert events == [("open", False), "rollback", "close"]


@pytest.mark.parametrize(("phase", "tail"), [("commit", ["commit", "rollback", "close"]), ("close", ["commit", "close"])])
def test_database_errors_are_translated_after_one_transaction_without_retry(
    settings, actor, transaction, phase, tail,
):
    connection, events, failures = transaction
    failures[phase] = psycopg.OperationalError("synthetic driver detail")
    connection.execute.return_value.fetchall.side_effect = [[(8,)], [(101, 8, 456)]]
    with pytest.raises(queries.CompletionUnavailableError, match=r"^Maintenance completions unavailable\. Please try again\.$"):
        queries.create_maintenance_completions(
            settings, actor=actor, vehicle_id=123,
            request=MaintenanceCompletionCreate(schedule_ids=[8], service_record_id=456),
        )
    assert events == [("open", False), *tail]


def test_unlink_checks_the_exact_pair_after_locking_the_service(settings, actor, row, transaction):
    connection, events, _ = transaction
    connection.execute.return_value.fetchone.side_effect = [(123,), (8, 456), row, (101,)]
    result = queries.remove_maintenance_completion(
        settings, actor=actor, vehicle_id=123, completion_id=101,
        confirmation=ServiceRemovalRequest(confirm_removal=True),
        prepare_response=lambda value: events.append(("prepare", value.id)),
    )
    parent, pair, service, delete = [call.args for call in connection.execute.call_args_list]
    assert parent[0].endswith("FOR UPDATE")
    assert pair[1] == (101, 123, 7)
    assert service[0].endswith("FOR UPDATE OF s") and service[1] == (456, 123, 7)
    assert delete[0].startswith("DELETE FROM public.maintenance_completions AS c")
    assert delete[1] == (101, 123, 7, 8, 456)
    assert result.model_dump() == {"id": 101, "deleted": True}
    assert events == [("open", False), ("prepare", 101), "commit", "close"]


def test_unlink_requires_explicit_confirmation_before_opening_a_connection(settings, actor, transaction):
    connection, events, _ = transaction
    with pytest.raises(ValueError, match="confirmation|Confirm"):
        queries.remove_maintenance_completion(
            settings, actor=actor, vehicle_id=123, completion_id=101,
            confirmation=ServiceRemovalRequest.model_construct(confirm_removal=False),
        )
    assert not events
    connection.execute.assert_not_called()
