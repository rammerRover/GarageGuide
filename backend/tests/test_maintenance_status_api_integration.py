from datetime import date

import pytest

from app import database, maintenance_completion_queries as completions, maintenance_schedule_queries as queries, vehicle_queries
from authentication_support import AUTH_HEADERS
from test_maintenance_schedule_queries_integration import create, list_schedules
from test_service_api_integration import assert_headers
from test_service_queries_integration import reserved_service
from test_vehicle_queries_integration import create_owned, reserved_vehicle
from test_vehicles_integration import accounts, install


pytestmark = pytest.mark.integration
TODAY = date(2026, 11, 24)


def status_path(vehicle_id):
    return f"/api/vehicles/{vehicle_id}/maintenance-schedules/status"


def test_native_empty_owned_snapshot_and_indistinguishable_denials(client, native_database, accounts, monkeypatch):
    owner, other = accounts
    actor = owner.session
    vehicle = create_owned(native_database, actor, reserved_vehicle(native_database, actor))
    monkeypatch.setattr(queries, "get_current_date", lambda: TODAY)
    install(client, owner)

    empty = client.get(status_path(vehicle.id))
    assert_headers(empty, 200, native_database, owner)
    assert empty.json() == {
        "vehicle": vehicle.model_dump(mode="json"), "as_of_date": TODAY.isoformat(),
        "readings_timestamp_warning": "missing", "schedules": [],
    }

    install(client, other)
    foreign = client.get(status_path(vehicle.id) + f"?user_id={actor.user.id}")
    missing = client.get(status_path(2147483647))
    for response in (foreign, missing):
        assert_headers(response, 404)
        assert response.json() == {"detail": "Vehicle not found."}
    assert list_schedules(native_database, actor, vehicle) == []
    assert vehicle_queries.get_vehicle(native_database.settings, actor=actor, vehicle_id=vehicle.id) == vehicle


def test_native_saved_limits_use_one_read_only_snapshot_and_leave_exact_rows_untouched(
    client, native_database, accounts, monkeypatch,
):
    owner = accounts[0]
    actor = owner.session
    vehicle = create_owned(native_database, actor, reserved_vehicle(
        native_database, actor, mileage="99999999999.9", operating_hours="2.1",
    ))
    baseline = date(2020, 1, 1)
    first = create(
        native_database, actor, vehicle, native_database.reserve_maintenance_schedule(vehicle.id, actor.user.id),
        interval_days=2147483647, baseline_date=baseline.isoformat(),
        interval_miles="99999999999.9", baseline_mileage="99999999999.9",
        interval_hours="0.2", baseline_hours="1.8",
    )
    second = create(
        native_database, actor, vehicle, native_database.reserve_maintenance_schedule(vehicle.id, actor.user.id),
        interval_days=(TODAY - baseline).days, baseline_date=baseline.isoformat(),
    )
    monkeypatch.setattr(queries, "get_current_date", lambda: TODAY)
    monkeypatch.setattr(queries, "_current_instant", lambda: vehicle.readings_updated_at)
    install(client, owner)

    guarded_connect = database.connect_database
    read_modes = []

    def observe_connection(settings, *, read_only):
        connection = guarded_connect(settings, read_only=read_only)
        if read_only:
            read_modes.append(connection.execute("SHOW transaction_read_only").fetchone())
        return connection

    with monkeypatch.context() as patches:
        patches.setattr(database, "connect_database", observe_connection)
        response = client.get(status_path(vehicle.id))

    assert_headers(response, 200, native_database, owner)
    assert read_modes == [("on",)]
    assert response.json() == {
        "vehicle": vehicle.model_dump(mode="json"), "as_of_date": TODAY.isoformat(),
        "readings_timestamp_warning": None, "schedules": [
            {"schedule": first.model_dump(mode="json"), "status": "overdue", "limits": [
                {"kind": "days", "status": "upcoming", "due_value": None,
                 "remaining": 2147483647 - (TODAY - baseline).days, "issue": None},
                {"kind": "mileage", "status": "upcoming", "due_value": "199999999999.8",
                 "remaining": "99999999999.9", "issue": None},
                {"kind": "hours", "status": "overdue", "due_value": "2.0", "remaining": "-0.1", "issue": None},
            ], "effective_baselines": {
                "days": {"value": baseline.isoformat(), "service_record_id": None, "service_date": None},
                "mileage": {"value": "99999999999.9", "service_record_id": None, "service_date": None},
                "hours": {"value": "1.8", "service_record_id": None, "service_date": None},
            }, "linked_services": []},
            {"schedule": second.model_dump(mode="json"), "status": "due", "limits": [
                {"kind": "days", "status": "due", "due_value": TODAY.isoformat(), "remaining": 0, "issue": None},
            ], "effective_baselines": {
                "days": {"value": baseline.isoformat(), "service_record_id": None, "service_date": None},
            }, "linked_services": []},
        ],
    }
    assert list_schedules(native_database, actor, vehicle) == [first, second]
    assert vehicle_queries.get_vehicle(native_database.settings, actor=actor, vehicle_id=vehicle.id) == vehicle


