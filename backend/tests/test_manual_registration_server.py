from unittest.mock import Mock

import pytest

from app import (
    database, maintenance_completion_queries, maintenance_schedule_queries, security,
    service_queries, session_queries, user_queries, vehicle_queries,
)
from app.config import AuthSettings, Settings, get_settings, TEST_DATABASE
from app.maintenance_completion_schemas import MaintenanceCompletionCreate
from app.maintenance_schedule_schemas import MaintenanceScheduleCreate, MaintenanceSchedulePatch
from app.schemas import LoginRequest
from app.service_schemas import ServiceCreate, ServicePatch, ServiceRemovalRequest
from app.vehicle_schemas import VehicleCreate, VehiclePatch
from database_support import TestDatabaseSafetyError
import manual_registration_server as manual


pytestmark = pytest.mark.usefixtures("forbid_database")


def test_manual_backend_requires_explicit_opt_in_before_settings(monkeypatch):
    monkeypatch.delenv("RUN_DB_TESTS", raising=False)
    settings = Mock()
    monkeypatch.setattr(manual, "load_settings", settings)
    with pytest.raises(TestDatabaseSafetyError):
        with manual.prepared_test_backend():
            pytest.fail("Unsafe manual backend was exposed")
    settings.assert_not_called()


@pytest.mark.parametrize("target", ["garageguide_app", "postgres", "another_database"])
def test_manual_backend_rejects_unsafe_settings_before_connect(monkeypatch, target):
    monkeypatch.setenv("RUN_DB_TESTS", "1")
    monkeypatch.setenv("PGDATABASE", target)
    with pytest.raises(ValueError, match=TEST_DATABASE):
        with manual.prepared_test_backend():
            pytest.fail("Unsafe manual backend was exposed")


@pytest.fixture
def guarded_setup(monkeypatch):
    monkeypatch.setenv("RUN_DB_TESTS", "1")
    settings = Settings("unused", 5432, TEST_DATABASE, "synthetic", "")
    monkeypatch.setattr(manual, "load_settings", lambda *, testing: settings)
    monkeypatch.setattr(manual, "load_auth_settings", lambda *, testing: AuthSettings(
        "testing", False, "http://127.0.0.1:8000"
    ))
    native = Mock()
    native.reserve_email.side_effect = [f"reserved-{n}@example.com" for n in range(3)]
    monkeypatch.setattr(manual, "NativeTestDatabase", Mock(return_value=native))
    original_connect = Mock()
    original_create = Mock(return_value="synthetic result")
    monkeypatch.setattr(database, "connect_database", original_connect)
    monkeypatch.setattr(user_queries, "create_user", original_create)
    return settings, native, original_connect, original_create


def test_manual_backend_limits_accounts_and_restores_after_failure(guarded_setup):
    settings, native, original_connect, original_create = guarded_setup
    with pytest.raises(RuntimeError, match="Synthetic stop"):
        with manual.prepared_test_backend() as (application, emails):
            assert database.connect_database is native.connect
            assert application.dependency_overrides[get_settings]() is settings
            user_queries.create_user(settings, email=emails[0], password_hash="synthetic hash")
            with pytest.raises(TestDatabaseSafetyError):
                user_queries.create_user(settings, email="unreserved@example.com", password_hash="synthetic hash")
            assert original_create.call_count == 1
            raise RuntimeError("Synthetic stop")
    native.check_schema.assert_called_once()
    native.cleanup.assert_called_once()
    assert database.connect_database is original_connect
    assert user_queries.create_user is original_create


