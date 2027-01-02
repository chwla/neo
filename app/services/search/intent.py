from __future__ import annotations

import json
import logging
import re
from difflib import get_close_matches
from typing import TYPE_CHECKING, Literal

from app.services import text_task
from app.services.current_time import now_here, today_for_prompt, today_here
from app.services.disclosure import Label, join, label_of, public, to_json
from app.services.llm import GenerationCancelled, LLMMessage
from app.services.provider_runtime.scheduler import Preempted
from app.services.search import exact, forecast, money, places
from app.services.search.long_input import decision_text, request_text
from app.services.search.query_guard import QueryGuard
from app.services.search.types import ResolvedSearchIntent, SearchIntentKind

if TYPE_CHECKING:
    from app.services.llm import LLMClient

_SPACE = re.compile(r"\s+")
_LOG = logging.getLogger("neo.chat.routing")

#: What a provider may say about how a reply ended, and the errors a model call is known to
#: end in. Diagnostics repeat these words and no others: a gateway can put any text in a
#: finish reason, and an error's text can quote the request it was about.
_FINISH_REASONS = (
    "stop", "length", "content_filter", "tool_calls", "function_call", "load", "unload",
)
_ERROR_NAMES = (
    "AttributeError", "ConnectTimeout", "ConnectionError", "ConnectionRefusedError",
    "ConnectionResetError", "ContextTooLargeError", "GenerationCancelled", "HTTPError",
    "IncompleteResponse", "JSONDecodeError", "KeyError", "LookupError", "OSError", "Preempted",
    "ProviderFailure", "ProviderUsagePersistenceError", "ReadTimeout", "RequestException",
    "RuntimeError", "StreamStopped", "Timeout", "TimeoutError", "TypeError", "ValueError",
)
_UNLISTED = "other"


def _listed(value: object, known: tuple[str, ...]) -> str:
    """The entry of ``known`` that ``value`` equals, never ``value`` itself."""

    if not isinstance(value, str):
        return _UNLISTED
    return next((word for word in known if word == value), _UNLISTED)


def _may_ask_model(*texts: str | None) -> bool:
    """Whether ``texts`` may be given to an auxiliary model, which may be a hosted one.

    Only an explicit "not sensitive" from the detector counts. A likely credential, a text
    that is not one, a check that failed or any other answer means the model is not asked.
    """

    try:
        if any(text is not None and not isinstance(text, str) for text in texts):
            return False
        return QueryGuard(*texts).sensitive is False
    except Exception:  # noqa: BLE001 - a check that failed is not a pass
        return False


#: Fixed by where a decision came from, not reported by a model: a small model's
#: self-reported confidence is not calibrated and nothing consumed it. These keep
#: the stored field meaningful as a coarse label, and they are not probabilities.
_DETERMINISTIC_CONFIDENCE = 0.99
_MODEL_CONFIDENCE = 0.8
_FALLBACK_CONFIDENCE = 0.7
_QUESTION_WORD = re.compile(r"\b(?:who|what|when|where|why|how|which)\b", re.IGNORECASE)
# An explicit "remember ..." instruction is a memory-write command regardless of
# what follows it.  ``_PERSONAL_DECLARATION`` below only recognises specific
# shapes ("my name is", "I prefer", ...) immediately after the "remember"
# prefix, so a message like "Remember this for future chats: I want to improve
# at home coffee brewing... water temperature..." fell through to weather-signal
# matching on the word "temperature" instead of being treated as memory.
_EXPLICIT_REMEMBER_COMMAND = re.compile(r"^\s*(?:please\s+)?remember\b", re.IGNORECASE)
_EXPLICIT_LOOKUP = re.compile(
    r"(?:^\s*(?:please\s+)?(?:search|find|google)\b|"
    r"\b(?:look\s+up|lookup|verify|fact[- ]?check|check online)\b)",
    re.IGNORECASE,
)
#: A request to search with nothing else in it: it refers to the earlier
#: question, so the earlier question is what gets searched.
_BARE_SEARCH_COMMAND = re.compile(
    r"^\s*(?:(?:can|could|would)\s+you\s+|please\s+)?"
    r"(?:search|web\s+search|search\s+(?:it|that|this|for\s+(?:it|that|this))|"
    r"search\s+(?:the\s+)?(?:web|internet)|search\s+online|"
    r"look\s+(?:it|this|that)\s+up|google\s+(?:it|that|this)|check\s+online)"
    r"(?:\s+(?:please|for\s+me))?[.!?\s]*$",
    re.IGNORECASE,
)
#: An explicit instruction to use the web, with a subject. Only wording that
#: names the web itself counts; "find ..." or "verify ..." alone do not, because
#: "find the bug" and "verify my proof" are not requests to search.
_EXPLICIT_WEB_COMMAND = re.compile(
    r"(?:\b(?:search|look)\s+(?:up\s+)?(?:on\s+)?(?:the\s+)?(?:web|internet)\b|"
    r"\b(?:search|check|look\s+\S+(?:\s+\S+){0,6}\s+up)\s+online\b|"
    r"\bonline\s+search\b|\bweb\s+search\b|"
    r"\bgoogle\s+(?!it\b|that\b|this\b)\S|"
    r"^\s*(?:(?:can|could|would)\s+you\s+|please\s+)?look\s+up\s+(?!it\b|that\b|this\b)\S|"
    r"\bfact[- ]?check\b)",
    re.IGNORECASE,
)


def is_explicit_web_command(query: str) -> bool:
    """Whether the words themselves already ask for a web search."""

    return bool(_EXPLICIT_WEB_COMMAND.search(query or ""))


#: Longer than this, a message is treated as carrying material beyond a single
#: request. Generous for a question, short for anything pasted.
_SINGLE_REQUEST_MAX_CHARS = 280


def _is_single_request(query: str) -> bool:
    """A short message on one or two lines: the shape of a request, not a paste."""

    text = (query or "").strip()
    return len(text) <= _SINGLE_REQUEST_MAX_CHARS and text.count("\n") <= 1


#: Words that ask how things stand at present ("... yet?", "these days", "this year").
_CURRENT_STATUS = re.compile(
    r"\b(?:yet|so far|these days|nowadays|lately|recently|right now|currently|at the moment|"
    r"this (?:year|month|week|season|summer|winter|spring|fall|autumn)|latest|newest|"
    r"most recent|any new|anything new)\b",
    re.IGNORECASE,
)
#: The user speaking about themselves: "a friend I haven't seen recently", "the latest time
#: I can drink coffee", "why hasn't my starter risen yet" are not about the world now.
#: "The US" is a country.
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|im|i've|ive|i'd|my|me|mine|we|our|(?<!the )(?-i:us))\b", re.IGNORECASE
)
_CLAUSE_EDGE = re.compile(r"[.?!;,]")


def current_status_cue(text: str) -> str | None:
    """The word asking about the present state of the world, if ``text`` has one.

    A cue counts only in a clause that is not about the user, so personal and
    hypothetical uses of the same words are left to the router.
    """

    for match in _CURRENT_STATUS.finditer(text or ""):
        edges = [edge.end() for edge in _CLAUSE_EDGE.finditer(text, 0, match.start())]
        start = edges[-1] if edges else 0
        after = _CLAUSE_EDGE.search(text, match.end())
        clause = text[start : after.start() if after else len(text)]
        if not _FIRST_PERSON.search(clause):
            return match.group(0)
    return None


_MAY_I_ASK = (
    r"^(?:(?:hey|hi|hello|ok|so|and|neo|please|tell me|do you know|can you tell me)\b[\s,]*)*"
)
_HOLDS_OFFICE = re.compile(
    rf"{_MAY_I_ASK}who(?:['\u2019]?s| is| are) [^?.!\n]{{0,80}}?\b(president|prime minister|pm|"
    r"minister|chancellor|mayor|governor|senator|king|queen|emperor|pope|ceo|"
    r"chair(?:man|woman|person)|head of \w+|chief \w+|speaker|ambassador|captain|coach|"
    r"champions?)\b(?! in \d)", re.I,
)
_FALLS_ON = re.compile(
    rf"{_MAY_I_ASK}(when is|when['\u2019]s|(?:what|which) (?:date|day) is|how many days to|"
    r"how (?:many days|long) (?:is it |are there |left )?(?:until|till)) (?:the next )?"
    r"(?!.*\b(?:time|best|it|that|this|he|she|they|safe|better|ready|there)\b)(?!an? )"
    r"[^\W\d_][\w'\u2019-]*(?: [\w'\u2019-]+){0,3}[\s?.!]*$", re.I,
)


_JUST_NOW = r"(?:yesterday|today|tonight|last night|this morning|last week|last weekend)"
_JUST_HAPPENED = re.compile(
    rf"{_MAY_I_ASK}(?:"
    rf"who (won|is winning|beat|lost|scored|is playing|plays|played|got elected)\b[^.?!\n]{{0,80}}"
    rf"\b{_JUST_NOW}\b[^.?!\n]{{0,60}}|"
    rf"(?:what|how)(?:['\u2019]?s| is| are| was| were| did) [^.?!\n]{{0,60}}?"
    r"\b(scores?|results?|headlines)\b[^.?!\n]{0,40}?"
    rf"\b(?:{_JUST_NOW}|match|game|race|election|final|cup|league)\b[^.?!\n]{{0,60}}|"
    r"what happened (?:in|to|at|with) [^.?!\n]{1,60} "
    rf"({_JUST_NOW}))[\s?!.]*$", re.I,
)


