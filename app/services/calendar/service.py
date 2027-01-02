from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import DAILY, MONTHLY, WEEKLY, rrule
from pydantic import BaseModel, ValidationError

import app.services.calendar.store as store
from app.services.calendar import reminding
from app.services.calendar.intent import (
    CalendarDraftDecision,
    CalendarIntentClassifier,
    is_social_pleasantry,
    looks_like_a_declarative_calendar_statement,
    merge_modification_into_draft,
)
from app.services.calendar.types import (
    MAX_DESCRIPTION_LENGTH,
    MAX_LOCATION_LENGTH,
    MAX_TITLE_LENGTH,
    CalendarEvent,
    CalendarEventCreate,
    CalendarEventOccurrence,
    CalendarEventUpdate,
    PendingReminder,
    RecurrenceRule,
)
from app.services.search.live_data import resolve_timezone

if TYPE_CHECKING:
    from app.services.llm import LLMClient
    from app.services.pending_action import PendingCalendarProposal

MAX_RANGE_DAYS = 366
MAX_REMINDER_OFFSETS = 10
MAX_REMINDER_MINUTES = 43_200  # 30 days
#: How long after an event began a reminder that was missed is still worth showing.
REMINDER_CATCH_UP = timedelta(hours=1)

_FREQ = {"daily": DAILY, "weekly": WEEKLY, "monthly": MONTHLY}
_MUTATION_LOG = logging.getLogger("neo.calendar.mutation")

#: What the application actually did to the calendar during one chat turn.
#: The authority is the application's own record of the work it performed --
#: never the conversation history, never the wording of a reply, and never the
#: model's recollection. ``"failed"`` specifically means a calendar mutation
#: was requested and committed to but could not be completed, which is a
#: strictly different fact from ``"none"`` ("this turn was not about changing
#: the calendar at all") and is exactly the distinction that used to be lost.
CalendarTurnExecution = Literal["none", "create", "update", "delete", "failed"]


class CalendarValidationError(ValueError):
    pass


def _clean_title(title: str) -> str:
    cleaned = (title or "").strip()
    if not cleaned:
        raise CalendarValidationError("Title is required.")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise CalendarValidationError(f"Title exceeds {MAX_TITLE_LENGTH} characters.")
    return cleaned


def _clean_text(value: str, *, limit: int, label: str) -> str:
    cleaned = (value or "").strip()
    if len(cleaned) > limit:
        raise CalendarValidationError(f"{label} exceeds {limit} characters.")
    return cleaned


def _normalize_title(title: str) -> str:
    # Pure string ops, no regex: collapse all whitespace runs to a single
    # space and casefold for case-insensitive comparison.
    return " ".join((title or "").split()).casefold()