def test_manual_schedule_creation_captures_exact_id_before_response_preparation(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    schedule = MaintenanceScheduleCreate(name="New task", interval_days=30, baseline_date="2020-01-01")
    native.reserve_maintenance_schedule.return_value = "synthetic-reservation"
    native.require_reserved_vehicle.return_value = True
    result = Mock(id=13)

    def create(settings, *, actor, vehicle_id, schedule, prepare_response):
        native.reserve_maintenance_schedule.assert_called_once_with(8, 7)
        prepare_response(result)

    def fail_after_capture(value):
        assert value is result
        native.remember_maintenance_schedule.assert_called_once_with(13, 8, 7, "synthetic-reservation")
        raise RuntimeError("Synthetic prepare failure")

    monkeypatch.setattr(maintenance_schedule_queries, "create_maintenance_schedule", create)
    with manual.prepared_test_backend():
        with pytest.raises(RuntimeError, match="Synthetic prepare failure"):
            maintenance_schedule_queries.create_maintenance_schedule(
                settings, actor=actor, vehicle_id=8, schedule=schedule, prepare_response=fail_after_capture,
            )
    native.cleanup.assert_called_once()


def test_manual_schedule_update_requires_exact_fixture_id_and_parent(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    update = Mock()
    monkeypatch.setattr(maintenance_schedule_queries, "update_maintenance_schedule", update)
    options = {"actor": actor, "vehicle_id": 8, "schedule_id": 13, "patch": MaintenanceSchedulePatch(source_notes="Edited")}
    with manual.prepared_test_backend():
        native.require_reserved_vehicle.return_value = False
        with pytest.raises(vehicle_queries.VehicleNotFoundError):
            maintenance_schedule_queries.update_maintenance_schedule(settings, **options)
        native.is_tracked_schedule.assert_not_called()
        native.require_reserved_vehicle.return_value = True
        native.is_tracked_schedule.return_value = False
        with pytest.raises(maintenance_schedule_queries.MaintenanceScheduleNotFoundError):
            maintenance_schedule_queries.update_maintenance_schedule(settings, **options)
        update.assert_not_called()
        native.is_tracked_schedule.assert_called_once_with(13, 8, 7)
        native.is_tracked_schedule.return_value = True
        maintenance_schedule_queries.update_maintenance_schedule(settings, **options)
        update.assert_called_once_with(settings, **options, prepare_response=None)
    native.cleanup.assert_called_once()


def test_manual_completion_captures_exact_links_before_preparation(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    service = ServiceCreate(service_date="2020-01-01", service_type="maintenance", description="Guarded synthetic service")
    request = MaintenanceCompletionCreate(schedule_ids=[13, 14], service=service)
    result = Mock()

    def create(settings, *, actor, vehicle_id, request, prepare_response):
        native.reserve_service.assert_called_once_with(8, 7, service)
        prepare_response(result)

    def fail_after_capture(value):
        assert value is result
        native.remember_completion_batch.assert_called_once_with(result, request, 8, 7)
        raise RuntimeError("Synthetic completion preparation failure")

    monkeypatch.setattr(maintenance_completion_queries, "create_maintenance_completions", create)
    options = {"actor": actor, "vehicle_id": 8, "request": request, "prepare_response": fail_after_capture}
    with manual.prepared_test_backend():
        native.require_reserved_vehicle.return_value = True
        native.is_tracked_schedule.side_effect = [True, False]
        with pytest.raises(maintenance_completion_queries.CompletionNotFoundError):
            maintenance_completion_queries.create_maintenance_completions(settings, **options)
        native.reserve_service.assert_not_called()
        native.is_tracked_schedule.side_effect = [True, True]
        with pytest.raises(RuntimeError, match="Synthetic completion preparation failure"):
            maintenance_completion_queries.create_maintenance_completions(settings, **options)
    native.cleanup.assert_called_once()


def test_manual_unlink_requires_exact_tracked_link_vehicle_and_owner(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    unlink = Mock()
    monkeypatch.setattr(maintenance_completion_queries, "remove_maintenance_completion", unlink)
    options = {"actor": actor, "vehicle_id": 8, "completion_id": 101, "confirmation": ServiceRemovalRequest(confirm_removal=True)}
    with manual.prepared_test_backend():
        native.require_reserved_vehicle.return_value = True
        native.is_tracked_completion.return_value = False
        with pytest.raises(maintenance_completion_queries.CompletionNotFoundError):
            maintenance_completion_queries.remove_maintenance_completion(settings, **options)
        unlink.assert_not_called()
        native.is_tracked_completion.assert_called_once_with(101, 8, 7)
        native.is_tracked_completion.return_value = True
        maintenance_completion_queries.remove_maintenance_completion(settings, **options)
        unlink.assert_called_once_with(settings, **options, prepare_response=None)


def test_manual_backend_cleanup_runs_when_setup_fails(guarded_setup):
    _, native, original_connect, original_create = guarded_setup
    native.reserve_email.side_effect = RuntimeError("Synthetic setup failure")
    with pytest.raises(RuntimeError, match="setup failure"):
        with manual.prepared_test_backend():
            pytest.fail("Incomplete setup was exposed")
    native.cleanup.assert_called_once()
    assert database.connect_database is original_connect
    assert user_queries.create_user is original_create


def test_manual_launcher_reports_verified_cleanup_without_starting_server(guarded_setup, monkeypatch, capsys):
    _, native, _, _ = guarded_setup
    run = Mock()
    monkeypatch.setattr(manual.uvicorn, "run", run)
    assert manual.main([]) == 0
    native.cleanup.assert_called_once()
    assert run.call_args.kwargs == {"host": "127.0.0.1", "port": 8000, "access_log": False}
    assert "Verified cleanup:" in capsys.readouterr().out


def test_manual_launcher_never_reports_success_when_cleanup_fails(guarded_setup, monkeypatch, capsys):
    _, native, _, _ = guarded_setup
    native.cleanup.side_effect = RuntimeError("Synthetic cleanup failure")
    monkeypatch.setattr(manual.uvicorn, "run", Mock())
    assert manual.main([]) == 1
    captured = capsys.readouterr()
    assert "Verified cleanup:" not in captured.out
    assert "without confirmed cleanup" in captured.err


def test_manual_login_rejects_unreserved_credentials(guarded_setup, monkeypatch):
    verify = Mock()
    monkeypatch.setattr(user_queries, "verify_user_credentials", verify)
    with manual.prepared_test_backend() as (_, emails):
        credentials = LoginRequest(email="unreserved@example.com", password=chr(0x61) * 15)
        with pytest.raises(TestDatabaseSafetyError):
            user_queries.verify_user_credentials(guarded_setup[0], credentials)
        verify.assert_not_called()
    assert user_queries.verify_user_credentials is verify


@pytest.mark.parametrize("operation", ["create_session", "validate_and_extend_session", "revoke_session"])
def test_manual_session_writes_require_owned_cookie_and_restore_functions(
    guarded_setup, monkeypatch, operation
):
    settings, native, _, _ = guarded_setup
    original = Mock()
    monkeypatch.setattr(session_queries, operation, original)
    native.require_reserved_session.side_effect = TestDatabaseSafetyError("Unreserved session")
    token = security.generate_session_token()
    with manual.prepared_test_backend():
        with pytest.raises(TestDatabaseSafetyError):
            if operation == "create_session":
                user = Mock(id=7, email="reserved-0@example.com")
                session_queries.create_session(settings, user=user, presented_token=token)
            else:
                getattr(session_queries, operation)(settings, token)
        original.assert_not_called()
    assert getattr(session_queries, operation) is original


@pytest.mark.parametrize("operation", ["list_vehicles", "create_vehicle"])
def test_manual_vehicle_work_rejects_unreserved_owner_before_query(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    original = Mock()
    monkeypatch.setattr(vehicle_queries, operation, original)
    native.track_user.side_effect = TestDatabaseSafetyError("Unreserved owner")
    actor = Mock(user=Mock(id=7, email="unreserved@example.com"))
    with manual.prepared_test_backend():
        with pytest.raises(TestDatabaseSafetyError):
            if operation == "create_vehicle":
                request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
                vehicle_queries.create_vehicle(settings, actor=actor, vehicle=request)
            else:
                vehicle_queries.list_vehicles(settings, actor=actor)
        original.assert_not_called()
        native.reserve_vehicle.assert_not_called()
    assert getattr(vehicle_queries, operation) is original


def test_manual_vehicle_reservation_precedes_write_and_tracking(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    events = []
    native.track_user.side_effect = lambda *args: events.append("verify-owner")
    native.reserve_vehicle.side_effect = lambda *args: events.append("reserve-before-write")
    native.track_vehicle.side_effect = lambda *args: events.append("track-exact-result")
    original = Mock(side_effect=lambda *args, **kwargs: (events.append("insert"), Mock(id=8))[1])
    monkeypatch.setattr(vehicle_queries, "create_vehicle", original)
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
    with manual.prepared_test_backend():
        result = vehicle_queries.create_vehicle(settings, actor=actor, vehicle=request)
        assert result.id == 8
    assert events == ["verify-owner", "reserve-before-write", "insert", "track-exact-result"]
    native.track_vehicle.assert_called_once_with(8, 7, request)
    native.cleanup.assert_called_once()
    assert vehicle_queries.create_vehicle is original


def test_manual_lost_vehicle_result_still_runs_reserved_cleanup(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    original = Mock(side_effect=vehicle_queries.VehicleUnavailableError())
    monkeypatch.setattr(vehicle_queries, "create_vehicle", original)
    request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    with pytest.raises(vehicle_queries.VehicleUnavailableError):
        with manual.prepared_test_backend():
            vehicle_queries.create_vehicle(settings, actor=actor, vehicle=request)
    native.reserve_vehicle.assert_called_once_with(7, request)
    native.track_vehicle.assert_not_called()
    native.cleanup.assert_called_once()


@pytest.mark.parametrize("operation", ["list_vehicles", "create_vehicle"])
def test_manual_vehicle_wrappers_forward_transaction_preparation(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    callback = Mock()
    created = Mock(id=8)

    def query(*args, prepare_response, **kwargs):
        prepare_response(created)
        return created

    original = Mock(side_effect=query)
    monkeypatch.setattr(vehicle_queries, operation, original)
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
    with manual.prepared_test_backend():
        options = {"vehicle": request} if operation == "create_vehicle" else {}
        result = getattr(vehicle_queries, operation)(settings, actor=actor, prepare_response=callback, **options)
        assert result is created
    callback.assert_called_once_with(created)
    assert original.call_args.kwargs["prepare_response"] is callback
    native.cleanup.assert_called_once()


@pytest.mark.parametrize("operation", ["get_vehicle", "update_vehicle"])
def test_manual_profile_wrappers_guard_exact_identity_before_work_and_forward_callback(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    events = []
    native.track_user.side_effect = lambda *args: events.append("owner")
    native.require_reserved_vehicle.side_effect = lambda *args: events.append("exact-vehicle")
    callback = Mock()
    returned = Mock()
    original = Mock(side_effect=lambda *args, **kwargs: (events.append("query"), returned)[1])
    monkeypatch.setattr(vehicle_queries, operation, original)
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    options = {"patch": VehiclePatch(model="Updated")} if operation == "update_vehicle" else {}
    with manual.prepared_test_backend():
        assert getattr(vehicle_queries, operation)(settings, actor=actor, vehicle_id=8, prepare_response=callback, **options) is returned
    assert events == ["owner", "exact-vehicle", "query"]
    native.require_reserved_vehicle.assert_called_once_with(8, 7)
    assert original.call_args.kwargs == {"actor": actor, "vehicle_id": 8, "prepare_response": callback, **options}
    native.cleanup.assert_called_once()
    assert getattr(vehicle_queries, operation) is original


@pytest.mark.parametrize("operation", ["get_vehicle", "update_vehicle"])
def test_manual_profile_guard_rejects_untracked_vehicle_before_query_and_still_cleans(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    native.require_reserved_vehicle.side_effect = TestDatabaseSafetyError("Only tracked synthetic vehicles")
    original = Mock()
    monkeypatch.setattr(vehicle_queries, operation, original)
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    options = {"patch": VehiclePatch(model="Updated")} if operation == "update_vehicle" else {}
    with pytest.raises(TestDatabaseSafetyError):
        with manual.prepared_test_backend():
            getattr(vehicle_queries, operation)(settings, actor=actor, vehicle_id=8, **options)
    original.assert_not_called()
    native.cleanup.assert_called_once()


@pytest.mark.parametrize("operation", ["list_services", "create_service", "get_service", "update_service", "remove_service"])
def test_manual_service_wrappers_reject_unreserved_owners_before_queries(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    original = Mock()
    monkeypatch.setattr(service_queries, operation, original)
    native.track_user.side_effect = TestDatabaseSafetyError("Unreserved owner")
    actor = Mock(user=Mock(id=7, email="unreserved@example.com"))
    options = service_options(operation)
    with manual.prepared_test_backend():
        with pytest.raises(TestDatabaseSafetyError):
            getattr(service_queries, operation)(settings, actor=actor, vehicle_id=8, **options)
    original.assert_not_called()
    native.cleanup.assert_called_once()
    assert getattr(service_queries, operation) is original


def service_options(operation):
    if operation == "create_service":
        return {"service": ServiceCreate(service_date="2020-01-01", service_type="repair", description="Synthetic service")}
    if operation == "list_services":
        return {}
    return {"service_id": 9, **({"patch": ServicePatch(notes="Edited")} if operation == "update_service" else
        {"confirmation": ServiceRemovalRequest(confirm_removal=True)} if operation == "remove_service" else {})}


@pytest.mark.parametrize("operation", ["list_services", "create_service", "get_service", "update_service", "remove_service"])
def test_manual_services_guard_reserve_before_write_and_forward_preparation(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    events = []
    native.track_user.side_effect = lambda *args: events.append("owner")
    native.require_reserved_vehicle.side_effect = lambda *args: (events.append("parent"), True)[1]
    native.require_reserved_service.side_effect = lambda *args: events.append("service")
    native.reserve_service.side_effect = lambda *args: events.append("reserve")
    native.track_service.side_effect = lambda *args: events.append("track")
    callback = Mock()
    returned = Mock(id=9)
    original = Mock(side_effect=lambda *args, **kwargs: (events.append("query"), returned)[1])
    monkeypatch.setattr(service_queries, operation, original)
    options = service_options(operation)
    with manual.prepared_test_backend():
        assert getattr(service_queries, operation)(settings, actor=actor, vehicle_id=8, prepare_response=callback, **options) is returned
    assert events == (["owner", "parent", "reserve", "query", "track"] if operation == "create_service" else
        ["owner", "parent", "query"] if operation == "list_services" else ["owner", "service", "query"])
    assert original.call_args.kwargs == {"actor": actor, "vehicle_id": 8, "prepare_response": callback, **options}
    if operation == "create_service":
        native.track_service.assert_called_once_with(9, 8, 7, options["service"])
    else:
        native.reserve_service.assert_not_called()
    native.cleanup.assert_called_once()


@pytest.mark.parametrize("operation", ["list_services", "create_service"])
def test_manual_service_missing_or_foreign_parent_remains_safe_not_found(guarded_setup, monkeypatch, operation):
    settings, native, _, _ = guarded_setup
    native.require_reserved_vehicle.return_value = False
    original = Mock()
    monkeypatch.setattr(service_queries, operation, original)
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    with manual.prepared_test_backend():
        with pytest.raises(vehicle_queries.VehicleNotFoundError):
            getattr(service_queries, operation)(settings, actor=actor, vehicle_id=8, **service_options(operation))
    original.assert_not_called()
    native.reserve_service.assert_not_called()
    native.cleanup.assert_called_once()


def test_manual_lost_service_ack_keeps_reservation_and_cleans(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    monkeypatch.setattr(service_queries, "create_service", Mock(side_effect=service_queries.ServiceUnavailableError()))
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    with pytest.raises(service_queries.ServiceUnavailableError):
        with manual.prepared_test_backend():
            service_queries.create_service(settings, actor=actor, vehicle_id=8, **service_options("create_service"))
    native.reserve_service.assert_called_once()
    native.track_service.assert_not_called()
    native.cleanup.assert_called_once()


def test_manual_link_setup_is_opt_in_and_cleans_if_setup_fails(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-2@example.com"))
    request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
    original = Mock(return_value=Mock(id=8))
    monkeypatch.setattr(vehicle_queries, "create_vehicle", original)
    seed = Mock(side_effect=RuntimeError("Synthetic setup failure"))
    monkeypatch.setattr(manual, "prepare_browser_service_links", seed)
    with pytest.raises(RuntimeError):
        with manual.prepared_test_backend(service_links=True):
            vehicle_queries.create_vehicle(settings, actor=actor, vehicle=request)
    seed.assert_called_once_with(native, settings, actor, 8)
    native.track_vehicle.assert_called_once()
    native.cleanup.assert_called_once()


def test_manual_link_fixture_setup_reserves_before_exact_owner_scoped_inserts(guarded_setup, monkeypatch):
    settings, native, _, _ = guarded_setup
    actor = Mock(user=Mock(id=7, email="reserved-0@example.com"))
    events = []
    native.reserve_part_snapshot.side_effect = lambda *args: (events.append("reserve-part"), "synthetic-part")[1]
    native.reserve_maintenance_schedule.side_effect = lambda *args: (events.append("reserve-schedule"), "synthetic-schedule")[1]
    native.remember_maintenance_schedule.side_effect = lambda *args: events.append("remember-schedule")
    native.reserve_maintenance_completion.side_effect = lambda *args: events.append("reserve-completion")
    connection = Mock()
    connection.execute.side_effect = lambda sql, params: (events.append("insert"), Mock(fetchone=Mock(return_value=(11,))))[1]
    from unittest.mock import MagicMock
    context = MagicMock()
    context.__enter__.return_value = connection
    native.connect.return_value = context
    monkeypatch.setattr(service_queries, "create_service", Mock(side_effect=[Mock(id=9), Mock(id=10)]))
    manual.prepare_browser_service_links(native, settings, actor, 8)
    assert events == [
        "reserve-part", "insert", "reserve-schedule", "insert", "remember-schedule", "reserve-completion", "insert",
    ]
    for call in connection.execute.call_args_list:
        sql, params = call.args
        assert "user_id = %s" in sql and params[-2:] == (8, 7)
    native.reserve_part_snapshot.assert_called_once_with(9, 8, 7)
    native.remember_part_snapshot.assert_called_once_with(11, 9, 8, 7, "synthetic-part")
    native.remember_maintenance_schedule.assert_called_once_with(11, 8, 7, "synthetic-schedule")
    native.reserve_maintenance_completion.assert_called_once_with(11, 10, 8, 7)


@pytest.mark.parametrize("enabled,email,expected", [(False, "reserved-2@example.com", False), (True, "reserved-0@example.com", False), (True, "reserved-1@example.com", False), (True, "reserved-2@example.com", True)])
def test_manual_links_only_seed_for_explicit_third_account(guarded_setup, monkeypatch, enabled, email, expected):
    settings, native, _, _ = guarded_setup
    seed = Mock()
    monkeypatch.setattr(manual, "prepare_browser_service_links", seed)
    monkeypatch.setattr(vehicle_queries, "create_vehicle", Mock(return_value=Mock(id=8)))
    actor = Mock(user=Mock(id=7, email=email))
    request = VehicleCreate(year=2020, make="Synthetic", model="Test", vehicle_type="Test")
    with manual.prepared_test_backend(service_links=enabled):
        vehicle_queries.create_vehicle(settings, actor=actor, vehicle=request)
    assert seed.call_count == int(expected)
    native.cleanup.assert_called_once()
