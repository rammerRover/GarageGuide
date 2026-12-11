import { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import ServiceFields from './ServiceFields.jsx'
import { serviceFields } from './serviceValidation.js'

export function CompletionForm({ state, store, opener }) {
  const { completion, pending, statusSnapshot, uncertain } = state
  const { errors, source, services, serviceId, scheduleIds, listMessage } = completion
  const heading = useRef(null)
  const firstSchedule = useRef(null)
  const savedService = useRef(null)
  const inputs = useRef({})
  useEffect(() => { heading.current?.focus() }, [])
  useEffect(() => {
    if (pending) return
    const field = serviceFields.find((name) => errors[name])
    const target = errors.schedule_ids ? firstSchedule.current
      : errors.service_record_id ? savedService.current : inputs.current[field]
    target?.focus()
  }, [errors, pending])

  return <form noValidate aria-labelledby="completion-form-title" className="registration schedule-form"
    onSubmit={(event) => { event.preventDefault(); void store.submitCompletion() }}>
    <h2 id="completion-form-title" ref={heading} tabIndex={-1}>Complete maintenance</h2>
    <p>Record the work once, even when it completes more than one task.</p>
    <fieldset disabled={pending || uncertain || !statusSnapshot}>
      <legend>Choose schedules</legend>
      {state.schedules.map((schedule, index) => <label key={schedule.id} className="completion-choice">
        <input type="checkbox" checked={scheduleIds.includes(schedule.id)}
          ref={index === 0 ? firstSchedule : undefined} aria-invalid={Boolean(errors.schedule_ids)}
          aria-describedby={errors.schedule_ids ? 'completion-schedules-error' : undefined}
          onChange={(event) => store.selectCompletionSchedule(schedule.id, event.target.checked)} />
        <span>{schedule.name} (task {schedule.id})</span>
      </label>)}
      {errors.schedule_ids && <p className="field-error" id="completion-schedules-error">{errors.schedule_ids}</p>}
      <fieldset>
        <legend>Service record</legend>
        {['existing', 'new'].map((mode) => <label key={mode} className="completion-choice">
          <input name="completion-source" type="radio" checked={source === mode}
            onChange={() => store.chooseCompletionSource(mode)} />
          <span>{mode === 'existing' ? 'Use a saved service' : 'Record a new service'}</span>
        </label>)}
      </fieldset>
      {source === 'existing' ? <div className="form-field">
        {services?.length > 0 && <>
          <label htmlFor="completion-saved-service">Saved service</label>
          <select id="completion-saved-service" ref={savedService} value={serviceId}
            aria-invalid={Boolean(errors.service_record_id)}
            aria-describedby={errors.service_record_id ? 'completion-saved-service-error' : undefined}
            onChange={(event) => store.chooseCompletionService(event.target.value)}>
            <option value="">Choose a service</option>
            {services.map((service) => <option value={service.id} key={service.id}>
              {service.service_date} — {service.description}
            </option>)}
          </select>
        </>}
        {services?.length === 0 && <p>No saved services for this vehicle. Choose Record a new service to continue.</p>}
        {listMessage && <div role="status" aria-atomic="true">
          <p>{listMessage} You can still record a new service.</p>
          <button type="button" onClick={() => { void store.retryServices() }}>Retry saved services</button>
        </div>}
        {errors.service_record_id && <p id="completion-saved-service-error" className="field-error">{errors.service_record_id}</p>}
      </div> : <ServiceFields prefix="completion-service" state={completion} store={{ edit: store.editService }} inputs={inputs} />}
      <div className="profile-actions">
        <button type="submit" disabled={source === 'existing' && !services?.length}>Save completion</button>
      </div>
    </fieldset>
    <button type="button" disabled={pending || uncertain} onClick={() => {
      if (store.cancelCompletion()) requestAnimationFrame(() => opener.current?.focus())
    }}>Cancel completion</button>
  </form>
}

function LinkedService({ link, schedule, state, store }) {
  const confirmation = useRef(null)
  const trigger = useRef(null)
  const confirming = state.unlinkTarget === link.id && !state.uncertain
  useEffect(() => {
    if (confirming) confirmation.current?.focus()
  }, [confirming])
  return <li>
    <Link to={`/vehicles/${schedule.vehicle_id}/services/${link.service_record_id}`}>Service on {link.service_date} (#{link.service_record_id})</Link>
    <div className="profile-actions">
      <button type="button" ref={trigger} disabled={state.pending || state.uncertain}
        aria-label={`Unlink service ${link.service_record_id} from ${schedule.name}`}
        aria-expanded={confirming} onClick={() => store.beginUnlink(link.id)}>Unlink</button>
    </div>
    {confirming && <div role="group" aria-label="Confirm unlink" className="session-panel">
      <p ref={confirmation} tabIndex={-1}>Unlinking can change this task’s next due point. The service and its other links will remain.</p>
      <div className="profile-actions">
        <button type="button" disabled={state.pending} onClick={() => { void store.confirmUnlink() }}>Confirm unlink</button>
        <button type="button" disabled={state.pending} onClick={() => {
          if (store.cancelUnlink()) trigger.current?.focus()
        }}>Cancel unlink</button>
      </div>
    </div>}
  </li>
}

export function LinkedServices({ entry, state, store }) {
  if (!entry.linked_services?.length) return null
  return <section aria-labelledby={`completion-links-${entry.schedule.id}`} className="schedule-status">
    <h4 id={`completion-links-${entry.schedule.id}`}>Linked services</h4>
    <ul>{entry.linked_services.map((link) =>
      <LinkedService key={link.id} link={link} schedule={entry.schedule} state={state} store={store} />)}</ul>
  </section>
}
