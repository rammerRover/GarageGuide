# Feature: Complete scheduled maintenance

**From build-plan:** feature 9
**Build attempt:** 1
**Branch:** feature/complete-scheduled-maintenance
**Archive:** blueprint/history/features/09-complete-scheduled-maintenance.md
**Status:** verified

## Goal

Let a signed-in owner complete one or more maintenance schedules on one
vehicle with a single service record. The owner can link a saved service or
record new work and link it in the same save. The schedule page recalculates
the next due points and identifies the service that supplies each baseline.

## In scope

- Link one existing or newly recorded service to one or more schedules on the
  same owned vehicle. Save the request atomically and reject duplicate links.
- Derive an effective baseline and its source separately for each enabled
  calendar, mileage, or operating-hours limit.
- Unlink one selected schedule/service pairing after explicit confirmation.
  Recalculate from the remaining links.
- Extend the existing protected Maintenance schedules page with completion,
  baseline-source, and unlink controls. Reuse the service fields and Feature 8
  status and reminder presentation.

## Out of scope

- Schema changes, dependencies, automatic completion, schedule or service
  deletion, and changes to the existing service edit/delete guards.
- Changes to the vehicle's saved readings or readings timestamp, the manually
  entered schedule baselines as a side effect of completion, or expense math.
- Parts entry in the completion form, expense summaries, catalog work,
  background notifications, and unrelated repairs.

## Build loop

Start from Feature 8 on local `main` at
`3393d836ddbdde345712a4e0a59b599193966936`. After specification approval,
verify the base and create the specified branch. Complete the five steps in
order and stop once for approval after each step. Run focused checks during
development and the full applicable suites once in Step 5. Checkpoint commits
require separate explicit approval. This feature writes linked user data, so
obtain a fresh independent review of the approved checkpoint before
`$complete`.

## Build steps

- [x] 1. Implement effective-baseline selection and its result models. Cover
  calendar, mileage, and hours independently and preserve Feature 8 status
  behavior when no links qualify. **Done when:** focused database-free tests
  prove ordering, floors, null and zero, later lower qualifying readings,
  source attribution, and fallback after removing a source.
- [x] 2. Implement owner-scoped linking, create-and-link, and unlink queries.
  Reuse the existing service input rules and extend guarded fixtures only
  as needed. **Done when:** focused query tests and guarded native cases
  prove whole-request rollback, same-vehicle and owner isolation, duplicate
  handling, coordinated link/edit/delete races, exact cleanup, and preservation
  of the original service cost, schedule settings, and vehicle readings.
- [x] 3. Expose authenticated completion writes and extend the existing
  maintenance status snapshot with effective baselines, sources, and link
  summaries. **Done when:** focused API and query tests prove exact public
  results, safe errors, commit-before-success, a read-only status snapshot,
  and recalculation after both link and unlink.
- [x] 4. Add completion and unlink controls to the protected schedule page.
  **Done when:** focused frontend tests, lint, and build cover the existing
  and new service paths, multiple schedules, per-limit provenance, confirm
  and cancel, duplicate and unavailable states, read-only retry, and stale
  requests. Prepare the guarded development and preview walkthrough and
  record browser observations before requesting review.
- [x] 5. Verify the complete feature and freeze the checkpoint proposal.
  **Done when:** the full applicable database-free backend, guarded PostgreSQL,
  and frontend suites, dependency check, lint, build, and whitespace checks
  pass. The packet records exact cleanup, browser evidence by source,
  limitations, the complete proposed diff, paths, and raw hashes.

## Files / areas

- Extend the calculator and public status models in
  `backend/app/maintenance_status.py` and the scoped read in
  `backend/app/maintenance_schedule_queries.py`.
- Add focused completion schemas, queries, and routes alongside the existing
  maintenance schedule and service code under `backend/app/`. Register the
  routes in the existing FastAPI entry point. Reuse `ServiceCreate` and the
  service insert inside the caller's transaction for create-and-link.
