import {
  completeMaintenance, createMaintenanceSchedule, getMaintenanceStatus, listServices, unlinkMaintenance,
  uncertainMaintenanceCompletion, uncertainMaintenanceUnlink, uncertainScheduleSave, updateMaintenanceSchedule,
} from './api.js'
import { parseSessionDeadline } from './sessionDeadline.js'
import { prepareScheduleInput, scheduleDraft, scheduleFields } from './scheduleValidation.js'
import { serviceDraft, serviceFields } from './serviceValidation.js'
import { isVehicleId, vehicleIdMessage } from './vehicleValidation.js'

const defaultApi = { getMaintenanceStatus, createMaintenanceSchedule, updateMaintenanceSchedule, listServices, completeMaintenance, unlinkMaintenance }
const emptyCompletion = () => ({
  open: false, source: 'existing', scheduleIds: [], serviceId: '', draft: serviceDraft(), services: null,
  listMessage: '', errors: {},
})
const empty = (vehicleId = null) => ({
  vehicleId, vehicle: null, schedules: [], saved: null, draft: scheduleDraft(),
  statusSnapshot: null, saveConfirmation: '', refreshFailed: false,
  status: 'idle', pending: false, review: null, uncertain: false, inspected: false,
  message: '', errors: {}, focusVersion: 0,
  completion: emptyCompletion(), unlinkTarget: null, uncertainCompletion: null,
})
const sameContext = (first, second) => first === second || Boolean(first && second &&
  first.generation === second.generation && first.location === second.location && first.user === second.user)

