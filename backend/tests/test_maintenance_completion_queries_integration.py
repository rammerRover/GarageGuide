from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event

import pytest

from app import database, maintenance_completion_queries as queries, service_queries, vehicle_queries
from app.maintenance_completion_schemas import MaintenanceCompletionCreate
from app.service_schemas import ServicePatch, ServiceRemovalRequest
from test_maintenance_schedule_queries_integration import create as create_schedule, list_schedules
from test_service_queries_integration import owned_vehicle, reserved_service
from test_service_record_queries_integration import owned, read, remove, update, wait_for_blocker
from test_vehicle_queries_integration import actors


pytestmark = pytest.mark.integration
CONFIRM = ServiceRemovalRequest(confirm_removal=True)


def schedule(native, actor, vehicle):
    name = native.reserve_maintenance_schedule(vehicle.id, actor.user.id)
    return create_schedule(native, actor, vehicle, name, interval_miles="1000.0", baseline_mileage="0.0")


def create(native, actor, vehicle, schedule_ids, *, existing=None, service=None, prepare=None):
    request = MaintenanceCompletionCreate(
        schedule_ids=schedule_ids, **({"service": service} if existing is None else {"service_record_id": existing.id}),
    )

    def capture(result):
        native.remember_completion_batch(result, request, vehicle.id, actor.user.id)
        if prepare is not None:
            prepare(result)

    return queries.create_maintenance_completions(
        native.settings, actor=actor, vehicle_id=vehicle.id, request=request, prepare_response=capture,
    )


def unlink(native, actor, vehicle, link_id):
    return queries.remove_maintenance_completion(
        native.settings, actor=actor, vehicle_id=vehicle.id, completion_id=link_id, confirmation=CONFIRM,
    )


def links_and_expenses(native, actor, vehicle):
    with native.connect(native.settings, read_only=True) as connection:
        links = connection.execute(
            "SELECT c.id, c.schedule_id, c.service_record_id FROM public.maintenance_completions AS c "
            "JOIN public.vehicles AS v ON v.id = c.vehicle_id "
            "WHERE v.id = %s AND v.user_id = %s ORDER BY c.schedule_id", (vehicle.id, actor.user.id),
        ).fetchall()
        expenses = connection.execute(
            "SELECT e.recorded_total_usd FROM public.vehicle_expense_summary AS e "
            "JOIN public.vehicles AS v ON v.id = e.vehicle_id WHERE v.id = %s AND v.user_id = %s",
            (vehicle.id, actor.user.id),
        ).fetchone()[0]
    return links, expenses


def test_link_and_unlink_preserve_one_expense_the_service_other_links_and_vehicle(native_database, actors, owned):
    native, actor = native_database, actors[0]
    vehicle, record = owned
    first, second = (schedule(native, actor, vehicle) for _ in range(2))
    assert links_and_expenses(native, actor, vehicle) == ([], Decimal("42.50"))
    result = create(native, actor, vehicle, [second.id, first.id], existing=record)
    kept, removed = result.completions
    assert result.service == record
    assert links_and_expenses(native, actor, vehicle) == ([
        (kept.id, first.id, record.id), (removed.id, second.id, record.id),
    ], Decimal("42.50"))

    assert unlink(native, actor, vehicle, removed.id).model_dump() == {"id": removed.id, "deleted": True}
    with pytest.raises(queries.CompletionNotFoundError):
        unlink(native, actor, vehicle, removed.id)

    assert links_and_expenses(native, actor, vehicle) == ([(kept.id, first.id, record.id)], Decimal("42.50"))
    assert read(native, actor, vehicle, record) == record
    assert list_schedules(native, actor, vehicle) == [first, second]
    assert vehicle_queries.get_vehicle(native.settings, actor=actor, vehicle_id=vehicle.id) == vehicle
    with pytest.raises(service_queries.ServiceEditBlockedError):
        update(native, actor, vehicle, record, notes="Still protected by the other link")


