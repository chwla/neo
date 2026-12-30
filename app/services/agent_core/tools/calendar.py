"""Adapters over ``CalendarService`` for Agent Mode.

Every mutating call is classified ``external_write``, which the permission
overlay (``agent_core/permissions.py``) maps to "ask" in every mode, including
AUTO -- Neo never creates, moves, or removes a calendar event without a human
approving it first, the same way ``deliver_changes`` never leaves the sandbox
unapproved. Reading the calendar stays ``read``, allowed everywhere.
"""

from __future__ import annotations

from pydantic import ValidationError

from app.services.agent_core.tools.base import AgentTool, ToolContext
from app.services.calendar.service import CalendarService
from app.services.calendar.types import CalendarEventCreate, CalendarEventUpdate

RECURRENCE_SCHEMA = {
    "type": "object",
    "properties": {
        "freq": {"type": "string", "enum": ["daily", "weekly", "monthly"]},
        "interval": {"type": "integer", "minimum": 1, "maximum": 365},
        "by_weekday": {
            "type": "array",
            "items": {"type": "integer", "minimum": 0, "maximum": 6},
            "description": "Weekly only. 0=Monday .. 6=Sunday.",
        },
        "until": {"type": "string", "description": "ISO date; mutually exclusive with count."},
        "count": {"type": "integer", "minimum": 1, "maximum": 730},
    },
    "required": ["freq"],
}

_DRAFT_PROPERTIES = {
    "title": {"type": "string"},
    "description": {"type": "string"},
    "location": {"type": "string"},
    "start_at": {"type": "string", "description": "ISO 8601 datetime, with timezone offset."},
    "end_at": {"type": "string"},
    "all_day": {"type": "boolean"},
    "timezone": {"type": "string", "description": "IANA timezone name."},
    "recurrence": RECURRENCE_SCHEMA,
    "reminder_minutes_before": {"type": "array", "items": {"type": "integer"}},
}


#: Of an event that repeats, a change says which of its dates it is about.
_WHICH_DATES = {
    "only_on": {
        "type": "string",
        "description": "For an event that repeats: only this date of it, as YYYY-MM-DD.",
    },
    "every_date": {
        "type": "boolean",
        "description": "For an event that repeats: true to change all of its dates.",
    },
}


def _service() -> CalendarService:
    return CalendarService()


def _one_date(arguments: dict, event_id: str) -> str | None:
    """The one date a change is about, or ``None`` for the whole event."""

    event = _service().get_event(event_id)
    if event is None or event.recurrence is None:
        return None
    if only := str(arguments.get("only_on") or "")[:10]:
        return only
    if arguments.get("every_date") is True:
        return None
    raise ValueError(
        f"'{event.title}' repeats. Pass `only_on` with one date (YYYY-MM-DD), or "
        "`every_date`: true if the user means all of its dates."
    )


def _spoken_of(verb: str):
    """What the person is asked to allow, with the event's name and the dates."""

    def summary(arguments: dict) -> str:
        event_id = str(arguments.get("event_id") or "")
        try:
            event = _service().get_event(event_id)
        except Exception:  # noqa: BLE001 - the question is asked either way
            event = None
        if event is None:
            return f"{verb} calendar event {event_id}"
        if event.recurrence is None:
            return f"{verb} '{event.title}' ({event.start_at})"
        only = str(arguments.get("only_on") or "")[:10]
        return f"{verb} '{event.title}', {f'only on {only}' if only else 'on every date'}"

    return summary


def list_calendar_events(arguments: dict, context: ToolContext) -> str:
    start = arguments.get("start")
    end = arguments.get("end")
    if not start or not end:
        raise ValueError("`start` and `end` are required ISO 8601 datetimes.")
    occurrences = _service().list_events(str(start), str(end))
    if not occurrences:
        return "No events in that range."
    lines = [
        f"{occ.id}: {occ.title} ({occ.occurrence_start}"
        f"{', one date of an event that repeats' if occ.is_recurring_instance else ''})"
        for occ in occurrences
    ]
    return "\n".join(lines)


