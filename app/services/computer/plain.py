"""Requests that need no model: "Open Calculator", and the first step of "Add milk to my
Reminders".

Only when the app is on this computer under that very name. Everything else is the model's to
understand. The step itself goes the way of any other: it asks first, shows the sign, and is
written down.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.services.computer import wish

#: Neo has a calendar of its own, so which one is meant is for the router to say.
_OWN = {"calendar"}

_ASKING = (
    r"(?:(?:hey |ok )?neo[,!]? )?"
    r"(?:please |can you |could you |bitte |por favor |per favore )*"
)
_VERB = r"(?:open up|open|launch|start|abre|abrir|abra|apri|ouvre|ouvrir|öffne|starte)"
_THE = r"(?: (?:the|my|el|la|le|il|den|die|das|o|a))?"
_AFTER = r"(?: (?:app|application|program))?"
_END = r"(?: (?:please|now|for me|bitte|por favor|per favore))*\s*[.!?]*"


def _names(installed: Iterable[str]) -> dict[str, str]:
    """What an app may be called, and its name: "Chrome" is Google Chrome."""

    found = {name.casefold(): name for name in installed}
    for name in list(found.values()):
        short = name.casefold().split()[-1]
        if wish.by_a_known_maker(name) and len(short) > 2:
            found.setdefault(short, name)
    return {said: name for said, name in found.items() if len(said) > 2 and said not in _OWN}


def apps_to_open(text: str, installed: Iterable[str] | None = None) -> tuple[list[str], bool]:
    """The apps a request starts by opening, and whether that is all it asks for."""

    said = " ".join(text.split()).casefold()
    # A longer request is worth a look only at its beginning, and this runs for every message.
    start = re.match(rf"{_ASKING}{_VERB}{_THE} ", said)
    if start is None:
        return [], False
    names = _names(wish.installed() if installed is None else installed)
    if not names:
        return [], False
    one = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    rest, apps = said[start.end():], []
    while found := re.match(rf"({one}){_AFTER}(?![\w-])", rest):
        apps.append(names[found[1]])
        rest = rest[found.end():]
        if re.fullmatch(_END, rest):
            return list(dict.fromkeys(apps)), True
        more = re.match(rf"(?:,? and|,|,? y|,? und|,? et|,? e){_THE} (?=(?:{one})(?![\w-]))", rest)
        if more is None:
            break
        rest = rest[more.end():]
    # "Open Notes and write ...": the first part is clear, the rest is the model's.
    if len(apps) == 1 and re.match(r",? (?:and|then|and then|y|und|et|e) \w|, \w", rest):
        return apps, False
    return [], False


#: Neo has notes of its own too: only "the Notes app" says for certain which ones are meant.
_OWN_TOO = _OWN | {"notes"}
_WHERE = (
    r"(?:in|into|to|on|onto|from|with|using|use|via|of|through|inside)"
    r"(?: (?:the|my|your))?(?: (?:app|application|program))?"
)
_ONLY_ASKING = re.compile(r"(?:how (?:do|can|could|to|does|would|should)|why|explain)\b", re.I)


def asks_how(text: str) -> bool:
    """A question about an app, not something to do in it: "How do I use Reader View?" """

    return bool(
        re.match(r"(?:how (?:do|can|could|to|does|would|should)|why)\b", text.strip(), re.I)
    )


_ON_THE_SCREEN = re.compile(
    rf"^{_ASKING}(?:tell me |say |describe )?(?:"
    r"what(?:['\u2019]?s| is| do you see| can you see) (?:now |open |currently |there )?on "
    r"(?:my|the) (?:screen|desktop|display)|"
    r"(?:look at|read|check|see|describe) (?:what(?:['\u2019]?s| is) on )?my (?:screen|display)|"
    r"my (?:screen|display))(?: right now| now| at the moment| currently)?"
    rf"(?: to me| for me)?{_END}$", re.I,
)


def about_the_screen(text: str) -> bool:
    """"What's on my screen?": a model that cannot look would make something up."""

    return _ON_THE_SCREEN.match(" ".join(text.split())) is not None


_SHOWN = re.compile(
    rf"^{_ASKING}(?:"
    r"(?:show|teach|tell) me (?:on (?:the|my) screen )?(?:how|where|which|what to)\b|"
    r"(?:guide|walk|talk|take) me through\b|point me to\b|teach me\b|"
    r"zeige? mir,? (?:wie|wo|welche)|montre[- ]moi (?:comment|où|quel)|"
    r"(?:mu[eé]strame|ens[eé][ñn]ame) (?:c[oó]mo|d[oó]nde|a )|mostrami (?:come|dove)|"
    r"(?:mostre-me|me mostr[ae]) (?:como|onde)|laat me zien (?:hoe|waar)"
    r")|\bI(?:'ll| will| want to| would like to|'d like to)? (?:press|click|do)\b[^.!?]{0,40}"
    r"\bmyself\b",
    re.I,
)


def to_be_shown(text: str) -> bool:
    """Whether the person wants to do it with their own hands and only be shown the way."""

    return _SHOWN.search(" ".join(text.replace("\u2019", "'").split())) is not None


def into_an_app(text: str, installed: Iterable[str] | None = None) -> bool:
    """Whether a text that is asked for is to go into an app: "in Notes", "the Mail app"."""

    said = " ".join(text.split())
    names = {n.split()[-1] if wish.by_a_known_maker(n) else n
             for n in (wish.installed() if installed is None else installed)}
    if not names:
        return False
    one = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    into = rf"{_WHERE} (?:{one})(?![\w-])|(?:{one}) (?:app|application|program)\b"
    return re.search(rf"(?i)(?<![\w-])(?:{into})", said) is not None


def app_to_work_in(text: str, installed: Iterable[str] | None = None) -> str | None:
    """The one app a request says it is about: "in Mail", "my Reminders app".

    Asked to add something to Reminders, a small model searched the web for how that is done.
    The name has to be written as the app writes it, unless the word "app" follows: "in the
    news" is not News.
    """

    said = " ".join(text.split())
    if _ONLY_ASKING.match(said) or not re.search(rf"(?i)\b{_WHERE} |\bapp\b", said):
        return None
    names = wish.installed() if installed is None else installed
    called = {short: name for short, name in _names(names).items()}
    found: set[str] = set()
    for short, name in called.items():
        exact = name if name.casefold() == short else name.split()[-1]
        word = rf"{re.escape(exact)}(?![\w-])"
        # The end of a longer name is that app: "Microsoft Notes" is not "Notes".
        if re.search(rf"(?i)(?<![\w-]){_WHERE} {word} (?:app|application|program)\b", said) or (
            short not in _OWN_TOO
            and re.search(rf"(?<![\w-])(?<!not )(?i:{_WHERE}) {word}", said)
        ):
            found.add(name)
    return found.pop() if len(found) == 1 else None


_ADDRESS = re.compile(r"https?://[^\s<>\"'“”‘’]+", re.I)
_IN_BROWSER = re.compile(
    r"\b(?:in|with|using) (?:my|the|a) (?:web ?)?browser\b|"
    rf"^{_ASKING}(?:open|go to|visit|bring up|abre|ouvre|öffne|apri) (?:https?://)", re.I,
)


def page_to_open(text: str) -> str | None:
    """The one page a request says to use in the browser. "Sum up https://..." is not that: Neo
    reads such a page itself."""

    said = " ".join(text.split())
    found = {one.rstrip(".,;:!?)") for one in _ADDRESS.findall(said)}
    return found.pop() if len(found) == 1 and _IN_BROWSER.search(said) else None
