import psycopg
import pytest

from app import session_queries
from app.maintenance_completion_schemas import COMPLETION_ID_ERROR
from authentication_support import AUTH_HEADERS, CSRF_CASES, csrf_headers
from test_maintenance_schedule_api import assert_success, session
from test_service_api import PRIVATE, assert_safe
from test_service_queries import row, service, transaction


pytestmark = pytest.mark.usefixtures("forbid_database")
PATH = "/api/vehicles/123/maintenance-completions"
POST = {"schedule_ids": [8], "service_record_id": 456}
DELETE = {"confirm_removal": True}


def mutate(client, method, path=None, **options):
    options.setdefault("headers", AUTH_HEADERS)
    if "json" not in options and "content" not in options:
        options["json"] = POST if method == "POST" else DELETE
    return client.request(method, path or (PATH if method == "POST" else f"{PATH}/101"), **options)


def arrange_write(method, connection, row):
    if method == "POST":
        connection.execute.return_value.fetchall.side_effect = [[(8,)], [(101, 8, 456)]]
    else:
        connection.execute.return_value.fetchone.side_effect = [(123,), (8, 456), row, (101,)]


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_success_uses_session_owner_and_returns_the_committed_public_shape(client, session, transaction, row, method):
    connection, events, _ = transaction
    arrange_write(method, connection, row)
    path = PATH if method == "POST" else f"{PATH}/101"
    response = mutate(client, method, path + "?user_id=999", headers={
        **AUTH_HEADERS, "Content-Type": "application/json; charset=utf-8",
    })
    if method == "POST":
        expected = {"service": {
            "id": 456, "vehicle_id": 123, "service_date": "2020-01-01", "service_type": "repair",
            "description": row[4], "mileage": None, "operating_hours": None, "cost": "0.00", "notes": None,
            "created_at": "2026-11-18T00:00:00Z",
        }, "completions": [{"id": 101, "schedule_id": 8, "service_record_id": 456}]}
    else:
        expected = {"id": 101, "deleted": True}
    assert_success(response, 201 if method == "POST" else 200, expected, session)
    assert connection.execute.call_args_list[0].args[1] == (123, session[0].user.id)
    assert events == [("open", False), "commit", "close"]


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_commit_failure_cannot_publish_a_prepared_success(client, session, transaction, row, method, caplog):
    connection, events, failures = transaction
    arrange_write(method, connection, row)
    failures["commit"] = psycopg.OperationalError(PRIVATE)
    response = mutate(client, method)
    assert_safe(response, 503, caplog)
    assert response.json() == {"detail": "Maintenance completions unavailable. Please try again."}
    assert events == [("open", False), "commit", "rollback", "close"]


def test_duplicate_pair_discards_the_batch_without_returning_a_deadline(client, session, transaction, caplog):
    connection, events, _ = transaction
    connection.execute.return_value.fetchall.side_effect = [[(8,), (9,)], [(101, 8, 456)]]
    response = mutate(client, "POST", json={**POST, "schedule_ids": [8, 9]})
    assert_safe(response, 409, caplog)
    assert response.json() == {"detail": "A selected schedule is already linked to this service."}
    assert events == [("open", False), "rollback", "close"]


@pytest.mark.parametrize(("method", "initial_rows"), [
    ("POST", [None]), ("POST", [(123,), None]), ("DELETE", [None]), ("DELETE", [(123,), None]),
])
def test_missing_or_foreign_scope_uses_the_same_404(client, session, transaction, method, initial_rows, caplog):
    connection, events, _ = transaction
    connection.execute.return_value.fetchone.side_effect = initial_rows
    response = mutate(client, method)
    assert_safe(response, 404, caplog)
    assert response.json() == {"detail": "Maintenance completion target not found."}
    assert len(connection.execute.call_args_list) == len(initial_rows)
    assert events[-2:] == ["rollback", "close"]


@pytest.mark.parametrize(("method", "path", "payload", "field"), [
    ("POST", PATH.replace("/123/", "/0123/"), POST, ["path", "vehicle_id"]),
    ("DELETE", f"{PATH}/2147483648", DELETE, ["path", "completion_id"]),
    ("DELETE", f"{PATH}/%EF%BC%91", DELETE, ["path", "completion_id"]),
    ("POST", PATH, {**POST, "schedule_ids": [8, 8]}, ["body", "schedule_ids"]),
    ("POST", PATH, {**POST, "schedule_ids": [PRIVATE]}, ["body", "schedule_ids"]),
    ("POST", PATH, {**POST, "service": None}, ["body"]),
    ("POST", PATH, {"schedule_ids": [8], "service": {"service_date": PRIVATE}}, ["body", "service", "service_date"]),
    ("POST", PATH, {**POST, PRIVATE: PRIVATE}, ["body"]),
    ("DELETE", f"{PATH}/101", {"confirm_removal": False}, ["body", "confirm_removal"]),
    ("DELETE", f"{PATH}/101", {**DELETE, PRIVATE: PRIVATE}, ["body"]),
])
def test_invalid_input_is_redacted_before_any_write(client, session, transaction, method, path, payload, field, caplog):
    connection, _, _ = transaction
    response = mutate(client, method, path, json=payload)
    assert_safe(response, 422, caplog)
    details = response.json()["detail"]
    assert field in [item["loc"] for item in details]
    assert all(set(item) == {"loc", "msg", "type"} for item in details)
    if field == ["path", "completion_id"]:
        assert details[0]["msg"] == COMPLETION_ID_ERROR
    connection.execute.assert_not_called()


@pytest.mark.parametrize("method", ["POST", "DELETE"])
@pytest.mark.parametrize("policy", CSRF_CASES)
def test_mutation_policy_rejects_before_body_and_session_processing(client, session, transaction, method, policy, caplog):
    connection, _, _ = transaction
    response = mutate(client, method, headers=csrf_headers(policy), content="{")
    assert_safe(response, 403, caplog)
    assert response.json() == {"detail": "Request not allowed."}
    session[1].assert_not_called()
    connection.execute.assert_not_called()


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_allowed_requests_reject_invalid_json_before_writing(client, session, transaction, method, caplog):
    connection, _, _ = transaction
    response = mutate(client, method, content="{")
    assert_safe(response, 422, caplog)
    assert response.json() == {"detail": [{"loc": ["body"], "msg": "Provide valid JSON.", "type": "json_invalid"}]}
    connection.execute.assert_not_called()


@pytest.mark.parametrize(("error", "status"), [
    (session_queries.InvalidSessionError(), 401),
    (psycopg.OperationalError(PRIVATE), 503),
])
def test_session_failures_do_not_open_a_completion_transaction(client, session, transaction, error, status, caplog):
    _, events, _ = transaction
    session[1].side_effect = error
    response = mutate(client, "POST")
    assert_safe(response, status, caplog)
    assert not events
    if status == 401:
        assert "Max-Age=0" in response.headers["set-cookie"]
    else:
        assert response.json() == {"detail": "Authentication unavailable. Please try again."}


def test_unexpected_failure_is_generic_and_logged_without_values(client, session, transaction, caplog):
    connection, events, _ = transaction
    connection.execute.side_effect = RuntimeError(PRIVATE)
    response = mutate(client, "POST")
    assert_safe(response, 500, caplog)
    assert response.json() == {"detail": "Internal server error"}
    assert events[-2:] == ["rollback", "close"]
