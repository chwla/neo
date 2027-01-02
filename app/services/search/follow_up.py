"""A message that goes on from the one before: "and how many people live there?".

Alone it means nothing to a search engine, and Neo does not search for what was said earlier in
a chat, which may be private. So the question before is searched for with it only when that is a
question about the world and holds nothing about the person. Otherwise the chat model answers,
which has read the conversation.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from app.services.llm import GenerationCancelled, LLMMessage
from app.services.memory.contracts import Sensitivity
from app.services.memory.policy import keyword_sensitivity, turn_may_contain_memory
from app.services.provider_runtime.scheduler import Preempted
from app.services.search import places
from app.services.text_task import another_version

if TYPE_CHECKING:
    from app.services.disclosure import Label
    from app.services.llm import LLMClient

_LOG = logging.getLogger("neo.chat.routing")
_WHICH_PLACE = (
    "{said}\n\nThe next message is: \"{prompt}\"\n\nWhich place does \"there\" mean? "
    "Reply with the name of the place and nothing else."
)
_IN_FULL = (
    "Somebody asked: \"{before}\" and then: \"{prompt}\"\nWrite the second question once more so "
    "that it can be understood without the first. Keep its words where you can, and say what "
    "words like \"it\", \"he\", \"they\" or \"there\" stand for. Answer with the question only."
)
#: Longer than this, a message says itself what it is about.
_MOST_WORDS = 14
_MOST_CHARS_BEFORE = 200
_LEAD = r"^(?:(?:and|or|but|so|then|ok(?:ay)?|well|hm+|oh|sorry|thanks|no|yes|please)\b[\s,.!]*)*"
#: The same in Spanish, French, German, Hindi, Portuguese, Italian, Russian.
_AND = re.compile(
    r"^[\s\u00bf]*(?:y(?! combinator)|et(?! al)|und|aur|\u0914\u0930|\u0438|"
    r"e (?:os?|as?|em|no|na|qua\w+|como|come|dove|onde|quem|chi|il|la|lo|le|i|gli|in|per|para))\s",
    re.I,
)
#: "What about Paris?", "and in winter?": half a question.
_HALF = re.compile(
    r"^(?:ok(?:ay)?[\s,]+|so[\s,]+)?(?:(?:and|or|but)\s+(?!(?:so|then) )|(?:what|how) about\b)",
    re.I,
)
_THERE = re.compile(
    r"(?<!\bis )(?<!\bare )(?<!\bwas )(?<!\bwere )(?<!\bbe )(?<!\bhas )(?<!\bhave )\bthere\b"
    r"(?!['\u2019]|\s+(?:is|are|was|were|will|would|has|have|be|any|a|an|no)\b)",
    re.I,
)
_THEM = re.compile(
    r"\b(?:he|she|him|her|hers|his|they|them|their|theirs|its|those|these|both|"
    r"(?:that|this) one|the (?:first|second|third|last|other|same|next) (?:one|two|option))\b|"
    r"\bit\b(?!\s+(?:\w+\s+){0,2}(?:to|that|if|when)\b|['\u2019]?s? (?:rain|snow)ing\b)|"
    r"\b(?:is|was|as|do|does|did|of|in|to|or|for|say|use|how|about|spell|means?|makes?|fix|like|"
    r"with|from|work|eat|cook|open|call|pronounce|understand|explain) (?:that|this)\b"
    r"(?!\s+[a-z]+\s+(?:is|are|was|a)\b|\s+(?:summer|winter|spring|autumn|year|month|week|weekend|"
    r"song|one|bananas)\b)",
    re.I,
)
#: "What time is it?", "is it raining?" and "is it safe to eat old rice?" point at nothing. "Is it
#: safe?" and "is it worth buying a new one?" do.
_IT_OF_NOTHING = re.compile(
    r"\bwhat (?:time|day|date|year|month) is it\b|"
    r"\bis it (?:\w+ ){0,2}(?:raining|snowing|late|early|cold|hot|warm)\b|"
    r"\bis it (?:\w+ ){0,2}(?:legal|possible|safe|ok|okay|normal|true|worth|better|bad|good)\b"
    r"(?= (?:\w+ ){0,3}(?:to|that|if|when|for|\w+ing)\b)"
    r"(?!.*\b(?:one|ones|it|them|this|that|there|you|me|us)[\s.?!]*$)",
    re.I,
)
#: Something the message names itself, which its "it" then stands for.
_OWN_SUBJECT = re.compile(
    r"\b(?:an?|the|my|your|our|this|that|every|each|no)\s+(?!(?:first|second|third|last|other|"
    r"same|next|best|most|one|way)\b)[a-z]{3,}|"
    r"\b(?:do|does|did|is|are|was|were|can|could|will|would|should|have|has|had)\s+(?!(?:i|you|we|"
    r"it|that|this|these|those|he|she|they|there|not|so|as|also|still|more|less|much|many|any|"
    r"some|all|both|really|ever|always|now|the|an?|my)\b)[a-z]{3,}",
    re.I,
)
#: "Why?", "tell me more", "which one is cheaper?": nothing in it says of what.
_OF_WHAT = re.compile(
    rf"{_LEAD}(?:(?:why|how|when|where|who|which|how come|how so|since when|really|like what|"
    r"what else|who else|why not|go on|continue|another(?: one)?|"
    r"(?:(?:tell|show) me |say )?(?:some |a bit )?more(?: details?| examples?)?(?: please)?)"
    r"[\s.!?]*$|which (?:one|is|are|of)\b|"
    r"(?:(?:can|could) you )?(?:give|show|tell|write) me (?:an(?:other)?|some|more|a few|one|two|"
    r"three|\d+)(?: more| other)? examples?(?: please)?[\s.!?]*$|"
    r"(?:(?:what else|which|what) (?:can|could|should|do) (?:i|we)|(?:what else|which|what) (?:do|"
    r"would) you (?=recommend|suggest|prefer|advise)) ?\w+(?: then| now)?[\s.!?]*$|"
    r"(?:(?:give|show|find|tell) me )?(?:(?:something|anything|one|some) )?"
    r"(?:cheaper|faster|bigger|smaller|older|newer|better|closer|\w+ more)"
    r"(?: ones?| options?)?(?: please)?[\s.!?]*$)",
    re.I,
)
_ASKS = re.compile(
    r"^(?:what|which|who|whose|whom|where|when|why|how|is|are|was|were|do|does|did|can|could|will|"
    r"would|should|has|have)\b",
    re.I,
)
_OF_A_PERSON = re.compile(
    r"\b(?:i|i['\u2019]?m|me|my|mine|myself|we|(?<!the )(?-i:us)|our|ours)\b", re.I
)


def there(text: str) -> bool:
    """Whether "there" is a place named before."""

    said = " ".join(text.split())
    return (
        len(said.split()) <= _MOST_WORDS and _THERE.search(said) is not None
        and not names(said)
    )  # fmt: skip


_TWO_PLACES = re.compile(
    r"\b(?:from|between) (?P<one>[A-Z][\w'-]+(?: [A-Z][\w'-]+)*) (?:to|and) "
    r"(?P<two>[A-Z][\w'-]+(?: [A-Z][\w'-]+)*)"
)


def time_apart(text: str, before: list[str]) -> str | None:
    """"And what is the time difference?", with the two places of the question before."""

    if not before or not re.fullmatch(
        rf"{_LEAD}(?:what(?:['\u2019]?s| is) )?(?:the )?time difference[\s?.!]*", text.strip(), re.I
    ):
        return None
    found = _TWO_PLACES.search(before[-1][:300])
    return found and f"time difference between {found['one']} and {found['two']}"


def asks_the_time(text: str) -> bool:
    return re.search(r"\b(?:what|which) (?:time|day|date)\b|\bhow late\b", text, re.I) is not None


def asks_the_weather(text: str) -> bool:
    return re.search(
        r"\b(?:weather|forecast|temperatures?|degrees|hot|cold|warm|cool|humid|wind|windy|sun|"
        r"sunny|rain\w*|snow\w*|storm\w*|cloud\w*|umbrella|jacket|coat)\b", text, re.I,
    ) is not None  # fmt: skip


def leans(text: str) -> bool:
    """Whether a message can only be understood with what was said before it."""

    said = " ".join(text.split())
    words = len(said.split())
    if not words or words > _MOST_WORDS or "\n" in text.strip():
        return False
    if another_version(said) or there(said) or _OF_WHAT.match(said):
        return True
    if (_HALF.match(said) or _AND.match(said)) and words <= 9:
        return True
    if _IT_OF_NOTHING.search(said):
        return False
    found = _THEM.search(said)
    return found is not None and not (
        _OWN_SUBJECT.search(said[: found.start()]) or names(said[: found.start()])
    )


#: "Who was the top scorer?", after the world cup. Alone it can stand for anything.
_OF_THAT = re.compile(
    rf"{_LEAD}(?:who|when|where|what|which|how (?:big|long|old|high|far|much|many))"
    r"(?:['\u2019]?s| (?:is|was|are|were)) (?:the|its|their|his|her) "
    r"(?!(?:time|date|day|weather|news|temperature|meaning|matter|point|difference|best|latest)\b)"
    r"[a-z-]+(?: [a-z-]+)?[\s.?!]*$",
    re.I,
)


def may_lean(text: str) -> bool:
    """Whether a short question names a thing "the ..." without saying of what. It goes on from
    the one before if that is a question about the world, and stands alone otherwise."""

    said = " ".join(text.split())
    return _OF_THAT.match(said) is not None and not names(said)


def about_the_world(text: str) -> bool:
    """A question that tells a search engine nothing about the person who asks it."""

    said = " ".join(text.split())
    return bool(
        0 < len(said) <= _MOST_CHARS_BEFORE and _ASKS.match(re.sub(_LEAD, "", said, flags=re.I))
        and not _OF_A_PERSON.search(said) and not re.search(r"[.!?]\s+\S", said)
        and keyword_sensitivity(said) is Sensitivity.NORMAL and not turn_may_contain_memory(said)
    )  # fmt: skip


_A_NAME = r"(?<=[^\W\d_] )[A-Z][\w'\u2019-]+(?: [A-Z][\w'\u2019-]+)*"


def place_meant(prompt: str, said: str, *, llm: LLMClient | None, label: Label) -> str | None:
    """The place that "there" means, if the last exchange names it."""

    if llm is None:
        return None
    asked = _WHICH_PLACE.format(said=said, prompt=prompt)
    try:
        place = llm.chat_with_metadata(
            [LLMMessage(role="user", content=asked, source_label=label)],
            temperature=0.0,
            num_predict=200,
        ).content
    except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
        raise
    except Exception as exc:  # noqa: BLE001 - then the person is asked for the place
        _LOG.warning("place_meant_failed error=%s", type(exc).__name__)
        return None
    named = (place or "").strip(" .*\"'\n")
    # "Hamburg, Germany", or "The place is Hamburg.", where only Hamburg was spoken of.
    for place in (named, named.split(",")[0].strip(), *re.findall(_A_NAME, named)):
        if 1 < len(place) <= 60 and re.search(rf"\b{re.escape(place)}\b", said, re.I):
            return place
    return None


def asks_on(text: str) -> bool:
    """Whether it asks for one more fact, and not to have the answer explained."""

    said = re.sub(_LEAD, "", " ".join(text.split()), flags=re.I)
    return (
        len(said.split()) >= 3 and _ASKS.match(said) is not None and not _OF_A_PERSON.search(said)
        and not re.search(
            r"\b(?:you|mean|means|explain|sure|true|correct|right|source|sources|answer|again)\b",
            said, re.I,
        )
    )  # fmt: skip


def after(prompt: str, before: str) -> str:
    return f"{prompt} (asked right after: {before})"


_IT_WAS = re.compile(
    r"(?P<name>[^\W\d_][\w.\u2019'-]*(?: [^\W\d_][\w.\u2019'-]*){1,4}) "
    r"(?:has been (?:the )?[^\[\]\n]{3,80} since [\w ,]{4,30}|is the [^\[\]\n]{3,80}) "
    r"\[\d+\]\.(?:\n|$)"
)


def who_it_was(asked: str, told: str) -> str | None:
    """The person in Neo's own sentence about who holds an office, for what goes on from it."""

    found = _IT_WAS.match(told) if re.search(r"\bwho\b", asked, re.I) else None
    return found["name"] if found and len(found["name"]) <= 60 else None