def test_atomic_create_and_link_records_a_new_service_cost_once(native_database, actors):
    native, actor = native_database, actors[0]
    vehicle = owned_vehicle(native, actor)
    first, second = (schedule(native, actor, vehicle) for _ in range(2))
    request = reserved_service(native, actor, vehicle, mileage="0.0", operating_hours=None, cost="12.34")

    def uncommitted(result):
        assert links_and_expenses(native, actor, vehicle) == ([], Decimal("0"))

    result = create(native, actor, vehicle, [first.id, second.id], service=request, prepare=uncommitted)
    actual_links, expenses = links_and_expenses(native, actor, vehicle)
    assert actual_links == [(link.id, link.schedule_id, result.service.id) for link in result.completions]
    assert len(actual_links) == 2 and expenses == Decimal("12.34")
    assert service_queries.list_services(native.settings, actor=actor, vehicle_id=vehicle.id).services == [result.service]
    assert (result.service.mileage, result.service.operating_hours) == (Decimal("0.0"), None)
    assert list_schedules(native, actor, vehicle) == [first, second]
    assert vehicle_queries.get_vehicle(native.settings, actor=actor, vehicle_id=vehicle.id) == vehicle


def test_preparation_failure_rolls_back_the_new_service_and_all_links(native_database, actors):
    native, actor = native_database, actors[0]
    vehicle = owned_vehicle(native, actor)
    selected = [schedule(native, actor, vehicle).id for _ in range(2)]
    request = reserved_service(native, actor, vehicle, cost="12.34")

    def fail(result):
        raise RuntimeError("Synthetic response preparation failure")

    with pytest.raises(RuntimeError, match="Synthetic response preparation failure"):
        create(native, actor, vehicle, selected, service=request, prepare=fail)

    assert links_and_expenses(native, actor, vehicle) == ([], Decimal("0"))
    assert service_queries.list_services(native.settings, actor=actor, vehicle_id=vehicle.id).services == []


def test_duplicate_pair_rolls_back_other_inserts_in_the_same_batch(native_database, actors, owned):
    native, actor = native_database, actors[0]
    vehicle, record = owned
    first, second = (schedule(native, actor, vehicle) for _ in range(2))
    added = create(native, actor, vehicle, [second.id], existing=record).completions[0]
    with pytest.raises(queries.DuplicateCompletionError):
        create(native, actor, vehicle, [first.id, second.id], existing=record)
    assert links_and_expenses(native, actor, vehicle) == ([(added.id, second.id, record.id)], Decimal("42.50"))


def test_missing_wrong_vehicle_and_foreign_targets_share_one_not_found_outcome(native_database, actors, owned):
    native, (actor, foreign) = native_database, actors
    vehicle, record = owned
    unrelated = owned_vehicle(native, actor)
    foreign_vehicle = owned_vehicle(native, foreign)
    mine = schedule(native, actor, vehicle)
    wrong_parent = schedule(native, actor, unrelated)
    theirs = schedule(native, foreign, foreign_vehicle)
    new_service = reserved_service(native, actor, vehicle)
    outcomes = []
    for owner, parent, ids in (
        (foreign, vehicle, [mine.id]), (actor, unrelated, [wrong_parent.id]),
        (actor, vehicle, [mine.id, theirs.id]), (actor, vehicle, [2147483647]),
    ):
        with pytest.raises(queries.CompletionNotFoundError) as caught:
            create(native, owner, parent, ids, existing=record)
        outcomes.append(caught.value.args)
    with pytest.raises(queries.CompletionNotFoundError):
        create(native, actor, vehicle, [mine.id, wrong_parent.id], service=new_service)
    assert outcomes == [("Maintenance completion target not found.",)] * 4
    assert links_and_expenses(native, actor, vehicle) == ([], Decimal("42.50"))
    assert service_queries.list_services(native.settings, actor=actor, vehicle_id=vehicle.id).services == [record]
    link = create(native, actor, vehicle, [mine.id], existing=record).completions[0]
    for owner, parent, target in ((foreign, vehicle, link.id), (actor, unrelated, link.id), (actor, vehicle, 2147483647)):
        with pytest.raises(queries.CompletionNotFoundError) as caught:
            unlink(native, owner, parent, target)
        assert caught.value.args == outcomes[0]
    assert links_and_expenses(native, actor, vehicle) == ([(link.id, mine.id, record.id)], Decimal("42.50"))