- Extend `frontend/src/MaintenanceSchedulesPage.jsx`, `api.js`,
  `scheduleState.js`, and `maintenanceStatus.js`. Reuse `ServiceFields.jsx`
  and link to the existing protected service record page.
- Add focused tests under `backend/tests/` and `frontend/tests/`. Reuse the
  existing guarded fixtures and add browser evidence to
  `docs/verification/BROWSER_CHECKS.md`.

## Data / contracts

### Effective baseline and status

- `maintenance_schedules.baseline_date`, `baseline_mileage`, and
  `baseline_hours` remain the manually saved starting values and floors.
  Completion and unlink never overwrite them.
- For each enabled limit, consider only services linked to that schedule.
  Use the newest qualifying service by `service_date`, then higher service
  record ID for ties. The timestamp of the link and the order links were
  created do not affect the selection.
- For calendar, a service qualifies when its date is at least the saved
  baseline date and no later than the captured as-of date. For mileage or
  hours, it must have that reading and the reading must be at least the
  saved baseline for that limit. Exclude future-dated stored service rows
  from all effective-baseline selection until their date.
- Missing mileage or hours skips only that limit. Zero is known. If no
  linked service qualifies for a limit, use its manual baseline and identify
  the source as manually set. One schedule can show a different source for
  each enabled limit.
- A backdated link cannot replace a newer qualifying service. It can supply
  a reading that newer linked services lack. A newer qualifying reading may
  be lower than a prior linked reading while remaining at or above the
  manual floor, so its next due target may be earlier.
- Compute due values with the existing interval and Feature 8 calculator.
  Preserve exact decimal strings, calendar overflow handling, signed
  remaining amounts, precedence, and advisory reading timestamp behavior.
  Compare against the last saved current vehicle readings. Missing or
  below-baseline current readings remain a Feature 8 status condition.
- For example, a 1,000-mile interval with a manual floor of 5,000 mi and a
  linked service at 6,000 mi produces a 7,000 mi target. A newer dated
  service without mileage may move the calendar target and leaves the
  mileage target at 7,000 mi. Unlinking the 6,000 mi service returns the
  mileage target to 6,000 mi if no other mileage qualifies.

### Completion writes and ownership

- The signed-in owner comes from the validated session. Scope the vehicle,
  service, schedules, and completion IDs to that owner and vehicle using
  parameterized queries. Reject all IDs outside that scope with the same
  not-found response.
- Use the existing `maintenance_completions` pair uniqueness and composite
  same-vehicle foreign keys. Store only links. One service row carries the
  service date, historical readings, and cost, even when linked to several
  schedules. A new service enters expense totals once; linking or unlinking
  a saved service leaves its cost and expense totals unchanged.
- In one transaction, lock the owned vehicle, lock the selected existing
  service row with the same row lock as the service edit/delete guards, then
  resolve the selected schedules in stable ID order. For a new service,
  validate the schedules and create the service on that same connection.
  Keep these operations under the transaction through commit. Validate the
  entire selection before inserting links. The pair uniqueness constraint
  must also protect against races. A duplicate, invalid target, or failed
  insert rolls back the full request, including any newly created service.
- Recheck owner, service, and link state after waiting for locks. If linking
  commits first, the existing service guards still block actual edits and
  deletion. If an edit commits first, linking uses the committed service
  values. If deletion commits first, linking fails without writing links.
- Unlink locks and revalidates the same owned service and exact pairing.
  Remove only the confirmed link. Preserve the service, its cost, other
  links, schedule settings, and vehicle readings. Recalculate status from
  remaining links, which may make a task due again. The existing edit/delete
  guards apply while any completion remains. Unlink alone never deletes
  the service, schedule, or parts.
- Prepare the public mutation response within the transaction. Return it
  only after commit and connection closure. Reuse the existing uncertain
  outcome behavior when acknowledgment is lost.

### API

- `POST /api/vehicles/{vehicle_id}/maintenance-completions` accepts one
  nonempty list of unique `schedule_ids` and exactly one of
  `service_record_id` or `service` (the existing service-create shape).
  Return `201` with the public `service` and its newly created
  `completions` (`id`, `schedule_id`, and `service_record_id`),
  ordered by schedule ID.
