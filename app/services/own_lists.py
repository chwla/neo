"""Neo's own tasks, notes and projects, from an ordinary chat.

The model only sorts a message and points at its words. What is saved, ticked off or found, and
what is said about it, is decided here, so nothing is called done that was not. A note that is
found is named in the reply and shown by the interface: its text never becomes part of the
chat, which a later turn may give to an online AI.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.services.calendar.intent import (
    _FIXED_DAY_OFFSETS,
    _WEEKDAY_INDEX,
    CalendarDateResolutionError,
    _parse_clock_time,
    resolve_calendar_date_expression,
)
from app.services.computer import plain
from app.services.computer import wish as apps
from app.services.disclosure import Label, public
from app.services.llm import GenerationCancelled, LLMMessage
from app.services.notes.service import NotesService, NotesValidationError
from app.services.notes.types import NoteCreate
from app.services.projects.service import ProjectsService, ProjectsValidationError
from app.services.projects.types import ProjectCreate
from app.services.provider_runtime.scheduler import Preempted
from app.services.search.intent import _may_ask_model
from app.services.search.long_input import decision_text
from app.services.tasks.service import TasksService, TasksValidationError
from app.services.tasks.types import TaskCreate, TaskListItem

_LOG = logging.getLogger(__name__)
KIND = "own_lists"

#: Only whether the model is worth asking; it never starts anything. "Project" alone is an
#: everyday word of anybody who writes code, so it counts where one is to be made or removed.
_CUE = re.compile(
    r"\b(?:tasks?|to-?dos?|to do list|shopping list|notes?|"
    r"aufgaben?|aufgabenliste|einkaufsliste|notiz(?:en)?|tareas?|notas?|tâches?|"
    r"(?:mes|liste\s+des?)\s+taches?|"  # without its accent "tache" is a stain
    r"tarefas?|compit[oi]|(?:create|start|make|add|set up|new|delete|remove|rename)\b.{0,30}"
    # "a project called Garden", not "a project plan"
    r"\bprojects?(?=\W*$|\s*[.:,!\"'\u201c]|\s+(?:called|named|for|about|in|on|to)\b|\s+(?-i:[A-Z]))|"
    r"projekt\b.{0,40}\b(?:an|erstellen|anlegen)|(?:crea|cr[ée]e[rz]?|cria|criar)\b.{0,30}\bpro\w+t)",
    re.I,
)
#: "How do I change a task?" asks how, and is told so; nothing was to be changed.
_ASKS_HOW = re.compile(
    r"^\W*(?:how|why|what|when|where|which|who|comment|pourquoi|quand|o[uù]|wie|warum|wann|wo|"
    r"c[oó]mo|por\s?qu[eé]|cu[aá]ndo|d[oó]nde|qu[eé]|come|perch[eé]|kaise|kya|hoe|waarom)\b",
    re.I,
)
#: "Write a to-do list for moving house", "Make notes from this": to be written, not to be kept.
#: "Make a shopping list", after a party was planned, as well: it says nothing to put on one.
_TO_BE_WRITTEN = re.compile(
    r"^\W*(?:(?:please|can you|could you)\s+)*(?:write|make|create|draft|generate|suggest|give me|"
    r"prepare)\s+(?:me\s+)?(?:(?:a|an|some|my)\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:lists?(?:\s+(?:for|of|about|to)\b|(?:\s+(?:please|now|for me|then))*\W*$)|"
    r"notes\s+(?:from|on|about|of|for)\b|"
    # Sent to somebody: "a thank you note", "a note to my teacher", but not "a note to call her".
    r"(?:thank[\s-]?you|thanks|apology|sorry|love|farewell|good\s?bye|welcome|condolence|sympathy|"
    r"sick|birthday|greeting|cover|get[\s-]well|congratulat\w+)\s+notes?\b|"
    r"note\s+to\s+(?:my|our|his|her|their|the|an?)\s+\w)", re.I,
)  # fmt: skip
#: "In the Notes app": that one, and not what Neo keeps itself.
_AN_APP = re.compile(
    r"\b(?:tasks?|to-?dos?|notes?|notizen|notas) (?:app|application|program)\b", re.I
)
#: "Make a note: ..." or a first line above what is to be kept. "9:30" and links have no space.
_THEN_THE_TEXT = re.compile(
    r"\s*(?P<head>[^\n:]{3,120})(?::[ \t]+|:?[ \t]*\n)\s*(?P<text>\S[\s\S]*)"
)
#: How a message begins that has a longer text to be kept. "My tasks for today: ..." and "Here are
#: my notes: ..." begin like that too, but what is wanted with those stands further down.
_AN_ORDER = re.compile(
    r"\s*(?:(?:hey|hi|ok|okay|neo|please|can you|could you|would you|bitte|por favor)[\s,]+)*"
    r"(?:add|put|save|make|create|write|jot|keep|store|start|set up|new|"
    r"note (?:down|this|these|that)|"
    r"f[\u00fcu]g\w*|schreib\w*|notier\w*|speicher\w*|erstell\w*|leg\w*|neue\w?|"
    r"a\u00f1ad\w*|agreg\w*|apunt\w*|anot\w*|guard\w*|crea\w*|nuev\w*|"
    r"ajout\w*|enregistr\w*|cr\u00e9e\w*|nouve\w*|adicion\w*|salv\w*|cri[ae]\w*|nov[oa]|"
    r"aggiung\w*|scriv\w*|annot\w*|nuov\w*)\b", re.I,
)  # fmt: skip
_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)]|\[[ x]?\])\s+")
_FAR = 200

_SORT = """You sort messages sent to Neo, an assistant that keeps the user's own tasks, notes and \
projects.
Return exactly one JSON object and nothing else:
{"do": "add_task", "items": ["<words of the message>"], "day": null, "time": ""}