def create_calendar_event(arguments: dict, context: ToolContext) -> str:
    try:
        payload = CalendarEventCreate.model_validate({**arguments, "source": "neo"})
    except ValidationError as exc:
        raise ValueError(f"Invalid event: {exc}") from exc
    event = _service().create_event(payload)
    return f"Created '{event.title}' at {event.start_at} (id {event.id})."


def update_calendar_event(arguments: dict, context: ToolContext) -> str:
    event_id = arguments.get("event_id")
    if not event_id:
        raise ValueError("`event_id` is required.")
    only = _one_date(arguments, str(event_id))
    # A model that fills every field in means nothing by an empty one.
    fields = {
        key: value
        for key, value in arguments.items()
        if key not in {"event_id", *_WHICH_DATES} and value is not None
    }
    try:
        payload = CalendarEventUpdate.model_validate(fields)
    except ValidationError as exc:
        raise ValueError(f"Invalid update: {exc}") from exc
    if only:
        event = _service().change_date(str(event_id), only, payload)
    else:
        event = _service().update_event(str(event_id), payload)
    if event is None:
        raise ValueError(f"No event with id '{event_id}'{f' on {only}' if only else ''}.")
    return f"Updated '{event.title}', now at {event.start_at}."


def delete_calendar_event(arguments: dict, context: ToolContext) -> str:
    event_id = arguments.get("event_id")
    if not event_id:
        raise ValueError("`event_id` is required.")
    only = _one_date(arguments, str(event_id))
    event = _service().get_event(str(event_id))
    if only and event is not None and _service().skip_date(str(event_id), only):
        return f"Removed '{event.title}' on {only}. Its other dates stay."
    if only or event is None or not _service().delete_event(str(event_id)):
        raise ValueError(f"No event with id '{event_id}'{f' on {only}' if only else ''}.")
    return f"Removed '{event.title}'."


TOOLS = [
    AgentTool(
        name="list_calendar_events",
        description="List calendar events between two ISO 8601 datetimes, expanding recurrence.",
        parameters={
            "type": "object",
            "properties": {
                "start": {"type": "string"},
                "end": {"type": "string"},
            },
            "required": ["start", "end"],
        },
        risk="read",
        handler=list_calendar_events,
        summary=lambda a: f"List calendar events {a.get('start')} to {a.get('end')}",
    ),
    AgentTool(
        name="create_calendar_event",
        description=(
            "Add a new event to the user's calendar. Always confirmed with the user before "
            "it is created, even in fully autonomous mode."
        ),
        parameters={
            "type": "object",
            "properties": _DRAFT_PROPERTIES,
            "required": ["title", "start_at"],
        },
        risk="external_write",
        handler=create_calendar_event,
        summary=lambda a: f"Add '{a.get('title', '(untitled)')}' at {a.get('start_at', '')}",
    ),
    AgentTool(
        name="update_calendar_event",
        description=(
            "Change an existing calendar event (found via list_calendar_events). Always "
            "confirmed with the user first, even in fully autonomous mode."
        ),
        parameters={
            "type": "object",
            "properties": {"event_id": {"type": "string"}, **_WHICH_DATES, **_DRAFT_PROPERTIES},
            "required": ["event_id"],
        },
        risk="external_write",
        handler=update_calendar_event,
        summary=_spoken_of("Change"),
    ),
    AgentTool(
        name="delete_calendar_event",
        description=(
            "Remove an event from the user's calendar. Always confirmed with the user first, "
            "even in fully autonomous mode."
        ),
        parameters={
            "type": "object",
            "properties": {"event_id": {"type": "string"}, **_WHICH_DATES},
            "required": ["event_id"],
        },
        risk="external_write",
        handler=delete_calendar_event,
        summary=_spoken_of("Remove"),
    ),
]