def run_queued(native, monkeypatch, first, second, expected_error=None):
    connections, waiting = [], []
    opened = Event()

    def observe(settings, *, read_only):
        connection = native.connect(settings, read_only=read_only)
        connections.append(connection)
        if len(connections) == 2:
            opened.set()
        return connection

    with monkeypatch.context() as patches, ThreadPoolExecutor(max_workers=1) as pool:
        patches.setattr(database, "connect_database", observe)

        def confirm_wait(result):
            waiting.append(pool.submit(second))
            assert opened.wait(timeout=2)
            wait_for_blocker(connections[0], connections[1].info.backend_pid)

        initial = first(confirm_wait)
        if expected_error is None:
            following = waiting[0].result(timeout=5)
        else:
            with pytest.raises(expected_error):
                waiting[0].result(timeout=5)
            following = None
    assert all(connection.closed for connection in connections)
    return initial, following


def test_concurrent_duplicate_cannot_create_a_second_link(native_database, actors, owned, monkeypatch):
    native, actor = native_database, actors[0]
    vehicle, record = owned
    selected = schedule(native, actor, vehicle)

    def link(prepare=None):
        return create(native, actor, vehicle, [selected.id], existing=record, prepare=prepare)

    initial, _ = run_queued(native, monkeypatch, link, link, queries.DuplicateCompletionError)
    assert links_and_expenses(native, actor, vehicle) == ([
        (initial.completions[0].id, selected.id, record.id),
    ], Decimal("42.50"))


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_link_first_serializes_with_existing_service_guards(native_database, actors, owned, monkeypatch, operation):
    native, actor = native_database, actors[0]
    vehicle, record = owned
    selected = schedule(native, actor, vehicle)

    def link(prepare):
        return create(native, actor, vehicle, [selected.id], existing=record, prepare=prepare)

    def change():
        if operation == "edit":
            return update(native, actor, vehicle, record, mileage="700.0")
        return remove(native, actor, vehicle, record)

    blocked = service_queries.ServiceEditBlockedError if operation == "edit" else service_queries.ServiceRemovalBlockedError
    initial, _ = run_queued(native, monkeypatch, link, change, blocked)
    assert read(native, actor, vehicle, record) == record
    assert links_and_expenses(native, actor, vehicle) == ([
        (initial.completions[0].id, selected.id, record.id),
    ], Decimal("42.50"))


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_service_change_first_is_observed_after_waiting_to_link(native_database, actors, owned, monkeypatch, operation):
    native, actor = native_database, actors[0]
    vehicle, record = owned
    selected = schedule(native, actor, vehicle)

    def change(prepare):
        if operation == "edit":
            return service_queries.update_service(
                native.settings, actor=actor, vehicle_id=vehicle.id, service_id=record.id,
                patch=ServicePatch(mileage="700.0"), prepare_response=prepare,
            )
        return remove(native, actor, vehicle, record, prepare_response=prepare)

    def link():
        return create(native, actor, vehicle, [selected.id], existing=record)

    blocked = queries.CompletionNotFoundError if operation == "delete" else None
    initial, following = run_queued(native, monkeypatch, change, link, blocked)
    if operation == "delete":
        assert initial.deleted and following is None
        assert links_and_expenses(native, actor, vehicle) == ([], Decimal("0"))
    else:
        assert following.service == initial
        assert following.service.mileage == Decimal("700.0")
        assert links_and_expenses(native, actor, vehicle) == ([
            (following.completions[0].id, selected.id, record.id),
        ], Decimal("42.50"))
