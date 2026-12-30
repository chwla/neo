import { useCallback, useEffect, useMemo, useState } from "react";

import { Modal } from "./App.jsx";
import { api } from "./api.js";
import Icon from "./WorkspaceIcon.jsx";
import "./calendar.css";

const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const REMINDER_PRESETS = [
  [0, "At start"],
  [5, "5 minutes before"],
  [15, "15 minutes before"],
  [30, "30 minutes before"],
  [60, "1 hour before"],
  [1440, "1 day before"],
];

/** What "every 2" counts, for each way an event can repeat. */
const REPEAT_UNIT = { daily: "days", weekly: "weeks", monthly: "months" };

function pad(value) {
  return String(value).padStart(2, "0");
}

function dateKey(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function toLocalInputValue(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${dateKey(date)}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalInputValue(value) {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const offsetMinutes = -date.getTimezoneOffset();
  const sign = offsetMinutes >= 0 ? "+" : "-";
  const offsetHours = pad(Math.floor(Math.abs(offsetMinutes) / 60));
  const offsetRemainder = pad(Math.abs(offsetMinutes) % 60);
  return `${dateKey(date)}T${pad(date.getHours())}:${pad(date.getMinutes())}:00${sign}${offsetHours}:${offsetRemainder}`;
}

function startOfMonth(date) {
  return new Date(date.getFullYear(), date.getMonth(), 1);
}

function addMonths(date, count) {
  return new Date(date.getFullYear(), date.getMonth() + count, 1);
}

function buildMonthGrid(monthCursor) {
  const first = startOfMonth(monthCursor);
  // Monday-start weeks, matching the backend's 0=Monday `by_weekday` convention.
  const leadingDays = (first.getDay() + 6) % 7;
  const gridStart = new Date(first.getFullYear(), first.getMonth(), 1 - leadingDays);
  return Array.from({ length: 42 }, (_, index) => {
    const day = new Date(gridStart);
    day.setDate(gridStart.getDate() + index);
    return day;
  });
}

function emptyDraft(defaultStart) {
  return {
    title: "",
    description: "",
    location: "",
    start_at: defaultStart ? toLocalInputValue(defaultStart.toISOString()) : "",
    end_at: "",
    all_day: false,
    repeats: "none",
    interval: 1,
    by_weekday: [],
    ends: "never",
    until: "",
    count: 10,
    reminders: [],
  };
}

function toDraft(event) {
  if (!event) return emptyDraft();
  const recurrence = event.recurrence || null;
  return {
    title: event.title || "",
    description: event.description || "",
    location: event.location || "",
    start_at: toLocalInputValue(event.start_at),
    end_at: event.end_at ? toLocalInputValue(event.end_at) : "",
    all_day: Boolean(event.all_day),
    repeats: recurrence?.freq || "none",
    interval: recurrence?.interval || 1,
    by_weekday: recurrence?.by_weekday || [],
    ends: recurrence?.until ? "on" : recurrence?.count ? "after" : "never",
    until: (recurrence?.until || "").slice(0, 10),
    count: recurrence?.count || 10,
    skip: recurrence?.skip || null,
    reminders: event.reminder_minutes_before || [],
  };
}

function buildPayload(draft) {
  const start_at = fromLocalInputValue(draft.start_at);
  if (!start_at) {
    throw new Error("Choose when it starts.");
  }
  let recurrence = null;
  if (draft.repeats !== "none") {
    recurrence = {
      freq: draft.repeats,
      interval: Math.max(1, Number(draft.interval) || 1),
      by_weekday:
        draft.repeats === "weekly" && draft.by_weekday.length ? draft.by_weekday : null,
      until: draft.ends === "on" && draft.until ? draft.until : null,
      count: draft.ends === "after" ? Math.max(1, Number(draft.count) || 1) : null,
      // The dates taken out of it stay out.
      skip: draft.skip,
    };
  }
  return {
    title: draft.title.trim(),
    description: draft.description,
    location: draft.location,
    start_at,
    end_at: draft.end_at ? fromLocalInputValue(draft.end_at) : null,
    all_day: draft.all_day,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
    recurrence,
    reminder_minutes_before: draft.reminders,
  };
}

function formatMonthLabel(date) {
  return date.toLocaleDateString([], { month: "long", year: "numeric" });
}

function formatEventTime(occurrence) {
  if (occurrence.all_day) return "All day";
  const date = new Date(occurrence.occurrence_start);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function dayAt(key) {
  return new Date(`${key}T00:00:00`);
}

function formatDay(key) {
  return dayAt(key).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
}

/** A day in the list of what comes next: "Tomorrow" is easier than a date. */
function formatComingDay(key) {
  const tomorrow = new Date();
  tomorrow.setDate(tomorrow.getDate() + 1);
  if (key === dateKey(new Date())) return "Today";
  if (key === dateKey(tomorrow)) return "Tomorrow";
  return dayAt(key).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
}

function EventRow({ occurrence, when, time = "", onOpen }) {
  const facts = [
    time,
    occurrence.location,
    occurrence.is_recurring_instance ? "Repeats" : "",
    occurrence.source === "neo" ? "Added by Neo" : "",
  ].filter(Boolean);
  return (
    <li>
      <button type="button" className="cal-event" onClick={() => onOpen(occurrence)}>
        <span className="cal-event-when">{when}</span>
        <span className="cal-event-what">
          <strong>{occurrence.title}</strong>
          {facts.length ? <small>{facts.map((fact) => <span key={fact}>{fact}</span>)}</small> : null}
        </span>
      </button>
    </li>
  );
}

export default function Calendar({ initialEventId = null }) {
  const [monthCursor, setMonthCursor] = useState(() => startOfMonth(new Date()));
  const [occurrences, setOccurrences] = useState([]);
  const [selectedDay, setSelectedDay] = useState(() => dateKey(new Date()));
  const [selectedEvent, setSelectedEvent] = useState(null);
  // Of an event that repeats: the date it was opened on, and whether only that one is meant.
  const [openedOn, setOpenedOn] = useState(null);
  const [only, setOnly] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(() => emptyDraft());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Until the first answer nothing is known, so no day is called empty.
  const [loaded, setLoaded] = useState(false);

  const grid = useMemo(() => buildMonthGrid(monthCursor), [monthCursor]);

  const load = useCallback(async () => {
    const start = grid[0];
    const end = grid[grid.length - 1];
    const rangeEnd = new Date(end.getFullYear(), end.getMonth(), end.getDate() + 1);
    try {
      const data = await api.calendarEventsList(start.toISOString(), rangeEnd.toISOString());
      setOccurrences(data.events || []);
      setLoaded(true);
    } catch (err) {
      setError(err.message || "Could not load your events.");
    }
  }, [grid]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!initialEventId) return;
    api
      .calendarEvent(initialEventId)
      .then((data) => {
        setSelectedEvent(data.event);
        setOpenedOn(null);
        setOnly(false);
        setDraft(toDraft(data.event));
        setEditing(true);
      })
      .catch(() => {});
  }, [initialEventId]);

  const occurrencesByDay = useMemo(() => {
    const map = {};
    for (const occurrence of occurrences) {
      const key = dateKey(new Date(occurrence.occurrence_start));
      (map[key] ||= []).push(occurrence);
    }
    return map;
  }, [occurrences]);

  const dayOccurrences = occurrencesByDay[selectedDay] || [];
  // From the weeks on screen: the ones after the chosen day, soonest first.
  const coming = useMemo(
    () => occurrences
      .filter((occurrence) => dateKey(new Date(occurrence.occurrence_start)) > selectedDay)
      .sort((a, b) => new Date(a.occurrence_start) - new Date(b.occurrence_start))
      .slice(0, 5),
    [occurrences, selectedDay],
  );

  function openNewEvent(day) {
    const start = new Date(day || dayAt(selectedDay));
    start.setHours(9, 0, 0, 0);
    setSelectedEvent(null);
    setOpenedOn(null);
    setOnly(false);
    setDraft(emptyDraft(start));
    setEditing(true);
    setError("");
  }

  async function openOccurrence(occurrence) {
    setBusy(true);
    setError("");
    try {
      const data = await api.calendarEvent(occurrence.id);
      setSelectedEvent(data.event);
      setOpenedOn(occurrence.is_recurring_instance ? occurrence : null);
      setOnly(false);
      setDraft(toDraft(data.event));
      setEditing(true);
    } catch (err) {
      setError(err.message || "Could not open that event.");
    } finally {
      setBusy(false);
    }
  }

  /** One date of a repeating event shows its own times; all of them, the ones they began with. */
  function chooseDates(one) {
    const times = one
      ? { start_at: openedOn.occurrence_start, end_at: openedOn.occurrence_end }
      : selectedEvent;
    setOnly(one);
    setDraft((current) => ({
      ...current,
      start_at: toLocalInputValue(times.start_at),
      end_at: toLocalInputValue(times.end_at),
    }));
  }

  function toggleWeekday(day) {
    setDraft((current) => ({
      ...current,
      by_weekday: current.by_weekday.includes(day)
        ? current.by_weekday.filter((item) => item !== day)
        : [...current.by_weekday, day].sort(),
    }));
  }

  function toggleReminder(minutes) {
    setDraft((current) => ({
      ...current,
      reminders: current.reminders.includes(minutes)
        ? current.reminders.filter((item) => item !== minutes)
        : [...current.reminders, minutes].sort((a, b) => a - b),
    }));
  }

  function closeEditor() {
    setEditing(false);
    setSelectedEvent(null);
    setError("");
  }

  async function saveEvent(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const payload = buildPayload(draft);
      if (selectedEvent) {
        await api.updateCalendarEvent(selectedEvent.id, payload, onlyDate);
      } else {
        await api.createCalendarEvent(payload);
      }
      setEditing(false);
      setSelectedEvent(null);
      await load();
    } catch (err) {
      setError(err.message || "Could not save the event.");
    } finally {
      setBusy(false);
    }
  }

  async function removeEvent() {
    if (!selectedEvent) return;
    const question = onlyDate
      ? `Delete this event on ${formatDay(dateKey(new Date(openedOn.occurrence_start)))} only?`
      : selectedEvent.recurrence ? "Delete this event on every date?" : "Delete this event?";
    if (!window.confirm(question)) return;
    setBusy(true);
    setError("");
    try {
      await api.deleteCalendarEvent(selectedEvent.id, onlyDate);
      setEditing(false);
      setSelectedEvent(null);
      await load();
    } catch (err) {
      setError(err.message || "Could not delete the event.");
    } finally {
      setBusy(false);
    }
  }

  const today = dateKey(new Date());
  // The date as the series counts it, which is where the event takes place.
  const onlyDate = only && openedOn ? openedOn.occurrence_start.slice(0, 10) : null;

  return (
    <main className="ws-panel cal">
      <div className="cal-inner">
        <header className="cal-head">
          <h1>Calendar</h1>
          <button className="neo-button primary" type="button" onClick={() => openNewEvent()}>
            <Icon name="plus" />
            New event
          </button>
        </header>

        {error && !editing ? <div className="neo-error" role="alert">{error}</div> : null}

        <div className="cal-columns">
          <section aria-labelledby="cal-month">
            {/* The arrows come first, so they stay put when the name of the month gets longer. */}
            <div className="cal-month-head">
              <button className="cal-step" type="button" aria-label="Previous month" title="Previous month"
                onClick={() => setMonthCursor((current) => addMonths(current, -1))}>
                <Icon name="back" />
              </button>
              <button className="cal-step" type="button" aria-label="Next month" title="Next month"
                onClick={() => setMonthCursor((current) => addMonths(current, 1))}>
                <Icon name="next" />
              </button>
              <h2 id="cal-month" aria-live="polite">{formatMonthLabel(monthCursor)}</h2>
            </div>

            <div className="cal-month">
              {WEEKDAY_LABELS.map((label) => (
                <div key={label} className="cal-weekday" aria-hidden="true">{label}</div>
              ))}
              {grid.map((day) => {
                const key = dateKey(day);
                const inMonth = day.getMonth() === monthCursor.getMonth();
                const items = occurrencesByDay[key] || [];
                return (
                  <button
                    type="button"
                    key={key}
                    className={`cal-cell${inMonth ? "" : " is-outside"}${key === selectedDay ? " is-selected" : ""}`}
                    aria-label={`${formatDay(key)}${items.length ? `: ${items.map((item) => item.title).join(", ")}` : ""}`}
                    aria-pressed={key === selectedDay}
                    aria-current={key === today ? "date" : undefined}
                    onClick={() => setSelectedDay(key)}
                    onDoubleClick={() => openNewEvent(day)}
                  >
                    <span className="cal-cell-top">
                      <span className="cal-date">{day.getDate()}</span>
                      {items.length > 2 ? <span className="cal-more">+{items.length - 2} more</span> : null}
                    </span>
                    {items.slice(0, 2).map((occurrence) => (
                      <span
                        key={`${occurrence.id}-${occurrence.occurrence_start}`}
                        className={`cal-mark${occurrence.source === "neo" ? " by-neo" : ""}`}
                      >
                        {occurrence.title}
                      </span>
                    ))}
                  </button>
                );
              })}
            </div>
          </section>

          <section className="cal-day" aria-labelledby="cal-day">
            <h2 id="cal-day">{formatDay(selectedDay)}</h2>
            {dayOccurrences.length ? (
              <ul className="cal-events">
                {dayOccurrences.map((occurrence) => (
                  <EventRow
                    key={`${occurrence.id}-${occurrence.occurrence_start}`}
                    occurrence={occurrence}
                    when={formatEventTime(occurrence)}
                    onOpen={openOccurrence}
                  />
                ))}
              </ul>
            ) : loaded ? <p>Nothing on this day.</p> : null}
            <button className="cal-add" type="button" onClick={() => openNewEvent(dayAt(selectedDay))}>
              <Icon name="plus" />
              Add to this day
            </button>

            {coming.length ? (
              <>
                <h3>Coming up</h3>
                <ul className="cal-events">
                  {coming.map((occurrence) => (
                    <EventRow
                      key={`${occurrence.id}-${occurrence.occurrence_start}`}
                      occurrence={occurrence}
                      when={formatComingDay(dateKey(new Date(occurrence.occurrence_start)))}
                      time={formatEventTime(occurrence)}
                      onOpen={openOccurrence}
                    />
                  ))}
                </ul>
              </>
            ) : loaded && !dayOccurrences.length ? (
              <p className="cal-hint">
                You can also tell Neo in a chat, for example “Dentist on Friday at ten”. It shows
                you the event before it adds it.
              </p>
            ) : null}
          </section>
        </div>
      </div>

      {/* The editor is a dialog: the day you were reading is still there behind it. */}
      {editing ? (
        <Modal title={selectedEvent ? "Edit event" : "New event"} onClose={closeEditor}>
          <form className="cal-form" onSubmit={saveEvent}>
            {selectedEvent?.recurrence ? (
              openedOn ? (
                <label>
                  This event repeats. Change
                  <select value={only ? "one" : "all"} onChange={(e) => chooseDates(e.target.value === "one")}>
                    <option value="all">Every date</option>
                    <option value="one">Only {formatDay(dateKey(new Date(openedOn.occurrence_start)))}</option>
                  </select>
                </label>
              ) : <p className="cal-note">This event repeats. A change applies to every date.</p>
            ) : null}
            <label>
              Title
              <input
                className="cal-title"
                value={draft.title}
                maxLength={200}
                onChange={(e) => setDraft({ ...draft, title: e.target.value })}
                placeholder="Lunch with Asha"
                autoFocus
              />
            </label>
            <div className="cal-pair">
              <label>
                Starts
                <input
                  type="datetime-local"
                  value={draft.start_at}
                  onChange={(e) => setDraft({ ...draft, start_at: e.target.value })}
                  required
                />
              </label>
              <label>
                Ends
                <input
                  type="datetime-local"
                  value={draft.end_at}
                  onChange={(e) => setDraft({ ...draft, end_at: e.target.value })}
                />
              </label>
            </div>
            <label>
              <input
                type="checkbox"
                checked={draft.all_day}
                onChange={(e) => setDraft({ ...draft, all_day: e.target.checked })}
              />
              All day
            </label>

            {only ? null : <div className="cal-pair">
              <label>
                Repeats
                <select
                  value={draft.repeats}
                  onChange={(e) => setDraft({ ...draft, repeats: e.target.value })}
                >
                  <option value="none">Does not repeat</option>
                  <option value="daily">Daily</option>
                  <option value="weekly">Weekly</option>
                  <option value="monthly">Monthly</option>
                </select>
              </label>
              {draft.repeats !== "none" ? (
                <label>
                  Every how many {REPEAT_UNIT[draft.repeats]}
                  <input
                    type="number"
                    min={1}
                    max={365}
                    value={draft.interval}
                    onChange={(e) => setDraft({ ...draft, interval: e.target.value })}
                  />
                </label>
              ) : null}
            </div>}
            {!only && draft.repeats === "weekly" ? (
              <div className="cal-days" role="group" aria-label="On these days">
                {WEEKDAY_LABELS.map((label, index) => (
                  <button
                    key={label}
                    className="cal-weekday-pick"
                    type="button"
                    aria-pressed={draft.by_weekday.includes(index)}
                    onClick={() => toggleWeekday(index)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            ) : null}
            {!only && draft.repeats !== "none" ? (
              <div className="cal-pair">
                <label>
                  Stops
                  <select
                    value={draft.ends}
                    onChange={(e) => setDraft({ ...draft, ends: e.target.value })}
                  >
                    <option value="never">Never</option>
                    <option value="on">On a date</option>
                    <option value="after">After a number of times</option>
                  </select>
                </label>
                {draft.ends === "on" ? (
                  <label>
                    Last day
                    <input
                      type="date"
                      value={draft.until}
                      min={draft.start_at.slice(0, 10)}
                      required
                      onChange={(e) => setDraft({ ...draft, until: e.target.value })}
                    />
                  </label>
                ) : null}
                {draft.ends === "after" ? (
                  <label>
                    How many times
                    <input
                      type="number"
                      min={1}
                      max={730}
                      value={draft.count}
                      onChange={(e) => setDraft({ ...draft, count: e.target.value })}
                    />
                  </label>
                ) : null}
              </div>
            ) : null}

            <fieldset>
              <legend>Remind me</legend>
              {REMINDER_PRESETS.map(([minutes, label]) => (
                <label key={minutes}>
                  <input
                    type="checkbox"
                    checked={draft.reminders.includes(minutes)}
                    onChange={() => toggleReminder(minutes)}
                  />
                  {label}
                </label>
              ))}
            </fieldset>

            <label>
              Place
              <input
                value={draft.location}
                onChange={(e) => setDraft({ ...draft, location: e.target.value })}
              />
            </label>
            <label>
              Notes
              <textarea
                value={draft.description}
                onChange={(e) => setDraft({ ...draft, description: e.target.value })}
              />
            </label>

            {error ? <div className="neo-error" role="alert">{error}</div> : null}
            <div className="dialog-actions">
              <button className="neo-button primary" type="submit" disabled={busy || !draft.title.trim()}>
                Save
              </button>
              {selectedEvent ? (
                <button className="neo-button danger" type="button" onClick={removeEvent} disabled={busy}>
                  Delete
                </button>
              ) : null}
            </div>
          </form>
        </Modal>
      ) : null}
    </main>
  );
}