def _parse_dt(value: str, *, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise CalendarValidationError(f"{label} is not a valid ISO 8601 datetime.") from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _validate_reminders(minutes: list[int]) -> list[int]:
    if len(minutes) > MAX_REMINDER_OFFSETS:
        raise CalendarValidationError(f"At most {MAX_REMINDER_OFFSETS} reminders are allowed.")
    cleaned = []
    for value in minutes:
        if value < 0 or value > MAX_REMINDER_MINUTES:
            raise CalendarValidationError("Reminder offsets must be between 0 and 30 days.")
        cleaned.append(int(value))
    return sorted(set(cleaned))


def _recurrence_to_json(rule: RecurrenceRule | None) -> str | None:
    return rule.model_dump_json() if rule is not None else None


def _recurrence_from_json(raw: str | None) -> RecurrenceRule | None:
    return RecurrenceRule.model_validate_json(raw) if raw else None


def _event_row_to_model(row: dict) -> CalendarEvent:
    return CalendarEvent(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        location=row["location"],
        start_at=row["start_at"],
        end_at=row["end_at"],
        all_day=row["all_day"],
        timezone=row["timezone"],
        recurrence=_recurrence_from_json(row["recurrence_json"]),
        reminder_minutes_before=json.loads(row["reminder_minutes_before_json"] or "[]"),
        source=row["source"],
        created_via=json.loads(row["created_via_json"]) if row["created_via_json"] else None,
        deleted=row["deleted"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _zone_of(event: CalendarEvent, start: datetime) -> tzinfo | None:
    """Where the event's clock times are meant: nine o'clock stays nine when the clocks change.

    "UTC" beside another offset is an event whose zone was never written down."""
    try:
        zone = ZoneInfo(event.timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return start.tzinfo
    unknown = zone.key in {"UTC", "Etc/UTC"} and start.utcoffset()
    return start.tzinfo if unknown else zone


def _begins(event: CalendarEvent) -> datetime:
    start = _parse_dt(event.start_at, label="start_at")
    return start.astimezone(_zone_of(event, start))


def _last_moment(until: str | None, zone: tzinfo | None) -> datetime | None:
    """The end of a series: a day named without a time belongs to it as a whole."""
    try:
        moment = datetime.fromisoformat(until or "")
    except ValueError:
        return None
    if moment.time() == time():
        moment = datetime.combine(moment.date(), time.max, tzinfo=moment.tzinfo)
    return moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)


def _rrule_for(rule: RecurrenceRule, dtstart: datetime) -> rrule:
    kwargs: dict[str, Any] = {"dtstart": dtstart, "interval": rule.interval}
    if rule.by_weekday:
        from dateutil.rrule import weekday as _weekday

        kwargs["byweekday"] = [_weekday(day) for day in rule.by_weekday]
    # Without either it has no end: every caller asks for a bounded stretch of it.
    if last := _last_moment(rule.until, dtstart.tzinfo):
        kwargs["until"] = last
    elif rule.count:
        kwargs["count"] = rule.count
    return rrule(_FREQ[rule.freq], **kwargs)


def _expand_occurrences(
    event: CalendarEvent, range_start: datetime, range_end: datetime
) -> list[CalendarEventOccurrence]:
    start_dt = _parse_dt(event.start_at, label="start_at")
    duration = None
    if event.end_at:
        duration = _parse_dt(event.end_at, label="end_at") - start_dt

    if event.recurrence is None:
        end_dt = start_dt + duration if duration is not None else start_dt
        if end_dt < range_start or start_dt > range_end:
            return []
        return [
            CalendarEventOccurrence(
                **event.model_dump(),
                occurrence_start=event.start_at,
                occurrence_end=event.end_at,
                is_recurring_instance=False,
            )
        ]

    occurrences: list[CalendarEventOccurrence] = []
    series = _rrule_for(event.recurrence, _begins(event))
    skipped = set(event.recurrence.skip or ())
    # One that began before the range may still be going on in it.
    earliest = range_start - max(duration or timedelta(), timedelta())
    for occurrence_start in series.between(earliest, range_end, inc=True):
        if occurrence_start.date().isoformat() in skipped:
            continue
        occurrence_end = occurrence_start + duration if duration is not None else None
        occurrences.append(
            CalendarEventOccurrence(
                **event.model_dump(),
                occurrence_start=occurrence_start.isoformat(),
                occurrence_end=occurrence_end.isoformat() if occurrence_end else None,
                is_recurring_instance=True,
            )
        )
    return occurrences


class MutationValidationResult(BaseModel):
    """Deterministic post-write check: does the tool's return value actually
    match what was proposed, or is it silently wrong (different date/time,
    timezone, or operation)? A caller must never report success to the user
    from "the call didn't raise" alone -- this is the thing that's actually
    checked. No LLM involved; no retries."""

    is_consistent: bool
    action: Literal["create", "update", "delete"]
    event_id: str | None
    mismatches: list[str]


class CalendarService:
    def create_event(self, payload: CalendarEventCreate) -> CalendarEvent:
        start_dt = _parse_dt(payload.start_at, label="start_at")
        end_dt = _parse_dt(payload.end_at, label="end_at") if payload.end_at else None
        if end_dt is not None and end_dt < start_dt:
            raise CalendarValidationError("end_at cannot be before start_at.")
        return _event_row_to_model(store.insert_event(self._row(payload)))

    @staticmethod
    def _row(payload: CalendarEventCreate) -> dict[str, Any]:
        now = store.now_iso()
        return {
            "id": str(uuid.uuid4()),
            "title": _clean_title(payload.title),
            "description": _clean_text(
                payload.description, limit=MAX_DESCRIPTION_LENGTH, label="Description"
            ),
            "location": _clean_text(payload.location, limit=MAX_LOCATION_LENGTH, label="Location"),
            "start_at": payload.start_at,
            "end_at": payload.end_at,
            "all_day": payload.all_day,
            "timezone": payload.timezone or "UTC",
            "recurrence_json": _recurrence_to_json(payload.recurrence),
            "reminder_minutes_before_json": json.dumps(
                _validate_reminders(payload.reminder_minutes_before)
            ),
            "source": payload.source,
            "created_via_json": json.dumps(payload.created_via) if payload.created_via else None,
            "created_at": now,
            "updated_at": now,
        }

    def get_event(self, event_id: str) -> CalendarEvent | None:
        row = store.get_event(event_id)
        return _event_row_to_model(row) if row else None

    def update_event(self, event_id: str, payload: CalendarEventUpdate) -> CalendarEvent | None:
        existing = store.get_event(event_id)
        if existing is None:
            return None
        updates: dict = {}
        # Of what may be empty, "no longer any" and "not mentioned" are different things.
        given = payload.model_fields_set
        if payload.title is not None:
            updates["title"] = _clean_title(payload.title)
        if payload.description is not None:
            updates["description"] = _clean_text(
                payload.description, limit=MAX_DESCRIPTION_LENGTH, label="Description"
            )
        if payload.location is not None:
            updates["location"] = _clean_text(
                payload.location, limit=MAX_LOCATION_LENGTH, label="Location"
            )
        if payload.start_at is not None:
            _parse_dt(payload.start_at, label="start_at")
            updates["start_at"] = payload.start_at
        if "end_at" in given:
            updates["end_at"] = payload.end_at or None
        elif payload.start_at is not None and existing["end_at"]:
            # Moved, which makes it neither longer nor shorter.
            length = _parse_dt(existing["end_at"], label="end_at") - _parse_dt(
                existing["start_at"], label="start_at"
            )
            moved = _parse_dt(payload.start_at, label="start_at") + length
            updates["end_at"] = moved.isoformat()
        if updates.get("end_at") and _parse_dt(updates["end_at"], label="end_at") < _parse_dt(
            updates.get("start_at") or existing["start_at"], label="start_at"
        ):
            raise CalendarValidationError("end_at cannot be before start_at.")
        if payload.all_day is not None:
            updates["all_day"] = payload.all_day
        if payload.timezone is not None:
            updates["timezone"] = payload.timezone
        if "recurrence" in given:
            updates["recurrence_json"] = _recurrence_to_json(payload.recurrence)
        if payload.reminder_minutes_before is not None:
            updates["reminder_minutes_before_json"] = json.dumps(
                _validate_reminders(payload.reminder_minutes_before)
            )
        if not updates:
            return _event_row_to_model(existing)
        updated = store.update_event(event_id, updates)
        return _event_row_to_model(updated) if updated else None

    def delete_event(self, event_id: str) -> bool:
        return store.update_event(event_id, {"deleted": True}) is not None

    # -- one date of a repeating event ---------------------------------------------------------

    def date_meant(
        self, event: CalendarEvent, day: str | None, now: datetime
    ) -> CalendarEventOccurrence | None:
        """The date of a repeating event that is spoken of: the named one, else the next.
        ``None`` when there is none to come."""

        if event.recurrence is None:
            return None
        first = _begins(event)
        today = datetime.combine(now.astimezone(first.tzinfo).date(), time(), tzinfo=first.tzinfo)
        if day and (named := self._on(event, day)):
            return named
        for begins in _rrule_for(event.recurrence, first).xafter(today, inc=True):
            if found := self._on(event, begins.date().isoformat()):
                return found
        return None

    def _on(
        self, event: CalendarEvent, day: str, zone: tzinfo | None = None
    ) -> CalendarEventOccurrence | None:
        """What a repeating event has on a day, as counted where it takes place or in ``zone``."""

        if event.recurrence is None:
            return None
        if zone is None or event.all_day:
            zone = _begins(event).tzinfo
        try:
            morning = datetime.combine(date.fromisoformat(day), time(), tzinfo=zone)
        except ValueError:
            return None
        found = _expand_occurrences(event, morning, morning + timedelta(days=1))
        begins = (_parse_dt(one.occurrence_start, label="start_at") for one in found)
        return next(
            (one for one, at in zip(found, begins, strict=True)
             if at.astimezone(zone).date().isoformat() == day), None,
        )  # fmt: skip

    def date_named(
        self, event: CalendarEvent, day: str, now: datetime
    ) -> CalendarEventOccurrence | None:
        """What a repeating event has on a day the person named, which is a day where they are."""

        return self._on(event, day, now.tzinfo)

    @staticmethod
    def _without(rule: RecurrenceRule, day: str) -> str | None:
        skip = sorted({*(rule.skip or ()), day})
        return _recurrence_to_json(rule.model_copy(update={"skip": skip}))

    def skip_date(self, event_id: str, day: str) -> bool:
        """Take one date out of a repeating event. The others stay."""

        event = self.get_event(event_id)
        if event is None or self._on(event, day) is None:
            return False
        rule = self._without(event.recurrence, day)
        return store.update_event(event_id, {"recurrence_json": rule}) is not None

    def change_date(
        self,
        event_id: str,
        day: str,
        payload: CalendarEventUpdate,
        *,
        created_via: dict[str, Any] | None = None,
    ) -> CalendarEvent | None:
        """Change one date of a repeating event: it becomes an event of its own."""

        event = self.get_event(event_id)
        one = self._on(event, day) if event is not None else None
        if one is None:
            return None
        own = {
            **event.model_dump(exclude={"id", "deleted", "created_at", "updated_at"}),
            "start_at": one.occurrence_start,
            "end_at": one.occurrence_end,
            **payload.model_dump(exclude_none=True),
            "recurrence": None,
            "created_via": created_via,
        }
        if "end_at" in payload.model_fields_set:
            own["end_at"] = payload.end_at or None
        elif payload.start_at and one.occurrence_end:
            length = datetime.fromisoformat(one.occurrence_end) - datetime.fromisoformat(
                one.occurrence_start
            )
            own["end_at"] = (_parse_dt(payload.start_at, label="start_at") + length).isoformat()
        try:
            row = self._row(CalendarEventCreate.model_validate(own))
        except ValidationError as exc:
            raise CalendarValidationError(exc.errors()[0]["msg"]) from exc
        made = store.split_event(event_id, self._without(event.recurrence, day), row)
        return _event_row_to_model(made) if made else None

    def for_every_date(
        self, event: CalendarEvent, day: str, payload: CalendarEventUpdate
    ) -> CalendarEventUpdate:
        """A change described for one date of a repeating event, as the change of them all.

        "Move Monday's to Tuesday at ten" names one Monday; the series still begins when it
        began, on its Tuesday."""

        one = self._on(event, day)
        if one is None or payload.start_at is None:
            return payload
        wanted = _parse_dt(payload.start_at, label="start_at")
        zone = _zone_of(event.model_copy(update={"timezone": payload.timezone or event.timezone}),
                        wanted)  # fmt: skip
        wanted = wanted.astimezone(zone)
        was = datetime.fromisoformat(one.occurrence_start).astimezone(zone)
        first = _begins(event).astimezone(zone).date()
        rule = event.recurrence
        days = (wanted.date() - was.date()).days
        if payload.recurrence is not None or rule.freq == "daily" and rule.interval == 1:
            days = 0  # the new repetition says on which days, or it is there every day already
        weekdays = set(rule.by_weekday or ())
        if days and weekdays:
            weekdays = weekdays - {was.weekday()} | {wanted.weekday()}
            first += timedelta(days=min(days, 0))
            while first.weekday() not in weekdays:
                first += timedelta(days=1)
        else:
            first += timedelta(days=days)
        update: dict[str, Any] = {}
        start = datetime.combine(first, wanted.time(), tzinfo=zone)
        update["start_at"] = start.isoformat()
        if payload.end_at:
            length = _parse_dt(payload.end_at, label="end_at") - wanted
            update["end_at"] = (start + length).isoformat()
        if days:
            moved = [
                (date.fromisoformat(skipped) + timedelta(days=days)).isoformat()
                if not weekdays or date.fromisoformat(skipped).weekday() == was.weekday()
                else skipped
                for skipped in rule.skip or ()
            ]
            update["recurrence"] = rule.model_copy(
                update={"by_weekday": sorted(weekdays) or None, "skip": moved or None}
            )
        return payload.model_copy(update=update)

    def list_events(self, start: str, end: str) -> list[CalendarEventOccurrence]:
        range_start = _parse_dt(start, label="start")
        range_end = _parse_dt(end, label="end")
        if range_end < range_start:
            raise CalendarValidationError("end must be after start.")
        if (range_end - range_start) > timedelta(days=MAX_RANGE_DAYS):
            raise CalendarValidationError(f"Range may not exceed {MAX_RANGE_DAYS} days.")
        rows = store.list_events_starting_before((range_end + timedelta(days=1)).isoformat())
        occurrences: list[CalendarEventOccurrence] = []
        for row in rows:
            event = _event_row_to_model(row)
            occurrences.extend(_expand_occurrences(event, range_start, range_end))
        occurrences.sort(key=lambda item: _parse_dt(item.occurrence_start, label="start_at"))
        return occurrences

    def due_reminders(self, now: datetime | None = None) -> list[PendingReminder]:
        now = now or datetime.now(UTC)
        due: list[PendingReminder] = []
        for row in store.list_all_active_events():
            event = _event_row_to_model(row)
            if not event.reminder_minutes_before:
                continue
            offsets = sorted(event.reminder_minutes_before)
            written = _parse_dt(event.updated_at, label="updated_at")
            ahead = now + timedelta(minutes=offsets[-1])
            for occurrence in _expand_occurrences(event, now - REMINDER_CATCH_UP, ahead):
                occurrence_dt = _parse_dt(occurrence.occurrence_start, label="occurrence_start")
                begun = occurrence_dt <= now
                if begun and not max(written, now - REMINDER_CATCH_UP) <= occurrence_dt:
                    continue
                # Once it has begun, the last of its reminders says all there is to say.
                for offset in offsets[:1] if begun else offsets:
                    fire_at = occurrence_dt - timedelta(minutes=offset)
                    if fire_at > now:
                        continue
                    if store.delivery_exists(event.id, occurrence.occurrence_start, offset):
                        continue
                    delivery_id = str(uuid.uuid4())
                    store.insert_reminder_delivery(
                        {
                            "id": delivery_id,
                            "event_id": event.id,
                            "occurrence_start": occurrence.occurrence_start,
                            "offset_minutes": offset,
                            "delivered_at": store.now_iso(),
                        }
                    )
                    due.append(
                        PendingReminder(
                            delivery_id=delivery_id,
                            event_id=event.id,
                            event_title=event.title,
                            occurrence_start=occurrence.occurrence_start,
                            fire_at=fire_at.isoformat(),
                        )
                    )
        if due:
            from app.services import chat_events

            chat_events.tell("reminder.due", {})  # the open pages look at once
        return due

    def seconds_to_next(self, most: float, now: datetime | None = None) -> float:
        """How long until the next reminder is due; ``most`` when none is before that."""

        now = now or datetime.now(UTC)
        soonest = most
        for row in store.list_all_active_events():
            event = _event_row_to_model(row)
            for offset in event.reminder_minutes_before or []:
                early = now + timedelta(minutes=offset)
                for one in _expand_occurrences(event, early, early + timedelta(seconds=most)):
                    begins = _parse_dt(one.occurrence_start, label="occurrence_start")
                    if (left := (begins - early).total_seconds()) > 0:
                        soonest = min(soonest, left)
        return soonest

    def timer_runs(self, now: datetime | None = None) -> bool:
        """Whether a timer or an alarm is to ring within a few hours, or is ringing."""

        now = now or datetime.now(UTC)
        since, until = now - timedelta(minutes=3), now + timedelta(hours=3)
        return any(
            _expand_occurrences(event, since, until)
            for event in map(_event_row_to_model, store.list_all_active_events())
            if event.reminder_minutes_before and reminding.insists(event.title)
        )

    def pending_reminders(self) -> list[PendingReminder]:
        return [
            PendingReminder(
                delivery_id=row["id"],
                event_id=row["event_id"],
                event_title=row["event_title"],
                occurrence_start=row["occurrence_start"],
                fire_at=row["delivered_at"],
                insists=reminding.insists(row["event_title"]),
            )
            for row in store.list_pending_reminder_deliveries()
        ]

    def acknowledge_reminder(self, delivery_id: str) -> bool:
        row = next(
            (r for r in store.list_pending_reminder_deliveries() if r["id"] == delivery_id), None
        )
        put_away = store.acknowledge_reminder_delivery(delivery_id)
        if put_away:
            # A timer that has rung is over, and no date anybody looks up later.
            if row and reminding.is_timer(row["event_title"]):
                event = self.get_event(row["event_id"])
                if event is not None and event.recurrence is None:
                    self.delete_event(event.id)
            from app.services import chat_events

            chat_events.tell("reminder.due", {})  # another page stops ringing too
        return put_away

    def verify_mutation(
        self,
        action: Literal["create", "update", "delete"],
        *,
        event: CalendarEvent | None = None,
        deleted: bool | None = None,
        proposed: dict[str, Any] | None = None,
    ) -> MutationValidationResult:
        """Compare what a mutation actually did against what was proposed.

        Deterministic only -- direct field comparison, no LLM, no retries.
        ``update`` only compares fields ``proposed`` actually set, mirroring
        ``update_event``'s own "only touch what changed" contract; of an end or a
        repetition that is set to nothing, nothing may be left.
        """
        mismatches: list[str] = []
        event_id = event.id if event is not None else None

        if action == "delete":
            is_consistent = bool(deleted)
            if not is_consistent:
                mismatches.append("event was not deleted")
        else:
            if event is None:
                is_consistent = False
                mismatches.append("no event was returned")
            else:
                # ``CalendarEventUpdate.model_dump()`` always includes every
                # field key (``None`` for whatever the update didn't touch),
                # so presence is decided by value, not key membership -- the
                # same rule ``update_event`` itself uses to pick what to
                # write (``if payload.title is not None: ...``). For
                # ``create`` this is equally correct: required fields are
                # never ``None`` and optional ones with real defaults
                # (``all_day=False``) are still worth checking.
                proposed = proposed or {}
                if proposed.get("title") is not None and proposed.get("title") != event.title:
                    mismatches.append(
                        f"title: proposed {proposed.get('title')!r}, got {event.title!r}"
                    )
                if (
                    proposed.get("timezone") is not None
                    and proposed.get("timezone") != event.timezone
                ):
                    mismatches.append(
                        f"timezone: proposed {proposed.get('timezone')!r}, got {event.timezone!r}"
                    )
                if proposed.get("all_day") is not None and bool(proposed.get("all_day")) != bool(
                    event.all_day
                ):
                    mismatches.append(
                        f"all_day: proposed {proposed.get('all_day')!r}, got {event.all_day!r}"
                    )
                for dt_field in ("start_at", "end_at"):
                    proposed_value = proposed.get(dt_field)
                    if proposed_value is None:
                        continue
                    actual_value = getattr(event, dt_field)
                    try:
                        proposed_dt = (
                            _parse_dt(proposed_value, label=dt_field) if proposed_value else None
                        )
                        actual_dt = (
                            _parse_dt(actual_value, label=dt_field) if actual_value else None
                        )
                    except CalendarValidationError:
                        mismatches.append(f"{dt_field}: unparseable value")
                        continue
                    if proposed_dt != actual_dt:
                        mismatches.append(
                            f"{dt_field}: proposed {proposed_value!r}, got {actual_value!r}"
                        )
                if action == "update":
                    for field in ("end_at", "recurrence"):
                        if field in proposed and proposed[field] is None and getattr(event, field):
                            mismatches.append(f"{field}: still there")
                is_consistent = not mismatches

        result = MutationValidationResult(
            is_consistent=is_consistent,
            action=action,
            event_id=event_id,
            mismatches=mismatches,
        )
        _MUTATION_LOG.warning(
            "calendar_mutation=%s",
            json.dumps(result.model_dump(mode="json"), sort_keys=True),
        )
        return result

    def event_created_via(self, created_via: dict[str, Any]) -> CalendarEvent | None:
        """The event recorded as made by ``created_via``, including a deleted one."""

        row = store.find_event_created_via(json.dumps(created_via))
        return _event_row_to_model(row) if row else None

    def find_duplicate_event(
        self,
        candidate: CalendarEventCreate,
        *,
        exclude_event_id: str | None = None,
    ) -> CalendarEvent | None:
        """Deterministic duplicate lookup for a CREATE payload.

        Identity: normalized title (whitespace-collapsed, casefolded) plus
        the exact same start instant, among currently active events in this
        profile's calendar -- profile scope is already the DB-per-profile
        connection every other calendar query uses, so there is no column to
        filter on here. If both the candidate and a same-title/same-start
        existing event specify an ``end_at``, a differing end instant means
        they are NOT the same event. No regex, no LLM, no fuzzy matching --
        literal identity only. ``exclude_event_id`` lets a caller avoid an
        event matching itself; only the CREATE path calls this today.
        """
        target_title = _normalize_title(candidate.title)
        target_start = _parse_dt(candidate.start_at, label="start_at")
        target_end = _parse_dt(candidate.end_at, label="end_at") if candidate.end_at else None
        for row in store.list_all_active_events():
            if exclude_event_id and row["id"] == exclude_event_id:
                continue
            if _normalize_title(row["title"]) != target_title:
                continue
            try:
                if _parse_dt(row["start_at"], label="start_at") != target_start:
                    continue
                if target_end is not None and row["end_at"]:
                    if _parse_dt(row["end_at"], label="end_at") != target_end:
                        continue
            except CalendarValidationError:
                # An unparseable legacy row can't be confidently matched --
                # skip it rather than block the create over unrelated data.
                continue
            return _event_row_to_model(row)
        return None


def _format_day(moment: datetime) -> str:
    """``Tue 1 Sep 2026`` -- weekday first, so the day is readable at a glance."""
    # %-d is not portable, so the day number is interpolated directly.
    return f"{moment:%a} {moment.day} {moment:%b} {moment.year}"


def format_event_when(
    start_at: str | None,
    end_at: str | None = None,
    *,
    all_day: bool = False,
) -> str:
    """When an event happens, written the way a person would read it.

    An ISO timestamp is a storage format, not an answer: "2026-09-01T16:00:00
    +05:30" makes the reader parse a date out of punctuation, and it buries
    the two things they actually asked about -- which day, and how much of it
    the event takes. This is the one place that turns a stored instant into a
    sentence, so a proposal and a schedule listing can never word the same
    moment differently.

    Falls back to the raw value on anything unparseable rather than inventing
    a time: a draft that cannot be read is a draft the user must see verbatim.
    """
    if not start_at:
        return ""
    try:
        start = _parse_dt(start_at, label="start_at")
    except CalendarValidationError:
        return start_at
    day = _format_day(start)
    if all_day:
        # An all-day event genuinely starts at midnight, but showing that
        # midnight back to the user reads as an exact start time they never
        # gave. Describe the day itself instead.
        return f"{day} (all day)"
    when = f"{day}, {start:%H:%M}"
    if not end_at:
        return when
    try:
        end = _parse_dt(end_at, label="end_at")
    except CalendarValidationError:
        return when
    if end.date() == start.date():
        # The common case, and the one worth being compact about: a block of
        # the same day reads as a span, not as two separate timestamps.
        return f"{when}-{end:%H:%M}"
    return f"{when} to {_format_day(end)}, {end:%H:%M}"


def _day_of(occurrence: str, *, now: datetime, all_day: bool) -> str:
    """The date of one occurrence, where the person is."""
    begins = _parse_dt(occurrence, label="start_at")
    return _format_day(begins if all_day else begins.astimezone(now.tzinfo))


def describe_calendar_draft(
    action: str | None,
    title: str,
    draft: dict[str, Any] | None,
    *,
    only: str | None = None,
    repeats: bool = False,
) -> str:
    """What a card proposes. ``only`` names the one date meant of an event that ``repeats``."""
    draft = draft or {}
    if repeats:
        when = format_event_when(
            draft.get("start_at"), draft.get("end_at"), all_day=bool(draft.get("all_day"))
        )
        verb = "remove" if action == "delete" else "change"
        if not only:
            return f"**{title}** repeats and has no date to come. I can {verb} every date."
        if action == "delete" or not when:
            return f"**{title}** repeats. I can {verb} only {only}, or every date."
        if when.startswith(f"{only}, "):  # the same day at another time
            at = when.removeprefix(f"{only}, ")
            return f"**{title}** repeats. I can move it to {at} on {only} only, or on every date."
        return f"**{title}** repeats. I can move only {only} to {when}, or every date the same way."
    when = format_event_when(
        draft.get("start_at"), draft.get("end_at"), all_day=bool(draft.get("all_day"))
    )
    verb = {"create": "add", "update": "update", "delete": "remove"}.get(action, "update")
    told = reminding.described(draft) if action == "create" else ""
    again = reminding.again(draft.get("recurrence")) if action == "create" else ""
    begins = f", {again}, beginning {when}" if again and when else f" on {when}" if when else ""
    return f"I can {verb} **{title}**{begins}{told}."


@dataclass(frozen=True)
class CalendarProposalExecution:
    """What carrying out an approved proposal actually did.

    ``status`` is the application's own record, decided by
    ``verify_mutation`` rather than by "the call didn't raise": a write that
    landed but doesn't match what was proposed is ``"failed"``, not
    ``"approved"``. ``note`` carries the sentence explaining anything the
    user needs to know -- a duplicate, a mismatch, a validation failure --
    and is ``None`` on a clean success, where the card's own wording says
    everything.
    """

    status: Literal["approved", "duplicate", "failed"]
    event_id: str | None = None
    note: str | None = None
    event: CalendarEvent | None = None


def _execute_on_a_series(
    pending: PendingCalendarProposal,
    calendar: CalendarService,
    event: CalendarEvent,
    scope: Literal["one", "all"] | None,
) -> CalendarProposalExecution:
    """Carry out a proposal about an event that repeats: on the one date it names, or on all."""

    def failed(note: str) -> CalendarProposalExecution:
        return CalendarProposalExecution(status="failed", note=note)

    if not pending.repeats:  # the card is from before it could ask, or the event repeats since
        return failed("This event repeats. Ask me again, and you can choose between one date "
                      "and all of them.")  # fmt: skip
    if scope is None:
        return failed("This event repeats. Choose whether you mean one date or all of them.")
    day = (pending.occurrence or "")[:10]
    changes = {key: value for key, value in (pending.draft or {}).items() if value is not None}
    made_by = {"calendar_proposal": pending.source_message_id}
    gone = "That date is no longer in your calendar, so I didn't make the change."
    if pending.action == "delete" and scope == "one":
        if not calendar.skip_date(event.id, day):
            return failed(gone)
        return CalendarProposalExecution("approved", event.id, "Only this date. The others stay.")
    if pending.action == "delete":
        deleted = calendar.delete_event(event.id)
        checked = calendar.verify_mutation("delete", deleted=deleted)
        note = "It is off every date."
    elif scope == "one":
        earlier = calendar.event_created_via(made_by)
        if earlier is not None:
            return CalendarProposalExecution("duplicate", earlier.id, "This was already changed.")
        payload = CalendarEventUpdate.model_validate(changes)
        changed = calendar.change_date(event.id, day, payload, created_via=made_by)
        if changed is None:
            return failed(gone)
        checked = calendar.verify_mutation("update", event=changed, proposed=changes)
        note = "Only this date. The others stay."
    else:
        payload = calendar.for_every_date(event, day, CalendarEventUpdate.model_validate(changes))
        changed = calendar.update_event(event.id, payload)
        checked = calendar.verify_mutation(
            "update", event=changed, proposed=payload.model_dump(mode="json", exclude_unset=True)
        )
        note = "On every date."
    if not checked.is_consistent:
        return failed("I made a change, but it doesn't match what I proposed "
                      f"({'; '.join(checked.mismatches)}). Please double-check your calendar.")
    return CalendarProposalExecution("approved", checked.event_id or event.id, note)


def execute_calendar_proposal(
    pending: PendingCalendarProposal,
    calendar: CalendarService,
    scope: Literal["one", "all"] | None = None,
) -> CalendarProposalExecution:
    """Carry out a proposal the user approved, re-validating the stored draft.

    The authorization boundary: this is reached only from the approve route,
    which is reached only from a click on the proposal's own card. Nothing
    the model produced is trusted here -- the stored draft is re-validated
    through the same Pydantic models that built it, duplicates are re-checked
    against the live calendar, and the write is verified afterwards. The
    model never supplies or edits the payload that gets written.
    """
    event: CalendarEvent | None = None
    too_late: str | None = None
    try:
        existing = calendar.get_event(pending.event_id) if pending.event_id else None
        if pending.action != "create" and existing is not None and existing.recurrence is not None:
            return _execute_on_a_series(pending, calendar, existing, scope)
        if pending.action == "create":
            # Each event a card makes is stamped with that card. If the server died
            # after writing the event but before recording the decision, the retry
            # finds it here, even renamed, moved or deleted since, and adds nothing.
            made_by = {"calendar_proposal": pending.source_message_id}
            earlier = calendar.event_created_via(made_by)
            if earlier is not None:
                return CalendarProposalExecution(
                    status="duplicate",
                    event_id=earlier.id,
                    note=(
                        "This was already added to your calendar"
                        + (" and has since been removed" if earlier.deleted else "")
                        + ", so I didn't add it again."
                    ),
                    event=None if earlier.deleted else earlier,
                )
            payload: CalendarEventCreate | CalendarEventUpdate = CalendarEventCreate.model_validate(
                pending.draft or {}
            ).model_copy(update={"created_via": made_by})
            payload, too_late = _still_to_come(payload)
            duplicate = calendar.find_duplicate_event(payload)
            if duplicate is not None:
                return CalendarProposalExecution(
                    status="duplicate",
                    event_id=duplicate.id,
                    note=(
                        f'You already have "{duplicate.title}" scheduled at that time, '
                        "so I didn't create another one."
                    ),
                    event=duplicate,
                )
            event = calendar.create_event(payload)
            verification = calendar.verify_mutation(
                "create", event=event, proposed=payload.model_dump(mode="json")
            )
        elif pending.action == "update":
            if not pending.event_id:
                return CalendarProposalExecution(
                    status="failed",
                    note="I couldn't find that event anymore, so I didn't make the change.",
                )
            # In a chat, what is empty was not spoken of.
            payload = CalendarEventUpdate.model_validate(
                {key: value for key, value in (pending.draft or {}).items() if value is not None}
            )
            event = calendar.update_event(pending.event_id, payload)
            if event is None:
                return CalendarProposalExecution(
                    status="failed",
                    note="That event no longer exists, so I didn't make the change.",
                )
            verification = calendar.verify_mutation(
                "update",
                event=event,
                proposed=payload.model_dump(mode="json", exclude_unset=True),
            )
        else:
            if not pending.event_id:
                return CalendarProposalExecution(
                    status="failed",
                    note="I couldn't find that event anymore, so there's nothing to remove.",
                )
            deleted = calendar.delete_event(pending.event_id)
            verification = calendar.verify_mutation("delete", deleted=deleted)
    except Exception:
        return CalendarProposalExecution(
            status="failed",
            note=(
                "I couldn't make that change, because the details didn't validate. Nothing was "
                "written."
            ),
        )

    if not verification.is_consistent:
        return CalendarProposalExecution(
            status="failed",
            event_id=verification.event_id or pending.event_id,
            note=(
                "I made a change, but it doesn't match what I proposed "
                f"({'; '.join(verification.mismatches)}). Please double-check your calendar."
            ),
            event=event,
        )
    return CalendarProposalExecution(
        status="approved",
        event_id=verification.event_id or pending.event_id,
        event=event,
        note=too_late,
    )


def _still_to_come(payload: CalendarEventCreate) -> tuple[CalendarEventCreate, str | None]:
    """A timer that ran out before its card was approved starts at the click, and of a reminder
    whose time has passed it is said that it will not ring."""

    if not payload.reminder_minutes_before or payload.all_day or payload.recurrence is not None:
        return payload, None
    begins, now = _parse_dt(payload.start_at, label="start_at"), datetime.now(UTC)
    if begins > now:
        return payload, None
    zone = resolve_timezone(payload.timezone, None, "UTC")
    if again := reminding.started_again(payload.title, now.astimezone(begins.tzinfo or zone)):
        return payload.model_copy(update={"start_at": again}), (
            "Its time was already up, so it started when you approved it."
        )
    return payload, "That time has already passed, so this will not remind you."


class CalendarContextService:
    """The plain-chat integration point for calendar-shaped prompts.

    ``handle_prompt`` is the single semantic gate: it asks
    ``CalendarIntentClassifier`` exactly once whether the message is a
    calendar request at all and, if so, which of read/create/update/delete it
    is. There is no deterministic keyword/regex path into calendar behavior --
    a message that merely contains the word "calendar" (e.g. "what is a good
    calendar app?") must fail the classifier and fall through unchanged to
    normal chat. See ``app/services/chat.py`` for how this is wired into a
    chat turn -- it is only reached once the deterministic recovery/coding/
    git/tests/tasks routes have all declined the prompt, so it does not
    re-check ``chat_intent.py`` itself.

    Mutations (create/update/delete) never touch the database here: the
    classifier's draft is validated against the same Pydantic models the API
    uses, then returned as a proposal. Nothing is written until the user
    approves it through the normal ``/api/calendar/events`` endpoints, which
    validate again independently.
    """

    def __init__(self) -> None:
        self.calendar = CalendarService()
        self.classifier = CalendarIntentClassifier()
        #: What the most recent ``handle_prompt`` call did to the calendar.
        #: Every entry point resets it, so it always describes the current
        #: turn and never a previous one. Read by ``NeoChatService`` -- the
        #: same "last_*" reporting idiom ``last_web_debug`` and
        #: ``last_routing_debug`` already use, so no second authority is
        #: introduced: this reports, ``NeoChatService`` decides.
        self.last_execution: CalendarTurnExecution = "none"

    def _fail_closed(self) -> None:
        """Record that a committed calendar mutation could not be completed.

        Every ``return None`` below that follows the model *committing* to
        create/update/delete goes through here. Returning a bare ``None``
        was indistinguishable from "this message had nothing to do with the
        calendar", which is how a request that wrote nothing still reached
        free-text generation with its own wording as the only context.
        """
        self.last_execution = "failed"

    def _read_reply(self, now: datetime) -> str:
        """The user's next two weeks, grouped by day.

        A flat list of ISO timestamps makes the reader do the grouping: to see
        what Thursday looks like they have to scan every line and compare date
        prefixes. Days are the unit people actually think in, so the day is
        stated once as a heading and each entry carries only its time, which
        is the part that differs.
        """
        occurrences = self.calendar.list_events(
            now.isoformat(), (now + timedelta(days=14)).isoformat()
        )
        if not occurrences:
            return "Your calendar has nothing in the next two weeks."

        lines: list[str] = ["Upcoming events:"]
        current_day: date | None = None
        for occurrence in occurrences[:20]:
            try:
                start = _parse_dt(occurrence.occurrence_start, label="start_at")
                if not occurrence.all_day:
                    start = start.astimezone(now.tzinfo)
            except CalendarValidationError:
                # Never drop an event over a value we cannot read: show it
                # verbatim under its own heading rather than hiding it.
                lines.append(f"- {occurrence.title}: {occurrence.occurrence_start}")
                current_day = None
                continue
            if start.date() != current_day:
                current_day = start.date()
                lines.append("")
                lines.append(f"**{_format_day(start)}**")
            if occurrence.all_day:
                when = "All day"
            elif occurrence.occurrence_end:
                try:
                    end = _parse_dt(occurrence.occurrence_end, label="end_at").astimezone(
                        now.tzinfo
                    )
                    when = (
                        f"{start:%H:%M}-{end:%H:%M}"
                        if end.date() == start.date()
                        else f"{start:%H:%M} to {_format_day(end)}, {end:%H:%M}"
                    )
                except CalendarValidationError:
                    when = f"{start:%H:%M}"
            else:
                when = f"{start:%H:%M}"
            lines.append(f"- {when}: {occurrence.title}")
        if len(occurrences) > 20:
            lines.append("")
            lines.append(f"...and {len(occurrences) - 20} more.")
        return "\n".join(lines)

    def _about_set_ones(
        self, wish: str, kind: str, which: str, now: datetime
    ) -> tuple[str, dict[str, Any]] | None:
        """"What reminders do I have?", "how long does my timer run?", "stop the timer"."""

        told = {"response_kind": "calendar_read"}
        if wish == "stop" and kind != "reminder":
            ringing = [
                one.delivery_id for one in self.calendar.pending_reminders()
                if one.insists and reminding.is_a(kind, one.event_title)
            ]  # fmt: skip
            if ringing:
                for delivery in ringing:
                    self.calendar.acknowledge_reminder(delivery)
                return "Stopped.", told
        coming: dict[str, CalendarEventOccurrence] = {}
        for one in self.calendar.list_events(
            now.isoformat(), (now + timedelta(days=366)).isoformat()
        ):
            begins = _parse_dt(one.occurrence_start, label="start_at")
            if begins > now and one.reminder_minutes_before and reminding.is_a(kind, one.title):
                coming.setdefault(one.id, one)
        named = {k: o for k, o in coming.items() if which.casefold() in o.title.casefold()}
        unknown = bool(which and not named)  # all of them are shown, and the person chooses
        coming = named or coming
        if not coming:
            nothing = {"timer": "No timer is running.", "alarm": "No alarm is set."}.get(
                kind, "No reminder is set."
            )
            return nothing, told
        if wish == "stop" and len(coming) == 1 and not unknown:
            return self._build_response_for_decision(
                CalendarDraftDecision(action="delete", event_id=next(iter(coming))), now
            )
        lines = []
        for one in list(coming.values())[:20]:
            begins = _parse_dt(one.occurrence_start, label="start_at").astimezone(now.tzinfo)
            when = (
                f"{reminding.left(begins - now)} left, rings at {begins:%H:%M}"
                if reminding.is_timer(one.title)
                else format_event_when(begins.isoformat(), all_day=one.all_day)
            )
            rule = one.recurrence.model_dump() if one.recurrence else None
            again = f", {words}" if (words := reminding.again(rule)) else ""
            lines.append(f"- **{one.title}**: {when}{again}")
        if len(coming) > 20:
            lines.append(f"\n...and {len(coming) - 20} more.")
        listed = "\n".join(lines)
        if wish == "stop":
            return self._ask("delete", f"Which one should go?\n\n{listed}")
        name = {"timer": "timer", "alarm": "alarm"}.get(kind, "reminder")
        head = f"You have one {name}:" if len(coming) == 1 else f"Your {name}s:"
        return f"{head}\n\n{listed}", told

    def handle_prompt(
        self,
        prompt: str,
        *,
        llm: LLMClient | None,
        timezone: str | None,
        locale: str | None,
    ) -> tuple[str, dict[str, Any]] | None:
        self.last_execution = "none"
        if is_social_pleasantry(prompt):
            # Nothing the classifier could answer would make a greeting a
            # calendar request, so the call is pure latency on the message
            # most likely to be someone's first in a chat.
            return None
        zone = resolve_timezone(timezone, None, "UTC")
        now = datetime.now(zone)
        plain = reminding.timer(prompt, now) or reminding.simple(prompt, now)
        if plain is not None:
            made = self._build_response_for_decision(
                CalendarDraftDecision(is_calendar_action=True, action="create", draft=plain), now
            )
            if made is not None and (known := reminding.relied_on(prompt)):
                return f"{made[0]}\n\n{known}", made[1]
            return made
        if (question := reminding.missing(prompt, now)) is not None:
            return self._ask("create", question)
        if (about := reminding.about_set_ones(prompt)) is not None:
            return self._about_set_ones(*about, now)
        asked, prompt = prompt, reminding.with_clock_times(prompt, now)
        candidates, ids = self._shown_to_the_model(now)
        decision = self.classifier.classify(
            prompt,
            llm=llm,
            now=now,
            timezone_label=str(zone),
            candidate_events=candidates,
        )
        # Read per pass and accumulated, never read once at the end: the
        # refinement pass resets the flag, so a first pass that committed to
        # an unresolvable mutation would otherwise be forgotten the moment a
        # second opinion was asked for.
        unresolved = self.classifier.last_unresolved_mutation
        refinement_ran = False
        if decision is None and looks_like_a_declarative_calendar_statement(prompt):
            # Bounded, one-shot: the primary pass already declined, and the
            # message independently matches a narrow "declarative statement
            # about a dated personal event" shape -- ask once more, never
            # recursively, never on messages that don't match that shape.
            refinement_ran = True
            decision = self.classifier.classify_declarative(
                prompt,
                llm=llm,
                now=now,
                timezone_label=str(zone),
                candidate_events=candidates,
            )
            unresolved = unresolved or self.classifier.last_unresolved_mutation
        if decision is None:
            # The classifier declining is normally just "not a calendar
            # message". It is *not* that when the draft named an action but
            # its date/time could not be resolved exactly -- there the model
            # did commit to a mutation and the application refused to invent
            # the missing precision, which is a failed mutation.
            if unresolved:
                self._fail_closed()
            return self._when(asked) if not unresolved else None
        if decision.action == "read" and (question := self._when(asked)) is not None:
            return question
        draft = decision.draft
        if decision.action == "create" and draft:
            draft = reminding.reminded(draft, asked, now)
        decision = decision.model_copy(
            update={"event_id": ids.get(decision.event_id or ""), "draft": draft}
        )
        result = self._build_response_for_decision(decision, now)
        if result is None:
            return None
        reply, metadata = result
        if refinement_ran:
            # Popped by chat.py before this metadata is spread into
            # add_chat_message / the SSE "done" event -- it never reaches the
            # persisted ChatMessage, only the routing-diagnostic log.
            metadata = {
                **metadata,
                "_calendar_refinement": {
                    "ran": True,
                    "reason": "declarative_statement_shape",
                },
            }
        return reply, metadata

    def _when(self, prompt: str) -> tuple[str, dict[str, Any]] | None:
        """The question for somebody who is to be reminded, where the model found no time."""

        if not reminding.told_to_remind(prompt):
            return None
        return self._ask(
            "create",
            "When should I remind you, and of what? "
            "For example: remind me tomorrow at 9 to call the bank",
        )

    def names_an_event(self, prompt: str) -> bool:
        """Whether a message holds the whole title of an event around these weeks."""

        text, now = prompt.casefold(), datetime.now(UTC)
        words = set(re.findall(r"\w+", text))
        titles = {
            one.title.casefold() for one in self.calendar.list_events(
                (now - timedelta(days=14)).isoformat(), (now + timedelta(days=60)).isoformat()
            )
        }  # fmt: skip
        for title in titles:
            named = re.findall(r"\w+", title)
            if not any(len(word) > 1 and not word.isdigit() for word in named):
                continue
            # "standups" names the standup, and some scripts put no spaces between words.
            if all({word, f"{word}s", f"{word}es"} & words for word in named) or (
                not title.isascii() and title in text
            ):
                return True
        return False

    def _shown_to_the_model(self, now: datetime) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """The events it may choose from, and the real id behind each short one.

        An event that repeats is there once, with its next date: which date is meant is for the
        person to say and for ``date_named`` to find. A small model picks the wrong line of a
        long list, and gets a long id wrong."""

        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        found: dict[str, tuple[datetime, CalendarEventOccurrence]] = {}
        for occ in self.calendar.list_events(
            (now - timedelta(days=14)).isoformat(), (now + timedelta(days=60)).isoformat()
        ):
            begins = _parse_dt(occ.occurrence_start, label="start_at")
            begins = begins if occ.all_day else begins.astimezone(now.tzinfo)
            if occ.id not in found or found[occ.id][0] < today:
                found[occ.id] = begins, occ
        nearest = sorted(found.values(), key=lambda one: abs(one[0] - now))[:40]
        shown, ids = [], {}
        for number, (begins, occ) in enumerate(sorted(nearest, key=lambda one: one[0]), 1):
            ids[f"e{number}"] = occ.id
            one = {"id": f"e{number}", "title": occ.title, "start_at": begins.isoformat()}
            if occ.all_day:
                one["all_day"] = True
            if occ.is_recurring_instance:
                one["repeats"] = self.calendar.get_event(occ.id).recurrence.freq
            shown.append(one)
        return shown, ids

    @staticmethod
    def _changed_rule(event: CalendarEvent, said: dict[str, Any]) -> dict[str, Any] | None:
        """The repetition a change asks for, or ``None`` when it only says the present one again.

        "To 8:30, every day" keeps the end of a daily event and the dates taken out of it."""

        given = {key: value for key, value in said.items() if value is not None}
        if len(set(given.get("by_weekday") or ())) == 7:
            del given["by_weekday"]  # every day of the week
        try:
            new = RecurrenceRule.model_validate(given)
        except ValidationError:
            return said  # refused with the rest of the draft
        old = event.recurrence
        days = set(new.by_weekday or ())
        had = set(old.by_weekday or ()) or (
            {_begins(event).weekday()} if old.freq == "weekly" else set()
        )
        ends = new.until or new.count
        if (new.freq, new.interval) == (old.freq, old.interval) and days in (set(), had):
            if not ends:
                return None
            days = set(old.by_weekday or ())
        kept = {"until": new.until, "count": new.count} if ends else {
            "until": old.until, "count": old.count
        }  # fmt: skip
        return new.model_copy(
            update={"by_weekday": sorted(days) or None, "skip": old.skip, **kept}
        ).model_dump(exclude_none=True)

    def handle_proposal_modification(
        self,
        prompt: str,
        *,
        llm: LLMClient | None,
        timezone: str | None,
        locale: str | None,
        action: str,
        event_id: str | None,
        event_title: str | None,
        draft: dict[str, Any] | None,
        occurrence: str | None = None,
    ) -> tuple[str, dict[str, Any]] | None:
        """Re-propose the *pending* proposal with the user's changes applied.

        This is the modify path's replacement for a context-free
        re-classification. The proposal the user is looking at is the
        baseline and the authority for event identity: ``action`` and
        ``event_id`` are carried straight through from it and are never
        re-derived from the model, so a modification can never silently
        retarget a different event found in the calendar.

        Produces a proposal and nothing else -- the caller still has to get
        an explicit confirmation before anything is written, exactly as for
        a first-time proposal.
        """
        self.last_execution = "none"
        if not draft:
            return None
        zone = resolve_timezone(timezone, None, "UTC")
        now = datetime.now(zone)
        decision = self.classifier.classify_modification(
            prompt,
            llm=llm,
            now=now,
            baseline_action=action,
            baseline_title=event_title,
            baseline_draft=draft,
        )
        if decision is None:
            return None
        merged = merge_modification_into_draft(draft, decision.changes, now=now)
        if merged is None:
            return None
        # Identity comes from the pending proposal, never from the model.
        return self._build_response_for_decision(
            CalendarDraftDecision(
                is_calendar_action=True,
                action=action,
                confidence=decision.confidence,
                event_id=f"{event_id}@{occurrence[:10]}" if occurrence else event_id,
                draft=merged,
            ),
            now,
        )

    @staticmethod
    def _ask(action: str | None, question: str) -> tuple[str, dict[str, Any]]:
        return question, {
            "response_kind": "calendar_clarification",
            "metadata": {"calendar_clarification": {"action": action}},
        }

    def _build_response_for_decision(
        self, decision: CalendarDraftDecision, now: datetime
    ) -> tuple[str, dict[str, Any]] | None:
        if decision.action == "read":
            return self._read_reply(now), {"response_kind": "calendar_read"}
        event_id, _, day = (decision.event_id or "").partition("@")
        existing = self.calendar.get_event(event_id) if event_id else None
        repeats = decision.action != "create" and existing and existing.recurrence is not None
        # Which dates of an event that repeats is asked on its card, with a button for each.
        if decision.clarifying_question and not (
            repeats and (decision.action == "delete" or decision.draft)
        ):
            return self._ask(decision.action, decision.clarifying_question)
        # Every remaining fail-closed exit below sits inside a branch already
        # guarded on a mutating action -- "read" and clarifying questions have
        # returned above -- so each one is a mutation the model committed to
        # that produced nothing, and each records that rather than returning a
        # bare None.
        existing_title: str | None = None
        meant = None
        if decision.action in {"update", "delete"}:
            if existing is None:
                # The event named in the candidate list is gone by the time the
                # model answered (deleted, or the classifier hallucinated an id) --
                # fail closed rather than show a proposal for nothing.
                self._fail_closed()
                return None
            existing_title = existing.title
            if repeats and decision.which_day:
                meant = self.calendar.date_named(existing, decision.which_day, now)
                if meant is None:
                    said = _format_day(date.fromisoformat(decision.which_day))
                    coming = self.calendar.date_meant(existing, None, now)
                    then = coming and _day_of(
                        coming.occurrence_start, now=now, all_day=coming.all_day
                    )
                    after = f" Its next date is {then}. Which date do you mean?" if then else ""
                    return self._ask(
                        decision.action, f"**{existing.title}** is not on {said}.{after}"
                    )
            elif repeats:
                starts = str((decision.draft or {}).get("start_at") or "")[:10]
                if starts and not day:
                    meant = self.calendar.date_named(existing, starts, now)
                meant = meant or self.calendar.date_meant(existing, day, now)

        draft_payload: dict[str, Any] | None = None
        if decision.action in {"create", "update"} and decision.draft:
            draft = {key: value for key, value in decision.draft.items() if value is not None}
            if repeats and isinstance(draft.get("recurrence"), dict):
                rule = self._changed_rule(existing, draft.pop("recurrence"))
                draft |= {"recurrence": rule} if rule else {}
            if decision.action == "update" and not draft:
                self._fail_closed()  # nothing in it is a change
                return None
            # Its times were worked out where the person is, so that is what they are kept with.
            if draft.get("start_at") and isinstance(now.tzinfo, ZoneInfo):
                draft["timezone"] = now.tzinfo.key
            try:
                if decision.action == "create":
                    validated: CalendarEventCreate | CalendarEventUpdate = (
                        CalendarEventCreate.model_validate({**draft, "source": "neo"})
                    )
                else:
                    validated = CalendarEventUpdate.model_validate(draft)
            except Exception:
                self._fail_closed()
                return None
            draft_payload = validated.model_dump(
                mode="json", exclude_unset=decision.action == "update"
            )

        if decision.action in {"create", "update"} and draft_payload is None:
            # The model committed to "create"/"update" but produced nothing
            # actionable -- e.g. "schedule something sometime next week",
            # where no date was ever given. Without this guard that becomes a
            # contentless proposal ("I can add **that event**. Want me to
            # create it?") which the user cannot meaningfully approve and
            # which could only fail validation on confirmation. Fail closed
            # instead, the same way an invalid draft already does.
            self._fail_closed()
            return None

        title = (draft_payload or {}).get("title") or existing_title or "that event"
        only = (
            _day_of(meant.occurrence_start, now=now, all_day=meant.all_day) if meant else None
        )
        summary = describe_calendar_draft(
            decision.action, title, draft_payload, only=only, repeats=repeats
        )
        question = f"Want me to {decision.action} it on your calendar?"
        reply = f"{summary} {'Which should I do?' if meant else question}"
        return reply, {
            "response_kind": "calendar_proposal",
            "metadata": {
                "calendar_proposal": {
                    "action": decision.action,
                    "event_id": event_id or None,
                    "event_title": existing_title,
                    "draft": draft_payload,
                    **({"repeats": True} if repeats else {}),
                    **({"occurrence": meant.occurrence_start} if meant else {}),
                }
            },
        }
