"""The person's country, for the questions whose answer depends on it.

"What number do I call for an ambulance?" has no answer without a country, and search engines
and models take the United States for it. Neo takes the country of the computer's time zone,
or the one chosen in the settings, and uses it only for a question that needs it.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from app.services import chat_prefs
from app.services.disclosure import Label
from app.services.llm import GenerationCancelled, LLMMessage
from app.services.provider_runtime.scheduler import Preempted
from app.services.search import places
from app.services.search.follow_up import names
from app.services.search.intent import only_tells_of_me, won_last

if TYPE_CHECKING:
    from app.services.llm import LLMClient

_LOG = logging.getLogger("neo.chat.routing")
#: The choice in the settings: a country code, ``NOT_USED``, or nothing for the time zone.
KEY = "home_country"
NOT_USED = "none"
#: More than this is a text to work with, not a question about the law.
_MOST_CHARS = 300
#: For the yes or no. Some models think before it, whatever they are told.
_MOST_TOKENS = 200
_ASKED = (
    'Question: "{question}"\n\nTo answer it correctly, do you first have to know which country '
    "the person lives in? Answer only yes or no."
)
#: Done with what the message holds or with words alone, the same way everywhere. A contract
#: or a letter of notice is not.
_WITH_WORDS_GIVEN = re.compile(
    r"^(?:(?:please|can you|could you|would you|hey|hi|neo)[\s,]+)*"
    r"(?:fix|correct|proofread|rephrase|reword|rewrite|shorten|translate|summari[sz]e|draw|paint|"
    r"sketch|sing|play|spell|repeat|count|"
    r"(?:write|draft|compose|tell)\b(?!.*\b(?:contract|agreement|lease|notice|will|complaint|"
    r"application|resignation|invoice|legal|law|tax)\b)|"
    r"(?:(?:give|suggest|find|think of|recommend|i need|what(?:'s| is| are))\b.*)?\bnames? for)\b",
    re.I,
)
#: "The latest iPhone" is the same one everywhere, a tax rate or a holiday is not.
_NEWEST = re.compile(
    r"^(?:what|which|who)(?:'s|’s| is| are| was)? the (?:latest|newest|most recent)\b"
    r"(?!.*\b(?:laws?|tax\w*|rates?|rules?|prices?|costs?|news|visas?|holidays?|minimum|wages?|"
    r"limits?|elections?|government|president|minister|inflation|interest|fees?|benefits?)\b)",
    re.I,
)
#: No model has to be asked about these.
_EVERYWHERE_ANOTHER = re.compile(
    r"^(?=.*\b(?:what|when|which|is|are|how)\b).*\b(?:(?:public|bank|national|school) holidays?|"
    r"a holiday (?:on|today|tomorrow)|(?:it|today|tomorrow) a holiday|holidays (?:this|next) \w+|"
    r"minimum wages?|(?:legal )?(?:drinking|driving|voting) age|speed limits?|income tax|"
    r"emergency number)\b", re.I,
)
#: Papers, law and money: what a bank wants to see is another thing in every country.
_BY_LAW = re.compile(
    r"\b(?:bank accounts?|passports?|driv(?:ing|er'?s?) licen[cs]es?|licen[cs]es?|id cards?|"
    r"tax(?:es)?|insurance|pensions?|legal(?:ly)?|illegal|laws?|allowed to|rent(?:al)? "
    r"(?:agreement|contract|deposit)|sim cards?|power plugs?|voltage|(?:birth|marriage|death) "
    r"certificates?|citizenship|work permits?|start (?:a|my own) (?:company|business)|notice "
    r"period|(?:maternity|paternity|sick|paid) leave|police|ambulance|helplines?)\b", re.I,
)
#: "My bank account is 12345" and "call the police" ask for nothing that a country decides.
_ASKS_IT = re.compile(
    r"^(?:(?:hi|hey|hello|ok|so|and|but|please|neo|tell me)\b[\s,]*)*(?:how|what|which|when|"
    r"where|who|can i|may i|must i|should i|do i (?:need|have to|pay)|is (?:it|there|a|the)|"
    r"are (?:there|the)|am i|(?:write|draft|make|create) (?:me )?an? (?:rental|lease|tenancy|"
    r"work|employment))\b", re.I,
)
_A_DEFINITION = re.compile(
    r"^(?:what(?:'s| is| are| does) (?:an? |the )?[\w -]{2,40}(?: mean)?|"
    r"(?:define|explain) .*)[?.!\s]*$", re.I,
)
#: "How high is Kilimanjaro?", "who founded Nestle?": a fact about one named thing is the same
#: for everybody. What it costs, or whether it is a holiday, is not.
_ABOUT_THE_THING = re.compile(
    r"^(?:(?:and|so|ok|hey|hi|neo|please|tell me)[\s,]+)*(?:how (?:long|high|tall|deep|old|far|big|"
    r"large|fast|heavy|wide)|who(?:'s|\u2019s| is| was| were| are| founded| wrote| invented| "
    r"discovered| painted| built| owns| made| directed| sang)|when (?:was|were|did)|"
    r"where (?:was|were|did))\b(?!.*\b(?:I|me|my|we|(?<!the )(?-i:us)|our|you|costs?|prices?|"
    r"legal|law|allowed|holidays?|visas?|tax\w*|deliver\w*|available)\b)", re.I,
)
_WITH_THE = re.compile(
    r"^(?:United|Netherlands|Philippines|Bahamas|Maldives|Gambia|Czech|Dominican|UK|US)\b|"
    r"\b(?:Islands|Is)$"
)


def chosen() -> str:
    try:
        return chat_prefs.get_preference(KEY) or ""
    except Exception:  # noqa: BLE001 - a preference that cannot be read is unset
        return ""


def choose(value: str) -> None:
    """``""`` for the time zone's country, ``NOT_USED``, or a country code."""

    value = value.strip()
    if value and value != NOT_USED and (len(value) != 2 or places.country(value) is None):
        raise ValueError("Neo does not know this country.")
    chat_prefs.set_preference(KEY, value)