- `DELETE /api/vehicles/{vehicle_id}/maintenance-completions/{completion_id}`
  requires exactly `{"confirm_removal":true}` and returns
  `200 {"id":<completion_id>,"deleted":true}`. Repeated removal or a
  missing/foreign link returns the same `404`.
- Use the existing canonical positive ID parsing rules. Invalid request
  shape or IDs return sanitized `422`. A duplicate pair in a valid owned
  batch returns fixed `409` with
  `{"detail":"A selected schedule is already linked to this service."}`.
  Missing, wrong-vehicle, and foreign targets return fixed `404` with
  `{"detail":"Maintenance completion target not found."}`.
  Preserve the existing safe session, mutation-policy, unavailable, and
  unexpected-error conventions. Use no-store and attach the existing
  session deadline header only on successful authenticated responses.
- Extend `GET /api/vehicles/{vehicle_id}/maintenance-schedules/status`.
  Keep the stored schedule fields intact. For each enabled limit, return
  its effective baseline (`value`, `service_record_id`, and
  `service_date`), keyed by `days`, `mileage`, or `hours`. Use null
  service fields when the source is manual or unavailable. An unavailable
  baseline has a null value. Use the existing date and exact decimal wire
  formats.
- Each status entry also returns link summaries with `id`,
  `service_record_id`, and `service_date`, newest service first by
  the same date and ID rule. Return no cost or duplicated full service
  records in these summaries. Read the owned vehicle, schedules, and
  linked facts in one consistent read-only snapshot without per-schedule
  queries. Reuse this snapshot for the UI without adding polling.

### Schedule page

- Add **Complete maintenance** on the existing protected page. Allow
  selection of one or more tasks and a saved service from the same vehicle,
  or a new service using the existing form. Give a clear empty state for
  saved service selection. Keep existing schedule editing available.
- Show each limit's effective value and its source. Label manual values
  **Schedule baseline**. Display the service date and link to the owned
  service detail when it supplied the baseline. Show the linked services
  for each task with an **Unlink** control. Explain that unlink can change
  its next due point and keeps the service and other links. Require a
  deliberate confirmation.
- On confirmed save or unlink, acknowledge the write and refresh status
  with a GET. Until refreshed, withhold affected status results. If the
  refresh fails, retain the mutation confirmation and offer a read-only
  retry. On an uncertain write, retain enough input for inspection, gate
  affected status, and require a deliberate reload and comparison before
  resubmission. Warn that re-recording a service may duplicate it. Never
  retry a mutation automatically.
- Use accessible field labels, validation and status announcements, keyboard
  operation, focus after errors and confirmation, and pending guards.
  Preserve session-deadline, stale-response, and private-state controls on
  logout, expiration, account change, and navigation.

## Testing

- Cover newest-by-date and same-day ID order, backdated links, floors,
  missing and zero readings, independent sources, later lower qualifying
  readings, and fallback after unlinking the newest or last source. Verify
  Feature 8 status and warnings with and without completion sources.
- Cover owner and vehicle isolation, duplicate mixed batches, invalid
  targets, commit failures, concurrent duplicate linking, and rollback of a
  newly created service if any link fails. Coordinate native tests for
  both link-first and edit/delete-first orderings using lock evidence.
  Verify one cost for a service linked to multiple tasks and unchanged
  manual baselines, vehicle readings, other links, and service on unlink.
- Run only authorized native tests with explicit `RUN_DB_TESTS=1`,
  `garageguide_app_test`, and the existing first-statement connection
  guard. Register cleanup before writes, track exact fixture IDs, remove
  completions before their fixture parents, and verify absence through a
  separate guarded connection.
- Use focused API and frontend tests for validation, no-store, session
  deadline header, stale responses, save confirmation versus unknown
  outcomes, and read-only retry. In development and preview, use guarded
  fixtures for two-account isolation, multi-schedule completion, no
  duplicate cost, null and zero, per-limit attribution, unlink fallback,
  keyboard use, and narrow layout. Record actual observations and cleanup
  separately from simulations and automated checks.

