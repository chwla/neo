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

        return {
            "machine": {**found.as_dict(), "summary": wording.describe_machine(found)},
            "goals": chosen,
            "recommendations": [self._present(item, found, installed) for item in ranked],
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
        """Models for the built-in engine, judged for this computer, and three to pick from."""

        from app.services.local_models import downloads, pressure
        from app.services.native_runtime import residency

        chosen = _checked_goals(goals)
        memory = pressure.read()
        found = pressure.spare(probe.detect_native(fresh=fresh), memory)
        models = catalog.native_models()
        ranked = rank(models, found, goals=chosen, limit=len(models), include_unfit=True)
        # One model does everything in Neo, Agent Mode included, so the three suggestions
        # are ones whose tool calls were verified, where there are any.
        dependable = [
            item for item in ranked if catalog.capabilities(item.model)["tools"] == "verified"
        ]
        free_gb = memory.available_gb + residency.held_gb()

        def present(item: Recommendation) -> dict[str, Any]:
            stored = downloads.installed(item.model["native"])
            return {
                "id": item.model["id"], "name": item.model.get("display_name"),
                "download_bytes": item.model["download_bytes"],
                "licence": catalog.licence(item.model),
                "capabilities": catalog.capabilities(item.model),
                "fit": item.fit.as_dict(), "score": round(item.score, 1),
                # Whether there is room for it now, without closing anything.
                "fits_now": item.fit.tier != "too_big" and item.fit.required_gb <= free_gb,
                "plain": wording.plain(item.model, item.fit),
                "store_id": stored["id"] if stored else None,
            }

        return {
            "machine": {**found.as_dict(), "summary": wording.describe_machine(found)},
            "goals": chosen,
            "memory": memory.as_dict(),
            "choices": {
                name: item.model["id"]
                for name, item in (choices(dependable) or choices(ranked)).items()
            },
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
