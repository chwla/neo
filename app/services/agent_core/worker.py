"""Running a session in the background, durably.

Modelled on the chat generation worker, which is the only refresh-safe executor
Neo had: a daemon thread per unit of work, a database lease with a heartbeat, and
cancellation by flipping the row rather than killing the thread.

It replaces ``ThreadPoolExecutor(max_workers=2)`` from the old runner, which was
a process-global cap of two concurrent runs shared across every profile.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import uuid
from collections.abc import Callable

from app.services import stay_awake
from app.services.agent_core import events, store
from app.services.agent_core.completion import CompletionAdjudicator
from app.services.agent_core.loop import AgentLoop, resume_after_approval
from app.services.agent_core.types import EXTERNAL_EXECUTORS, TERMINAL_STATUSES
from app.services.computer.service import COMPUTER
from app.services.provider_runtime import streaming

_LOG = logging.getLogger(__name__)

#: Identifies this process in the lease, so a stale lease can be told apart from
#: one held by a live worker in another process.
PROCESS_WORKER_ID = str(uuid.uuid4())

#: How many heartbeats fit in one lease window.
HEARTBEATS_PER_LEASE = 3

#: Session id -> the profile storage it runs in. Keyed by profile because the
#: concurrency cap is a per-profile preference: counting every profile's runs
#: against each profile's cap let one account's work stall everyone else's.
_ACTIVE: dict[str, str] = {}
#: Sessions that were cancelled while their worker thread is still inside a model
#: call. The thread is still alive -- profile deletion waits on it -- but it no
#: longer holds a turn slot, or one stuck call would block the slot for as long
#: as the provider took to answer.
_RELEASED: set[str] = set()
#: Session id -> the stop scope its model calls run in, so cancelling a run ends the call
#: it is waiting on instead of leaving a local engine to finish it.
_STOPS: dict[str, streaming.StopScope] = {}
#: Answers that came while the worker that asked was still putting its things away. It is
#: started again with them as soon as it has.
_ANSWERED: dict[str, Callable[[], None]] = {}
#: Runs that are over and whose thread is telling the others so. They hold no turn slot, but
#: that reads the profile's database, so profile deletion waits for them too.
_TELLING: set[str] = set()
_when_done: Callable[[], None] | None = None
_LOCK = threading.Lock()


def when_done(tell: Callable[[], None]) -> None:
    """Called, in the run's profile, each time a run has let go of its chat and its slot.

    Whoever waits is started by it, whether or not a window is open to ask.
    """

    global _when_done
    _when_done = tell


def _tell(session_id: str) -> None:
    if _when_done is None:
        return
    try:
        _when_done()
    except Exception:
        # Never what a finished run fails with: an open window looks again within seconds.
        _LOG.exception("agent_after_run_failed session=%s", session_id)


def _forget_with_its_chat(session_id: str) -> None:
    """Its chat was deleted while the task was still in the middle of a step. What it was told
    and read goes now: a guest's database is looked through by nobody later."""

    try:
        store.delete_runs_of_gone_chats()
    except Exception:
        _LOG.warning("agent_run_of_gone_chat_kept session=%s", session_id, exc_info=True)


def _profile_key() -> str:
    from app.core.config import active_profile_storage_dir

    return active_profile_storage_dir.get() or ""


def _let_go(session_id: str) -> None:
    """This worker is done with the run. An answer that came in the meantime sets it going."""

    with _LOCK:
        _ACTIVE.pop(session_id, None)
        _RELEASED.discard(session_id)
        _STOPS.pop(session_id, None)
        go_on = _ANSWERED.pop(session_id, None)
    if go_on is not None:
        go_on()