### Step 1 verification results

- Ran `test_maintenance_status.py` and `test_maintenance_status_api.py` with
  `-m "not integration" -p no:cacheprovider`. All 60 tests passed. The
  existing Starlette/AnyIO deprecation warning was reported.
- The new cases cover eligibility before, on, and after the linked service
  date for all three limits, plus source ordering, manual floors, zero,
  unavailable values, and fallback after unlinking.
- The existing status API still uses the stored schedule values and keeps
  its current response shape. The pure calculator can exercise linked
  inputs directly for Step 1 tests.
- Whitespace checks passed. The user approved Step 1 before query work.

### Step 2 verification results

- Ran the focused completion, service, schedule, and linked-fixture
  database-free tests. All 102 passed.
- Ran `test_maintenance_completion_queries_integration.py` with
  `RUN_DB_TESTS=1` and `-m integration` against `garageguide_app_test`.
  All 10 passed. The existing guard checked each physical connection.
  PostgreSQL lock waits confirmed duplicate-link serialization and both
  orderings of linking against existing service edits and deletion.
- Native checks verified that a mixed duplicate batch and failed response
  preparation roll back the entire write. Linking one service to two tasks
  counted its cost once. Confirmed unlink preserved the service, its cost,
  the other link, the manual schedule settings, and the vehicle readings.
- Exact fixture IDs were captured before response preparation assertions.
  Separate guarded cleanup checks confirmed absence in all 10 cases,
  covering 20 synthetic users, 20 tracked sessions, 12 vehicles, 10 service
  records, 12 completion links, and 16 schedules. Counts include tracked IDs
  already absent after rollback or removal.
- Both focused suites reported the existing Starlette/AnyIO deprecation
  warning. Whitespace checks passed. The user approved Step 2 before API work.

### Step 3 verification results

- The focused database-free run covered the completion API and query files,
  maintenance status calculation and API, and existing schedule API.
  All 174 tests passed, including sanitized validation, mutation policy,
  identical 404s, duplicate conflicts, and failure after response preparation
  without publishing success.
- All three guarded cases in `test_maintenance_status_api_integration.py`
  passed against `garageguide_app_test`. They verified the existing
  behavior with no links, a real link and unlink through the API,
  recalculation for just the affected task, and ownership enforcement.
  Separate guarded cleanup checks verified absence of all exact fixtures
  across these cases, covering six users, six sessions, three vehicles,
  one service, two completion links, and four schedules.
- All 27 focused Node schedule tests passed. Targeted ESLint passed.
  The existing page accepts the new status fields and uses the effective
  date for calendar overflow. Completion controls and source display
  remain in Step 4.
- The Python runs reported the existing Starlette/AnyIO deprecation warning.
  Whitespace checks passed. The user approved Step 3 before UI work.

### Step 4 verification results

- All 38 focused Node schedule and completion tests passed. They cover
  both completion sources, multiple schedules, exact zero and null, duplicate
  and redacted validation responses, confirmed unlink, GET-only retry,
  uncertain outcomes, and discarded stale responses.
- All 86 database-free guarded-launcher and fixture-safety tests passed.
  The run reported the existing Starlette/AnyIO deprecation warning. No
  PostgreSQL connection was made for this step.
- Frontend lint and the production build passed. The build used Vite's
  runner config loader in the Windows sandbox and transformed 73 modules.
  Whitespace checks passed.
- The guarded browser walkthrough is in `docs/verification/BROWSER_CHECKS.md`.
  The user reported that Vite development and production preview both
  passed on December 2, 2026, in Chrome 157.0.8103.79. The browser record
  preserves the guarded backend's exact cleanup line and identifies the
  blocked-request checks as DevTools simulations.

### Step 5 final verification results

- Complete database-free backend suite passed with 2,964 tests and 560
  deselected. The complete frontend suite passed all 1,025 tests across
  14 test files.
- Complete guarded PostgreSQL suite passed all 560 tests against
  `garageguide_app_test` with `RUN_DB_TESTS=1`. Each test connection
  used the existing database-name guard before business SQL. The suite
  recorded 558 exact fixture absence confirmations, including all 11
  Feature 9 native cases.
