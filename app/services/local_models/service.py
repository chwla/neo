"""Orchestration for local model setup.

Routes stay thin: they parse and validate, this decides. Everything returned from here
is already shaped for the interface, and every model carries its prose alongside its
numbers so that no caller has to reinvent the phrasing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.services.local_models import catalog, installer, probe, wording
from app.services.local_models.sizing import choices, evaluate, rank
from app.services.local_models.types import GOALS, Machine, Recommendation

# The question the wizard asks first, in the words it asks it. Deliberately phrased as
# things a person wants to do, not as capabilities a model has -- someone who does not
# know what a model is still knows whether they want help with writing or with code.
GOAL_CHOICES: list[dict[str, str]] = [
    {
        "id": "chat",
        "label": "General questions and chat",
        "detail": "Everyday help, explanations and ideas.",
    },
    {
        "id": "writing",
        "label": "Writing and editing",
        "detail": "Drafting, rewriting and shortening long text.",
    },
    {
        "id": "coding",
        "label": "Programming",
        "detail": "Reading, writing and explaining code.",
    },
    {
        "id": "reasoning",
        "label": "Difficult problems",
        "detail": "Slower answers, worked through more carefully.",
    },
    {
        "id": "images",
        "label": "Pictures and screenshots",
        "detail": "Describing and answering questions about images.",
    },
    {
        "id": "offline",
        "label": "Working with no internet",
        "detail": "Small and self-contained, for travel or privacy.",
    },
]


def _checked_goals(goals: Sequence[str]) -> list[str]:
    """The goals asked for, once each, in the order given.

    An unknown one is rejected rather than dropped or defaulted: a typo that quietly
    answers for a different goal gives confident, wrong-shaped advice.
    """

    chosen = list(dict.fromkeys(goal for goal in goals if goal))
    if not chosen:
        raise ValueError(f"Choose at least one goal. Expected any of: {', '.join(GOALS)}.")
    for goal in chosen:
        if goal not in GOALS:
            raise ValueError(f"Unknown goal '{goal}'. Expected one of: {', '.join(GOALS)}.")
    return chosen


#: A first model that takes longer than this to arrive gets a smaller one offered beside it.
_A_LONG_WAIT_GB = 9.0


def _sooner(ranked: list[Recommendation], presented: list[dict[str, Any]]) -> dict[str, str] | None:
    """A good small model for somebody who has none yet and would wait long for the best one."""

    if not ranked or any(row["installed"] for row in presented):
        return None
    best = wording.download_gb(ranked[0].model, ranked[0].fit)
    if best < _A_LONG_WAIT_GB:
        return None
    for item, row in zip(ranked[1:], presented[1:], strict=True):
        size = wording.download_gb(item.model, item.fit)
        ready = any(way["kind"] == "one_click" for way in row["install_options"])
        if ready and item.fit.tier == "comfortable" and 0 < size <= best / 3:
            return {"id": item.model["id"], "wait": wording.download_wait(size)}
    return None


class LocalModelsService:
    def goals(self) -> dict[str, Any]:
        return {"goals": GOAL_CHOICES}

    def machine(self, *, fresh: bool = False) -> dict[str, Any]:
        found = probe.detect(fresh=fresh)
        return {**found.as_dict(), "summary": wording.describe_machine(found)}

    def recommendations(
        self,
        *,
        goals: Sequence[str] = ("chat",),
        limit: int = 40,
        include_unfit: bool = True,
        fresh: bool = False,
    ) -> dict[str, Any]:
        chosen = _checked_goals(goals)
        found = probe.detect(fresh=fresh)
        models = catalog.get_models()
        ranked = rank(models, found, goals=chosen, limit=limit, include_unfit=include_unfit)
        installed = installer.installed_tags()
        presented = [self._present(item, found, installed) for item in ranked]

        return {
            "machine": {**found.as_dict(), "summary": wording.describe_machine(found)},
            "goals": chosen,
            "recommendations": presented,
            "sooner": _sooner(ranked, presented),
        }

    def model(self, model_id: str, *, goals: Sequence[str] = ("chat",)) -> dict[str, Any]:
        chosen = _checked_goals(goals)

        row = catalog.get_model(model_id)
        if row is None:
            raise LookupError(f"No model called '{model_id}' in the catalog.")

        found = probe.detect()
        models = catalog.get_models()
        # Ranked among the whole catalog, so that its score means what it means in the
        # list: quality is judged as a share of the best model there is.
        ranked = rank(models, found, goals=chosen, limit=len(models), include_unfit=True)
        item = next((each for each in ranked if each.model.get("id") == model_id), None)
        if item is None:
            # Not a candidate for these goals at all -- a model that cannot see, asked
            # about for pictures -- but how it would fit is still worth answering.
            item = Recommendation(model=row, fit=evaluate(row, found, goal=chosen[0]), score=0.0)
        presented = self._present(item, found, installer.installed_tags())
        presented["manual_steps"] = catalog.manual_steps(row)
        return presented

    def installed(self) -> dict[str, Any]:
        """Which catalog models are already downloaded, and whether an engine is there."""

        tags = installer.installed_tags()
        return {
            "engine_available": installer.engine_available(),
            "installed": sorted(
                model["id"]
                for model in catalog.get_models()
                if model.get("ollama") and model["ollama"] in tags
            ),
        }

    def native_catalogue(
        self, *, goals: Sequence[str] = ("chat",), fresh: bool = False
    ) -> dict[str, Any]:
        """Models for the built-in engine, judged for this computer, and up to three to pick from.

        Only a model that passed Neo's everyday test is suggested. There may be none.
        """

        from app.services.local_models import downloads, pressure, setup, suitability
        from app.services.native_runtime import residency
        from app.services.provider_runtime.memory_budget import SystemMemory

        chosen = _checked_goals(goals)
        memory = pressure.read()
        machine = probe.detect_native(fresh=fresh)
        found = pressure.spare(machine, memory)
        models = catalog.native_models()

        # What ordinary use of each model takes, and what it may take with the other programs
        # left alone: what is free now, and what Neo's own engine would give back.
        needs = {m["id"]: residency.expected(m, memory.total_gb) / 1024**3 for m in models}
        free_gb = memory.available_gb + residency.held_gb()
        spare_gb = free_gb - SystemMemory(memory.total_gb, 0.0).headroom_gb

        def room(item: Recommendation) -> bool:
            return not memory.total_gb or needs[item.model["id"]] <= spare_gb

        def sees(model: dict[str, Any]) -> bool:
            return bool(catalog.capabilities(model)["vision"])

        def judged(computer: Machine) -> tuple[list[Recommendation], dict[str, Recommendation]]:
            ranked = rank(models, computer, goals=chosen, limit=len(models), include_unfit=True)
            able = [i for i in ranked if suitability.suggestible(i.model)]
            # Fitting is not enough: a suggested model also leaves the rest of the computer
            # alone and keeps up with reading, unless no model here does. Of those, one with
            # a weak spot is suggested only if there is no other. Among models that do all
            # that, the recommended one sees pictures if any does.
            well = [i for i in able if room(i) and suitability.keeps_up(i)]
            sound = [i for i in well if suitability.sound(i.model)]
            return ranked, choices(sound, sees) or choices(well, sees) or choices(able)

        ranked, suggested = judged(found)
        nothing = None if suggested else suitability.nothing_to_suggest(
            ranked, found, found is not machine and bool(judged(machine)[1])
        )
        sizes = setup.sizes(models)

        def present(item: Recommendation) -> dict[str, Any]:
            stored = downloads.installed(item.model["native"])
            fits, need = item.fit.tier != "too_big", needs[item.model["id"]]
            now = fits and need <= free_gb
            return {
                "id": item.model["id"], "name": item.model.get("display_name"),
                "download_bytes": item.model["download_bytes"],
                "licence": catalog.licence(item.model),
                "capabilities": catalog.capabilities(item.model),
                "fit": item.fit.as_dict(), "score": round(item.score, 1),
                # Whether there is room for it now, without closing anything.
                "fits_now": now,
                "memory_gb": round(need, 1),
                # Whether it would also leave other programs their room and keep up.
                "runs_well": fits and room(item) and suitability.keeps_up(item),
                "plain": wording.plain(item.model, item.fit),
                "uses": suitability.uses(item.model),
                "tested": bool(suitability.tested(item.model)),
                "passed": suitability.passed(item.model),
                "suggestible": suitability.suggestible(item.model),
                "warnings": suitability.warnings(item, room=room(item) or not now),
                "setup": sizes[item.model["id"]],
                "store_id": stored["id"] if stored else None,
            }

        return {
            "machine": {**found.as_dict(), "summary": wording.describe_machine(found)},
            "goals": chosen,
            "memory": memory.as_dict(),
            "choices": {name: item.model["id"] for name, item in suggested.items()},
            "nothing_to_suggest": nothing,
            "models": [present(item) for item in ranked],
            "support": [
                {"id": model["id"], "name": model.get("display_name"),
                 "purpose": model.get("purpose"), "download_bytes": model["download_bytes"],
                 "licence": catalog.licence(model),
                 "store_id": (downloads.installed(model["native"]) or {}).get("id")}
                for model in catalog.support_models()
            ],
        }

    def _present(
        self, item: Recommendation, machine: Machine, installed: set[str]
    ) -> dict[str, Any]:
        payload = item.as_dict()
        payload["plain"] = wording.plain(item.model, item.fit)
        payload["install_options"] = catalog.install_options(item.model, machine)
        payload["installed"] = bool(item.model.get("ollama") and item.model["ollama"] in installed)
        return payload
