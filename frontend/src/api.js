import { parseSessionDeadline } from './sessionDeadline.js'
import { isMaintenanceStatusSnapshot } from './maintenanceStatus.js'
import {
  duplicateScheduleMessage, exactScheduleShape, isOwnedScheduleList, isPublicSchedule,
  parseScheduleConflict, parseScheduleErrors, scheduleIdMessage,
} from './scheduleValidation.js'
import {
  catalogConflictMessage, catalogMissingMessage, exactPartShape, isCatalogPreview, isPartList,
  isPartRemoval, isServicePartId, matchesPartInput, parsePartErrors, partMessages,
  preparePartInput, preparePartLookup, snapshotIdMessage,
} from './servicePartValidation.js'
import { isPublicService, isServiceId, parseServiceErrors, prepareServiceInput, serviceFields, serviceIdMessage, serviceMessages } from './serviceValidation.js'
import {
  isPublicVehicle, isVehicleId, parseReadingConfirmation, parseVehicleErrors,
  prepareVehicleInput, prepareVehiclePatch, vehicleIdMessage,
} from './vehicleValidation.js'

export async function checkConnection() {
  const response = await fetch('/api/health/db', {
    credentials: 'same-origin',
    signal: AbortSignal.timeout(10000),
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) throw new Error('Connection unavailable')
  const result = await response.json()
  if (result.status !== 'ok' || result.database !== 'connected' || result.schema !== 'ready') {
    throw new Error('Unexpected connection response')
  }
}

const fieldNames = new Set(['email', 'password', 'password_confirmation'])
const safeMessages = new Set([
  'Field required.', 'Enter text.', 'Enter a valid value.', 'Provide valid JSON.',
  'Provide a JSON object.', 'Enter a valid email address.',
  'Enter valid Unicode characters.', 'Use between 15 and 128 characters.',
  'Passwords must match.', 'Enter valid credentials.',
])
const unexpected = {
  kind: 'unexpected', message: "We couldn't confirm registration. Please try again.",
}

function isPublicAccount(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return false
  const keys = Object.keys(data)
  return keys.length === 3 && ['id', 'email', 'created_at'].every((key) => keys.includes(key)) &&
    Number.isSafeInteger(data.id) && data.id > 0 &&
    typeof data.email === 'string' && data.email.trim().length > 0 &&
    typeof data.created_at === 'string' && data.created_at.includes('T') &&
    /(?:Z|[+-]\d{2}:\d{2})$/.test(data.created_at) &&
    !Number.isNaN(Date.parse(data.created_at))
}

function validationResult(detail) {
  if (!Array.isArray(detail) || detail.length === 0) return unexpected
  const errors = {}
  for (const entry of detail) {
    if (!entry || typeof entry !== 'object' || Object.keys(entry).length !== 3 ||
        !['loc', 'msg', 'type'].every((key) => Object.hasOwn(entry, key)) ||
        !Array.isArray(entry.loc) || entry.loc[0] !== 'body' ||
        typeof entry.type !== 'string' || !safeMessages.has(entry.msg)) return unexpected
    if (entry.loc.length === 2 && fieldNames.has(entry.loc[1])) {
      errors[entry.loc[1]] ??= entry.msg
    } else if (entry.loc.length !== 1) {
      return unexpected
    }
  }
  return { kind: 'invalid', errors, message: 'Check your details and try again.' }
}

function registrationResult(status, data) {
  if (status === 201) return isPublicAccount(data) ? { kind: 'success' } : unexpected
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== 1 || !Object.hasOwn(data, 'detail')) return unexpected
  if (status === 422) return validationResult(data.detail)
  if (status === 409 && data.detail === 'An account with this email already exists.') {
    return {
      kind: 'invalid', errors: { email: 'An account with this email already exists.' },
      message: 'An account with this email already exists.',
    }
  }
  if (status === 503 && data.detail === 'Registration unavailable. Please try again.') {
    return { kind: 'unavailable', message: 'Registration unavailable. Please try again.' }
  }
  return unexpected
}

export async function registerAccount(details, signal) {
  const controller = new AbortController()
  let timedOut = false
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) cancel()
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, 10000)
  try {
    const response = await fetch('/api/auth/register', {
      method: 'POST', signal: controller.signal,
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json', 'Content-Type': 'application/json',
        'X-GarageGuide-CSRF': '1',
      },
      body: JSON.stringify(details),
    })
    const data = await response.json()
    return registrationResult(response.status, data)
  } catch (error) {
    if (signal?.aborted) return { kind: 'cancelled' }
    if (timedOut) {
      return { kind: 'network', message: 'The request timed out. Your account may already have been created.' }
    }
    if (error instanceof TypeError || error?.name === 'AbortError') {
      return { kind: 'network', message: "We couldn't confirm registration. Check your connection and try again." }
    }
    return unexpected
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

const authenticationUnavailable = {
  kind: 'unavailable', message: "We couldn't confirm your session. Please try again.",
}
const authenticationUnexpected = {
  kind: 'unexpected', message: "We couldn't confirm the request. Please try again.",
}

function isAwareTimestamp(value) {
  return typeof value === 'string' &&
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value) &&
    Number.isFinite(Date.parse(value))
}