def in_full(prompt: str, before: str, *, llm: LLMClient | None, label: Label) -> str:
    """"And how many people live there?" as a question of its own, for a search engine.

    Both questions side by side are what it falls back to. Small models then often look for the
    answer to the first one again.
    """

    beside = after(prompt, before)
    if llm is None:
        return beside
    try:
        said = llm.chat_with_metadata(
            [LLMMessage(
                role="user", content=_IN_FULL.format(before=before, prompt=prompt),
                source_label=label,
            )],
            temperature=0.0,
            num_predict=200,
        ).content  # fmt: skip
    except (GenerationCancelled, Preempted):
        raise
    except Exception as exc:  # noqa: BLE001 - then both questions are searched for
        _LOG.warning("in_full_failed error=%s", type(exc).__name__)
        return beside
    lines = [line.strip(" *\"'\u201c\u201d") for line in (said or "").strip().splitlines()]
    question = lines[0] if len(lines) == 1 else ""
    if not 0 < len(question) <= 2 * len(beside) or leans(question) or _THERE.search(question):
        return beside
    # A name that got lost on the way: "the wall" for the Berlin Wall.
    return question if names(question) or not names(before) else beside


def names(text: str) -> bool:
    """A name in the message itself: "How old is Tom Hanks and where does he live?"."""

    return any(
        word[0].isupper() and word not in {"I", "I'm", "I\u2019m", "OK"}
        for word in re.findall(r"[^\W\d_][\w'\u2019-]*", text)[1:]
    ) or any(places.known(word) for word in re.findall(r"[^\W\d_]{4,}", text))