#: "Who won the last Cricket World Cup?", "who are the current Premier League champions?".
_WON_LAST = re.compile(
    rf"{_MAY_I_ASK}(?:who|which (?:team|country|club|side|player)|what (?:team|country|club))"
    r"(?:['\u2019]?s| is| are)? (?:(?:won|has won|holds)\s+)?(?:the )?(?:"
    r"(?P<when>last(?! (?:night|week\w*|month|year|time|summer|winter|spring|autumn|\w+day)\b)|"
    r"latest|most recent|current|reigning|defending|present) "
    r"(?:(?:champions?|winners?|(?:title ?)?holders?) (?:of|in) (?:the )?(?P<of>[^?!\n]{3,50}?)|"
    r"(?P<its>[^?!\n]{3,50}?)(?: (?P<won>champions?|winners?|title ?holders?))?)|"
    r"(?P<then>[^?!\n]{3,50}?) (?P<ago>last time|most recently))[\s?.!]*$", re.I,
)  # fmt: skip
_NO_CONTEST = re.compile(
    r"\b(?:match|game|race|election|elections|episode|season|debate|fight|test|series|war|battle|"
    r"round|set|point|lottery|argument|vote|(?:19|20)\d\d)\b", re.I,
)


def won_last(text: str) -> str | None:
    """The cup or league whose last winner somebody asks for."""

    found = _WON_LAST.match(" ".join(text.split()))
    if found is None or _FIRST_PERSON.search(text):
        return None
    if found["its"] and not (found["won"] or re.search(r"\bwon\b", found[0], re.I)):
        return None  # "Who is the current president?" asks for something else
    if found["then"] and not re.search(r"\bwon\b", found[0], re.I):
        return None
    name = found["of"] or found["its"] or found["then"]
    return None if _NO_CONTEST.search(name) else name


def changes_with_time(text: str) -> str | None:
    """Who holds an office, on which day a festival falls, and who won yesterday: a model has
    learned it once, and it was different by then."""

    if won_last(text) is not None:
        return "last winner"

    happened = _JUST_HAPPENED.match(text)
    if happened is not None and not _FIRST_PERSON.search(text):
        return next(word for word in happened.groups() if word)
    found = _HOLDS_OFFICE.match(text) or _FALLS_ON.match(text)
    return found[1] if found is not None and not _FIRST_PERSON.search(text) else None


def is_bare_search_command(query: str) -> bool:
    """Whether ``query`` only asks to search, without saying for what."""

    return bool(_BARE_SEARCH_COMMAND.match(query or ""))


_CURRENT_WEB_SIGNAL = re.compile(
    r"\b(?:latest|newest|current|currently|today|yesterday|tomorrow|recent news|"
    r"right now|this week|news|price|prices|cost|schedule|fixtures?|"
    r"ranking|rankings|version|available|availability)\b",
    re.IGNORECASE,
)
_LOCAL_DATETIME = re.compile(
    r"(?:"
    r"\b(?:what(?:'s| is)|tell me|show me)\s+(?:the\s+)?"
    r"(?:current\s+|exact\s+|local\s+)?(?:date|time|day)(?:\s+(?:today|now))?\b|"
    r"\bwhat\s+(?:date|time)\s+(?:is\s+it|it\s+is)\b|"
    r"\bwhat\s+the\s+(?:date|time)\s+is\b|"
    r"\bwhat\s+day\s+(?:of\s+the\s+week\s+)?is\s+(?:it|today)\b|"
    r"\btoday(?:'s| is the)?\s+date\b"
    r")",
    re.IGNORECASE,
)
#: What may stand around that question without asking for anything more.
_BESIDE = (
    r"(?:right now|now|today|currently|at the moment|at present|please|here|exactly|for me|is it|"
    r"it is|hi|hello|hey|neo|ok|okay|so|also|thanks|thank you|can you|could you|do you know|"
    r"tell me|what is|what's|(?:and|or)(?: the)? (?:date|time|day)|\W)"
)
_BEFORE_CLOCK = re.compile(rf"^(?:{_BESIDE}|and\b|\s)*$", re.IGNORECASE)
_AFTER_CLOCK = re.compile(
    rf"^(?:{_BESIDE}|\s)*?(?:\b(?:in|at|over in|for)\s+(?P<place>[^\d?!;:]{{2,80}}?))?"
    rf"(?:{_BESIDE}|\s)*$",
    re.IGNORECASE,
)
#: The same said shorter: "time in Tokyo", "current time in Berlin".
_CLOCK_THERE = re.compile(
    r"^(?:the\s+)?(?P<sure>(?:current|exact|local)\s+)?(?:date\s+and\s+time|time|date)\s+"
    r"(?:right\s+now\s+|now\s+)?in\s+(?P<place>[^\d?!;:]{2,80}?)(?:\s+(?:right\s+)?now)?[\s?!.]*$",
    re.IGNORECASE,
)
#: After an answer about one place: "and in Mumbai?", "what about London?"
_CLOCK_NEXT = re.compile(
    r"^(?:(?:and|or|what about|how about)\s+)+(?P<sure>in\s+)?(?P<place>[^\d?!;:]{2,80}?)[\s?!.]*$",
    re.IGNORECASE,
)
_WEATHER_SIGNAL = re.compile(
    r"\b(?:weather|forecast|temperature|how hot|how cold|rain(?:ing)?|snow(?:ing)?)\b",
    re.IGNORECASE,
)
_RELEASE_SIGNAL = re.compile(
    r"\b(?:release date|releas(?:e|ed|es|ing)|premier(?:e|ed|es|ing)|"
    r"coming out|launch(?: date|ed|es|ing)?)\b",
    re.IGNORECASE,
)
# The word "release" alone is not a request for a date. "What changed in the
# latest release of <software>?" is a changelog question, and routing it to the
# release-date pipeline made it demand a date that no source could supply.
_RELEASE_DATE_QUESTION = re.compile(
    r"(?:\bwhen\b|\bwhat date\b|\brelease date\b|\blaunch date\b|"
    r"\bpremiere date\b|\bcoming out\b|\bout yet\b|\bdrops?\b|"
    r"\bhow long until\b)",
    re.IGNORECASE,
)
# "What changed / what's new in X" can never be answered from training data, so
# it is an external-information request no matter what the model router thinks.
CHANGE_QUESTION = re.compile(
    r"(?:\bwhat(?:\'s|s)?\s+(?:has\s+)?(?:recently\s+)?(?:changed|new)\b|"
    r"\bwhat\s+changed\b|\bchangelog\b|\brelease notes\b|"
    r"\bnew\s+(?:features?|changes?)\s+in\b)",
    re.IGNORECASE,
)
_CONNECTOR_SIGNAL = re.compile(
    r"^\s*(?:(?:can|could|would)\s+you\s+|please\s+)?"
    r"(?:use|call|invoke|run|execute|query)\s+(?:the\s+)?"
    r"(?:[\w.-]+\s+)?(?:connector|mcp|api|tool)\b",
    re.IGNORECASE,
)

# These patterns identify declarations before generic freshness terms are considered.
# They intentionally cover common spelling variants from real user input.
_PERSONAL_DECLARATION = re.compile(
    r"^\s*(?:actually[,:\s]+|correction[,:\s]+|please\s+remember(?:\s+that)?\s+|"
    r"remember(?:\s+that)?\s+)?(?:"
    r"my\s+(?:name|age|occupation|job|location|country|nationality|education|"
    r"favo(?:u)?rite|preferred|goal|project|projects)\b|"
    r"call\s+me\b|i\s+go\s+by\b|"
    r"i(?:\s+am|'m)\s+\d{1,3}\s+years?\s+old\b|i\s+turned\s+\d{1,3}\b|"
    r"i\s+(?:recently\s+)?graduated\s+from\b|"
    r"i\s+(?:studied|attended|completed|earned)\b|"
    r"i(?:\s+am|'m|have\s+been)\s+(?:currently\s+)?(?:based|located)\s+in\b|"
    r"i(?:\s+currently)?\s+live\s+in\b|i(?:\s+am|'m)\s+from\b|"
    r"i\s+moved\s+to\b|i\s+work\s+as\b|"
    r"i(?:\s+am|'m)\s+(?:a|an)\b|"
    r"i(?:\s+am|'m)?\s+(?:(?:currently|now)\s+)?"
    r"(?:building|developing|creating|working\s+on|playing|reading|watching)\b|"
    r"i\s+(?:prefer|prioriti[sz]e|like|love+|hate|dislike|use)\b|"
    r"i\s+find\b|"
    r"i\s+(?:plan|intend|aim|hope)\s+to\b|"
    r"i\s+(?:mainly\s+)?want\s+to\b"
    r")",
    re.IGNORECASE,
)
_PERSONAL_RECALL = re.compile(
    r"\b(?:who am i|what(?:'s| is) my (?:current\s+)?"
    r"(?:name|age|location|occupation|job|education|country|nationality)|"
    r"how old am i|where (?:am i|do i live)|"
    r"what do you know about me|tell me about me|my profile|"
    r"(?:what|show|list|explain|remind me of|tell me about)\s+"
    r"(?:are\s+)?my\s+(?:current\s+|active\s+|latest\s+)?"
    r"(?:goals|projects|preferences|interests|favorites|favourites)|"
    r"what (?:projects )?am i (?:building|working on)|"
    r"what am i working on|what do i (?:prefer|like|use))\b",
    re.IGNORECASE,
)
_META_LANGUAGE = re.compile(
    r"\b(?:what does|define|meaning of|definition of|explain)\s+"
    r"(?:the\s+)?(?:word|term|phrase|keyword)\b",
    re.IGNORECASE,
)

# These are gates for retaining the semantic router, never permission to run
# a capability. Chat need not classify an ordinary offline question with
# another full inference. Ambiguous scheduling/live-data requests still do.
_QUICK_CAPABILITY_CUE = re.compile(
    r"\b(?:calendar|schedule|reschedule|appointments?|meetings?|events?|remind|reminder|"
    r"book|booked|booking|cancel|move|plans?|busy|free|available|availability|connect|email|"
    r"lunch|dinner|breakfast|dentist|doctor|flight|trip|birthday|anniversary|party|"
    r"today|tonight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|week|weekend|month|year|morning|afternoon|evening|"
    r"at\s+\d|in\s+\d+\s+(?:minutes?|hours?|days?))\b",
    re.IGNORECASE,
)
_QUICK_LOCAL_TASK = re.compile(
    r"^\s*(?:(?:can|could|would)\s+you\s+|please\s+)?"
    r"(?:write|rewrite|proofread|translate|summari[sz]e|debug|refactor|calculate)\b|"
    r"^\s*what\s+can\s+you\s+(?:do|di)\b",
    re.IGNORECASE,
)