function publicSession(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== 2 || !Object.hasOwn(data, 'user') ||
      !Object.hasOwn(data, 'expires_at') || !isPublicAccount(data.user) ||
      data.user.email !== data.user.email.trim().toLowerCase() ||
      !/^[^\s@]+@[^\s@]+$/.test(data.user.email) ||
      !isAwareTimestamp(data.user.created_at) || !isAwareTimestamp(data.expires_at)) return null
  return {
    user: { id: data.user.id, email: data.user.email, created_at: data.user.created_at },
    expires_at: data.expires_at,
  }
}

function authenticationResult(action, status, data) {
  if (status === 200 && action !== 'logout') {
    const session = publicSession(data)
    return session ? { kind: 'success', session } : authenticationUnexpected
  }
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== 1 || !Object.hasOwn(data, 'detail')) return authenticationUnexpected
  if (status === 401 && action === 'login' && data.detail === 'Invalid email or password.') {
    return { kind: 'invalid', message: 'Invalid email or password.', errors: {} }
  }
  if (status === 401 && action === 'session' && data.detail === 'Not authenticated.') {
    return { kind: 'guest' }
  }
  if (status === 422 && action === 'login') {
    const result = validationResult(data.detail)
    if (result.kind !== 'invalid' || Object.keys(result.errors).some((name) =>
      !['email', 'password'].includes(name))) return authenticationUnexpected
    return result
  }
  if (status === 403 && data.detail === 'Request not allowed.') {
    return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  }
  if (status === 503 && data.detail === 'Authentication unavailable. Please try again.') {
    return { kind: 'unavailable', message: 'Authentication unavailable. Please try again.' }
  }
  return authenticationUnexpected
}

async function authenticationRequest(action, details, signal) {
  const controller = new AbortController()
  let timedOut = false
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) cancel()
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, 10000)
  try {
    if (controller.signal.aborted) return { kind: 'cancelled' }
    const mutation = action !== 'session'
    const response = await fetch(`/api/auth/${action}`, {
      method: mutation ? 'POST' : 'GET', credentials: 'same-origin', signal: controller.signal,
      headers: mutation ? {
        Accept: 'application/json', 'Content-Type': 'application/json', 'X-GarageGuide-CSRF': '1',
      } : { Accept: 'application/json' },
      ...(mutation ? { body: JSON.stringify(details) } : {}),
    })
    if (action === 'logout' && response.status === 204) {
      const body = await response.text()
      controller.signal.throwIfAborted()
      return body === '' ? { kind: 'success' } : authenticationUnexpected
    }
    const body = await response.json()
    controller.signal.throwIfAborted()
    return authenticationResult(action, response.status, body)
  } catch (error) {
    if (signal?.aborted) return { kind: 'cancelled' }
    if (timedOut) {
      return {
        kind: 'network', message: 'The request timed out. It may already have completed. Please check before trying again.',
      }
    }
    if (error instanceof TypeError || error?.name === 'AbortError') {
      return { kind: 'network', message: "We couldn't confirm the request. Check your connection and try again." }
    }
    return authenticationUnexpected
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

export function loginAccount(details, signal) {
  return authenticationRequest('login', details, signal)
}

export async function getSession(signal) {
  const result = await authenticationRequest('session', undefined, signal)
  return ['success', 'guest', 'cancelled'].includes(result.kind) ? result : authenticationUnavailable
}

export function logoutAccount(signal) {
  return authenticationRequest('logout', {}, signal)
}

const uncertainVehicle = 'The vehicle may have been created. Check your garage before submitting again.'
const unexpectedVehicle = "We couldn't confirm the vehicle response."

function vehicleResult(method, response, data) {
  const successStatus = method === 'GET' ? 200 : 201
  const unexpected = {
    kind: method === 'POST' ? 'uncertain' : 'unexpected',
    message: `${unexpectedVehicle}${method === 'POST' ? ` ${uncertainVehicle}` : ' Please try again.'}`,
  }
  if (response.status === successStatus) {
    const deadline = parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At'))
    if (!deadline) return unexpected
    if (method === 'POST') return isPublicVehicle(data) ? { kind: 'success', vehicle: data, deadline } : unexpected
    if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).length !== 1 ||
        !Object.hasOwn(data, 'vehicles') || !Array.isArray(data.vehicles) || !data.vehicles.every(isPublicVehicle) ||
        new Set(data.vehicles.map((vehicle) => vehicle.id)).size !== data.vehicles.length) return unexpected
    return { kind: 'success', vehicles: data.vehicles, deadline }
  }
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== 1 || !Object.hasOwn(data, 'detail')) return unexpected
  if (response.status === 422 && method === 'POST') {
    const errors = parseVehicleErrors(data.detail)
    return errors ? { kind: 'invalid', errors, message: 'Check your details and try again.' } : unexpected
  }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') {
    return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') {
    return { kind: 'authentication-unavailable', message: "We couldn't confirm your session. Please try again." }
  }
  if (response.status === 503 && data.detail === 'Vehicles unavailable. Please try again.') {
    return { kind: 'unavailable', message: method === 'POST' ? `Vehicle creation is unavailable. ${uncertainVehicle}` : 'Your garage is unavailable. Please try again.' }
  }
  if (response.status === 500 && data.detail === 'Internal server error') {
    return { kind: 'unexpected', message: method === 'POST' ? `Vehicle creation was not confirmed. ${uncertainVehicle}` : 'Your garage could not be loaded. Please try again.' }
  }
  return unexpected
}