- Backend dependency check, frontend lint, production build, and tracked
  and untracked whitespace checks passed. The Python suites reported the
  existing Starlette/AnyIO deprecation warning. The frontend suite reported
  experimental Node MockTimers warnings and the build used Vite's runner
  config loader in the Windows sandbox.
- Final verification reused the user's December 2, 2026 Chrome walk-through
  results for both Vite development and production preview. The browser
  record retains the exact guarded cleanup output and the DevTools
  blocked-request simulations.
- The 25-file checkpoint proposal records the full diff, raw SHA-256 hashes,
  command results, and cleanup evidence. It awaits approval before staging
  or committing. Independent review is pending that checkpoint.

## Notes for the AI

- Keep the build plan, schema, dependency files, and prior findings intact.
- Reuse the existing service date provider and captured Feature 8 evaluation
  date and clock. Keep the baseline selection pure and the write transaction
  bounded to this service and selected schedules.
- Wait for implementation approval before creating the named branch.


<!-- blueprint:completion {"schemaVersion":2,"specBytes":20039,"specSha256":"dfe2f8b97f1b85ca8aa218681c78cf12cd69b44f9d521aa01f411cbaefe9b7da","branch":"refs/heads/feature/complete-scheduled-maintenance","head":"3ec83567ce30c8c2b12a3b2b30eb4b6c9ef370e0","baseRef":"refs/heads/main","baseCommit":"3393d836ddbdde345712a4e0a59b599193966936","sourceTree":"8a4f6668403b20c349784bd76907ba11943bbc18","landing":"local-merge","absentOptional":[]} -->

## Independent review

# Independent Review

**Status:** passed
**Target commit:** 3ec83567ce30c8c2b12a3b2b30eb4b6c9ef370e0
**Base commit:** 3393d836ddbdde345712a4e0a59b599193966936
**Base ref:** main
**Spec hash:** dfe2f8b97f1b85ca8aa218681c78cf12cd69b44f9d521aa01f411cbaefe9b7da
**Prepared by:** codex
**Builder model:** unknown (runtime did not expose exact model)
**Requested reviewer:** codex
**Requested model:** gpt-6.2-sol
**Requested execution:** automatic
**Requested at:** 2026-12-11T04:54:47Z
**Workflow:** regular
**Check required:** no

**Reviewer adapter:** codex
**Reviewer model:** gpt-6.2-sol
**Reviewer context:** fresh subagent
**Actual execution:** automatic
**Reviewed at:** 2026-12-11T04:58:02Z
**Scope:** current
**Lenses:** quality, security, performance, tests
**Verdict:** passed
**Check result:** not-required

## Commands

- `git status --porcelain=v1 --untracked-files=all`, `git rev-parse HEAD`, `git merge-base main HEAD`, and `Get-FileHash blueprint/context/current-feature.md`: pass. The exact target, base, and tracked spec matched the request. The pending receipt was the only pre-review change.
- `git diff --check main...HEAD`: pass.
- `git diff --name-only main...HEAD`, `git rev-parse HEAD:<path>`, and `Get-FileHash -LiteralPath <path>`: pass. All 25 checkpoint paths, committed blobs, and worktree raw file hashes matched the verification packet.
- `backend/.venv/Scripts/python.exe -m pytest -c backend/pyproject.toml backend/tests/test_maintenance_completion_api.py backend/tests/test_maintenance_completion_queries.py backend/tests/test_maintenance_status.py backend/tests/test_maintenance_status_api.py backend/tests/test_manual_registration_server.py -m 'not integration' -p no:cacheprovider`: pass, 174 tests, with the existing Starlette/AnyIO deprecation warning. Bytecode writes were disabled.
- Node 22.23.4 `--test frontend/tests/schedule.test.js`: pass, 38 tests.
- Node 22.23.4 `--input-type=module` with the schedule-store stale picker probe and simulated request results: reproduced F-11.

## Evidence