#: The capabilities the router may choose between, each with the one line the
#: router is told about it. A route whose capability is disabled is left out of
#: the prompt entirely, so the router can only choose what can actually run.
_ROUTE_LINES: dict[str, str] = {
    "direct": (
        "- direct: answer from general knowledge and the conversation: explanations, "
        "reasoning, math, writing, coding, advice, opinions, brainstorming and casual talk."
    ),
    "web": "- web: retrieve sources from the web.",
    "memory": (
        "- memory: the user asks about their own saved information, things they said "
        "earlier, their preferences, goals or past chats."
    ),
    "calendar": (
        "- calendar: the user wants to see, add, change or remove events or reminders in "
        "their own schedule, or states a specific upcoming personal commitment with a day "
        "or time."
    ),
    "weather": "- weather: the user wants current or forecast weather conditions for a place.",
    "computer": (
        "- computer: the user tells you to do something in an app on their own computer, such "
        "as open it, look something up in it, write or change something in it, or set a timer. "
        "Not when they ask how to do it themselves, or only want a text from you."
    ),
}
ROUTER_ROUTES: tuple[str, ...] = tuple(_ROUTE_LINES)
#: Without the person's apps, which only a chat with someone in front of it can use.
_CHAT_ROUTES = tuple(route for route in ROUTER_ROUTES if route != "computer")

#: Schematic examples: placeholders stand for whatever the user actually says.
#: Concrete prompts live in the tests, never here, so the router learns the
#: criteria rather than a handful of cases.
_ROUTE_EXAMPLES: dict[str, str] = {
    "web": (
        "USER: <asks for a value that changes over time>\n"
        'JSON: {"route":"web","query":"<the thing> <the value>","place":""}\n'
        "USER: <says they keep seeing some name or phrase everywhere and asks what it is>\n"
        'JSON: {"route":"web","query":"<the exact name or phrase>","place":""}\n'
        "USER: <asks what is going on with something lately>\n"
        'JSON: {"route":"web","query":"<the thing> latest news","place":""}'
    ),
    "direct": (
        "USER: <asks to explain a well-established concept>\n"
        'JSON: {"route":"direct","query":"","place":""}'
    ),
    "calendar": (
        "USER: <asks to be reminded of something at a stated time>\n"
        'JSON: {"route":"calendar","query":"","place":""}'
    ),
    "memory": (
        "USER: <asks what they told Neo earlier about themselves>\n"
        'JSON: {"route":"memory","query":"","place":""}'
    ),
    "weather": (
        "USER: <asks about conditions outside in a named place>\n"
        'JSON: {"route":"weather","query":"","place":"<the place>"}'
    ),
    "computer": (
        "USER: <tells you to do something in a named app on their computer>\n"
        'JSON: {"route":"computer","query":"","place":""}\n'
        "USER: <asks how something is done in an app, or asks you to write a text>\n"
        'JSON: {"route":"direct","query":"","place":""}'
    ),
}


def route_decision_prompt(
    routes: tuple[str, ...] | list[str] = _CHAT_ROUTES, *, today: str | None = None
) -> str:
    """The router's system prompt, listing only the routes that can run.

    The router decides from what an accurate answer requires. It is not asked
    for a confidence value: nothing consumed one, and a small model's
    self-reported confidence is not calibrated, so it only added output tokens.
    """

    enabled = [route for route in ROUTER_ROUTES if route in set(routes) or route == "direct"]
    choices = "|".join(enabled)
    return (
        "You are Neo's request router. Choose what should handle the user's latest message. "
        "A short excerpt of the conversation before it may come with it.\n"
        f"Today's date is {today or today_for_prompt()}. Interpret years relative to this date.\n\n"
        "Return exactly one JSON object and nothing else:\n"
        f'{{"route": "{choices}", "query": "<web search query, only for web, otherwise '
        'empty>", "place": "<the place named, only for weather, otherwise empty>"}\n\n'
        "Routes:\n" + "\n".join(_ROUTE_LINES[route] for route in enabled) + "\n\n"
        "Decide from what an accurate answer requires:\n"
        "- web if any part of it is live, current, local, niche or likely to have changed "
        "since you were trained, or would be more correct with sources, even when the rest "
        "asks for an explanation.\n"
        "- web if the user asks what is new or going on with something, keeps seeing or "
        "hearing about it, or asks whether it is real, in use or current.\n"
        "- web for a name or phrase you do not recognise, or that could be a recent product, "
        "tool, project, title or event.\n"
        "- calendar for anything in the user's own schedule, also when they only state it.\n"
        "- direct if general knowledge or the conversation answers it reliably. Explaining a "
        "well-established concept stays direct.\n"
        "- Never choose a route because of a single topic word, or because you are unsure.\n\n"
        'Use the excerpt to resolve "it", "that one", "what about ..." and short agreements: '
        "a follow-up continues the earlier request, and agreeing to an offer to search means "
        "web, about the earlier question. A web query stands alone, keeps the exact name or "
        "phrase the user uses, even when it looks like ordinary words, fixing only obvious "
        "typos, keeps numbers exactly, and has no personal details unless the user asked to "
        "search for them.\n\n"
        "Examples (placeholders stand for whatever the user actually says):\n"
        + "\n".join(_ROUTE_EXAMPLES[route] for route in enabled if route in _ROUTE_EXAMPLES)
        + "\n"
    )


_ROUTE_DECISION_JSON = re.compile(r"\{\s*\"route\".*?\}", re.DOTALL)


def _parse_route_decision(
    llm: object, raw: str, enabled: tuple[str, ...]
) -> tuple[str, str, str] | None:
    """``(route, query, place)`` from the router's reply, or ``None`` if unusable."""

    cleaned = llm.clean_response(raw) if hasattr(llm, "clean_response") else raw
    match = _ROUTE_DECISION_JSON.search(cleaned or "")
    try:
        payload = json.loads(match.group(0) if match else (cleaned or "").strip())
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    route = str(payload.get("route") or "").strip().lower()
    if route not in enabled:
        return None
    query = payload.get("query")
    place = payload.get("place")
    return (
        route,
        query.strip() if isinstance(query, str) else "",
        place.strip() if isinstance(place, str) else "",
    )


_WEATHER_LOCATION_SYSTEM_PROMPT = """You are Neo's conservative place-name checker.

A phrase was pulled out of a chat message as a possible location for a weather
lookup. Decide whether it actually names a real-world place (a city, region,
country, or other named geographic location) -- not a greeting, acknowledgement,
instruction, opinion, or unrelated sentence fragment.

Return exactly one JSON object with no Markdown or extra text:
{"location": "<place name>"} if the phrase clearly names a real place, or
{"location": null} if it does not, or you are unsure.

Never guess. When the phrase could plausibly be something other than a place,
return null.

Examples (placeholders stand for whatever the phrase actually is):
PHRASE: hi
JSON: {"location": null}
PHRASE: yeah got it
JSON: {"location": null}
PHRASE: stop using
JSON: {"location": null}
PHRASE: thanks
JSON: {"location": null}
PHRASE: I currently use a <device>
JSON: {"location": null}
PHRASE: <a city name>
JSON: {"location": "<the city name>"}
PHRASE: what about <a city name>
JSON: {"location": "<the city name>"}
PHRASE: <a multi-word place name in lowercase>
JSON: {"location": "<the place name, capitalised>"}
"""

_WEATHER_LOCATION_JSON = re.compile(r"\{\s*\"location\".*?\}", re.DOTALL)


#: The time is asked, and something after it: "What time is it, and is that late for coffee?"
_CLOCK_AND_MORE = re.compile(
    r"\b(?:what\s+time\s+(?:is\s+it|it\s+is)|what(?:'s|\s+is)\s+the\s+time)(?:\s+(?:right\s+)?now)?"
    r"\s*(?:[,.?!;]|\band\b|\bor\b)\s*\w",
    re.IGNORECASE,
)
#: "and the weather there?", "how is the weather there tomorrow?", "and tomorrow?"
_WEATHER_NEXT = re.compile(
    r"^(?:and|or|so|what about|how about|what(?:'s| is| will)|how(?:'s| is| will)|\s)*"
    r"(?:(?:the\s+)?(?:weather|forecast|temperature)(?:\s+(?:be|like))*"
    r"(?:\s+(?P<there>(?:over\s+)?there)|\s+(?:today|tomorrow|now))*|(?P<day>today|tomorrow))[\s?!.]*$",
    re.IGNORECASE,
)
_AGREES = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|correct|right|exactly|please|there|i do|of course)\b"
    r"(?:[\s,.!]*(?:please|there|thanks?|i do|that one))*[\s.!]*$",
    re.I,
)
#: What a small model takes for a place. There is a town that is called There.
_NO_PLACE = re.compile(r"\s*(?:over |out |up |down )?(?:t?here|home|outside|it|that)\b", re.I)
#: An answer to "Which place should I check the weather for?"
_ONLY_A_PLACE = re.compile(
    r"^(?!.*\b(?:no|not|never|nothing|none|forget|stop|cancel|thanks?|ok|okay|yes|sure|what|why|how|"
    r"who|where|when|i|my|me|you|it|that|this)\b)[^\d?!:;/\\]{2,60}$",
    re.IGNORECASE,
)


#: What no name of a place has in it. "Our Wi-Fi password is BlueMaple" and "tell me a joke" change
#: the subject, and must not reach a map on the web as the name of a town.
_NO_NAME = re.compile(
    r"\b(?:is|are|was|were|be|been|has|have|had|do|does|did|can|could|would|should|must|our|ours|"
    r"your|his|her|their|we|he|she|they|them|us|an|or|but|with|about|for|from|please|passwords?|"
    r"passcode|pin|tell|give|show|write|translate|make|find|search|explain|summari[sz]e|help|play|"
    r"calculate|remind|send|call|create|draw|let|let's|use|check|set|start|add)\b",
    re.I,
)
_SMALL_IN_NAMES = frozenset(
    "a al am an auf bei d da de del della den der des di do du e el en et im in la las le les los "
    "ob of on san sur the unter upon van vor y".split()
)