export const uncertainVehicleUpdate = 'The update may have completed. Reload this vehicle and check its current values before submitting again.'

function profileResult(method, response, data, vehicleId, submitted) {
  const mutation = method === 'PATCH'
  const unexpected = {
    kind: mutation ? 'uncertain' : 'unexpected', uncertain: mutation,
    message: mutation ? uncertainVehicleUpdate : "We couldn't confirm the vehicle response. Please try again.",
  }
  if (response.status === 200) {
    const deadline = parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At'))
    return isPublicVehicle(data) && String(data.id) === vehicleId && deadline
      ? { kind: 'success', vehicle: data, deadline } : unexpected
  }
  if (response.status === 409 && mutation) {
    const confirmation = parseReadingConfirmation(data, submitted)
    return confirmation ? {
      kind: confirmation.fields.length ? 'confirmation-required' : 'reload-required', ...confirmation,
      message: confirmation.fields.length ? 'Review and confirm the reading changes.' : 'The readings changed. Reload this vehicle and review its current values before saving.',
    } : unexpected
  }
  if (!data || typeof data !== 'object' || Array.isArray(data) ||
      Object.keys(data).length !== 1 || !Object.hasOwn(data, 'detail')) return unexpected
  if (response.status === 422) {
    const errors = parseVehicleErrors(data.detail, { patch: true })
    if (!mutation && (!errors || data.detail.some((entry) =>
      entry.loc.length !== 2 || entry.loc[0] !== 'path' || entry.loc[1] !== 'vehicle_id'))) return unexpected
    return errors ? { kind: 'invalid', errors, message: 'Check your details and try again.' } : unexpected
  }
  if (response.status === 404 && data.detail === 'Vehicle not found.') return { kind: 'not-found', message: 'Vehicle not found.' }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') {
    return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') {
    return { kind: 'authentication-unavailable', message: "We couldn't confirm your session. Please try again." }
  }
  if (response.status === 503 && data.detail === 'Vehicles unavailable. Please try again.') {
    return { kind: 'unavailable', uncertain: mutation, message: mutation ? uncertainVehicleUpdate : 'This vehicle is unavailable. Please try again.' }
  }
  if (response.status === 500 && data.detail === 'Internal server error') return unexpected
  return unexpected
}