- Reviewed the complete 25-file committed delta and adjacent application code, including authentication, session state, service edit and removal, SQL constraints and indexes, guarded fixture lifecycle, and the service form. Completion writes scope the vehicle, service, schedule selection, and exact unlink pairing to the session owner. Batch insertion and response preparation share one transaction, existing-service locking coordinates with the existing guards, and only committed writes publish success.
- The status GET uses one owner-scoped, read-only statement and groups link facts per schedule. The calculator selects eligible sources independently using service date and ID, respects manual floors and future-date exclusion, preserves decimal values and missing readings, and returns link summaries without service costs. The frontend checks response scope and shape, gates uncertainty and stale responses, and uses a deliberate GET for status recovery.
- Reused the matching checkpoint proposal and logs in `blueprint/.state/staging/feature-9-final-checks`. They record 2,964 database-free backend passes, 560 guarded PostgreSQL passes, 558 exact fixture-cleanup confirmations including all 11 Feature 9 native cases, 1,025 frontend passes, and passing lint, production build, dependency consistency, and whitespace checks. Their reported warnings include the existing Starlette/AnyIO deprecation and experimental Node MockTimers.
- Reused the user's December 2, 2026 Chrome development and production preview observations in `docs/verification/BROWSER_CHECKS.md`, including the exact guarded cleanup marker. The blocked-request observations were DevTools simulations.

## Findings

- F-11 [P2] open. Reload leaves a removed service selected in the completion picker. The completion route rejects the stale target atomically, and reopening the form refreshes the service list after status is restored.

## Remaining risk

- The fresh review used focused offline checks. Native PostgreSQL, browser behavior, and full-suite results rely on the matching checkpoint evidence.
- No configured load test or browser automation harness. No network-backed dependency vulnerability scan was authorized for this review.

## Implementation history

- 3ec83567ce30c8c2b12a3b2b30eb4b6c9ef370e0 feat: complete scheduled maintenance

## Verification evidence

| Check | Result |
| --- | --- |
| Step 5 database-free backend | 2,964 passed |
| Step 5 frontend | 1,025 passed across 14 files |
| Step 5 guarded PostgreSQL | 560 passed against garageguide_app_test |
| Step 5 dependency, lint, build, and whitespace | Passed |
| Independent focused checks | 174 backend and 38 frontend passed |
| Completion safety pass | 2,964 database-free backend tests and production build passed |

Completion reused the full frontend suite, guarded PostgreSQL suite,
dependency check, lint, and user browser results. The production build used
Vite's runner config loader. The existing Starlette/AnyIO deprecation and
Node MockTimers warnings were recorded in the checkpoint.

The native suite verified current_database() on physical connections.
Its 558 fixture cleanup records checked exact absence of
1024 users, 990 sessions, 486 vehicles,
303 services, 61 part snapshots,
33 completion links, 49 schedules, and
33 catalog entries. Counts include tracked IDs absent
after rollback or removal. All 11 Feature 9 native cases recorded cleanup.

### User-performed browser verification

The user reported that the walkthrough passed in both Vite development and
production preview on December 2, 2026, using Chrome 157.0.8103.79. The
blocked-request checks were DevTools simulations.

The user supplied this exact guarded backend output:

> Verified cleanup: all reserved synthetic accounts, sessions, vehicles,services, part snapshots, maintenance completions, and schedules are absent.

## Carried findings

F-04, F-08, F-09, F-10, and F-11 remain open and nonblocking in the live
ledger. F-11 covers a stale service option after the status reload that
follows a completion 404. The server rejects the stale target without
writing. Canceling and reopening the picker reloads its services.

## Try it now

In the guarded test environment, use Maintenance schedules to link one
reserved service to two tasks. Verify that the relevant baselines cite the
service and that Service history contains one record. Cancel an unlink
once, then confirm it on one task. Verify that only that link is removed
and status refreshes with a GET.

See the [guarded walkthrough](../../../docs/verification/BROWSER_CHECKS.md#feature-9-step-4-maintenance-completion-walkthrough)
for Vite development, preview, and exact cleanup.
