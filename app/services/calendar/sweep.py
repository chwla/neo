"""Periodic background sweep that marks calendar reminders due.

No scheduler library exists anywhere in Neo (no APScheduler/celery/cron), and
every profile has its own SQLite database selected through a contextvar
(``app.services.profile_accounts.profile_database``), so a single global timer
isn't enough by itself -- each sweep cycle has to visit every profile in turn.
This thread *marks* reminders due (writes a ``calendar_reminder_deliveries`` row) to
the second: it sleeps until the next one, and looks again when an event was written.
The pages that are open are told, and then read ``GET /calendar/reminders/pending``
(see ``app/api/routes/calendar.py``), which they also do every half minute by themselves.
"""

from __future__ import annotations

import logging
import os
import threading

from app.services import stay_awake
from app.services.calendar import store
from app.services.calendar.service import CalendarService
from app.services.calendar.store import initialize_calendar_tables
from app.services.computer import activity
from app.services.profile_accounts import list_profiles, profile_database

_LOG = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 30.0

_started = threading.Event()


def _sweep_once() -> tuple[float, bool]:
    """Mark what is due in every profile. Returns the seconds until the next one, and
    whether the computer should stay awake for a timer."""

    wait, awake = SWEEP_INTERVAL_SECONDS, False
    for profile in list_profiles():
        try:
            with profile_database(profile["id"]):
                # A profile provisioned before this feature shipped only gets
                # the table on its next login (`_initialize_profile_storage`).
                # The sweep runs independently of logins, so it has to be able
                # to create its own table too; `CREATE TABLE IF NOT EXISTS` is
                # a cheap no-op once the profile has logged in since.
                initialize_calendar_tables()
                calendar = CalendarService()
                calendar.due_reminders()
                wait = min(wait, calendar.seconds_to_next(wait))
                awake = awake or (calendar.timer_runs() and stay_awake.wanted())
                activity.tidy()
        except Exception:
            _LOG.warning("calendar_reminder_sweep_failed profile=%s", profile["id"], exc_info=True)
    return wait, awake


def _run() -> None:
    held = None
    while True:
        store.WRITTEN.clear()
        wait, awake = _sweep_once()
        if awake and held is None:
            held = stay_awake.working(asked=True)
            held.__enter__()
        elif held is not None and not awake:
            held.__exit__(None, None, None)
            held = None
        store.WRITTEN.wait(max(0.2, wait))


def start_reminder_sweep() -> None:
    """Start the sweep thread once per process.

    A no-op under pytest. ``create_app()`` runs once per real server process
    but many times per test process (each ``TestClient``-based fixture calls
    it fresh), and this thread would otherwise outlive the test that started
    it -- running forever against whatever env-derived paths happen to be
    live at each tick, well after that test's ``monkeypatch`` reverted them.
    That is exactly the kind of leak a test suite's filesystem guard exists to catch.
    """

    if _started.is_set() or os.environ.get("PYTEST_CURRENT_TEST") is not None:
        return
    _started.set()
    threading.Thread(target=_run, name="neo-calendar-reminder-sweep", daemon=True).start()