async function vehicleRequest(method, details, signal, vehicleId = null) {
  const controller = new AbortController()
  let timedOut = false
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) cancel()
  const timer = setTimeout(() => { timedOut = true; controller.abort() }, 10000)
  try {
    if (controller.signal.aborted) return { kind: 'cancelled' }
    const response = await fetch(vehicleId === null ? '/api/vehicles' : `/api/vehicles/${vehicleId}`, {
      method, credentials: 'same-origin', signal: controller.signal,
      headers: method === 'GET' ? { Accept: 'application/json' } : {
        Accept: 'application/json', 'Content-Type': 'application/json', 'X-GarageGuide-CSRF': '1',
      },
      ...(method === 'POST' || method === 'PATCH' ? { body: JSON.stringify(details) } : {}),
    })
    const data = await response.json()
    controller.signal.throwIfAborted()
    return vehicleId === null ? vehicleResult(method, response, data) : profileResult(method, response, data, vehicleId, details)
  } catch (error) {
    if (signal?.aborted) return { kind: 'cancelled' }
    if (vehicleId !== null) {
      const mutation = method === 'PATCH'
      return {
        kind: timedOut || error instanceof TypeError || error?.name === 'AbortError' ? 'network' : mutation ? 'uncertain' : 'unexpected',
        uncertain: mutation, message: mutation ? uncertainVehicleUpdate : 'This vehicle could not be loaded. Check your connection and try again.',
      }
    }
    if (timedOut || error instanceof TypeError || error?.name === 'AbortError') {
      return { kind: 'network', message: method === 'POST' ? `${timedOut ? 'The request timed out.' : 'Creation could not be confirmed.'} ${uncertainVehicle}` : 'Your garage could not be loaded. Check your connection and try again.' }
    }
    return { kind: method === 'POST' ? 'uncertain' : 'unexpected', message: `${unexpectedVehicle}${method === 'POST' ? ` ${uncertainVehicle}` : ' Please try again.'}` }
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

export function listVehicles(signal) {
  return vehicleRequest('GET', undefined, signal)
}

export function createVehicle(details, signal) {
  const prepared = prepareVehicleInput(details)
  if (prepared.invalid) return Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check your details and try again.' })
  return vehicleRequest('POST', prepared.details, signal)
}

export function getVehicle(vehicleId, signal) {
  if (!isVehicleId(vehicleId)) return Promise.resolve({ kind: 'invalid', errors: { vehicle_id: vehicleIdMessage }, message: 'Check the vehicle ID.' })
  return vehicleRequest('GET', undefined, signal, vehicleId)
}

export function updateVehicle(vehicleId, current, values, confirmation, signal) {
  if (!isVehicleId(vehicleId)) return Promise.resolve({ kind: 'invalid', errors: { vehicle_id: vehicleIdMessage }, message: 'Check the vehicle ID.' })
  if (!isPublicVehicle(current) || String(current.id) !== vehicleId) {
    return Promise.resolve({ kind: 'reload-required', message: 'Reload this vehicle before saving.' })
  }
  const prepared = prepareVehiclePatch(current, values, confirmation)
  if (prepared.invalid) return Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check your details and try again.' })
  if (prepared.unchanged) return Promise.resolve({ kind: 'unchanged', message: 'No changes to save.' })
  return vehicleRequest('PATCH', prepared.details, signal, vehicleId)
}

export const uncertainServiceMessages = {
  create: 'Creation may have completed. Reload this vehicle’s history and inspect the date, type, description, readings, and cost. An absent entry does not prove failure; the original request may still finish. Resubmitting can create a duplicate.',
  update: 'The edit may have completed. Reload the service record and inspect the saved values before editing again. Reloading discards your draft.',
  remove: 'Removal may have completed. Reload the record or history before trying again. A later not-found response proves only that the record is currently absent, not which request removed it.',
}
const serviceUnexpected = (operation) => ({
  kind: Object.hasOwn(uncertainServiceMessages, operation) ? 'uncertain' : 'unexpected',
  uncertain: Object.hasOwn(uncertainServiceMessages, operation),
  message: uncertainServiceMessages[operation] ?? 'Service history could not be loaded. Please try again.',
})

function serviceResult(operation, response, data, vehicleId, serviceId) {
  const unexpected = serviceUnexpected(operation)
  if (response.status === (operation === 'create' ? 201 : 200)) {
    const deadline = parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At'))
    if (!deadline) return unexpected
    if (operation === 'list') {
      if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).length !== 2 ||
          !Object.hasOwn(data, 'vehicle_id') || String(data.vehicle_id) !== vehicleId || !Number.isInteger(data.vehicle_id) ||
          !Array.isArray(data.services) || !data.services.every((record) => isPublicService(record) && String(record.vehicle_id) === vehicleId) ||
          new Set(data.services.map((record) => record.id)).size !== data.services.length) return unexpected
      return { kind: 'success', services: data.services, deadline }
    }
    if (operation === 'remove') {
      return data && typeof data === 'object' && !Array.isArray(data) && Object.keys(data).length === 3 &&
        Number.isInteger(data.id) && String(data.id) === serviceId && Number.isInteger(data.vehicle_id) &&
        String(data.vehicle_id) === vehicleId && data.deleted === true
        ? { kind: 'success', removed: data, deadline } : unexpected
    }
    return isPublicService(data) && String(data.vehicle_id) === vehicleId && (serviceId === null || String(data.id) === serviceId)
      ? { kind: 'success', record: data, deadline } : unexpected
  }
  if (!data || typeof data !== 'object' || Array.isArray(data) || Object.keys(data).length !== 1 || !Object.hasOwn(data, 'detail')) return unexpected
  if (response.status === 422) {
    const errors = parseServiceErrors(data.detail, operation)
    return errors ? { kind: 'invalid', errors, message: 'Check the highlighted fields.' } : unexpected
  }
  const missing = serviceId === null ? 'Vehicle not found.' : 'Service record not found.'
  if (response.status === 404 && data.detail === missing) return { kind: 'not-found', message: missing }
  if (response.status === 409 && ((operation === 'update' && data.detail === 'Service record is linked to maintenance completion and cannot be changed.') ||
      (operation === 'remove' && data.detail === 'Service record has linked data and cannot be removed.'))) {
    return { kind: 'conflict', message: operation === 'update'
      ? 'Service record is linked to maintenance completion and cannot be changed.' : 'Service record has linked data and cannot be removed.' }
  }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') return { kind: 'authentication-unavailable', message: "We couldn't confirm your session. Please try again." }
  if (response.status === 503 && data.detail === 'Service history unavailable. Please try again.') return {
    kind: 'unavailable', uncertain: unexpected.uncertain, message: unexpected.uncertain ? unexpected.message : 'Service history unavailable. Please try again.',
  }
  return unexpected
}