def of(timezone: str | None) -> str | None:
    """The code of the country to answer for, if there is one."""

    choice = chosen()
    if choice == NOT_USED:
        return None
    return choice or places.home_country(timezone)


def still(land: str | None) -> str | None:
    """The country an earlier answer was for, as far as the Settings let it count now."""

    choice = chosen()
    if land is None or choice == NOT_USED:
        return None
    return name(choice) if choice else land


def name(code: str | None) -> str | None:
    """As it stands in a sentence: "India", "the United States"."""

    land = places.country(code)
    if land is None:
        return None
    short = {"GB": "UK"}.get(code or "", land.name)
    return f"the {short}" if _WITH_THE.search(short) else short


def every() -> list[dict[str, str]]:
    """All countries by name, for the settings."""

    rows = [(row[0], row[1]) for row in places.country_rows()]
    return [{"code": code, "name": its} for code, its in sorted(rows, key=lambda row: row[1])]


#: Where something goes to says half of it: a visa for Thailand, a parcel to Germany.
_GOES_THERE = re.compile(
    r"\b(?:visas?|send|sending|ship|shipping|mail(?:ing)?|courier|parcels?|packages?|letters?|postage|"
    r"flights?|fly|flying|travel(?:l?ing)?|call(?:ing)?|phone|transfer(?:ring)?|emigrate|immigrate)\b"
    r"(?:.*?\b(?:to|for|in|a|an|need))? (?:the )?(?P<there>[^\d?!.,;]{2,40})", re.I,
)
_FROM_THERE = re.compile(r"\bfrom (?:the )?[A-Z]")


def goes_to(question: str, land: str) -> bool:
    """Whether a question names where something goes to, and not where it starts."""

    found = _GOES_THERE.search(" ".join(question.split())[:_MOST_CHARS])
    if found is None or _FROM_THERE.search(question):
        return False
    home = places.key(land)
    return _names_a_place(f"to {found['there']}") and f" {home} " not in f" {places.key(question)} "


def needed(question: str, *, llm: LLMClient | None, label: Label, land: str = "") -> bool:
    """Whether the answer depends on the country and the question names none.

    One short question to the model. Any doubt or failure means no.
    """

    asked = " ".join(question.split())
    if land and 0 < len(asked) <= _MOST_CHARS and not _WITH_WORDS_GIVEN.match(asked) and (
        goes_to(asked, land)
    ):
        return True
    if not 0 < len(asked) <= _MOST_CHARS or _names_a_place(asked):
        return False
    if _EVERYWHERE_ANOTHER.search(asked) and not _WITH_WORDS_GIVEN.match(asked):
        return True
    if _BY_LAW.search(asked) and _ASKS_IT.match(asked) and not (
        _WITH_WORDS_GIVEN.match(asked) or _A_DEFINITION.match(asked) or names(asked)
        or only_tells_of_me(asked)
    ):  # fmt: skip
        return True
    if llm is None:
        return False
    if _WITH_WORDS_GIVEN.match(asked) or _NEWEST.match(asked) or only_tells_of_me(asked):
        return False  # a small model says yes to these, and then "a cat in India"
    if won_last(asked) is not None:
        return False  # the winner is the same everywhere
    if _ABOUT_THE_THING.match(asked) and names(asked):
        return False  # and "to climb Kilimanjaro in India"
    try:
        said = llm.chat_with_metadata(
            [LLMMessage(role="user", content=_ASKED.format(question=asked), source_label=label)],
            temperature=0.0,
            num_predict=_MOST_TOKENS,
        ).content
    except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
        raise
    except Exception as exc:  # noqa: BLE001 - without an answer nothing is added
        _LOG.warning("home_country_check_failed error=%s", type(exc).__name__)
        return False
    return (said or "").strip(" *\"'.\n").casefold().startswith("yes")


def asked_at(question: str, land: str) -> str:
    """The question as it is searched for."""

    way = "from" if goes_to(question, land) else "in"
    return f"{question.rstrip(' ?!.')} {way} {land}"


#: A question that says where, or that is about the whole earth.
_SAYS_WHERE = re.compile(
    r"\b(?i:africa|europe|asia|(?:north |south |latin |central )?america|antarctica|oceania|"
    r"middle east|caribbean|balkans|scandinavia|world|worldwide|global(?:ly)?|olympics?|on earth|"
    r"(?:solar|milky) \w+|the (?:universe|moon|sun|ocean|sea))\b|"
    r"\b[Ii]n (?:the )?(?!I\b|January|February|March|April|May|June|July|August|September|October|"
    r"November|December|Spring|Summer|Autumn|Winter)[A-Z][\w-]{3,}"
)


def _names_a_place(question: str) -> bool:
    if _SAYS_WHERE.search(question):
        return True
    words = re.findall(r"[^\W\d_][\w'’.-]*", question)
    for size in (3, 2, 1):
        for start in range(len(words) - size + 1):
            said = re.sub(r"['’]s$", "", " ".join(words[start : start + size]))
            if len(said) <= 3 and not said.isupper():
                continue  # "us" and "no" are words first
            if places.known_country(said) is not None:
                return True
            # Cities are also words ("Center", "Nome"), so a capital letter has to say so.
            if start and said[0].isupper() and places.known(said) is not None:
                return True
    return False