def _may_be_a_place(said: str) -> bool:
    """Whether a bare reply can be the name of a place at all. It is asked of a service on the
    web, so what is plainly something else stays here."""

    name = said.strip(" .,?!")
    if places.known(name) is not None:
        return True
    words = name.replace(",", " ").split()
    if not 0 < len(words) <= 5 or _NO_NAME.search(name) or QueryGuard().refuses(name):
        return False
    return len(words) <= 4 or all(
        word[:1].isupper() or word.casefold() in _SMALL_IN_NAMES for word in words
    )


def _named_in(query: str, place: str) -> bool:
    """Whether the message names this place, be it with a slip of the pen: a small router also
    gives places nobody spoke of."""

    said, name = places.key(query).split(), places.key(place)
    return name in said or any(
        len(word) > 2 and get_close_matches(word, said, 1, 0.7) for word in name.split()
    )


#: The weather in Hindi written in Latin letters, German, Spanish, French, Italian, Portuguese,
#: Dutch. "Clima" alone is the climate.
_WEATHER_ELSEWHERE = re.compile(
    r"\b(?:mausam|barish|wetter(?:bericht|vorhersage)?|"
    r"(?:qu[e\u00e9] )?tiempo (?:hace|har[a\u00e1])|m[e\u00e9]t[e\u00e9]o|"
    r"temps (?:fait|fera)[- ]t?-?il|(?:che )?tempo (?:fa|far[a\u00e0])|previs[a\u00e3]o do tempo|"
    r"weerbericht|clima (?:de )?(?:hoy|ma[n\u00f1]ana|hoje|oggi))\b",
    re.I,
)
_TOMORROW_ELSEWHERE = re.compile(
    r"\b(?:kal|morgen|ma[n\u00f1]ana|demain|domani|amanh[a\u00e3])\b", re.I
)
_TODAY_ELSEWHERE = re.compile(
    r"\b(?:aaj|abhi|heute|jetzt|hoy|ahora|aujourd['\u2019]hui|oggi|hoje|agora|vandaag)\b", re.I
)
#: Another day than today or tomorrow, which the weather service is not asked for.
_ANOTHER_DAY = re.compile(
    r"\b(?:parso\w*|hafte|tha|thi|war|woche\w*|(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch|"
    r"gestern|ayer|hier|ieri|ontem|semana|semaine|settimana|week(?:end)?|wochenende)\b", re.I,
)
#: "Mumbai mein", "in Berlin" with a small letter: a place all the same.
_PLACE_ELSEWHERE = re.compile(
    r"\b(?!yahan?\b|wahan?\b|ghar\b|kaisa\b|din\b)([^\W\d_]{3,}) (?:mein|me|main|ka|ke|ki)\b|"
    r"\b(?:in|en|\u00e0|a|em|f\u00fcr) ([^\W\d_]{3,}(?: [^\W\d_]{3,})?)\W*$", re.I,
)


def _weather_elsewhere(query: str) -> tuple[str, str] | None:
    """The place and the day of "kal mausam kaisa rahega Mumbai mein?"."""

    if len(query) > 120 or not _WEATHER_ELSEWHERE.search(query) or _ANOTHER_DAY.search(query):
        return None
    day = "tomorrow" if _TOMORROW_ELSEWHERE.search(query) else "today"
    rest = query
    for said in (_WEATHER_ELSEWHERE, _TOMORROW_ELSEWHERE, _TODAY_ELSEWHERE):
        rest = said.sub(" ", rest)
    rest = _SPACE.sub(" ", rest).strip()
    if rest.startswith(query[:3]):
        rest = rest[:1].lower() + rest[1:]  # the capital that every sentence begins with
    found = re.findall(r"(?<![\w-])[A-Z\u00c0-\u00de][\w'-]+(?: [A-Z\u00c0-\u00de][\w'-]+)*", rest)
    if not found:
        found = [first or last for first, last in _PLACE_ELSEWHERE.findall(rest)]
    return (found[0], day) if len(found) == 1 else None


def _clock_question(query: str, previous: ResolvedSearchIntent | None) -> str | None:
    """Where the clock is that is asked about: "" for the person's own, ``None`` for another
    question. "What time is it, and is that late for coffee?" is one for the chat model."""

    asked = _LOCAL_DATETIME.search(query)
    if asked is not None and _RELEASE_SIGNAL.search(query) is None:
        rest = query[asked.end() :]
        if re.fullmatch(r"\s+there(?:\s+(?:right\s+)?now)?[\s?!.]*", rest, re.IGNORECASE):
            return (previous.location or None) if previous is not None else None
        after = _AFTER_CLOCK.match(rest)
        if after is None or _BEFORE_CLOCK.match(query[: asked.start()]) is None:
            return None
        return (after.group("place") or "").strip(" .,")
    there, next_one = _CLOCK_THERE.match(query), False
    if there is None and previous is not None and previous.kind is SearchIntentKind.LOCAL_DATETIME:
        there = _CLOCK_NEXT.match(query)
        next_one = there is not None
        wide = places.known(previous.location or "")
        if there is None and wide is not None and len(wide.zones) > 1 and places.known(query):
            return query.strip(" .,?!")  # the city, after "which city do you mean?"
    if there is None:
        return None
    place = there.group("place").strip(" .,")
    capitals = next_one and place[:1].isupper()
    if there.group("sure") or capitals or all(
        places.known(name) for name in places.several(place)
    ):
        return place
    return None


#: "What am I allergic to?", "When is my wedding?", "Do I like coffee?": only the person knows.
#: "Do I need a visa?" and "what do I do about ants?" ask about the world.
_ABOUT_ME = re.compile(
    r"^(?:(?:hi|hey|ok|so|neo|and|but|please)\b[\s,]*)*(?:"
    r"(?:what|which|who|where|when|how)\b(?:\s+[\w'-]+){0,3}?\s+(?:am|was|do|did|have|had)\s+i\b|"
    r"(?:am|was|do|did|have|had)\s+i\b|"
    r"(?:what|who|where|when|which|how\s+\w+)(?:'s|\s+(?:is|are|was|were))\s+(?:my|mine)\b"
    r")(?!\s+(?:need|have\s+to|do|get|make|use|say|fix|find|qualify|owe|pay|supposed|allowed|"
    r"eligible|entitled|apply|know\s+(?:if|that|whether))\b)",
    re.I,
)


_TELLS_OF_ME = re.compile(
    r"^(?:(?:hi|hey|hello|ok|so|neo|and|but|please|help)\b[\s,!.]*)*"
    r"(?:i|i'm|im|i've|my|we|our)\b",
    re.I,
)
_WANTS_TO_KNOW = re.compile(
    r"[?\d]|\b(?:need|want|wanna|look(?:ing)?|search|find|wonder(?:ing)?|know|would|should|could|"
    r"how|what|when|where|which|who|whose|why|whether|if|heard|read|saw|news|buy|book|recommend\w*|"
    r"tell|show|compare|error|version|update\w*)\b",
    re.I,
)


#: "My son has fever 102": how high it is, and no question.
_UNWELL = re.compile(
    r"\b(?:fever|temperature|headache|cough\w*|a cold|sore throat|pains?|hurts?|rash|vomit\w*|"
    r"diarrh\w+|stomach ache|stomachache|migraine|toothache|period|dizzy|nausea|nauseous)\b", re.I,
)


#: "Mere pet mein dard hai, kya khana chahiye": "pet" is the stomach, and no page that a search
#: in English letters finds is about it.
_UNWELL_HINDI = re.compile(
    r"^(?:mere|mera|meri|mujhe|mujhko|hamare|hamari)\b[^\n]{0,60}\b(?:dard|bukhar|bukhaar|khansi|"
    r"khaansi|ulti|dast|sardard|zukam|jukaam|jukam|chakkar|kamzori|thakan|neend nah?i[n]?)\b|"
    r"^neend (?:bilkul )?nah?in? (?:aati|aa rahi|aa rhi)\b", re.I,
)


def only_tells_of_me(query: str) -> bool:
    """"I have chest pain and my left arm hurts": told to somebody, and asked of no website."""

    said = request_text(query).replace("\u2019", "'")
    if len(said) <= 300 and _UNWELL_HINDI.match(said):
        return True
    if _UNWELL.search(said):
        said = re.sub(r"\d+(?:[.,/]\d+)?", "", said)
    return bool(
        len(said) <= 300 and _TELLS_OF_ME.match(said) and not _WANTS_TO_KNOW.search(said)
        and not _CURRENT_WEB_SIGNAL.search(said) and current_status_cue(said) is None
    )


def asks_about_me(query: str) -> bool:
    """Whether this asks for a fact about the person, and not for how things stand now."""

    asked = request_text(query).replace("\u2019", "'")
    return bool(
        len(asked) <= 200 and _ABOUT_ME.match(asked)
        and not _CURRENT_WEB_SIGNAL.search(asked) and current_status_cue(asked) is None
    )


_KIND_WORDS = (
    r"(?:e-?mail|letter|message|text|note|card|invitation|poem|haiku|limerick|song|lyrics|story|"
    r"fairy ?tale|speech|toast|wish|greeting|caption|tweet|post|bio|apology|reply|excuse|joke|"
    r"riddle|pun|dialogue|rhyme|slogan|compliment|thank[- ]you)"
)
#: Made up, not looked up: "write a short email to my landlord", "three names for a cat".
#: From common sense, and not from the page of a removal firm in another country.
_LIST_OR_PLAN = (
    r"(?:(?:to-? ?do|packing|shopping|grocery|cleaning|chores?|bucket) lists?\b|check ?lists?\b|"
    r"(?:meal|study|workout|exercise|revision|lesson|weekly|daily|cleaning) (?:plans?|routines?|"
    r"timetables?)\b)"
)
_QUIZ = r"(?:quiz(?:zes)?\b|(?:quiz|trivia|practice|exam|revision|riddle) questions?\b)"
#: "Quiz me on space", "give me three quiz questions about rivers", without their answers.
_QUIZZES = re.compile(
    r"^(?:(?:please|hey|hi|ok|neo|can you|could you|i want you to|let's (?:do|play|have))\b"
    r"[\s,]*)*"
    r"(?:(?:quiz|test) me\b(?! for\b)|"
    r"(?:(?:give|ask|make|write|create)(?: me| us)?|play|i want|i'd like)\b"
    rf"[\w\s-]{{0,40}}?\b{_QUIZ}|(?:an?|another|some|\d+) (?:\w+ )?{_QUIZ})", re.I,
)  # fmt: skip