export function createScheduleStore(session, api = defaultApi, now = Date.now) {
  let state = empty(), active = null, disposed = false, departed = false
  const listeners = new Set()
  const context = () => {
    const value = session.getSnapshot()
    return value.status === 'authenticated' && value.visible && !value.busy && value.checkedFor !== null &&
      value.user && Date.parse(value.expires_at) > now()
      ? { generation: value.generation, location: value.checkedFor, user: value.user.id } : null
  }
  let bound = context()
  const publish = (changes) => {
    state = { ...state, ...changes }
    for (const listener of listeners) listener()
  }
  const feedback = (changes) => publish({ pending: false, focusVersion: state.focusVersion + 1, ...changes })
  function clear(vehicleId = state.vehicleId) {
    active?.abort()
    active = null
    publish(empty(vehicleId))
  }
  function synchronize() {
    const next = context()
    if (!sameContext(bound, next)) { bound = next; clear() }
  }
  const unsubscribe = session.subscribe(synchronize)
  function ready() {
    synchronize()
    return !disposed && !departed && bound && !active && isVehicleId(state.vehicleId)
  }

  function changeCompletion(changes) {
    publish({ completion: { ...state.completion, ...changes } })
  }

  async function run(operation, send, confirmation) {
    const { vehicleId } = state
    const controller = new AbortController(), started = bound
    const current = () => !disposed && !departed && active === controller && !controller.signal.aborted && sameContext(started, context())
    const loading = operation === 'load'
    const listing = operation === 'services'
    const completionWrite = operation === 'complete' || operation === 'unlink'
    active = controller
    publish({
      pending: true, status: loading ? 'loading' : listing ? 'loading-services' : completionWrite ? 'saving-completion' : 'saving',
      ...(listing ? {} : { message: '', errors: {}, review: null }),
      ...(loading ? { statusSnapshot: null, refreshFailed: false, unlinkTarget: null } : listing ? {} : { saveConfirmation: '' }),
      ...(completionWrite ? { completion: { ...state.completion, errors: {} } } : {}),
    })
    const result = await session.authenticatedRequest(async (signal) => {
      const reply = loading ? await api.getMaintenanceStatus(vehicleId, signal)
        : await send(vehicleId, signal)
      if (signal.aborted || !current()) return { kind: 'cancelled' }
      if (reply.kind !== 'success') return reply
      const deadline = parseSessionDeadline(reply.deadline)
      const latest = session.getSnapshot().expires_at
      // Ignore missing, stale, invalid, or expired headers for the current request.
      return { ...reply, deadline: deadline && Date.parse(deadline) > Date.parse(latest) ? deadline : latest }
    }, controller.signal)
    if (!current()) { synchronize(); return { kind: 'cancelled' } }
    active = null

    if (listing) {
      publish({ pending: false, status: 'ready', completion: {
        ...state.completion,
        services: result.kind === 'success' ? result.services : null,
        listMessage: result.kind === 'success' ? '' : 'Saved services could not be loaded.',
      } })
    } else if (result.kind === 'success' && loading) {
      const snapshot = result.snapshot
      const schedules = snapshot.schedules.map((entry) => entry.schedule)
      const saved = state.saved && (schedules.find((item) => item.id === state.saved.id) ?? null)
      const missing = state.saved && !saved
      feedback({ status: 'ready', vehicle: snapshot.vehicle, schedules, saved,
        statusSnapshot: snapshot, inspected: state.uncertain,
        draft: missing ? scheduleDraft() : state.draft,
        message: state.uncertainCompletion === 'complete' ? `Schedules reloaded. ${uncertainMaintenanceCompletion}`
          : state.uncertainCompletion === 'unlink' ? `Schedules reloaded. ${uncertainMaintenanceUnlink}`
          : missing ? 'The schedule you were editing is no longer available.' : state.uncertain
            ? 'Schedules reloaded. Compare the saved values with your draft.'
          : state.saveConfirmation ? '' : 'Schedules loaded.' })
    } else if (result.kind === 'success') {
      if (completionWrite) {
        publish({ status: 'ready', statusSnapshot: null, saveConfirmation: confirmation, unlinkTarget: null,
          ...(operation === 'complete' ? { completion: emptyCompletion() } : {}) })
      } else {
        const byId = new Map(state.schedules.map((item) => [item.id, item]))
        byId.set(result.schedule.id, result.schedule)
        publish({ status: 'ready', statusSnapshot: null, schedules: [...byId.values()].sort((a, b) => a.id - b.id),
          saved: null, draft: scheduleDraft(), saveConfirmation: confirmation })
      }
      if (ready() && state.vehicleId === vehicleId && sameContext(started, bound)) await run('load')
    } else if (completionWrite) {
      if (['uncertain', 'network', 'unexpected', 'cancelled', 'unavailable'].includes(result.kind)) {
        feedback({ status: 'uncertain', uncertain: true, inspected: false, uncertainCompletion: operation,
          statusSnapshot: null, message: operation === 'complete' ? uncertainMaintenanceCompletion : uncertainMaintenanceUnlink })
      } else {
        feedback({ status: result.kind, message: result.message ?? 'Please try again.',
          ...(result.kind === 'not-found' ? { statusSnapshot: null, unlinkTarget: null } : {}),
          completion: { ...state.completion, errors: result.errors ?? {} } })
      }
    } else if (result.kind === 'duplicate') {
      feedback({ status: 'duplicate', review: result.matches, message: result.matches.length
        ? 'Review the current matches before saving.' : 'No matching schedules remain. Review your draft and choose Save schedule again.' })
    } else if (result.kind === 'not-found') {
      feedback({ ...empty(vehicleId), focusVersion: state.focusVersion + 1, status: 'not-found', message: result.message,
        saveConfirmation: state.saveConfirmation, refreshFailed: Boolean(loading && state.saveConfirmation) })
    } else if (!loading && ['uncertain', 'network', 'unexpected', 'cancelled', 'unavailable'].includes(result.kind)) {
      feedback({ status: 'uncertain', uncertain: true, inspected: false, message: uncertainScheduleSave })
    } else if (loading && state.saveConfirmation) {
      feedback({ status: result.kind, refreshFailed: true, message: 'Maintenance status could not be refreshed.' })
    } else {
      feedback({ status: result.kind, errors: result.errors ?? {}, message: result.message ?? 'Please try again.' })
    }
    return result
  }

  function change(field, value) {
    if (!ready() || !state.vehicle || !scheduleFields.includes(field) || state.draft[field] === value) return false
    publish({ draft: { ...state.draft, [field]: value }, review: null, errors: {},
      ...(state.uncertain || state.refreshFailed ? {} : { message: '', status: 'ready', saveConfirmation: '' }) })
    return true
  }

  function submit(separate = false) {
    if (!ready() || !state.vehicle || state.uncertain || separate !== Boolean(state.review?.length)) return
    const { details, errors, invalid, unchanged } = prepareScheduleInput(state.draft, state.saved)
    if (invalid || unchanged) {
      feedback({ status: invalid ? 'invalid' : 'ready', errors, message: invalid ? 'Check the highlighted fields.' : 'No changes to save.' })
      return
    }
    if (separate) details.reviewed_duplicate_ids = state.review.map((item) => item.id)
    const id = state.saved?.id
    return run('save', (vehicleId, signal) => id === undefined ? api.createMaintenanceSchedule(vehicleId, details, signal)
      : api.updateMaintenanceSchedule(vehicleId, String(id), details, signal), id === undefined ? 'Schedule created.' : 'Schedule saved.')
  }

  const canComplete = () => ready() && !state.uncertain && Boolean(state.statusSnapshot)
  const hasLink = (id) => state.statusSnapshot.schedules.some((entry) => entry.linked_services?.some((link) => link.id === id))
  const loadServices = () => run('services', (vehicleId, signal) => api.listServices(vehicleId, signal))
  function editCompletion(changes) {
    if (!canComplete() || !state.completion.open) return false
    changeCompletion({ ...changes, errors: {} })
    return true
  }

  return {
    getSnapshot: () => state,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener) },
    load(vehicleId) {
      if (disposed) return
      departed = false
      clear(vehicleId)
      if (!isVehicleId(vehicleId)) { feedback({ status: 'invalid-address', message: vehicleIdMessage }); return }
      if (ready()) return run('load')
    },
    reload() {
      if (ready()) {
        if (state.uncertain) publish({ inspected: false })
        if (!state.refreshFailed) publish({ saveConfirmation: '' })
        return run('load')
      }
    },
    change,
    copyReading(field) {
      const value = field === 'baseline_mileage' ? state.vehicle?.mileage :
        field === 'baseline_hours' ? state.vehicle?.operating_hours : null
      return typeof value === 'string' && change(field, value)
    },
    beginEdit(id) {
      if (!ready() || state.uncertain) return false
      const saved = state.review?.find((item) => item.id === id) ?? state.schedules.find((item) => item.id === id)
      if (!saved) return false
      publish({ saved, draft: scheduleDraft(saved), review: null, errors: {},
        ...(state.refreshFailed ? {} : { message: '', status: 'ready', saveConfirmation: '' }) })
      return true
    },
    clearDraft() {
      if (!ready() || state.uncertain) return false
      publish({ saved: null, draft: scheduleDraft(), review: null, errors: {},
        ...(state.refreshFailed ? {} : { message: '', status: 'ready', saveConfirmation: '' }) })
      return true
    },
    submit: () => submit(),
    saveSeparate: () => submit(true),
    beginCompletion() {
      if (!canComplete() || state.completion.open || !state.schedules.length) return
      publish({ completion: { ...emptyCompletion(), open: true }, unlinkTarget: null, message: '', saveConfirmation: '' })
      return loadServices()
    },
    retryServices() {
      if (canComplete() && state.completion.open && state.completion.services === null) return loadServices()
    },
    chooseCompletionSource(source) {
      return ['existing', 'new'].includes(source) && editCompletion({ source })
    },
    selectCompletionSchedule(id, checked) {
      if (!state.schedules.some((schedule) => schedule.id === id)) return false
      const previous = state.completion.scheduleIds
      return editCompletion({ scheduleIds: checked ? [...new Set([...previous, id])] : previous.filter((item) => item !== id) })
    },
    chooseCompletionService(id) {
      if (id !== '' && !state.completion.services?.some((service) => String(service.id) === id)) return false
      return editCompletion({ serviceId: id })
    },
    editService(field, value) {
      return serviceFields.includes(field) && editCompletion({ draft: { ...state.completion.draft, [field]: value } })
    },
    cancelCompletion() {
      if (!ready() || state.uncertain || !state.completion.open) return false
      publish({ completion: emptyCompletion() })
      return true
    },
    submitCompletion() {
      if (!canComplete() || !state.completion.open) return
      const { scheduleIds, source, serviceId, draft } = state.completion
      const details = source === 'new' ? { schedule_ids: scheduleIds, service: draft }
        : { schedule_ids: scheduleIds, service_record_id: serviceId ? Number(serviceId) : null }
      return run('complete', (vehicleId, signal) => api.completeMaintenance(vehicleId, details, signal), 'Maintenance completion saved.')
    },
    beginUnlink(id) {
      if (!canComplete() || !hasLink(id)) return false
      publish({ unlinkTarget: id, message: '', saveConfirmation: '' })
      return true
    },
    cancelUnlink() {
      if (!ready() || state.uncertain || state.unlinkTarget === null) return false
      publish({ unlinkTarget: null })
      return true
    },
    confirmUnlink() {
      if (!canComplete() || state.unlinkTarget === null || !hasLink(state.unlinkTarget)) return
      const id = String(state.unlinkTarget)
      return run('unlink', (vehicleId, signal) => api.unlinkMaintenance(vehicleId, id, true, signal), 'Service unlinked.')
    },
    acknowledgeInspection() {
      if (!ready() || !state.uncertain || !state.inspected) return false
      feedback({ uncertain: false, inspected: false, uncertainCompletion: null, unlinkTarget: null,
        status: 'ready', message: 'You can review or clear your draft before saving.' })
      return true
    },
    depart() { departed = true; clear() },
    dispose() { disposed = true; clear(); unsubscribe(); listeners.clear() },
  }
}