@stay_awake.working()
def _run_guarded(session_id: str, approval_id: str | None, loop_factory) -> None:
    lease_token = str(uuid.uuid4())
    claimed = None
    try:
        claimed = store.claim_session(session_id, PROCESS_WORKER_ID, lease_token)
    finally:
        if claimed is None:  # nothing to do here, and nothing to hold a turn slot for
            _let_go(session_id)
    if claimed is None:
        _LOG.info("agent_session_already_leased session=%s", session_id)
        return
    stop_heartbeat = threading.Event()

    def beat() -> None:
        # A long tool call can outlast the lease window; refreshing from a side
        # thread keeps a live worker from looking abandoned to the next claimant.
        # A heartbeat that cannot be written means the lease will expire and a
        # second worker may claim this run while this one is still going. So a
        # lost lease, or a beat that keeps failing, cancels the run rather than
        # ending this thread silently.
        failures = 0
        while not stop_heartbeat.wait(store.LEASE_SECONDS / HEARTBEATS_PER_LEASE):
            try:
                alive = store.heartbeat(session_id, lease_token)
            except Exception:
                failures += 1
                _LOG.warning("agent_heartbeat_failed session=%s", session_id, exc_info=True)
                if failures < HEARTBEATS_PER_LEASE - 1:
                    continue
                alive = False
            else:
                failures = 0
            if not alive:
                _LOG.warning("agent_lease_lost session=%s", session_id)
                try:
                    store.cancel_session(session_id)
                except Exception:
                    _LOG.warning("agent_lease_cancel_failed session=%s", session_id, exc_info=True)
                return

    # A new thread starts without the profile's context, and would look for this run in
    # another database: every beat found no lease, so it expired under a run still going.
    context = contextvars.copy_context()
    heart = threading.Thread(
        target=lambda: context.run(beat), name=f"neo-agent-hb-{session_id[:8]}", daemon=True
    )
    heart.start()
    try:
        # The one place that knows there is more than one kind of engine.
        # Everything around it -- the lease above, the heartbeat, the failure
        # handling below, the cancel-by-row-flip contract -- is identical for
        # both, which is the point of branching here rather than anywhere else.
        executor = str((store.get_session(session_id) or {}).get("executor") or "neo")
        if executor in EXTERNAL_EXECUTORS:
            from app.services import external_agents

            # An external run has no approval mechanism to resume into: neither
            # CLI exposes a per-call approval channel in non-interactive mode
            # (see docs/external-agents/cli-surface.md), so a session of this
            # kind never reaches waiting_approval in the first place.
            if not external_agents.run(session_id):
                # Every plan of the person's is used up, and they asked for the automatic
                # choice: Neo's own loop finishes it.
                executor = "neo"
        if executor not in EXTERNAL_EXECUTORS:
            loop = loop_factory()
            stops = streaming.StopScope()
            with _LOCK:
                _STOPS[session_id] = stops
            token = streaming.enter_scope(stops)
            try:
                if approval_id:
                    resume_after_approval(loop, session_id, approval_id)
                else:
                    loop.run(session_id)
            finally:
                streaming.exit_scope(token)
                # Nothing is on the screen in Neo's name while it waits or once it is done.
                row = store.get_session(session_id)
                COMPUTER.release(
                    session_id,
                    finished=row is None or row["status"] in TERMINAL_STATUSES,
                )
    except streaming.StreamStopped:
        # ``release_slot``: the row already says cancelled, as it does when the loop
        # itself notices between steps.
        _LOG.info("agent_session_stopped session=%s", session_id)
    except Exception as exc:
        _LOG.warning("agent_session_failed session=%s", session_id, exc_info=exc)
        session = store.get_session(session_id)
        if session and session["status"] not in TERMINAL_STATUSES:
            store.update_session(
                session_id,
                {
                    "status": "failed",
                    "stop_reason": "failed",
                    "error": str(exc),
                    "summary": f"The run failed: {exc}",
                    "completed_at": store.now_iso(),
                },
            )
            store.append_event(session_id, events.RUN_FAILED, {"detail": str(exc)})
    finally:
        stop_heartbeat.set()
        try:
            store.release_session(session_id, lease_token)
        finally:
            # Even when the release cannot be written -- a run that outlived its
            # deleted profile has no database left -- or the id would hold one of
            # the process's turn slots until restart.
            with _LOCK:
                _TELLING.add(session_id)
            try:
                _let_go(session_id)
                _forget_with_its_chat(session_id)
                _tell(session_id)
            finally:
                with _LOCK:
                    _TELLING.discard(session_id)


def start(session_id: str, *, approval_id: str | None = None, loop_factory=None) -> None:
    """Start (or resume) a session on a background thread.

    The submitting request's context is copied into the thread because Neo
    selects the profile database through a ContextVar. Without the copy the
    worker resolves the base database, finds no such session, and the run sits
    queued forever with nothing logged -- the exact failure the old runner hit.
    """

    context = contextvars.copy_context()
    with _LOCK:
        if session_id in _ACTIVE:
            if approval_id is not None:
                _ANSWERED[session_id] = lambda: context.run(
                    start, session_id, approval_id=approval_id, loop_factory=loop_factory
                )
            return
        _ACTIVE[session_id] = _profile_key()

    factory = loop_factory or default_loop_factory
    thread = threading.Thread(
        target=lambda: context.run(_run_guarded, session_id, approval_id, factory),
        name=f"neo-agent-{session_id[:8]}",
        daemon=True,
    )
    thread.start()