def wants_a_quiz(query: str) -> bool:
    asked = request_text(query).replace("\u2019", "'")
    return bool(
        len(asked) <= 200 and _QUIZZES.match(asked)
        and not re.search(r"\b(?:answers?|solutions?|online|website|app)\b", asked, re.I)
    )


_MADE_UP = re.compile(
    r"^(?:(?:please|hey|hi|ok|neo|can you|could you|would you|i need|i want|help me|give me|"
    r"suggest|think of|find|find me|come up with|make up|invent|tell me|tell|write|write me|draft|"
    r"compose|create|make|make me|show me|what(?:['\u2019]s| is| are))\b[\s,]*)+"
    r"(?:(?:to|an?|the|some|any|few|another|more|other|one|two|three|four|five|six|seven|eight|"
    rf"nine|ten|\d{{1,2}}|(?!of\b)[a-z-]+)\s+){{0,4}}?"
    rf"(?:{_KIND_WORDS}s?\b(?! (?:of|from|by|board)\b)|{_QUIZ}|{_LIST_OR_PLAN}|"
    r"(?:nick)?names? for\b|titles? for\b|ideas? for an?\b)",
    re.I,
)
_LOOKED_UP = re.compile(
    r"\b(?:search|google|online|web(?:site)?|internet|sources?|according|look up|famous|real|"
    r"official|20[2-9]\d)\b|https?:",
    re.I,
)


def made_up(query: str) -> bool:
    """Whether words alone answer this, so that no page on the web has to be read for it."""

    asked = request_text(query)
    if wants_a_quiz(query):
        return not _LOOKED_UP.search(asked) and not _CURRENT_WEB_SIGNAL.search(asked)
    found = _MADE_UP.match(asked)
    if found is not None and re.search(r"\b(?:write|draft|compose)\b", found[0], re.I):
        # "Write a message to my boss that I am sick today" tells when, and asks for no news.
        asked = re.sub(
            r"\b(?:today|yesterday|tomorrow|tonight|this week|right now|currently|current|"
            r"available|availability|schedule)\b(?!['\u2019]s)", " ", asked, flags=re.I,
        )  # fmt: skip
    return bool(
        found is not None and not _LOOKED_UP.search(asked)
        and not _CURRENT_WEB_SIGNAL.search(asked) and current_status_cue(asked) is None
    )  # fmt: skip


def about_a_fault_at_home(query: str) -> bool:
    """"My wifi is slow, what can I try?": the usual things to try are known without a page, and
    a search finds whatever else is slow. An error code, a model or a version is looked up."""

    asked = request_text(query)
    return bool(
        len(asked) <= 160 and text_task.tells_of_a_fault(asked)
        and not re.search(r"\d|\b(?:error|near|nearby|shop|outage|down for)\b", asked, re.I)
        and not re.search(r"(?<=[\w,] )(?!I\b|I'|Wi-?Fi\b|PC\b|TV\b|Mac\b)[A-Z]\w", asked)
        and not _LOOKED_UP.search(re.sub(r"\b(?:internet|online)\b", " ", asked, flags=re.I))
        and not _CURRENT_WEB_SIGNAL.search(asked) and current_status_cue(asked) is None
    )  # fmt: skip


def asks_for_a_text(query: str) -> bool:
    """"Write a poem about music", "Translate this": done with words alone."""

    return bool(_QUICK_LOCAL_TASK.search(request_text(query)) or text_task.split(query))


#: What a file of words or a table is called. Pictures, slides and sound are others.
_FILE = (
    r"(?:pdfs?|excel|xlsx?|spreadsheets?|csv|docx?|word(?=\s+(?:doc\w*|files?))|"
    r"word(?=\s*(?:[.,!?:;]|please\b|format\b|$)))\b"
    r"(?!\s+(?:formula\w*|macros?|functions?|scripts?|parser|reader|viewer|commands?|code|editor|"
    r"converter|app|apps|program\w*|course|class|tutorial|skills?))"
)
_MAKES = (
    r"^(?:(?:hi|hey|ok|so|neo|and|now|then|please|can|could|would|will|you|i|i'd|like|need|want|to|"
    r"have)\b[\s,]*)*"
)
_ASKS_FOR_A_FILE = re.compile(
    _MAKES + r"(?:(?:create|make|generate|give|write|prepare|build|do|get)\s+(?:(?:me|us)\s+)?)?"
    rf"(?:an?|the|one|another)\s+(?:[\w-]+\s+){{0,3}}?{_FILE}|"
    r"^(?:an?\s+)?(?:pdf|excel\s+(?:sheet|file|table)|spreadsheet|word\s+(?:doc\w*|file))\s+"
    r"(?:for|of|with|about)\s|"
    + _MAKES + r"(?:create|make|generate|give|export|save|write|turn|convert|put|prepare|list|send|"
    r"download|show)\b(?:(?!\b(?:how|script|program|code|function|formula|app|python|sure)\b)"
    rf"[^\n?]){{0,200}}?\s(?:as|in|into|to)\s+(?:an?\s+|the\s+)?(?:\w+\s+)?{_FILE}",
    re.I,
)  # fmt: skip
_IS_A_TABLE = re.compile(r"\b(?:excel|xlsx?|spreadsheets?|csv)\b", re.I)


def asks_for_a_file(query: str) -> Literal["", "pdf", "word", "excel"]:
    """"Make me an Excel sheet of my expenses": which kind of file somebody wants, if any."""

    found = _ASKS_FOR_A_FILE.match(request_text(query).replace("\u2019", "'"))
    if found is None:
        return ""
    if _IS_A_TABLE.search(found[0]):
        return "excel"
    return "pdf" if re.search(r"\bpdfs?\b", found[0], re.I) else "word"


_TRANSLATES = re.compile(
    r"translat|\b(?:\u00fcbersetz|tradu|vertaal|przet\u0142umacz|anuvad)|перев|अनुवाद|翻[译譯訳]|번역",
    re.I,
)
#: Words of nearly every English sentence that hardly any other language has.
_ENGLISH = re.compile(
    r"\b(?:the|what|how|why|when|where|who|which|are|does|did|could|you|my|it|of|to|for|and|with|"
    r"this|that|please|should|would|have|has|not|from|your|be|give|tell|make|write|explain|show|"
    r"help|best|i'm|it's)\b",
    re.I,
)


def in_another_language(query: str) -> bool:
    """Whether this is written in another language than English, as far as its words tell."""

    said = request_text(query).replace("\u2019", "'")
    words = re.findall(r"[^\W\d_]{2,}", said)
    return bool(
        len(said) <= 600 and (len(words) >= 3 or any(ord(letter) > 0x36F for letter in said))
        and not _ENGLISH.search(said) and not _TRANSLATES.search(said)
    )


_NEWS = re.compile(
    r"\b(?:news|headlines?|nachrichten|noticias|not\u00edcias|nouvelles|actualit\u00e9s|notizie|nieuws|"
    r"khabar(?:e|en)?|samachar)\b|समाचार|ख़?बर|新闻|ニュース|뉴스|новости",
    re.I,
)


def asks_for_news(query: str) -> bool:
    """Whether only what is written today can answer this."""

    return bool(_NEWS.search(request_text(query)) and not asks_for_a_text(query))


