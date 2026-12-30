"""How the person arranges their memory: categories, and what never leaves this computer.

Kept beside the memories rather than in them. The records, their history, encryption and
indexes stay as they are, an older Neo simply does not see this table, and a memory nobody
arranged gets its category from what it is about, without a model.

What replaces a memory takes over its place: a corrected one stays where the person put it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.services.memory.contracts import Sensitivity
from app.services.memory.policy import classify_sensitivity
from app.services.memory.taxonomy import InitialDomain, MemoryType

#: Neo's own categories: key, name, and what belongs there.
CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("about_me", "About me", "Your name, age, languages and other facts about you"),
    ("people", "People", "Family, friends and others in your life"),
    ("work", "Work and school", "Your job, studies and what you learn"),
    ("health", "Health", "Health, food you can't have, sport"),
    ("home", "Home and places", "Where you live, places and trips"),
    ("likes", "Likes and dislikes", "What you enjoy and what you don't"),
    ("answers", "How to answer me", "How Neo should write. It follows these in every chat"),
    ("goals", "Goals and plans", "What you want to reach"),
    ("projects", "Projects", "What you are working on"),
    ("dates", "Dates and events", "What happens when"),
    ("other", "Other", "Everything else"),
)
_KEYS = frozenset(key for key, _, _ in CATEGORIES)
MAX_OWN = 40
MAX_NAME, MAX_ABOUT = 40, 160

_FOR_TYPE = {
    MemoryType.IDENTITY: "about_me",
    MemoryType.EDUCATION: "work",
    MemoryType.EMPLOYMENT: "work",
    MemoryType.PREFERENCE: "likes",
    MemoryType.GOAL: "goals",
    MemoryType.PROJECT: "projects",
    MemoryType.EVENT: "dates",
    MemoryType.ACTIVITY: "dates",
}
_FOR_DOMAIN = {
    InitialDomain.HEALTH_FITNESS.value: "health",
    InitialDomain.TRAVEL.value: "home",
    InitialDomain.CAREER.value: "work",
    InitialDomain.LEARNING.value: "work",
}
_HOME_SLOTS = re.compile(r"(?:^|[:._])(?:location|home|address|city|country|residence)(?:$|[:._])")
#: Somebody else in the person's life, in the languages people most often write to Neo in.
#: What it misses lands in another category and can be moved; nothing depends on it.
_PEOPLE = re.compile(
    r"\b(?:mother|father|mum|mom|dad|parents?|sisters?|brothers?|sons?|daughters?|kids?|children"
    r"|child|wife|husband|partner|girlfriend|boyfriend|fianc[ée]e?|friends?|cousins?|uncles?"
    r"|aunts?|nieces?|nephews?|grand(?:mother|father|ma|pa|parents?|sons?|daughters?)|colleagues?"
    r"|neighbou?rs?|roommates?|flatmates?|housemates?|boss|bab(?:y|ies)|twins"
    r"|(?:my|his|her) ex|(?:mother|father|sister|brother|son|daughter)s?-in-law"
    r"|mutter|vater|schwester|bruder|sohn|tochter|freund(?:in)?|ehe(?:frau|mann)"
    r"|madre|padre|herman[ao]s?|hij[ao]s?|espos[ao]|amig[ao]s?"
    r"|mère|père|sœur|frère|fils|fille|mari|amie?s?"
    r"|moeder|vader|zus|broer|zoon|dochter|vriend(?:in)?)\b",
    re.IGNORECASE,
)


def _words(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE)


#: Where a plain sentence belongs that nobody sorted, the first that fits. Like the people
#: above: English first, the plainest words of a few other languages, and nothing but the
#: list on the Memory page depends on it.
_BY_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "likes",
        _words(
            r"I(?:['’]m| am)? (?:really |also |absolutely |a (?:big |huge )?)?(?:like|love|enjoy"
            r"|hate|dislike|prefer|adore|loathe|fan of|fond of|(?:not )?into|not a (?:big "
            r"|huge )?fan of|crazy about|mad about|bored by|tired of)"
            r"|I (?:do not|don['’]t|can['’]t|cannot|never) (?:really )?(?:like|enjoy|stand|bear)"
            r"|(?:likes|loves|enjoys|hates|dislikes|prefers|adores|loathes)(?! to be\b)"
            r"|favou?rites?|ich (?:mag|liebe|hasse)|me (?:gusta|encanta)n?|j['’](?:aime|adore)"
            r"|je (?:déteste|préfère)|ik (?:hou|haat)"
        ),
    ),
    (
        "goals",
        _words(
            r"(?:want|wants|hope|hopes|plan|plans|aim|aims|intend|intends|try|trying|planning"
            r"|hoping|(?:would|I['’]d) (?:really )?(?:like|love)) to|sav(?:e|ing) (?:up )?for"
            r"|dream(?:s|ing)? of|need to (?:save|reach|finish)"
            r"|(?:training|train|practi[sc]ing) for|(?:one|some) ?day|goals?|ich will|quiero"
            r"|je veux|ik wil"
        ),
    ),
    (
        "health",
        _words(
            r"allerg\w*|alérgic\w*|intoleran\w*|vegetari\w*|végétari\w*|vegan\w*|vegano|veganer\w*"
            r"|diet|coeliac|celiac|gluten|diabet\w*|asthma\w*|asma|migraines?|epilep\w*"
            r"|blood pressure|medicines?|medication|tablets?|pills?|insulin|surgery|operation"
            r"|injur\w*|pregnan\w*|blood (?:type|group|sugar)|glasses|contact lenses|hearing aids?"
            r"|swell\w*|rash|doctor|dentist|physio\w*|therap\w*|hospital appointment"
            r"|(?:can['’]t|cannot|must not|don['’]t|do not) (?:eat|drink)"
            r"|bro(?:ke|ken) (?:my|a|an) (?:\w+ )?(?:arm|leg|ankle|wrist|foot|hand|rib|nose|hip"
            r"|finger|toe)|yoga|pilates|gym|jogging|marathon|work ?outs?"
            r"|(?:go|goes|went) (?:running|swimming)"
        ),
    ),
    (
        "projects",
        _words(
            r"(?:I['’]m|I am|we['’]re|we are) (?:building|writing|making|restoring|renovating"
            r"|designing|developing|working on|setting up)"
        ),
    ),
    (
        "work",
        _words(
            r"work(?:s|ing|ed)? (?:as|at|for|in)|jobs?|career|employer|salary|shifts?|retired"
            r"|promot(?:ed|ion)|office|colleagues?|clients?|contract|apprentice\w*|internship"
            r"|(?:run|runs|own|owns) (?:a|an|my own|the) (?:\w+ )?(?:business|company|shop|store"
            r"|bakery|caf[ée]|restaurant|studio|farm|school|practice)|(?:bachelor|master)['’]?s"
            r"|phd|freelanc\w*|self-employed|stud(?:y|ies|ying)|learn(?:s|ing)?|teach(?:es|ing)?"
            r"|degree|university|college|school|exams?|thesis|homework|arbeite|studiere|lerne"
            r"|trabajo|estudio|travaille|étudie|werk (?:als|bij|in|voor)|studeer"
        ),
    ),
    (
        "dates",
        _words(
            r"birthdays?|anniversar(?:y|ies)|appointments?|deadlines?|due (?:on|in|by)|expires?"
            r"|(?:runs? out|ends?|starts?|begins?|opens?|closes?) (?:on|in|at)"
            r"|every (?:other )?(?:mon|tues|wednes|thurs|fri|satur|sun)day"
            r"|(?:on|is|are|this|next) (?:mon|tues|wednes|thurs|fri|satur|sun)days?"
            r"|\d{1,2}(?:st|nd|rd|th)? (?:of )?(?:january|february|march|april|may|june|july"
            r"|august|september|october|november|december)"
            r"|(?:january|february|march|april|may|june|july|august|september|october|november"
            r"|december) \d{1,2}|\d{4}-\d{2}-\d{2}|geburtstag|cumpleaños|anniversaire|verjaardag"
        ),
    ),
    (
        "home",
        _words(
            r"live[sd]? (?:in|at|near|on|by)|living (?:in|at|near)|mov(?:ed|ing) to|address"
            r"|landlord|(?:we|I) rent|house|home|flat|apartment|garden|garage|cellar|attic|kitchen"
            r"|bedroom|bathroom|boiler|fence|keys?|wi-?fi|bins|park(?:s|ing)? (?:on|in|at)"
            r"|neighbou?rhood|trips?|holidays?|vacation|flights?|fly(?:ing)? to"
            r"|travel(?:s|ling|ing)?|passport|going to (?-i:[A-Z])\w+|wohne|vivo en|habite|woon"
        ),
    ),
    (
        "about_me",
        re.compile(
            r"\A\s*(?:I|I['’](?:m|ve|d|ll)|my|we|our|ich|mein|soy|tengo|me llamo|mi|je|j['’]\w+"
            r"|mon|ma|ik|mijn|(?:the )?user|has|is|was|speaks|plays|drives|owns|wears"
            r"|collects|can|can['’]t)\b",
            re.IGNORECASE,
        ),
    ),
)


#: Something typed on the Memory page that tells Neo what to do: "Keep answers short".
_WISH = re.compile(
    r"\s*(?:please\s+)?(?:(?:always|never|do\s+not|don['’]t)\s+)?"
    r"(?:answer|reply|respond|explain|use|write|format|(?:call|address|give|show|tell|ask)\s+me"
    r"|keep\s+(?:it|things|(?:your\s+|the\s+)?(?:answers?|repl(?:y|ies)|explanations?|sentences?)))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Place:
    """Where one memory stands. ``chosen``: the person put it there themselves."""

    category: str
    chosen: bool = False
    here_only: bool = False


class ShelfError(ValueError):
    """What the person asked for cannot be done; the message is for them."""


def suggested(memory_type: MemoryType | str, domain: str, slot: str, said: str) -> str:
    """The category of a memory nobody put anywhere yet."""

    try:
        kind = MemoryType(memory_type)
    except ValueError:
        kind = MemoryType.KNOWLEDGE
    if (
        kind is MemoryType.PREFERENCE
        and domain in (InitialDomain.GLOBAL.value, InitialDomain.COMMUNICATION.value)
        and re.search(
            r"answer|repl(?:y|ies)|respon|verbos|tone|format|languag|explan",
            f"{slot} {said}",
            re.IGNORECASE,
        )
    ):
        return "answers"
    if domain in _FOR_DOMAIN and kind not in (MemoryType.GOAL, MemoryType.PROJECT):
        return _FOR_DOMAIN[domain]
    if kind is MemoryType.IDENTITY and _HOME_SLOTS.search(slot):
        return "home"
    if kind in (MemoryType.KNOWLEDGE, MemoryType.EVENT, MemoryType.ACTIVITY) and _PEOPLE.search(
        said
    ):
        return "people"
    if kind is MemoryType.KNOWLEDGE:
        return next((place for place, words in _BY_WORDS if words.search(said)), "other")
    return _FOR_TYPE.get(kind, "other")


# -- the person's own categories ---------------------------------------------------------


def categories(db: Session) -> list[dict[str, object]]:
    """Neo's categories and then the person's own, in the order they were made."""

    listed = [
        {"key": key, "name": name, "about": about, "own": False} for key, name, about in CATEGORIES
    ]
    if _exists(db):
        listed += [
            {"key": row.key, "name": row.name, "about": row.about, "own": True}
            for row in db.execute(
                text("SELECT key, name, about FROM memory_own_categories ORDER BY rowid")
            )
        ]
    return listed


def make_category(db: Session, name: str, about: str = "") -> str:
    name, about = _name(db, name), about.strip()[:MAX_ABOUT]
    if sum(1 for one in categories(db) if one["own"]) >= MAX_OWN:
        raise ShelfError(f"You can have up to {MAX_OWN} categories of your own.")
    _create(db)
    key = f"own-{uuid4().hex[:12]}"
    db.execute(
        text("INSERT INTO memory_own_categories (key, name, about) VALUES (:key, :name, :about)"),
        {"key": key, "name": name, "about": about},
    )
    return key


def change_category(
    db: Session, key: str, *, name: str | None = None, about: str | None = None
) -> None:
    _own(db, key)
    if name is not None:
        db.execute(
            text("UPDATE memory_own_categories SET name = :name WHERE key = :key"),
            {"key": key, "name": _name(db, name, besides=key)},
        )
    if about is not None:
        db.execute(
            text("UPDATE memory_own_categories SET about = :about WHERE key = :key"),
            {"key": key, "about": about.strip()[:MAX_ABOUT]},
        )


def remove_category(db: Session, key: str) -> None:
    """Take a category away. Its memories stay and go back to where Neo would put them."""

    _own(db, key)
    db.execute(text("UPDATE memory_places SET category = NULL WHERE category = :key"), {"key": key})
    db.execute(text("DELETE FROM memory_own_categories WHERE key = :key"), {"key": key})


def _own(db: Session, key: str) -> None:
    if not any(one["own"] and one["key"] == key for one in categories(db)):
        raise ShelfError("Only a category you made yourself can be changed or removed.")


def _name(db: Session, name: str, besides: str | None = None) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise ShelfError(f"Give the category a name of up to {MAX_NAME} characters.")
    if any(
        str(one["name"]).casefold() == name.casefold() and one["key"] != besides
        for one in categories(db)
    ):
        raise ShelfError(f"There is a category called {name} already.")
    return name


# -- where a memory stands ---------------------------------------------------------------


def places(db: Session, memory_ids: Iterable[str]) -> dict[str, dict[str, object]]:
    """What the person decided about these memories, or about what they replaced."""

    wanted = {str(one): str(one) for one in memory_ids}
    found: dict[str, dict[str, object]] = {}
    if not wanted or not _exists(db):
        return found
    seen: set[frozenset[tuple[str, str]]] = set()
    # A memory may have been corrected or moved any number of times.
    while wanted and (steps := frozenset(wanted.items())) not in seen:
        seen.add(steps)
        rows = {
            row.memory_id: {
                "category": row.category,
                "here_only": bool(row.here_only),
            }
            for row in db.execute(
                text(
                    "SELECT memory_id, category, here_only FROM memory_places "
                    "WHERE memory_id IN :ids"
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": list(set(wanted.values()))},
            )
        }
        for memory_id, at in list(wanted.items()):
            if at in rows:
                found[memory_id] = rows[at]
                del wanted[memory_id]
        before = _replaced(db, set(wanted.values()))
        wanted = {one: before[at] for one, at in wanted.items() if at in before}
    return found


def known(db: Session, category: str | bool | None) -> None:
    if category is not None and all(one["key"] != category for one in categories(db)):
        raise ShelfError("There is no such category.")


def place(db: Session, memory_id: str, **decided: str | bool | None) -> None:
    """Keep what the person decided about one memory: ``category`` (None: Neo chooses) and
    ``here_only``. What is not named stays as it was."""

    known(db, decided.get("category"))
    now = places(db, [memory_id]).get(memory_id) or {"category": None, "here_only": False}
    now |= decided
    _create(db)
    db.execute(
        text(
            "INSERT INTO memory_places (memory_id, category, here_only) "
            "VALUES (:id, :category, :here_only) ON CONFLICT(memory_id) DO UPDATE SET "
            "category = excluded.category, here_only = excluded.here_only"
        ),
        {"id": memory_id, "category": now["category"], "here_only": int(bool(now["here_only"]))},
    )


def tidy(db: Session) -> None:
    """Forget where memories stood that are gone."""

    if _exists(db):
        db.execute(
            text("DELETE FROM memory_places WHERE memory_id NOT IN (SELECT id FROM memory_records)")
        )


def before(db: Session, memory_id: str) -> list[str]:
    """What this memory replaced, the latest first."""

    earlier, at = [], memory_id
    while (at := _replaced(db, {at}).get(at)) is not None and at not in earlier:
        earlier.append(at)
    return earlier


def stands(
    memory: dict[str, object] | None, *, memory_type: str, domain: str, slot: str, said: str
) -> Place:
    chosen = (memory or {}).get("category")
    return Place(
        category=str(chosen or suggested(memory_type, domain, slot, said)),
        chosen=bool(chosen),
        here_only=bool((memory or {}).get("here_only")),
    )


def is_a_wish(said: str) -> bool:
    """Whether the person, writing a memory themselves, tells Neo how to answer."""

    return _WISH.match(said) is not None


def filed_under(db: Session, category: str) -> set[str]:
    """The memories the person put in ``category``, and what took the place of one of them."""

    if not _exists(db):
        return set()
    decided = {
        row.memory_id: row.category
        for row in db.execute(text("SELECT memory_id, category FROM memory_places"))
    }
    found = latest = {one for one, its in decided.items() if its == category}
    while latest:
        latest = {
            row.from_memory_id
            for row in db.execute(
                text(
                    "SELECT from_memory_id FROM memory_relations "
                    "WHERE relation_type = 'supersedes' AND to_memory_id IN :ids"
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": list(latest)},
            )
            if row.from_memory_id not in decided
        }
        if latest <= found:
            break
        found = found | latest
    return found


def here_only(db: Session, memory_ids: Iterable[str]) -> set[str]:
    """Those that never leave this computer: the person said so, or they are private anyway."""

    ids = [str(one) for one in memory_ids]
    if not ids:
        return set()
    kept = {one for one, decided in places(db, ids).items() if decided["here_only"]}
    return kept | {
        row.id
        for row in db.execute(
            text(
                "SELECT id, sensitivity, display_text FROM memory_records WHERE id IN :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": ids},
        )
        if private(row.sensitivity, row.display_text)
    }


#: What a memory that is only a value ("Kit", "34") is the answer to.
_CALLED = {
    "identity:global:name": "Name",
    "identity:global:age": "Age",
    "identity:global:origin": "From",
    "identity:global:employer": "Works at",
    "identity:global:occupation": "Work",
    "identity:global:current_location": "Lives in",
}
_A_SENTENCE = re.compile(r"\b(?:I|my|we|our|me)\b|['’]m\b|[.!?。]\s*$", re.IGNORECASE)


def called(slot: str | None, said: str | None) -> str | None:
    """The words to put before it on screen, or None if it speaks for itself."""

    text = (said or "").strip()
    if not text or len(text.split()) > 5 or _A_SENTENCE.search(text):
        return None
    return _CALLED.get(slot or "")


def private(sensitivity: str, said: str | None) -> bool:
    """Health, where somebody lives, the number of a passport or an account: nobody has to say
    that these stay here. By what a memory says as well, because one typed on the Memory page
    of an earlier Neo was stored like any other."""

    return sensitivity != Sensitivity.NORMAL.value or (
        classify_sensitivity(said or "") is not Sensitivity.NORMAL
    )


def _replaced(db: Session, memory_ids: set[str]) -> dict[str, str]:
    """For each memory the one it took the place of."""

    if not memory_ids:
        return {}
    return {
        row.from_memory_id: row.to_memory_id
        for row in db.execute(
            text(
                "SELECT from_memory_id, to_memory_id FROM memory_relations "
                "WHERE relation_type = 'supersedes' AND from_memory_id IN :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": list(memory_ids)},
        )
    }


def _exists(db: Session) -> bool:
    return (
        db.execute(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_places'")
        ).first()
        is not None
    )


def _create(db: Session) -> None:
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS memory_places (memory_id TEXT PRIMARY KEY, category TEXT, "
            "here_only INTEGER NOT NULL DEFAULT 0)"
        )
    )
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS memory_own_categories (key TEXT PRIMARY KEY, "
            "name TEXT NOT NULL, about TEXT NOT NULL DEFAULT '')"
        )
    )
