"""What a model was found to be good at, and which models Neo may suggest on its own.

Each catalogue model was run inside Neo on the engine build Neo pins: everyday questions,
facts to remember, harder questions, small coding tasks, Agent Mode, pictures and Research.
The catalogue holds the counts (``native.tested``); the marks here turn them into words.
They were set before the first model was tested. An answer that ran out of time counts as
not right, because that is what someone would see; a fault of Neo or the engine is not counted.

A model that misses the everyday mark can still be chosen by hand. Neo never suggests it,
not even as the fastest one. A model tested on another engine build counts as untested.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.services.local_models.types import Machine, Recommendation

#: Needed before Neo suggests a model for anything: right answers, and facts remembered.
EVERYDAY_MARK = 13 / 16
REMEMBERING_MARK = 4 / 6
GOOD, FAIR = 0.85, 0.60
#: From this share of answers on, running out of time is worth a warning.
OFTEN_LATE = 0.25

#: What people use a model for, what it is called, and the count that says how well it goes.
USES = (
    ("chat", "Chat", "everyday"),
    ("reasoning", "Harder questions", "harder"),
    ("coding", "Coding", "coding"),
    ("agent", "Agent Mode", "agent"),
    ("research", "Research", "research"),
    ("pictures", "Pictures", "pictures"),
)
#: What people will ask of any model. Pictures depend on the model's kind, and Research on
#: what the web returned as much as on the model.
CORE = {"chat", "reasoning", "coding", "agent"}
_WORDS = {"good": "Good", "fair": "Fair", "weak": "Weak", "none": "Not supported",
          "untested": "Not tested"}


def tested(model: dict[str, Any]) -> dict[str, Any]:
    """The counts found on the engine build Neo pins, or nothing."""

    from app.services.native_runtime import manifest

    found = (model.get("native") or {}).get("tested") or {}
    return found if found.get("runtime") == manifest.load().build else {}


def _share(count: Any) -> float | None:
    try:
        right, of = count
        return right / of if of else None
    except (TypeError, ValueError):
        return None


def _level(share: float | None) -> str:
    if share is None:
        return "untested"
    return "good" if share >= GOOD else "fair" if share >= FAIR else "weak"


def uses(model: dict[str, Any]) -> list[dict[str, Any]]:
    """How well the model does each thing, for the interface."""

    from app.services.local_models import catalog

    found, sees = tested(model), catalog.capabilities(model)["vision"]
    rows = []
    for use, name, key in USES:
        level = _level(_share(found.get(key)))
        if use == "pictures" and not model.get("vision") and not sees:
            level = "none"
        # "14 of 16" only where it was counted on this engine build.
        count = found.get(key) if level in ("good", "fair", "weak") else None
        late = (found.get("timeouts") or {}).get(key, 0) if count else 0
        rows.append({"use": use, "name": name, "level": level, "word": _WORDS[level],
                     "right": count[0] if count else None, "of": count[1] if count else None,
                     "late": late})
    return rows


def passed(model: dict[str, Any]) -> bool:
    """Whether the model did well enough in Neo's everyday test."""

    found = tested(model)
    return (
        (_share(found.get("everyday")) or 0.0) >= EVERYDAY_MARK
        and (_share(found.get("remembering")) or 0.0) >= REMEMBERING_MARK
    )


def suggestible(model: dict[str, Any]) -> bool:
    """Whether Neo may suggest this model without being asked."""

    from app.services.local_models import catalog

    # One model does everything in Neo, Agent Mode included.
    return passed(model) and catalog.capabilities(model)["tools"] == "verified"


def sound(model: dict[str, Any]) -> bool:
    """Whether the model is weak at nothing everyone uses, time running out included."""

    return all(row["level"] != "weak" for row in uses(model) if row["use"] in CORE)


def keeps_up(item: Recommendation) -> bool:
    """Whether replies arrive at least as fast as people read."""

    from app.services.local_models.sizing import READING_PACE

    return (item.fit.tokens_per_sec or 0.0) >= READING_PACE


def warnings(item: Recommendation, *, room: bool = True) -> list[str]:
    """What someone should know before choosing this model, the most important first.

    ``room`` says whether it would leave other programs the memory they are using now.
    """

    from app.services.local_models import catalog

    model, found, notes = item.model, tested(item.model), []
    if not found:
        notes.append("Neo has not tested this model yet.")
    elif not passed(model):
        notes.append("It made too many mistakes in Neo's everyday test for Neo to suggest it.")
    if item.fit.tier == "too_big":
        notes.append("It needs more memory than this computer can give it.")
    elif item.fit.tier == "tight":
        notes.append("It only just fits, so close other apps first.")
    elif not room:
        notes.append("It would slow down other apps that are open now.")
    if item.fit.tier != "too_big" and item.fit.tokens_per_sec and not keeps_up(item):
        notes.append("It writes more slowly than most people read on this computer.")
    rows = uses(model)
    levels = {row["use"]: row["level"] for row in rows}
    late = [row["name"] for row in rows if row["late"] and row["late"] / row["of"] >= OFTEN_LATE]
    # What is weak only because of the time it takes is said once, as that.
    weak = [row["name"] for row in rows
            if row["use"] != "chat" and row["level"] == "weak" and row["name"] not in late]
    if late:
        notes.append(f"Often runs out of time on: {', '.join(late)}.")
    if weak:
        notes.append(f"Weak at: {', '.join(weak)}.")
    if levels["pictures"] == "none":
        notes.append("It cannot see pictures.")
    if catalog.capabilities(model)["thinking"] == "always":
        notes.append("It always thinks first, so even short answers take a moment.")
    return notes


def nothing_to_suggest(
    ranked: Sequence[Recommendation], machine: Machine, without_pressure: bool
) -> dict[str, str]:
    """Why no model is suggested here, for a person, and what they can do instead.

    ``without_pressure`` says whether something would be suggested if this computer were
    not already short of memory.
    """

    if machine.usable_memory_gb <= 0:
        return {
            "reason": "unknown",
            "title": "Neo could not measure this computer's memory",
            "detail": "So it cannot tell which model would run well. You can still choose one.",
        }
    if without_pressure:
        return {
            "reason": "busy",
            "title": "This computer is short of memory right now",
            "detail": "Close some apps, or restart the computer, and look again. Neo can "
                      "suggest a model once there is room.",
        }
    able = [item for item in ranked if suggestible(item.model)]
    if not able:
        return {
            "reason": "untested",
            "title": "No model has passed Neo's tests for this version",
            "detail": "You can still choose one yourself.",
        }
    if not any(item.fit.tier in ("comfortable", "good") for item in able):
        least = min(able, key=lambda item: item.fit.required_gb)
        return {
            "reason": "memory",
            "title": "This computer has too little memory for a model Neo can recommend",
            "detail": f"The smallest one that passed Neo's tests, {least.model['display_name']}, "
                      f"needs about {least.fit.required_gb:.1f} GB to itself. About "
                      f"{machine.usable_memory_gb:.1f} GB can be used for AI here.",
        }
    return {
        "reason": "speed",
        "title": "Models that passed Neo's tests would be very slow here",
        "detail": "Each answer would take minutes on this computer's processor.",
    }