class SearchIntentResolver:
    """Resolve live-data intent conservatively.

    Topic similarity alone never selects a live operation. Personal declarations
    are suppressed before freshness and feature-name matching.
    """

    #: What the last ``route_with_model`` call did: ``{"status": "ok" | "failed" |
    #: "skipped", ...}``. Read by the chat service for diagnostics.
    last_router: dict[str, object] | None = None

    def resolve(
        self,
        query: str,
        *,
        previous: ResolvedSearchIntent | None = None,
        llm: LLMClient | None = None,
        timezone: str | None = None,
        locale: str | None = None,
    ) -> ResolvedSearchIntent:
        original = query
        cleaned = _SPACE.sub(" ", query).strip()

        if not cleaned:
            return self._result(
                SearchIntentKind.NONE,
                original,
                cleaned,
                "Empty query.",
                1.0,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        if text_task.split(original) is not None:
            return self._result(
                SearchIntentKind.NONE, original, cleaned,
                "Works on a text that stands in the message.", 0.99, route="direct",
                timezone=timezone, locale=locale, decision_source="structured",
            )  # fmt: skip
        if _EXPLICIT_REMEMBER_COMMAND.search(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                original,
                cleaned,
                "Explicit remember command; keep local and offer it to memory.",
                0.99,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )
        if self._is_personal_declaration(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                original,
                cleaned,
                "Personal declaration; keep local and offer it to memory.",
                0.99,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )
        if _PERSONAL_RECALL.search(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                original,
                cleaned,
                "Personal recall query; use local memory.",
                0.99,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )
        if _META_LANGUAGE.search(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                original,
                cleaned,
                "Meta-language explanation does not require live data.",
                0.98,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        if _CONNECTOR_SIGNAL.search(cleaned):
            return self._result(
                SearchIntentKind.CONNECTOR_TOOL,
                original,
                cleaned,
                "Explicit connector/tool invocation.",
                0.92,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        clock = _clock_question(cleaned, previous)
        if clock is not None:
            return self._result(
                SearchIntentKind.LOCAL_DATETIME,
                original,
                cleaned,
                "Current date/time can be resolved from a validated local timezone.",
                0.99,
                location=clock or None,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        weather = self._weather_intent(cleaned, previous, llm, original=original)
        if weather is not None:
            return weather.model_copy(
                update={
                    "original_query": original,
                    "timezone": timezone,
                    "locale": locale,
                }
            )

        currency = self._currency_intent(cleaned, previous)
        if currency is not None:
            return currency.model_copy(
                update={
                    "original_query": original,
                    "timezone": timezone,
                    "locale": locale,
                }
            )

        release = self._release_intent(cleaned, previous)
        if release is not None:
            return release.model_copy(
                update={
                    "original_query": original,
                    "timezone": timezone,
                    "locale": locale,
                }
            )

        if _EXPLICIT_LOOKUP.search(cleaned):
            return self._result(
                SearchIntentKind.GENERAL_WEB,
                original,
                cleaned,
                "Explicit online lookup request.",
                0.99,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        if CHANGE_QUESTION.search(cleaned) and _CURRENT_WEB_SIGNAL.search(cleaned):
            return self._result(
                SearchIntentKind.GENERAL_WEB,
                original,
                cleaned,
                "Asks what changed in something current; needs external sources.",
                0.95,
                timezone=timezone,
                locale=locale,
                decision_source="structured",
            )

        return self._result(
            SearchIntentKind.NONE,
            original,
            cleaned,
            "No clear live-data request.",
            0.8,
            timezone=timezone,
            locale=locale,
            decision_source="fallback",
        )

    def resolve_explicit(
        self,
        query: str,
        *,
        previous: ResolvedSearchIntent | None = None,
        timezone: str | None = None,
        locale: str | None = None,
    ) -> ResolvedSearchIntent | None:
        """Stage A: requests that are unambiguous without asking a model.

        Only operations whose wording fully specifies them: the current local date
        or time, a currency conversion (or a follow-up to one), a release-date
        question, an explicit connector command, or an explicit instruction to
        search the web for something. Everything else returns ``None`` and is
        decided by ``route_with_model``. No model is called here.
        """

        cleaned = _SPACE.sub(" ", query or "").strip()
        if not cleaned:
            return None
        # A rule can only call a request unambiguous when the request is all the
        # message contains. Pasted material -- a document, a log, code -- can hold
        # any of these phrases ("released on", "convert", "what time") without the
        # user asking for that operation, so such messages go to the router.
        if exact.counted(query) is not None:  # that text is only counted
            return self._result(
                SearchIntentKind.EXACT, query, cleaned[:160],
                "Letters or words to count.", 0.99, route="exact",
                timezone=timezone, locale=locale, decision_source="structured",
            )  # fmt: skip
        if not _is_single_request(query):
            return None
        context = {"timezone": timezone, "locale": locale}
        if _CONNECTOR_SIGNAL.search(cleaned):
            return self._result(
                SearchIntentKind.CONNECTOR_TOOL,
                query,
                cleaned,
                "Explicit connector/tool invocation.",
                0.99,
                decision_source="structured",
                route="connector",
                **context,
            )
        between = places.between(cleaned) or places.apart(cleaned)
        clock = between.there if between is not None else _clock_question(cleaned, previous)
        if clock is not None:
            return self._result(
                SearchIntentKind.LOCAL_DATETIME,
                query,
                cleaned,
                "Current date/time can be resolved from a validated local timezone.",
                0.99,
                location=clock or None,
                decision_source="structured",
                route="time",
                **context,
            )
        if (there := _weather_elsewhere(cleaned)) is not None:
            return self._result(
                SearchIntentKind.WEATHER,
                query,
                f"Weather in {there[0]} {there[1]}",
                "Asks for the weather at a place, in another language.",
                0.97,
                location=there[0],
                date=there[1],
                decision_source="structured",
                route="weather",
                **context,
            )
        if forecast.about_the_thing(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                query,
                cleaned,
                "Asks what the word means, which every chat model knows.",
                0.95,
                decision_source="structured",
                route="direct",
                **context,
            )
        weather = forecast.asked(cleaned, today_here(timezone))
        place = weather.place if weather is not None else ""
        if weather is not None and not place and previous is not None and previous.location:
            if previous.kind is not SearchIntentKind.WEATHER:
                weather = None  # "and the weather?", after the time in Tokyo
            else:
                place = previous.location
        if weather is not None:
            return self._result(
                SearchIntentKind.WEATHER,
                query,
                forecast.query(weather.about, place, weather.days) if place else cleaned,
                "Asks for the weather, and for nothing else.",
                0.97,
                location=place or None,
                date=weather.days,
                decision_source="structured",
                route="weather",
                **context,
            )
        if exact.answer(cleaned, now_here(timezone)) is not None:
            return self._result(
                SearchIntentKind.EXACT,
                query,
                cleaned,
                "Arithmetic or a date, which is calculated.",
                0.99,
                decision_source="structured",
                route="exact",
                **context,
            )
        if _CLOCK_AND_MORE.search(cleaned) and not (
            _WEATHER_SIGNAL.search(cleaned) or _QUICK_CAPABILITY_CUE.search(cleaned)
        ):
            return self._result(
                SearchIntentKind.NONE,
                query,
                cleaned,
                "Asks the time and more; the chat model is told what the clock shows.",
                0.95,
                decision_source="structured",
                route="direct",
                **context,
            )
        currency = self._currency_intent(cleaned, previous)
        if currency is not None:
            return currency.model_copy(
                update={
                    "original_query": query,
                    "decision_source": "structured",
                    "route": "currency",
                    **context,
                }
            )
        release = self._release_intent(cleaned, previous)
        if release is not None:
            return release.model_copy(
                update={
                    "original_query": query,
                    "decision_source": "structured",
                    "route": "release_date",
                    **context,
                }
            )
        if _EXPLICIT_WEB_COMMAND.search(cleaned) and not is_bare_search_command(cleaned):
            return self._result(
                SearchIntentKind.GENERAL_WEB,
                query,
                cleaned,
                "Explicit instruction to search the web.",
                0.99,
                decision_source="structured",
                route="web",
                **context,
            )
        return None

    def resolve_follow_up(
        self,
        query: str,
        previous: ResolvedSearchIntent | None,
        *,
        timezone: str | None = None,
        locale: str | None = None,
        said_before: str = "",
    ) -> ResolvedSearchIntent | None:
        """A short question that goes on from the clock, the weather or the exchange asked about
        just before: "and in Mumbai?", "and tomorrow?", "and in euros?", or only the place, after
        Neo asked for it. ``None`` for every other message. No model is called here."""

        if said_before and (
            whole := exact.goes_on(query, said_before, now_here(timezone))
        ) is not None:
            return self._result(
                SearchIntentKind.EXACT, query, whole,
                "Goes on from what was calculated before.", 0.97, route="exact",
                timezone=timezone, locale=locale, decision_source="structured",
            )  # fmt: skip
        if previous is not None and previous.kind is SearchIntentKind.EXACT and (
            whole := exact.asked_again(query, previous.resolved_query, now_here(timezone))
        ) is not None:
            return self._result(
                SearchIntentKind.EXACT, query, whole,
                "Asks what was calculated before with one thing changed.", 0.97, route="exact",
                timezone=timezone, locale=locale, decision_source="structured",
            )  # fmt: skip
        if previous is None or not _is_single_request(query) or previous.kind not in {
            SearchIntentKind.LOCAL_DATETIME, SearchIntentKind.WEATHER, SearchIntentKind.CURRENCY
        }:  # fmt: skip
            return None
        cleaned = _SPACE.sub(" ", query).strip()
        common = {"timezone": timezone, "locale": locale, "decision_source": "structured"}
        if previous.kind is SearchIntentKind.CURRENCY:
            exchange = self._currency_intent(cleaned, previous)
            return exchange and exchange.model_copy(update={"route": "currency", **common})

        before = forecast.about(previous.resolved_query) or "weather"

        def weather(place: str, day: str, about: str = before) -> ResolvedSearchIntent:
            return self._result(
                SearchIntentKind.WEATHER, query, forecast.query(about, place, day),
                "Goes on from the weather or the place asked about before.", 0.97,
                location=place, date=day, route="weather", **common,
            )  # fmt: skip

        if previous.entity and not previous.location:  # Neo asked "do you mean ...?"
            other = re.sub(r"^no\b[\s,.]*(?:i meant?\s+)?(?:in\s+)?", "", cleaned, flags=re.I)
            place = previous.entity if _AGREES.match(cleaned) else (
                other.strip(" .,?!") if _ONLY_A_PLACE.match(other) else ""
            )
            place = place if _may_be_a_place(place) else ""
            if place and previous.kind is SearchIntentKind.WEATHER:
                return weather(place, previous.date or "today")
            if place:
                return self._result(
                    SearchIntentKind.LOCAL_DATETIME, query, cleaned,
                    "Goes on from the clock or the place asked about before.", 0.97,
                    location=place, route="time", **common,
                )  # fmt: skip
        said = _WEATHER_NEXT.match(cleaned)
        if said is not None and previous.location and (
            previous.kind is SearchIntentKind.WEATHER or said.group("there")
        ):
            day = "tomorrow" if "tomorrow" in cleaned.casefold() else "today"
            return weather(previous.location, day, forecast.about(cleaned) or before)
        there = forecast.asked_there(cleaned, today_here(timezone)) if previous.location else None
        if there is not None:
            return weather(previous.location, there.days, there.about)
        if previous.kind is SearchIntentKind.WEATHER and previous.location:
            days = forecast.more_days(cleaned, today_here(timezone))
            if days is not None:
                return weather(previous.location, days)
        if previous.kind is SearchIntentKind.WEATHER:
            there = _CLOCK_NEXT.match(cleaned)
            place = there.group("place").strip(" .,") if there is not None else ""
            if there is not None and not (
                there.group("sure") or place[:1].isupper() or places.known(place)
            ):
                place = ""
            if not previous.location and not place and _ONLY_A_PLACE.match(cleaned):
                place = re.sub(r"^in\s+", "", cleaned, flags=re.IGNORECASE).strip(" .,?!")
            if place and _WEATHER_SIGNAL.search(place) is None and _may_be_a_place(place):
                return weather(place, previous.date or "today")
        clock = _clock_question(cleaned, previous)
        if clock:
            return self._result(
                SearchIntentKind.LOCAL_DATETIME, query, cleaned,
                "Goes on from the clock or the place asked about before.", 0.97,
                location=clock, route="time", **common,
            )  # fmt: skip
        return None

    def resolve_without_model(
        self, query: str, *, web_enabled: bool, timezone: str | None = None,
        locale: str | None = None,
    ) -> ResolvedSearchIntent | None:
        """Skip auxiliary inference only when no live capability is indicated.

        Explicit routes have already been resolved by the caller. With search
        enabled, unfamiliar factual questions still reach the semantic router.
        Memory recall remains part of answer context on the direct route.
        """
        cleaned = request_text(query)
        # These English cues cannot exclude a capability in another language.
        if any(char.isalpha() and not char.isascii() for char in cleaned):
            return None
        if not cleaned or any(pattern.search(cleaned) for pattern in (
            _QUICK_CAPABILITY_CUE, _WEATHER_SIGNAL, _CONNECTOR_SIGNAL,
            _EXPLICIT_WEB_COMMAND, _CURRENT_WEB_SIGNAL,
        )):
            return None
        if web_enabled and (current_status_cue(cleaned) or not _QUICK_LOCAL_TASK.search(cleaned)):
            return None
        return self._result(
            SearchIntentKind.NONE, query, _SPACE.sub(" ", query).strip(),
            "Answer directly without an auxiliary routing call.",
            _DETERMINISTIC_CONFIDENCE, decision_source="structured", route="direct",
            timezone=timezone, locale=locale,
        )

    def route_with_model(
        self,
        query: str,
        *,
        llm: LLMClient | None,
        context: str | None = None,
        previous: ResolvedSearchIntent | None = None,
        timezone: str | None = None,
        locale: str | None = None,
        routes: tuple[str, ...] | list[str] = _CHAT_ROUTES,
        query_label: Label | None = None,
    ) -> ResolvedSearchIntent:
        """Stage B: one fast, non-reasoning model call chooses the capability.

        The same prompt, inputs and settings are used whatever effort the turn
        has, so Low and High always route identically. A failure -- no client,
        a provider error, unparseable output, or output cut off at its limit --
        is recorded in ``last_router`` and falls back to a direct answer; an
        explicit request never depends on this, because Stage A already took it.

        The model may be a hosted one, so a message or conversation that holds a
        likely credential, or that could not be checked, is not given to it: the
        call is skipped and the direct answer stands.
        """

        input_label = label_of(query_label)
        if context or previous is not None:
            input_label = join(input_label, Label.private("chat_private"))
        cleaned = _SPACE.sub(" ", query or "").strip()
        base = self._result(
            SearchIntentKind.NONE,
            query,
            cleaned,
            "Router unavailable; answering directly.",
            _FALLBACK_CONFIDENCE,
            source_label_json=to_json(input_label),
            timezone=timezone,
            locale=locale,
            decision_source="fallback",
            route="direct",
        )
        self.last_router = {"status": "skipped"}
        if llm is None or not cleaned:
            return base
        enabled = tuple(
            route for route in ROUTER_ROUTES if route in set(routes) or route == "direct"
        )
        # The whole message, before it is shortened: what is left out of the excerpt can be
        # what says that something in it is a password.
        if not _may_ask_model(query, context):
            return base
        # Of a long message only what reads like the request, so that routing a pasted
        # document neither costs reading it twice nor is decided by the document's words.
        asked = decision_text(query)
        excerpt = context.strip() if context else ""
        # Then what is sent, the turns read together: "what is the door code?" and "it's
        # 4471" are a credential between them, and neither is one alone.
        if not _may_ask_model(asked, f"{excerpt}\n{asked}" if excerpt else None):
            return base
        user_content = (
            f"CONVERSATION EXCERPT:\n{excerpt}\n\nLATEST MESSAGE: {asked}"
            if excerpt
            else f"LATEST MESSAGE: {asked}"
        )
        messages = [
            LLMMessage(
                role="system",
                content=route_decision_prompt(enabled, today=today_for_prompt(timezone)),
                source_label=public("builtin:route_decision"),
            ),
            LLMMessage(role="user", content=user_content, source_label=input_label),
        ]
        finish_reason: str | None = None
        try:
            with_metadata = getattr(llm, "chat_with_metadata", None)
            if callable(with_metadata):
                result = with_metadata(messages, temperature=0.0)
                raw = str(getattr(result, "content", "") or "")
                reported = getattr(result, "finish_reason", None)
                if reported is not None:
                    finish_reason = _listed(reported, _FINISH_REASONS)
            else:
                raw = llm.chat(messages, temperature=0.0)
        except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
            raise
        except Exception as exc:  # provider errors, timeouts
            error = _listed(type(exc).__name__, _ERROR_NAMES)
            self.last_router = {"status": "failed", "cause": f"provider_error: {error}"}
            _LOG.warning("router_failed cause=provider_error error=%s", error)
            return base
        try:
            decision = _parse_route_decision(llm, raw, enabled)
        except (GenerationCancelled, Preempted):
            raise
        except Exception:  # noqa: BLE001 - a reply that cannot be read is an unusable one
            decision = None
        if decision is None:
            cause = "length" if finish_reason == "length" else "unparseable"
            self.last_router = {"status": "failed", "cause": cause, "finish_reason": finish_reason}
            _LOG.warning("router_failed cause=%s finish_reason=%s", cause, finish_reason)
            return base
        route, search_query, place = decision
        self.last_router = {"status": "ok", "route": route, "finish_reason": finish_reason}
        common = {
            "source_label_json": to_json(input_label),
            "timezone": timezone,
            "locale": locale,
            "decision_source": "model",
            "route": route,
        }
        if route == "web":
            return self._result(
                SearchIntentKind.GENERAL_WEB,
                query,
                search_query or cleaned,
                "Router: the answer needs sources from the web.",
                _MODEL_CONFIDENCE,
                **common,
            )
        if route == "calendar":
            return self._result(
                SearchIntentKind.CALENDAR,
                query,
                cleaned,
                "Router: the request concerns the user's own schedule.",
                _MODEL_CONFIDENCE,
                **common,
            )
        if route == "weather" and forecast.only_tells(cleaned):
            return self._result(
                SearchIntentKind.NONE,
                query,
                cleaned,
                "Router: weather, but the message asks for nothing.",
                _MODEL_CONFIDENCE,
                **{**common, "route": "direct"},
            )
        if route == "weather" and forecast.of_another_time(cleaned):
            return self._result(
                SearchIntentKind.GENERAL_WEB,
                query,
                cleaned,
                "Router: weather, but of a time that no forecast reaches.",
                _MODEL_CONFIDENCE,
                **{**common, "route": "web"},
            )
        if route == "weather":
            weather = self._weather_intent(
                cleaned,
                previous,
                llm,
                confirmed=True,
                place=(
                    place
                    if place and _named_in(query, place) and not _NO_PLACE.match(place)
                    else None
                ),
                original=query,
            )
            if weather is not None:
                return weather.model_copy(
                    update={"original_query": query, "confidence": _MODEL_CONFIDENCE, **common}
                )
            return self._result(
                SearchIntentKind.WEATHER,
                query,
                cleaned,
                "Router: weather, but no place was named.",
                _MODEL_CONFIDENCE,
                **common,
            )
        # Only a message that is one short request: pasted code or a document may use the
        # same words ("currently", "latest") without asking about the world.
        if route == "direct" and _is_single_request(query):
            cue = current_status_cue(cleaned) or changes_with_time(cleaned)
            if cue is not None:
                # A message that also asks how things stand now ("... and whether any cars
                # use them yet") cannot be answered from training data, however much of it
                # is explanation; a small router often lets the explanation decide.
                self.last_router = {**self.last_router, "current_cue": cue}
                return self._result(
                    SearchIntentKind.GENERAL_WEB,
                    query,
                    cleaned,
                    f"Asks how things stand now ({cue!r}); the answer needs sources.",
                    _MODEL_CONFIDENCE,
                    **{**common, "route": "web"},
                )
        reason = (
            "Router: the user asks about their own saved information."
            if route == "memory"
            else "Router: answerable from general knowledge and the conversation."
        )
        return self._result(
            SearchIntentKind.NONE, query, cleaned, reason, _MODEL_CONFIDENCE, **common
        )

    @staticmethod
    def _model_confirm_location(fragment: str, llm: LLMClient | None) -> str | None:
        """Ask the selected chat model whether ``fragment`` names a real place.

        Mirrors ``route_with_model``'s conservative-by-default contract: a missing
        client, a fragment that may hold a credential, a provider error, or an
        unparseable/ambiguous/wrongly-typed reply all resolve to ``None`` (reject)
        -- never to a guessed location.
        """
        if llm is None or not fragment.strip() or not _may_ask_model(fragment):
            return None
        try:
            raw = llm.chat(
                [
                    LLMMessage(role="system", content=_WEATHER_LOCATION_SYSTEM_PROMPT),
                    LLMMessage(role="user", content=f"PHRASE: {fragment.strip()}"),
                ],
                temperature=0.0,
            )
        except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
            raise
        except Exception as exc:  # provider errors, timeouts
            _LOG.warning(
                "location_check_failed cause=provider_error error=%s",
                _listed(type(exc).__name__, _ERROR_NAMES),
            )
            return None
        try:
            cleaned = llm.clean_response(raw) if hasattr(llm, "clean_response") else raw
            match = _WEATHER_LOCATION_JSON.search(cleaned)
            payload = json.loads(match.group(0) if match else cleaned.strip())
        except (GenerationCancelled, Preempted):
            raise
        except Exception:  # noqa: BLE001 - a reply that cannot be read names no place
            return None
        if not isinstance(payload, dict):
            return None
        location = payload.get("location")
        if not isinstance(location, str):
            return None
        location = location.strip()
        return location or None

    def _confirm_place(
        self, fragment: str, llm: LLMClient | None, *said: str | None
    ) -> str | None:
        """``_model_confirm_location``, unless ``said``, the message ``fragment`` was cut
        from, may hold a credential: a piece of one does not look like one."""

        if llm is None or not _may_ask_model(*said):
            return None
        return self._model_confirm_location(fragment, llm)

    def _is_personal_declaration(self, query: str) -> bool:
        match = _PERSONAL_DECLARATION.search(query)
        if match is None:
            return False

        # "I want to find today's weather" is an information request, not a goal.
        if re.match(
            r"^\s*i\s+want\s+to\s+(?:find|know|check|search|look\s+up|see)\b",
            query,
            re.IGNORECASE,
        ) and (_CURRENT_WEB_SIGNAL.search(query) or _WEATHER_SIGNAL.search(query)):
            return False

        remainder = query[match.end() :]
        explicit_follow_up = re.search(
            r"(?:[?,;]|\b(?:but|then|also)\b).*\b"
            r"(?:who|what|when|where|why|how|search|look\s+up|verify|find)\b",
            remainder,
            re.IGNORECASE,
        )
        return explicit_follow_up is None

    def _currency_intent(
        self, query: str, previous: ResolvedSearchIntent | None
    ) -> ResolvedSearchIntent | None:
        asked = money.asked(query)
        if asked is None and previous is not None and previous.kind is SearchIntentKind.CURRENCY:
            if previous.amount is None or not previous.from_currency or not previous.to_currency:
                return None
            asked = money.goes_on(
                query, previous.amount, previous.from_currency, previous.to_currency
            )
        if asked is None:
            return None
        return self._result(
            SearchIntentKind.CURRENCY,
            query,
            f"Convert {asked.amount} {asked.first} to {asked.second}",
            "Explicit currency conversion or contextual conversion follow-up.",
            0.98,
            amount=asked.amount,
            from_currency=asked.first,
            to_currency=asked.second,
        )

    def _weather_intent(
        self,
        query: str,
        previous: ResolvedSearchIntent | None,
        llm: LLMClient | None = None,
        *,
        confirmed: bool = False,
        place: str | None = None,
        original: str | None = None,
    ) -> ResolvedSearchIntent | None:
        """Find the place and day for a weather request.

        ``confirmed`` means the router already decided this is a weather request,
        so the weather-word check is skipped and only parameters are extracted;
        ``place`` is the place the router read from the message, which needs no
        second confirmation. ``original`` is the message as it was written, where
        ``query`` is a tidied copy; both are checked before a model sees a part.
        """

        prior_is_weather = previous is not None and previous.kind == SearchIntentKind.WEATHER
        explicit = confirmed or _WEATHER_SIGNAL.search(query) is not None
        if not explicit and not prior_is_weather:
            return None
        if not confirmed and forecast.only_tells(query):
            return None

        whole, today = query, today_here()
        days = forecast.days_in(query, today)
        if days is not None:
            query = forecast.without_days(query)  # "Goa next week" is no place
            place = forecast.without_days(place) if place else None
        location: str | None = place.strip(" .,?!") if place and place.strip() else None
        matched_pattern_index: int | None = None
        for index, pattern in enumerate(
            (
                r"\b(?:weather|forecast|temperature)\s+(?:in|for|at)\s+"
                r"(?P<location>[A-Za-z][A-Za-z .'-]{1,60}?)(?:\s+(?:today|now|tomorrow))?[?.!]*$",
                r"^(?P<location>[A-Za-z][A-Za-z .'-]{1,60}?)\s+"
                r"(?:weather|forecast|temperature)(?:\s+(?:today|now|tomorrow))?[?.!]*$",
                r"\bi\s+(?:live|am based|am located)\s+in\s+"
                r"(?P<location>[A-Za-z][A-Za-z .'-]{1,60}?)(?:[,;]|$)",
            )
        ):
            if location is not None:
                break
            match = re.search(pattern, query, re.IGNORECASE)
            if match:
                location = match.group("location").strip(" .,?!")
                matched_pattern_index = index
                break
        if (
            location
            and matched_pattern_index is not None
            and re.search(
                r"\b(?:i|you|want|find|check|show|tell|what|when|where|how|today's)\b",
                location,
                re.IGNORECASE,
            )
        ):
            location = None

        # Pattern index 1 ("<text> weather") accepts arbitrary leading text as
        # a location -- e.g. "stop using weather" -> "stop using". The regex
        # has no way to know whether that leading text names a real place, so
        # a cheap, deterministic model check confirms the guess before it is
        # trusted. A rejection must not silently fall back to "same place as
        # before" either (see `pattern2_rejected` below) -- otherwise "stop
        # using weather" right after a query about one city would resolve to
        # that city's weather instead of being recognised as unrelated.
        pattern2_rejected = False
        if matched_pattern_index == 1 and location:
            confirmed = self._confirm_place(location, llm, original, query)
            if confirmed is None:
                pattern2_rejected = True
            location = confirmed

        if location is None and not explicit and prior_is_weather:
            fragment = re.sub(
                r"\b(?:today|now|tomorrow|please|what about|and|try again|again|same)\b",
                " ",
                query,
                flags=re.IGNORECASE,
            )
            fragment = _SPACE.sub(" ", fragment).strip(" .,?!")
            if not fragment:
                # The whole message was filler/date words ("and tomorrow?"),
                # so this is a pure date continuation of the same question.
                location = previous.location
            else:
                # A genuine "for where?" follow-up answer is a short place
                # name, not a new full sentence. This length/punctuation
                # bound is only a cheap pre-filter -- "hi" and "yeah got it"
                # both pass it trivially -- so a plausible-looking fragment is
                # additionally confirmed by the model before it is trusted as
                # a location. A rejected or unconfirmable fragment falls
                # through to `return None` below instead of resolving to
                # WEATHER at all, which is what stops a single bad guess from
                # re-arming this branch on the next turn: a non-WEATHER
                # intent cannot make the next turn's `prior_is_weather` true.
                looks_like_place = (
                    len(fragment.split()) <= 5
                    and not _QUESTION_WORD.search(fragment)
                    and not re.search(r"[.!?;:]", query)
                )
                if looks_like_place:
                    location = self._confirm_place(fragment, llm, original, query)
        if location is None and prior_is_weather and explicit and not pattern2_rejected:
            location = previous.location
        if not location and not explicit:
            return None

        date = days or ("tomorrow" if re.search(r"\btomorrow\b", whole, re.I) else "today")
        about = forecast.about(whole)
        if about is None and previous is not None and prior_is_weather:
            about = forecast.about(previous.resolved_query)
        resolved = forecast.query(about, location, date) if location else whole
        return self._result(
            SearchIntentKind.WEATHER,
            whole,
            resolved,
            "Explicit weather request or contextual weather follow-up.",
            0.97,
            location=location,
            date=date,
        )

    def _release_intent(
        self, query: str, previous: ResolvedSearchIntent | None
    ) -> ResolvedSearchIntent | None:
        if _RELEASE_SIGNAL.search(query) is None:
            return None
        if _RELEASE_DATE_QUESTION.search(query) is None:
            return None

        entity = self._release_entity(query)
        declared_entity = re.search(
            r"\bi(?:\s+am|'m)\s+(?:currently\s+)?"
            r"(?:playing|watching|reading)\s+"
            r"(?P<entity>[^,;?!]{2,100})",
            query,
            re.IGNORECASE,
        )
        if declared_entity is not None:
            entity = declared_entity.group("entity").strip()
        if (
            (not entity or entity.lower() in {"it", "this", "that"})
            and previous is not None
            and previous.kind == SearchIntentKind.RELEASE_DATE
        ):
            entity = previous.entity
        if not entity or entity.lower() in {"it", "this", "that"}:
            return None
        # A place named at the end of the question ("... in <Place>?"), whatever
        # it is: capitalised words after "in" or "for", not a list of countries.
        region_match = re.search(
            r"\b(?:in|for)\s+(?P<region>[A-Z][\w.-]*(?:\s+[A-Z][\w.-]*){0,2})\s*[?.!]*\s*$",
            query,
        )
        region = region_match.group("region") if region_match else None
        if (
            region is None
            and previous is not None
            and previous.kind == SearchIntentKind.RELEASE_DATE
        ):
            region = previous.region
        resolved = f"{entity} {region + ' ' if region else ''}release date official"
        return self._result(
            SearchIntentKind.RELEASE_DATE,
            query,
            resolved.strip(),
            "Explicit release-date request.",
            0.95,
            entity=entity,
            region=region,
        )

    @staticmethod
    def _release_entity(query: str) -> str | None:
        cleaned = re.sub(
            r"^\s*(?:when|what date)\s+(?:is|will|does|did)?\s*",
            "",
            query,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\b(?:going to|set to|scheduled to|will|does|did|is)?\s*"
            r"(?:release|released|releasing|premiere|coming out|launch)\b.*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip(" .,?!")
        cleaned = re.sub(r"^(?:the\s+)?", "", cleaned, flags=re.IGNORECASE)
        if re.match(r"^(?:what|who|how|why|which)\b", cleaned, flags=re.IGNORECASE):
            return None
        return cleaned or None

    @staticmethod
    def _result(
        kind: SearchIntentKind,
        original_query: str,
        resolved_query: str,
        reason: str,
        confidence: float,
        **kwargs: object,
    ) -> ResolvedSearchIntent:
        return ResolvedSearchIntent(
            kind=kind,
            original_query=original_query,
            resolved_query=resolved_query,
            reason=reason,
            confidence=confidence,
            **kwargs,
        )


def resolve_search_intent(
    query: str,
    *,
    previous: ResolvedSearchIntent | None = None,
    timezone: str | None = None,
    locale: str | None = None,
) -> ResolvedSearchIntent:
    return SearchIntentResolver().resolve(
        query,
        previous=previous,
        timezone=timezone,
        locale=locale,
    )