def test_native_completion_writes_update_status_and_unlink_only_the_chosen_pair(
    client, native_database, accounts, monkeypatch,
):
    owner, foreign = accounts
    actor = owner.session
    native = native_database
    vehicle = create_owned(native, actor, reserved_vehicle(native, actor, mileage="150.0"))
    schedule_values = {"interval_days": 5, "baseline_date": "2026-11-19",
                       "interval_miles": "30.0", "baseline_mileage": "100.0"}
    first, second = [
        create(native, actor, vehicle, native.reserve_maintenance_schedule(vehicle.id, actor.user.id), **schedule_values)
        for _ in range(2)
    ]
    service = reserved_service(native, actor, vehicle, service_date="2026-11-22", mileage="120.0", cost="15.50")
    original_create = completions.create_maintenance_completions

    def capture(settings, *, actor, vehicle_id, request, prepare_response):
        def prepare(result):
            native.remember_completion_batch(result, request, vehicle_id, actor.user.id)
            prepare_response(result)
        return original_create(settings, actor=actor, vehicle_id=vehicle_id, request=request, prepare_response=prepare)

    monkeypatch.setattr(completions, "create_maintenance_completions", capture)
    monkeypatch.setattr(queries, "get_current_date", lambda: TODAY)
    link_path = f"/api/vehicles/{vehicle.id}/maintenance-completions"
    install(client, owner)
    before = client.get(status_path(vehicle.id))
    assert_headers(before, 200, native, owner)
    original_entries = before.json()["schedules"]
    assert [entry["status"] for entry in original_entries] == ["overdue", "overdue"]

    payload = {"schedule_ids": [second.id, first.id], "service": service.model_dump(mode="json")}
    added = client.post(link_path, headers=AUTH_HEADERS, json=payload)
    assert_headers(added, 201, native, owner)
    service_id = added.json()["service"]["id"]
    first_link, second_link = added.json()["completions"]
    linked = client.get(status_path(vehicle.id))
    assert_headers(linked, 200, native, owner)
    assert linked.json()["vehicle"] == before.json()["vehicle"]

    for entry, original, link in zip(linked.json()["schedules"], original_entries, (first_link, second_link), strict=True):
        assert entry["schedule"] == original["schedule"]
        assert entry["status"] == "due"
        assert [limit["due_value"] for limit in entry["limits"]] == ["2026-11-27", "150.0"]
        assert entry["effective_baselines"] == {
            "days": {"value": "2026-11-22", "service_record_id": service_id, "service_date": "2026-11-22"},
            "mileage": {"value": "120.0", "service_record_id": service_id, "service_date": "2026-11-22"},
        }
        assert entry["linked_services"] == [{"id": link["id"], "service_record_id": service_id, "service_date": "2026-11-22"}]

    duplicate_payload = {"schedule_ids": [first.id], "service_record_id": service_id}
    duplicate = client.post(link_path, headers=AUTH_HEADERS, json=duplicate_payload)
    assert_headers(duplicate, 409)
    assert duplicate.json() == {"detail": "A selected schedule is already linked to this service."}
    target = f"{link_path}/{first_link['id']}"
    install(client, foreign)
    for denied in (
        client.post(link_path, headers=AUTH_HEADERS, json=duplicate_payload),
        client.request("DELETE", target, headers=AUTH_HEADERS, json={"confirm_removal": True}),
    ):
        assert_headers(denied, 404)
        assert denied.json() == {"detail": "Maintenance completion target not found."}

    install(client, owner)
    removed = client.request("DELETE", target, headers=AUTH_HEADERS, json={"confirm_removal": True})
    assert_headers(removed, 200, native, owner)
    assert removed.json() == {"id": first_link["id"], "deleted": True}
    after = client.get(status_path(vehicle.id))
    assert_headers(after, 200, native, owner)
    assert after.json()["schedules"] == [original_entries[0], linked.json()["schedules"][1]]
    assert after.json()["vehicle"] == before.json()["vehicle"]
