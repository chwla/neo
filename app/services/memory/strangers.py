"""How close any memory comes to a question by chance, for the embedding model in use.

Every model has its own scale: with one, two unrelated sentences score 0.36, with another 0.7. So
"similar" is not a fixed number. A question is compared with what these made-up people would have
told Neo, and a memory fits only when it comes much closer than theirs do. They are embedded once
per model and kept beside the vectors; nothing about the person is in them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

import numpy
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

_LOG = logging.getLogger(__name__)
_VERSION = "1"

#: How far above their usual closeness a memory has to be, in standard deviations.
CLEARLY = 3.0
#: A memory further than this below the closest one is a side issue.
BEHIND_THE_BEST = 0.1

SAYINGS = (
    "Is a carpenter and has a workshop behind the house",
    "Lives in a small flat near the harbour",
    "Has two brothers and a stepsister",
    "Collects old postage stamps",
    "Prefers to be called by the surname at work",
    "Goes swimming before breakfast",
    "Is saving up for a motorcycle",
    "The passport expires next autumn",
    "Is left-handed",
    "Sings in a choir on Wednesday evenings",
    "Does not like horror films",
    "Has a meeting with the accountant every quarter",
    "Wants to learn how to weld",
    "The washing machine is still under warranty",
    "Grew up on an island",
    "Takes the tram to the office",
    "Has a parrot that repeats everything",
    "Is married and has a grown-up daughter",
    "Keeps a diary",
    "Likes answers with bullet points",
    "Uses an iPad for reading comics",
    "Has high blood pressure",
    "Volunteers at an animal shelter",
    "Studied law but never practised it",
    "Is moving to a new house in spring",
    "The internet contract ends in December",
    "Supports the local football club",
    "Cannot swim",
    "Has an exam in statistics next month",
    "Is planning a wedding for sixty guests",
    "Drinks oat milk",
    "Speaks Portuguese with the grandparents",
    "Runs an online shop for candles",
    "The best friend moved to Canada",
    "Has a sore shoulder from tennis",
    "Is reading a history of the Silk Road",
    "Wakes up at six without an alarm",
    "Donates blood twice a year",
    "Repairs vintage radios",
    "The parking permit is for zone four",
)


def _name(provider) -> str:
    return "\n".join(
        str(part)
        for part in (
            _VERSION,
            provider.provider_name,
            provider.model_name,
            provider.provider_version,
            provider.dimension,
        )
    )


def _read(engine: Engine, name: str) -> numpy.ndarray | None:
    try:
        with engine.connect() as connection:
            stored = connection.execute(
                text("SELECT vectors FROM memory_strangers WHERE model = :name"), {"name": name}
            ).scalar()
    except SQLAlchemyError:  # not made yet
        return None
    if not stored:
        return None
    vectors = numpy.frombuffer(stored, dtype="<f4")
    return vectors.reshape(len(SAYINGS), -1) if vectors.size % len(SAYINGS) == 0 else None


def learn(engine: Engine, provider, should_stop: Callable[[], bool] = lambda: False) -> bool:
    """Embed them for this model, once. False when it could not be finished now."""

    name = _name(provider)
    if _read(engine, name) is not None:
        return True
    vectors = []
    for saying in SAYINGS:
        if should_stop():
            return False
        try:
            vector = numpy.asarray(provider.embed(saying), dtype="<f4")
        except Exception:  # noqa: BLE001 - tried again with the next batch of work
            _LOG.debug("memory_strangers_not_embedded", exc_info=True)
            return False
        length = float(numpy.linalg.norm(vector))
        if not length or vector.size != int(provider.dimension):
            return False
        vectors.append(vector / length)
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS memory_strangers "
                "(model TEXT PRIMARY KEY, vectors BLOB NOT NULL)"
            )
        )
        connection.execute(text("DELETE FROM memory_strangers"))
        connection.execute(
            text("INSERT INTO memory_strangers (model, vectors) VALUES (:name, :vectors)"),
            {"name": name, "vectors": numpy.stack(vectors).tobytes()},
        )
    return True


def fits_from(engine: Engine, provider, question: Sequence[float]) -> float | None:
    """The cosine from which a memory fits ``question``; None while that is not known."""

    known = _read(engine, _name(provider))
    asked = numpy.asarray(question, dtype="<f4")
    length = float(numpy.linalg.norm(asked))
    if known is None or known.shape[1] != asked.size or not length:
        return None
    usual = known @ (asked / length)
    spread = float(usual.std())
    return float(usual.mean()) + CLEARLY * spread if spread else None


__all__ = ("BEHIND_THE_BEST", "SAYINGS", "fits_from", "learn")