async function serviceRequest(operation, vehicleId, serviceId, details, signal) {
  if (!isVehicleId(vehicleId) || (serviceId !== null && !isServiceId(serviceId))) return {
    kind: 'invalid', errors: !isVehicleId(vehicleId) ? { vehicle_id: vehicleIdMessage } : { service_id: serviceIdMessage }, message: 'Check the record address.',
  }
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) cancel()
  const timer = setTimeout(cancel, 10000)
  const method = { list: 'GET', detail: 'GET', create: 'POST', update: 'PATCH', remove: 'DELETE' }[operation]
  const mutation = method !== 'GET'
  let dispatched = false
  try {
    if (controller.signal.aborted) return { kind: 'cancelled' }
    dispatched = true
    const response = await fetch(`/api/vehicles/${vehicleId}/services${serviceId === null ? '' : `/${serviceId}`}`, {
      method, credentials: 'same-origin', signal: controller.signal,
      headers: mutation ? { Accept: 'application/json', 'Content-Type': 'application/json', 'X-GarageGuide-CSRF': '1' } : { Accept: 'application/json' },
      ...(mutation ? { body: JSON.stringify(details) } : {}),
    })
    const data = await response.json()
    controller.signal.throwIfAborted()
    return serviceResult(operation, response, data, vehicleId, serviceId)
  } catch {
    if (mutation && dispatched) return serviceUnexpected(operation)
    return signal?.aborted ? { kind: 'cancelled' } : { kind: 'network', message: 'Service history could not be loaded. Check your connection and try again.' }
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

export const listServices = (vehicleId, signal) => serviceRequest('list', vehicleId, null, undefined, signal)
export const getService = (vehicleId, serviceId, signal) => serviceRequest('detail', vehicleId, serviceId, undefined, signal)
export function createService(vehicleId, values, signal) {
  const prepared = prepareServiceInput(values)
  return prepared.invalid ? Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check the highlighted fields.' })
    : serviceRequest('create', vehicleId, null, prepared.details, signal)
}
export function updateService(vehicleId, serviceId, current, values, signal) {
  if (!isPublicService(current) || String(current.id) !== serviceId || String(current.vehicle_id) !== vehicleId) return Promise.resolve({ kind: 'reload-required', message: 'Reload this record before saving.' })
  const prepared = prepareServiceInput(values, current)
  if (prepared.invalid) return Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check the highlighted fields.' })
  if (prepared.unchanged) return Promise.resolve({ kind: 'unchanged', message: 'No changes to save.' })
  return serviceRequest('update', vehicleId, serviceId, prepared.details, signal)
}
export function removeService(vehicleId, serviceId, confirmed, signal) {
  if (confirmed !== true) return Promise.resolve({ kind: 'invalid', errors: { confirm_removal: 'Confirm removal with true.' }, message: 'Confirm removal first.' })
  return serviceRequest('remove', vehicleId, serviceId, { confirm_removal: true }, signal)
}

export const uncertainPartMessages = {
  add: 'The part may have been added. Reload and inspect the saved name, part number, manufacturer, quantity, and notes. An absent entry does not prove failure; the original request may still finish. Resubmitting can create a duplicate.',
  remove: 'Removal may have completed. Reload and inspect the parts before trying again. A later not-found response shows only current absence, not which request removed it.',
}
const partFailure = (operation) => ({ kind: Object.hasOwn(uncertainPartMessages, operation) ? 'uncertain' : 'unexpected',
  uncertain: Object.hasOwn(uncertainPartMessages, operation),
  message: uncertainPartMessages[operation] ?? 'Service parts could not be loaded. Please try again.' })

function partResult(operation, response, data, vehicleId, serviceId, snapshotId, details) {
  const failure = partFailure(operation)
  if (response.status === (operation === 'add' ? 201 : 200)) {
    const deadline = parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At'))
    if (operation === 'list' && isPartList(data, vehicleId, serviceId)) return { kind: 'success', parts: data.parts, deadline }
    if (operation === 'lookup' && isCatalogPreview(data) && data.manufacturer === details.manufacturer && data.part_number === details.part_number) return { kind: 'success', preview: data, deadline }
    if (operation === 'add' && matchesPartInput(data, details) && String(data.service_record_id) === serviceId) return { kind: 'success', part: data, deadline }
    if (operation === 'remove' && isPartRemoval(data, serviceId, snapshotId)) return { kind: 'success', removed: data, deadline }
    return failure
  }
  if (!exactPartShape(data, ['detail'])) return failure
  if (response.status === 422) {
    const errors = parsePartErrors(data.detail)
    return errors ? { kind: 'invalid', errors, message: 'Check the highlighted fields.' } : failure
  }
  if (response.status === 404) {
    if (['Vehicle not found.', 'Service record not found.'].includes(data.detail)) return { kind: 'not-found', message: data.detail }
    if (operation === 'lookup' && data.detail === catalogMissingMessage) return { kind: 'catalog-missing', message: catalogMissingMessage }
    if (operation === 'remove' && data.detail === 'Part snapshot not found.') return { kind: 'snapshot-missing', message: 'This snapshot is currently absent. Reload and inspect the saved parts.' }
  }
  if (response.status === 409 && operation === 'add' && details.source === 'catalog' && data.detail === catalogConflictMessage) return { kind: 'stale-preview', message: catalogConflictMessage }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') return { kind: 'authentication-unavailable', message: "We couldn't confirm your session. Please try again." }
  if (response.status === 503 && data.detail === 'Service parts unavailable. Please try again.') return { kind: 'unavailable', uncertain: failure.uncertain,
    message: failure.uncertain ? failure.message : 'Service parts unavailable. Please try again.' }
  return failure
}

async function partRequest(operation, vehicleId, serviceId, snapshotId, details, signal) {
  if (!isVehicleId(vehicleId) || !isServiceId(serviceId) || (operation === 'remove' && !isServicePartId(snapshotId))) return {
    kind: 'invalid', errors: !isVehicleId(vehicleId) ? { vehicle_id: vehicleIdMessage } :
      !isServiceId(serviceId) ? { service_id: serviceIdMessage } : { snapshot_id: snapshotIdMessage }, message: 'Check the record address.',
  }
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  if (signal?.aborted) cancel()
  const timer = setTimeout(cancel, 10000)
  const method = { list: 'GET', lookup: 'POST', add: 'POST', remove: 'DELETE' }[operation]
  const write = operation === 'add' || operation === 'remove'
  let dispatched = false
  try {
    if (controller.signal.aborted) return { kind: 'cancelled' }
    dispatched = true
    const response = await fetch(`/api/vehicles/${vehicleId}/services/${serviceId}/parts${operation === 'lookup' ? '/lookup' : operation === 'remove' ? `/${snapshotId}` : ''}`, {
      method, credentials: 'same-origin', signal: controller.signal,
      headers: method === 'GET' ? { Accept: 'application/json' } :
        { Accept: 'application/json', 'Content-Type': 'application/json', 'X-GarageGuide-CSRF': '1' },
      ...(method !== 'GET' ? { body: JSON.stringify(details) } : {}),
    })
    const data = await response.json()
    controller.signal.throwIfAborted()
    return partResult(operation, response, data, vehicleId, serviceId, snapshotId, details)
  } catch (error) {
    if (write && dispatched) return partFailure(operation)
    if (signal?.aborted) return { kind: 'cancelled' }
    return error instanceof TypeError || error?.name === 'AbortError'
      ? { kind: 'network', message: 'Service parts could not be loaded. Check your connection and try again.' } : partFailure(operation)
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

export const listServiceParts = (vehicleId, serviceId, signal) => partRequest('list', vehicleId, serviceId, undefined, undefined, signal)
export function lookupServicePart(vehicleId, serviceId, values, signal) {
  const prepared = preparePartLookup(values)
  return prepared.invalid ? Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check the highlighted fields.' })
    : partRequest('lookup', vehicleId, serviceId, undefined, prepared.details, signal)
}
export function addServicePart(vehicleId, serviceId, values, signal) {
  const prepared = preparePartInput(values)
  return prepared.invalid ? Promise.resolve({ kind: 'invalid', errors: prepared.errors, message: 'Check the highlighted fields.' })
    : partRequest('add', vehicleId, serviceId, undefined, prepared.details, signal)
}
export function removeServicePart(vehicleId, serviceId, snapshotId, confirmed, signal) {
  if (confirmed !== true) return Promise.resolve({ kind: 'invalid', errors: { confirm_removal: partMessages.confirm_removal }, message: 'Confirm removal first.' })
  return partRequest('remove', vehicleId, serviceId, snapshotId, { confirm_removal: true }, signal)
}

export const uncertainScheduleSave = 'The save may have completed. Reload and inspect the saved schedules before trying again. If a new task is absent, the original request may still finish. Submitting again can create a duplicate.'

const scheduleFailure = (mutation) => mutation
  ? { kind: 'uncertain', message: uncertainScheduleSave }
  : { kind: 'unexpected', message: "We couldn't load the maintenance schedules. Please try again." }

function scheduleResult(method, response, data, vehicleId, scheduleId, statusSnapshot) {
  const mutation = method !== 'GET'
  const failure = scheduleFailure(mutation)
  if (response.status === (method === 'POST' ? 201 : 200)) {
    const deadline = parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At'))
    if (statusSnapshot) {
      return isMaintenanceStatusSnapshot(data, vehicleId) ? { kind: 'success', snapshot: data, deadline } : failure
    }
    if (!mutation) {
      return exactScheduleShape(data, ['vehicle_id', 'schedules']) && Number.isInteger(data.vehicle_id) &&
        String(data.vehicle_id) === vehicleId && isOwnedScheduleList(data.schedules, vehicleId)
        ? { kind: 'success', schedules: data.schedules, deadline } : failure
    }
    return isPublicSchedule(data) && String(data.vehicle_id) === vehicleId &&
      (method === 'POST' || String(data.id) === scheduleId)
      ? { kind: 'success', schedule: data, deadline } : failure
  }
  if (response.status === 409 && mutation) {
    const matches = parseScheduleConflict(data, vehicleId, scheduleId)
    return matches ? { kind: 'duplicate', matches, message: duplicateScheduleMessage } : failure
  }
  if (!exactScheduleShape(data, ['detail'])) return failure
  if (response.status === 422) {
    const errors = parseScheduleErrors(data.detail, mutation)
    return errors ? { kind: 'invalid', errors, message: 'Check the highlighted fields and try again.' } : failure
  }
  const missing = method === 'PATCH' ? 'Maintenance schedule not found.' : 'Vehicle not found.'
  if (response.status === 404 && data.detail === missing) return { kind: 'not-found', message: missing }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') {
    return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') return { kind: 'authentication-unavailable' }
  if (response.status === 503 && data.detail === 'Maintenance schedules unavailable. Please try again.') {
    return mutation ? failure : { kind: 'unavailable', message: data.detail }
  }
  return failure
}

async function maintenanceRequest(url, method, details, signal, interpret, failure) {
  if (signal?.aborted) return { kind: 'cancelled' }
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal?.addEventListener('abort', cancel, { once: true })
  const timer = setTimeout(cancel, 10000)
  const mutation = method !== 'GET'
  try {
    const response = await fetch(url, {
      method, credentials: 'same-origin', signal: controller.signal,
      headers: mutation ? { Accept: 'application/json', 'Content-Type': 'application/json', 'X-GarageGuide-CSRF': '1' } :
        { Accept: 'application/json' },
      ...(mutation ? { body: JSON.stringify(details) } : {}),
    })
    const data = await response.json()
    controller.signal.throwIfAborted()
    return interpret(response, data)
  } catch {
    return signal?.aborted ? { kind: 'cancelled' } : failure
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', cancel)
  }
}

function scheduleRequest(method, vehicleId, scheduleId, details, signal, statusSnapshot = false) {
  if (!isVehicleId(vehicleId) || (method === 'PATCH' && !isVehicleId(scheduleId))) return Promise.resolve({
    kind: 'invalid', message: !isVehicleId(vehicleId) ? vehicleIdMessage : scheduleIdMessage,
  })
  const path = `/api/vehicles/${vehicleId}/maintenance-schedules`
  const url = statusSnapshot ? `${path}/status` : method === 'PATCH' ? `${path}/${scheduleId}` : path
  return maintenanceRequest(url, method, details, signal,
    (response, data) => scheduleResult(method, response, data, vehicleId, scheduleId, statusSnapshot),
    scheduleFailure(method !== 'GET'))
}

export const listMaintenanceSchedules = (vehicleId, signal) => scheduleRequest('GET', vehicleId, null, undefined, signal)
export const getMaintenanceStatus = (vehicleId, signal) => scheduleRequest('GET', vehicleId, null, undefined, signal, true)
export const createMaintenanceSchedule = (vehicleId, details, signal) => scheduleRequest('POST', vehicleId, null, details, signal)
export const updateMaintenanceSchedule = (vehicleId, scheduleId, details, signal) => scheduleRequest('PATCH', vehicleId, scheduleId, details, signal)

export const uncertainMaintenanceCompletion = 'The completion may have saved. Reload the schedules and inspect their linked services before trying again. If you recorded a new service, also check Service history. Recording it again can create a duplicate even if it is absent after a reload.'
export const uncertainMaintenanceUnlink = 'The unlink may have completed. Reload the schedules and inspect their linked services before trying again. An absent link only shows it is no longer there.'
const completionFields = {
  schedule_ids: 'Choose one or more distinct schedules.',
  service_record_id: 'Choose a saved service.',
  confirm_removal: 'Confirm removal with true.',
}
const invalidCompletion = (errors = {}) => ({ kind: 'invalid', errors, message: 'Check the completion details and try again.' })
const numericId = (value) => Number.isInteger(value) && isVehicleId(String(value))

function completionErrors(details) {
  if (!Array.isArray(details) || !details.length) return null
  const errors = {}
  for (const entry of details) {
    if (!exactScheduleShape(entry, ['loc', 'msg', 'type']) || !Array.isArray(entry.loc) || typeof entry.msg !== 'string' ||
        !['value_error', 'missing', 'extra_forbidden', 'json_invalid', 'model_type', 'model_attributes_type'].includes(entry.type)) return null
    const [where, field, nested] = entry.loc
    if (where === 'path' && entry.loc.length === 2 && ['vehicle_id', 'completion_id'].includes(field)) continue
    if (where !== 'body') return null
    if (entry.loc.length === 1) continue
    if (entry.loc.length === 2 && Object.hasOwn(completionFields, field)) errors[field] = completionFields[field]
    else if (entry.loc.length === 3 && field === 'service' && serviceFields.includes(nested)) errors[nested] = serviceMessages[nested]
    else if (entry.loc.length !== 2 || field !== 'service') return null
  }
  return errors
}

function confirmedCompletion(data, vehicleId, request) {
  if (!exactScheduleShape(data, ['service', 'completions']) || !isPublicService(data.service) ||
      String(data.service.vehicle_id) !== vehicleId || !Array.isArray(data.completions) ||
      data.completions.length !== request.schedule_ids.length ||
      (request.service_record_id !== undefined && data.service.id !== request.service_record_id) ||
      (request.service && serviceFields.some((field) => data.service[field] !== (request.service[field] ?? null)))) return false
  const expected = [...request.schedule_ids].sort((left, right) => left - right)
  return data.completions.every((link, index) => exactScheduleShape(link, ['id', 'schedule_id', 'service_record_id']) &&
    numericId(link.id) && link.schedule_id === expected[index] && link.service_record_id === data.service.id) &&
    new Set(data.completions.map((link) => link.id)).size === expected.length
}

function completionResult(response, data, vehicleId, linkId, details, failure) {
  if (response.status === (linkId === null ? 201 : 200)) {
    const matches = linkId === null ? confirmedCompletion(data, vehicleId, details)
      : exactScheduleShape(data, ['id', 'deleted']) && numericId(data.id) && String(data.id) === linkId && data.deleted === true
    return matches ? { kind: 'success', deadline: parseSessionDeadline(response.headers.get('X-GarageGuide-Session-Expires-At')) } : failure
  }
  if (!exactScheduleShape(data, ['detail'])) return failure
  if (response.status === 422) {
    const errors = completionErrors(data.detail)
    return errors ? invalidCompletion(errors) : failure
  }
  if (response.status === 401 && data.detail === 'Not authenticated.') return { kind: 'guest' }
  if (response.status === 403 && data.detail === 'Request not allowed.') {
    return { kind: 'forbidden', message: 'The request was not accepted. Refresh the page and try again.' }
  }
  if (response.status === 503 && data.detail === 'Authentication unavailable. Please try again.') return { kind: 'authentication-unavailable' }
  if (response.status === 404 && data.detail === 'Maintenance completion target not found.') {
    return { kind: 'not-found', message: 'The selected service, schedule, or link is unavailable. Reload and inspect the schedules.' }
  }
  if (linkId === null && response.status === 409 && data.detail === 'A selected schedule is already linked to this service.') {
    return { kind: 'conflict', message: 'A selected schedule is already linked to this service. Review your selection.' }
  }
  return failure
}

function completionRequest(vehicleId, linkId, details, signal) {
  const path = `/api/vehicles/${vehicleId}/maintenance-completions`
  const failure = { kind: 'uncertain', message: linkId === null ? uncertainMaintenanceCompletion : uncertainMaintenanceUnlink }
  return maintenanceRequest(linkId === null ? path : `${path}/${linkId}`, linkId === null ? 'POST' : 'DELETE', details, signal,
    (response, data) => completionResult(response, data, vehicleId, linkId, details, failure), failure)
}

export function completeMaintenance(vehicleId, values, signal) {
  if (!isVehicleId(vehicleId)) return Promise.resolve(invalidCompletion())
  const scheduleIds = values?.schedule_ids
  if (!Array.isArray(scheduleIds) || !scheduleIds.length || !scheduleIds.every(numericId) ||
      new Set(scheduleIds).size !== scheduleIds.length) return Promise.resolve(invalidCompletion({ schedule_ids: completionFields.schedule_ids }))
  if (exactScheduleShape(values, ['schedule_ids', 'service_record_id'])) {
    if (!numericId(values.service_record_id)) return Promise.resolve(invalidCompletion({ service_record_id: completionFields.service_record_id }))
    return completionRequest(vehicleId, null, values, signal)
  }
  if (!exactScheduleShape(values, ['schedule_ids', 'service'])) return Promise.resolve(invalidCompletion())
  const prepared = prepareServiceInput(values.service)
  return prepared.invalid ? Promise.resolve(invalidCompletion(prepared.errors))
    : completionRequest(vehicleId, null, { schedule_ids: scheduleIds, service: prepared.details }, signal)
}

export function unlinkMaintenance(vehicleId, linkId, confirmed, signal) {
  if (!isVehicleId(vehicleId) || !isVehicleId(linkId) || confirmed !== true) return Promise.resolve(invalidCompletion())
  return completionRequest(vehicleId, linkId, { confirm_removal: true }, signal)
}