def is_active(session_id: str) -> bool:
    with _LOCK:
        return session_id in _ACTIVE


def active_ids() -> set[str]:
    """Every session with a worker thread in this process, whatever its profile.

    For callers that must not touch a run that is still going: profile deletion,
    which waits for these threads, and the lease sweep, which leaves them alone.
    """

    with _LOCK:
        return set(_ACTIVE) | _TELLING


def slot_holders() -> set[str]:
    """The current profile's sessions that are using a turn slot right now.

    Read by the concurrency cap, which has to count a run that has been handed a
    thread but has not yet flipped its row to ``running``.  Counting only the
    database would let a second turn in through that window. Only this profile's
    runs count, and not one that has been cancelled and is merely letting go.
    """

    profile = _profile_key()
    with _LOCK:
        return {
            session_id
            for session_id, owner in _ACTIVE.items()
            if owner == profile and session_id not in _RELEASED
        }


def release_slot(session_id: str) -> None:
    """Give back a cancelled run's turn slot, and end the model call it is waiting on."""

    with _LOCK:
        if session_id in _ACTIVE:
            _RELEASED.add(session_id)
        stops = _STOPS.get(session_id)
    if stops is not None:
        stops.stop()


#: Minutes in a row a task waits for an AI elsewhere that was asked too much, before it gives up.
WAITS_FOR_ROOM = 5


def default_loop_factory() -> AgentLoop:
    from app.services.agent_core.context import MAX_STEP_OUTPUT
    from app.services.llm import get_llm_client as client_for

    def get_llm_client(**how) -> object:
        client = client_for(route_name="agent", **how)
        client.waits = WAITS_FOR_ROOM
        return client

    def llm() -> object:
        # Generous: a single write_file call carries the whole file body as an
        # argument, and a truncated turn costs an extra round trip to recover. A
        # memory-limited engine gets a smaller ceiling per step (AgentLoop._think).
        return get_llm_client(num_predict=MAX_STEP_OUTPUT, timeout=900)

    def in_apps() -> object:
        # Reasoning before every small step in a window took 3 to 15 seconds each time with
        # gemma4, and the step itself less than one (``loop._way_is_clear``).
        return get_llm_client(num_predict=MAX_STEP_OUTPUT, timeout=900, disable_thinking=True)

    def completion_client() -> object:
        # Without reasoning, like every other short structured call: a model that thinks
        # first used up the limit, and a finished run ended as one Neo could not check.
        return get_llm_client(num_predict=400, timeout=60, disable_thinking=True)

    window, memory_limited = _context_window()
    return AgentLoop(
        llm_factory=llm,
        app_llm_factory=in_apps,
        adjudicator=CompletionAdjudicator(completion_client),
        context_window=window,
        memory_limited=memory_limited,
    )


def _context_window() -> tuple[int | None, bool]:
    """The window an agent run can use, and whether memory is what limits it.

    A local model on the CPU shares this machine's RAM with everything else, so
    its usable window is what memory can hold (``memory_budget``), not the
    model's native window. So does any model on Neo's own engine, where a window
    that does not fit is an error rather than a slower run. Every other engine
    keeps the native window.
    """

    try:
        from app.services.provider_runtime.router import select

        route = select("chat", "agent")
    except Exception:
        return None, False
    record = route.get("model_record") or {}
    native = record.get("context_window")
    provider = route.get("provider_record") or {}
    base_url = str(provider.get("base_url") or "")
    model = str(record.get("model_name") or "")
    try:
        from app.services.llm_registry import engines
        from app.services.native_runtime import residency
        from app.services.provider_runtime import memory_budget

        traits = engines.engine_traits(provider)
        if traits.managed:
            safe = residency.usable_context(model)
        elif not traits.load_per_request or not base_url or not model:
            return native, False
        elif engines.placement(provider, record) != "cpu":
            return native, False
        else:
            safe = memory_budget.safe_context(
                base_url, model, loaded=engines.loaded_state(provider, record)
            )
    except Exception:  # noqa: BLE001 - sizing falls back to the native window
        _LOG.debug("agent_context_budget_unavailable", exc_info=True)
        return native, False
    if not safe or (native and safe >= native):
        return native, False
    return safe, True
