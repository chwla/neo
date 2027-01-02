"""Saved prompts: list, keep, change and delete them."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.services import saved_prompts as prompts

router = APIRouter(prefix="/prompts", tags=["prompts"])


class Prompt(BaseModel):
    #: Empty takes the first words of the text.
    name: str = Field(default="", max_length=prompts.MOST_NAME)
    text: str = Field(max_length=prompts.MOST_TEXT)

    @field_validator("text")
    @classmethod
    def says_something(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("Write the prompt first.")
        return text.strip()


@router.get("")
def every() -> dict[str, list[dict[str, Any]]]:
    return {"prompts": prompts.every()}


@router.post("", status_code=201)
def keep(payload: Prompt) -> dict[str, Any]:
    try:
        return prompts.keep(payload.name, payload.text)
    except prompts.TooMany as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put("/{identifier}")
def change(identifier: str, payload: Prompt) -> dict[str, Any]:
    changed = prompts.keep(payload.name, payload.text, identifier)
    if changed is None:
        raise HTTPException(status_code=404, detail="This prompt is not there any more.")
    return changed


@router.post("/{identifier}/used", status_code=204)
def used(identifier: str) -> None:
    prompts.used(identifier)


@router.delete("/{identifier}", status_code=204)
def forget(identifier: str) -> None:
    prompts.forget(identifier)