"do" is one of:
- add_task: the user tells you to put something on their task list, to-do list or shopping list. \
items: each thing by itself, in the user's words.
- finish_task: the user tells you to tick off a task, or says that it is done. items: the task.
- add_note: the user tells you to write something down as a note. items: what to write down, in \
the user's words.
- keep_answer: the user wants your last answer saved as a note. items: [].
- find_note: the user asks what a note of theirs says, or whether they have one about something. \
items: what it is about, in one or two words.
- add_project: the user tells you to make a new project in Neo. items: its name.
- change: the user wants a task, note or project that is there deleted, renamed, moved to \
another day or changed in another way. items: [].
- other: everything else, such as a question, an opinion, a list of all tasks, a plan, letter or \
message you should write, something to do with a list or notes that stand in the message, code, an \
app on the computer, or an event in the calendar.
"day" is null unless a task has a day it must be done by. Then it is {"kind": "today"}, \
{"kind": "tomorrow"}, {"kind": "weekday", "weekday": "friday"} or \
{"kind": "explicit_date", "explicit_date": "YYYY-MM-DD"}. "time" is "HH:MM" or "".

Examples:
USER: put stamps and glue on my shopping list
JSON: {"do": "add_task", "items": ["stamps", "glue"], "day": null, "time": ""}
USER: new task, renew the library card by thursday
JSON: {"do": "add_task", "items": ["renew the library card"], "day": {"kind": "weekday", \
"weekday": "thursday"}, "time": ""}
USER: I have swept the yard, tick it off
JSON: {"do": "finish_task", "items": ["swept the yard"], "day": null, "time": ""}
USER: write down that the spare key is with the baker
JSON: {"do": "add_note", "items": ["the spare key is with the baker"], "day": null, "time": ""}
USER: keep that in my notes
JSON: {"do": "keep_answer", "items": [], "day": null, "time": ""}
USER: which paint colour did I note for the hall?
JSON: {"do": "find_note", "items": ["paint hall"], "day": null, "time": ""}
USER: push the fence painting task to monday
JSON: {"do": "change", "items": [], "day": null, "time": ""}
USER: how do I take better notes?
JSON: {"do": "other", "items": [], "day": null, "time": ""}
USER: write a note to my neighbour about the noise
JSON: {"do": "other", "items": [], "day": null, "time": ""}
USER: write a packing list for a week at sea
JSON: {"do": "other", "items": [], "day": null, "time": ""}
USER: turn these notes into a short speech: the bride is a sailor, they met in a storm
JSON: {"do": "other", "items": [], "day": null, "time": ""}"""


class Wish(BaseModel):
    """What the model made of a message. A field it left out says nothing."""

    do: str = "other"
    items: list[str] = Field(default_factory=list)
    day: dict[str, Any] | None = None
    time: str = ""

    @field_validator("items", mode="before")
    @classmethod
    def _one_is_a_list_too(cls, value: Any) -> Any:
        value = [value] if isinstance(value, str) else value or []
        return [str(item) for item in value if item] if isinstance(value, list) else []

    @field_validator("day", mode="before")
    @classmethod
    def _a_day_however_it_is_given(cls, value: Any) -> Any:
        """A small model writes "friday", or {"kind": "friday"}, for what it was shown."""

        if isinstance(value, dict) and value.get("kind") in {"weekday", "explicit_date"}:
            return value
        for said in value.values() if isinstance(value, dict) else [value]:
            word = str(said or "").strip().casefold()
            if word in _WEEKDAY_INDEX:
                return {"kind": "weekday", "weekday": word}
            if word in _FIXED_DAY_OFFSETS:
                return {"kind": word}
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", word):
                return {"kind": "explicit_date", "explicit_date": word}
        return {"kind": "not_understood"} if value else None

    @field_validator("time", mode="before")
    @classmethod
    def _none_is_nothing(cls, value: Any) -> Any:
        return value if isinstance(value, str) else ""


def _words(text: str) -> set[str]:
    """Its words, "plants" and "plant" being one."""

    found = re.findall(r"\w+", text.casefold())
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in found}


def _open_tasks() -> list[TaskListItem]:
    return TasksService().list_tasks(include_done=False, limit=100)[0]


def _named(prompt: str, tasks: Sequence[TaskListItem]) -> list[TaskListItem]:
    """The tasks whose whole title stands in the message."""

    said, text = _words(prompt), prompt.casefold()
    return [
        task for task in tasks
        if (words := _words(task.title)) and any(len(word) > 1 for word in words)
        and (words <= said or (not task.title.isascii() and task.title.casefold() in text))
    ]  # fmt: skip


def concerns(prompt: str) -> bool:
    """Whether the model is worth asking about a message."""

    first = prompt.strip().split("\n", 1)[0]  # what follows is a text, whatever it mentions
    cue = _CUE.search(first[:_FAR] if len(first) > 2 * _FAR else first)
    if not cue and (len(prompt) > 2 * _FAR or not _named(prompt, _open_tasks())):
        return False
    if _TO_BE_WRITTEN.match(prompt):
        return False
    # An app may have the name of something of Neo's: "in my notes" is not the Notes app.
    others = {name for name in apps.installed() if not _CUE.fullmatch(name)}
    return not _AN_APP.search(prompt) and not plain.into_an_app(prompt, others)


def _sorted(prompt: str, *, llm: Any, label: Label) -> Wish | None:
    if llm is None or not _may_ask_model(prompt):
        return None
    try:
        raw = llm.chat([
            LLMMessage(role="system", content=_SORT, source_label=public("builtin:own_lists")),
            LLMMessage(role="user", content=f"USER: {prompt}\nJSON:", source_label=label),
        ], temperature=0.0)
        raw = llm.clean_response(raw) if hasattr(llm, "clean_response") else raw
        found = re.search(r"\{.*\}", raw or "", re.DOTALL)
        return Wish.model_validate(json.loads(found.group(0))) if found else None
    except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
        raise
    except (ValidationError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - without an answer this is an ordinary message
        _LOG.warning("own_lists_not_sorted", exc_info=True)
        return None


def _as_said(prompt: str, item: str) -> str:
    """The words of the message that ``item`` stands for, or nothing if it made them up."""

    words = re.findall(r"\w+", item)
    if not words:
        return ""
    same = re.search(r"(?<!\w)" + r"\W+".join(map(re.escape, words)) + r"(?!\w)", prompt, re.I)
    if same is None and not _words(item) <= _words(prompt):
        return ""
    text = " ".join((same.group(0) if same else item).split())
    return _capital(text)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _due(wish: Wish, now: datetime) -> tuple[str | None, str]:
    """When a task is due, as it is kept and as it is said."""

    if wish.day is None:
        return None, ""
    try:
        day = resolve_calendar_date_expression(wish.day, now=now)
        at = _parse_clock_time(wish.time) if wish.time.strip() else None
    except CalendarDateResolutionError:
        return None, ""
    if day < now.date():
        return None, ""
    said = f"due {day:%a} {day.day} {day:%b}"
    if at is None:
        return day.isoformat(), said
    return datetime.combine(day, at, tzinfo=now.tzinfo).isoformat(), f"{said}, {at:%H:%M}"


def _now(timezone: str | None) -> datetime:
    try:
        return datetime.now(ZoneInfo(timezone)) if timezone else datetime.now().astimezone()
    except (KeyError, ValueError, OSError):  # a zone this computer does not know
        return datetime.now(UTC).astimezone()


def _reply(text: str, **about: Any) -> tuple[str, dict[str, Any]]:
    return text, {"response_kind": KIND, "metadata": {KIND: about} if about else {}}


def _add_tasks(titles: list[str], wish: Wish, now: datetime) -> tuple[str, dict[str, Any]]:
    if not titles:
        return _reply("What should I put on your list? Nothing was added yet.")
    due_at, due = _due(wish, now)
    there = {task.title.casefold() for task in _open_tasks()}
    new = [title for title in dict.fromkeys(titles) if title.casefold() not in there]
    if not new:
        return _reply(
            f"**{titles[0]}** is on your task list already." if len(titles) == 1
            else "All of that is on your task list already."
        )  # fmt: skip
    made = [TasksService().create_task(TaskCreate(title=one, due_at=due_at)) for one in new]
    ending = f", {due}" if due else ""
    if len(made) == 1:
        said = f"Added to your tasks: **{made[0].title}**{ending}."
    else:
        said = f"Added {len(made)} tasks{ending}:\n\n" + "\n".join(f"- {t.title}" for t in made)
    if wish.day is not None and not due:
        said += " I could not tell which day you meant, so it has no due date."
    return _reply(said, did="added", what="task", ids=[task.id for task in made])


def _finish_task(prompt: str, wish: Wish) -> tuple[str, dict[str, Any]]:
    tasks = _open_tasks()
    meant = [words for item in wish.items if (words := _words(_as_said(prompt, item)))]
    named = _named(prompt, tasks)
    # "Mark milk as done" for "Buy milk", and "paid the rent" for "Pay rent".
    found = named or [
        task for task in tasks
        if any(words <= _words(task.title) for words in meant)
    ] or [
        task for task in tasks
        if any(len(words & _words(task.title)) * 2 >= len(_words(task.title)) for words in meant)
    ]  # fmt: skip
    if len(found) > 1:  # "Buy milk" and "Buy milk for Ravi": the longer one was said in full
        longest = max(len(_words(task.title)) for task in found)
        full = [task for task in named if len(_words(task.title)) == longest]
        found = full if len(full) == 1 and len(meant) < 2 else found
    if not found:
        listed = "\n".join(f"- {task.title}" for task in tasks[:8])
        return _reply(
            "I found no open task like that, so nothing was ticked off."
            + (f" Your open tasks:\n\n{listed}" if listed else "")
        )
    if len(found) > max(1, len(meant)):
        listed = "\n".join(f"- {task.title}" for task in found[:8])
        return _reply(f"Which one is done? Nothing was ticked off yet.\n\n{listed}")
    before = {task.id: task.status for task in found}
    for task in found:
        TasksService().set_status(task.id, "done")
    return _reply(
        f"Ticked off: {', '.join(f'**{task.title}**' for task in found)}.",
        did="finished", what="task", ids=list(before), before=before,
    )


def _title(text: str) -> str:
    """The first line, or as much of its first sentence as a list of notes has room for."""

    line = next(line for line in text.splitlines() if line.strip()).strip().lstrip("#").strip()
    line = _BULLET.sub("", line).replace("**", "") or text.strip()
    if len(line) > 80:
        line = re.split(r"(?<=[.!?:\u3002])\s", line, maxsplit=1)[0]
    return line if len(line) <= 80 else f"{line[:80].rsplit(' ', 1)[0].rstrip(' ,;')}\u2026"


def _add_note(text: str, key: str | None) -> tuple[str, dict[str, Any]]:
    text = text.strip()
    if not text:
        return _reply("What should the note say? Nothing was saved yet.")
    note, _ = NotesService().create(NoteCreate(title=_title(text), body=text, write_id=key))
    return _reply(f"Saved in your notes: **{note.title}**", did="added", what="note",
                  ids=[note.id])  # fmt: skip


def _find_note(prompt: str, wish: Wish) -> tuple[str, dict[str, Any]]:
    about = " ".join(wish.items).strip()
    wanted = _words(about) or _words(prompt)
    scores: dict[str, int] = {}
    notes = {}
    for word in {about, *(word for word in wanted if len(word) > 2)} - {""}:
        for note in NotesService().list_notes(q=word, limit=20)[0]:
            notes[note.id] = note
            # The title says what a note is about; its text only mentions it.
            in_title = 3 if _words(word) <= _words(note.title) else 1
            scores[note.id] = scores.get(note.id, 0) + in_title
    if not scores:
        return _reply(f"I found no note about {about}." if about else "I found no such note.")
    best = max(scores.values())
    found = [notes[one] for one in sorted(scores, key=scores.get, reverse=True)
             if scores[one] * 2 > best][:3]  # fmt: skip
    named = ", ".join(f"**{note.title}**" for note in found)
    return _reply(f"This is in your notes: {named}", did="found", what="note",
                  ids=[note.id for note in found])  # fmt: skip


def _add_project(name: str) -> tuple[str, dict[str, Any]]:
    if not name:
        return _reply("What should the project be called? Nothing was created yet.")
    there, _ = ProjectsService().list_projects(q=name, limit=50)
    if any(one.title.casefold() == name.casefold() for one in there):
        return _reply(f"You already have a project called **{name}**.")
    made = ProjectsService().create_project(ProjectCreate(title=name))
    return _reply(f"Created the project **{made.title}**.", did="added", what="project",
                  ids=[made.id])  # fmt: skip


def handle(
    prompt: str,
    *,
    llm: Any,
    label: Label,
    timezone: str | None,
    last_answer: str = "",
    key: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """The reply to a message about the person's own lists, or ``None`` for any other message.

    ``key``: the message's own, so that a turn that runs twice saves one note."""

    parts = _THEN_THE_TEXT.match(prompt)
    text = parts["text"].strip() if parts and _CUE.search(parts["head"]) else ""
    lines = [line for line in text.splitlines() if line.strip()]
    asked, secret = decision_text(prompt), not _may_ask_model(prompt)
    if "\n" in prompt.strip() or len(text) > _FAR or secret:
        # Saved instead of answered would be the worse mistake.
        if not text or not _AN_ORDER.match(prompt) or lines[-1].rstrip().endswith("?"):
            return None
        shown = text if len(text) <= 2 * _FAR else f"{text[:_FAR]} ... {text[-_FAR:]}"
        asked = f"{parts['head'].strip()}: {'<the text>' if secret else shown}"
    wish = _sorted(asked, llm=llm, label=label)
    if wish is None:
        return None
    items = [said for item in wish.items if (said := _as_said(prompt, item))]
    # In a list with bullets, a line without one is no thing to do.
    bullets = [line for line in lines if _BULLET.match(line)] or lines
    bullets = [_capital(_BULLET.sub("", line).strip()) for line in bullets]
    try:
        if wish.do == "add_task":
            titles = items if len(lines) < 2 and items else bullets
            return _add_tasks([title.rstrip(" .") for title in titles], wish, _now(timezone))
        if wish.do == "finish_task":
            return _finish_task(prompt, wish)
        if wish.do == "add_note" or (wish.do == "keep_answer" and text):
            return _add_note(_capital(text) if text else "\n".join(items), key)
        if wish.do == "keep_answer":
            if not last_answer.strip():
                return _reply("There is no answer of mine to save yet, so nothing was saved.")
            return _add_note(last_answer, key)
        if wish.do == "find_note":
            return _find_note(prompt, wish)
        if wish.do == "add_project":
            return _add_project(items[0].rstrip(" .") if items else "")
    except (TasksValidationError, NotesValidationError, ProjectsValidationError) as exc:
        return _reply(f"Nothing was saved: {exc}")
    if wish.do in {"change", "delete"} and not _ASKS_HOW.match(prompt):
        return _reply(
            "Nothing was changed or deleted. From a chat I can add tasks, notes and projects, "
            "tick tasks off and find your notes. Open the one you mean to change or delete it."
        )
    return None
