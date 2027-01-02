"""A message that holds a text and what is to be done with it: translate, correct, shorten.

Small models take such a text for something said to them. Asked "correct this: can you tells me
what time is it", one told the time; "make this more polite: send me the money now" was refused.
With the text apart from the task, and the task last, the same models do what was asked, and the
text decides nothing else: not what is searched for, nor what is remembered about the person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Measured with a dozen sentences that ask for something. What a model must not do is left out:
#: told "you do not answer the text", a small one refused to translate it.
SYSTEM_PROMPT = (
    "You are an editor and translator. You are given a text that one person wrote to another, and "
    "a task. You do the task and reply with the new text. Keep the language of the text unless the "
    "task names another one."
)

_LEAD = (
    r"(?:(?:hi|hey|hello|ok|okay|so|neo|please|kindly|now|can\s+you|could\s+you|would\s+you|"
    r"will\s+you|help\s+me(?:\s+to)?|i\s+(?:want|need)\s+(?:you\s+)?to|i'd\s+like\s+(?:you\s+)?to)"
    r"[\s,!.]+)*"
)
_A_TEXT = (
    r"(?:this|it|that|the\s+following|following|these|(?:my|the|a|this)\s+(?:\w+\s+)?(?:text|"
    r"sentences?|paragraph|e-?mail|letter|message|reply|post|caption|essay|writing|wording))"
)
#: What is done to a text. "Fix" and "check" are said of much else.
_TASK = (
    rf"{_LEAD}(?:"
    r"translate|proof\s?read|rephrase|reword|rewrite|re-write|paraphrase|shorten|simplify|polish|"
    r"summari[sz]e|condense|"
    rf"(?:correct|improve|expand)(?=\s+{_A_TEXT}\b|\s*[:\n]|\s+(?:the|my)?\s*(?:grammar|spelling|"
    r"english|punctuation))|"
    r"(?:fix|check|correct)\s+(?:(?:the|my|this|any|all)\s+)*(?:\w+\s+)?(?:grammar|spelling|typos?|"
    r"punctuation|english|wording|sentences?|paragraph)|"
    rf"(?:make|turn|put|change|convert|write)\s+{_A_TEXT}\s+(?:sound\s+|a\s+(?:bit|little)\s+|"
    r"much\s+)?(?:more|less|shorter|longer|simpler|clearer|better|friendlier|nicer|politer|polite|"
    r"formal|informal|casual|professional|into|in|as|to)|"
    r"\u00fcbersetz\w*|korrigier\w*|formulier\w*|k\u00fcrz\w*|fass\w*|traduis\w*|traduire|corrige\w*|"
    r"reformule\w*|r\u00e9sume\w*|traduce\w*|traducir|traduzca|corr[i\u00ed]ge\w*|traduza|traduzir|"
    r"corrija|resuma|traduci|correggi|riassumi|vertaal"
    r")\b"
)
#: "Translate to French: …", or the task on a line of its own before the text or after it. Only
#: the first and the last line are looked at: a message can hold a whole book.
_BEFORE = re.compile(rf"(?P<task>{_TASK}[^:\n]{{0,90}}?)\s*(?::(?!//)|\n)", re.I)
_AFTER = re.compile(rf"(?P<task>{_TASK}[^:\n]{{0,90}}?)\s*[:.!]?\s*$", re.I)
_A_LINE = 240
#: In one sentence with the text.
_A_SENTENCE = 1_500
#: "Translate 'where is the station' to Hindi"
_QUOTED = re.compile(
    rf"^\s*(?P<task>{_TASK}[^\"'\u2018\u201c\u201e\u00ab\n]{{0,60}}?)\s*[:\s][\"'\u2018\u201c\u201e\u00ab]"
    r"(?P<text>[^\n]+)[\"'\u2019\u201d\u201c\u00bb](?P<rest>[^\"\n]{0,60})$",
    re.I,
)
#: "Translate good morning to French"
_INTO = re.compile(
    rf"^\s*{_LEAD}translate\s+(?P<text>[^\n:]{{2,200}}?)\s+(?P<rest>(?:in)?to\s+[^\W\d_]+)"
    r"[\s.!?]*$",
    re.I,
)
#: Something that is not in the message: an earlier one, a file, a page.
_ELSEWHERE = re.compile(
    r"^\W*(?:this|that|it|these|those|them|the\s+(?:above|previous|last|first|second|third|whole|"
    r"following|next|same)|above|previous|last|(?:my|your|the)\s+(?:last|previous|first|second|"
    r"answer|reply|message|text|notes?|essay|e-?mail|letter|conversation|chat)|everything)\b"
    r"(?:\W+\w+){0,5}\W*$",
    re.I,
)
_A_FILE = re.compile(
    r"^\W*(?:(?:the|my|this|that|an?|it's|in)\s+)*(?:(?:attached|uploaded|last|new)\s+)?(?:attachment|"
    r"pdf|file|document|photo|picture|image|screenshot|page|article|video)s?\b(?:\W+\w+){0,3}\W*$|"
    r"\battach(?:ed|ment)\b",
    re.I,
)
_A_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
#: "Turn this into a Word document: …" is for ``answer_files``, a picture or a sound for nobody.
_INTO_A_FILE = re.compile(
    r"\b(?:pdfs?|excel|xlsx?|spreadsheets?|csv|docx?|word\s+(?:doc\w*|files?)|(?:to|in|into)\s+word|"
    r"powerpoint|slides?|pictures?|images?|audio|mp3|song|videos?)\b",
    re.I,
)
#: Work on code is for somebody who knows code, and may need the rest of the chat.
_CODE = re.compile(
    r"\b(?:code|function|script|quer(?:y|ies)|regex|sql|css|html|json|yaml|xml|config\w*|program|"
    r"python|java|javascript|typescript|rust|golang|kotlin|swift|ruby|php|bash|shell|powershell|"
    r"react|error|bug|binary|hex|morse|base64)\b|\bc(?:\+\+|#)",
    re.I,
)
_LOOKS_LIKE_CODE = re.compile(r"```|[{};]\s*$|^\s*(?:def|import|from|const|let|var|class)\s", re.M)
#: The person wants to read more than the text that comes out of it.
_AND_SAYS_WHY = re.compile(
    r"\b(?:explain\w*|why|tell|show|list|reasons?|point\s+out|highlight|mark|versions?|options?|"
    r"alternatives?|ways|variants?|examples?|words?\s+mean\w*|teach)\b",
    re.I,
)


#: 'I will translate the text. Here is the translation: "..."', and nothing after it.
_LED_IN = re.compile(
    r"[^\"]{0,300}\b(?:here\s+is|here's)\b[^\n\":]{0,80}\b(?:translation|translated|corrected|"
    r"text|version|sentence)\b[^\n\":]{0,40}:\s*\"(?P<text>[^\"]+)\"$", re.I,
)


@dataclass(frozen=True)
class TextTask:
    task: str
    text: str

    def message(self) -> str:
        """What the model reads."""

        only = "" if _AND_SAYS_WHY.search(self.task) else " Reply only with the new text."
        task = self.task[0].upper() + self.task[1:]
        return f'I wrote this text:\n"""\n{self.text}\n"""\n\nTask: {task}.{only}'

    def result(self, reply: str) -> str:
        """The reply without the marks around it that only the message had."""

        said = reply.strip()
        if '"""' in said and '"""' not in self.text:
            # "Here is the corrected text: \"\"\" ... \"\"\"", with or without the second ones.
            before, _, after = said.partition('"""')
            inside, second, rest = after.partition('"""')
            if before.strip() and inside.strip() and (second or before.rstrip().endswith(":")):
                if not _AND_SAYS_WHY.search(self.task):
                    return inside.strip()
                parts = (before.strip(), inside.strip(), rest.strip())
                return "\n\n".join(part for part in parts if part)
        led = None if _AND_SAYS_WHY.search(self.task) else _LED_IN.match(said)
        if led is not None and '"' not in self.text:
            return led["text"].strip()
        # The marks the text stood in, and only one pair of them copied in half.
        if said.count('"""') == 1 and '"""' not in self.text and len(said) > 3:
            return said.removeprefix('"""').removesuffix('"""').strip()
        for mark in ('"""', '"', "\u201c"):
            end = "\u201d" if mark == "\u201c" else mark
            inside = said[len(mark) : -len(end)]
            if (
                len(said) > 2 * len(mark) and said.startswith(mark) and said.endswith(end)
                and '"' not in inside and "\u201c" not in inside
                and not self.text.startswith(mark[0])
            ):  # fmt: skip
                return inside.strip()
        return reply


#: "Shorter please", "I don't understand, simpler please", "now in German", "as a list".
_ANOTHER = re.compile(
    r"^(?:(?:and|but|ok(?:ay)?|hm+|oh|sorry|thanks|no|yes|please|now|then|can you|could you|"
    r"would you|i (?:do not|don['\u2019]?t|did not|didn['\u2019]?t) (?:understand|get|follow)"
    r"(?: (?:it|that|this))?|"
    r"(?:(?:that|it)(?:['\u2019]?s| is| was)|this is)? ?(?:too|very|a bit|so) \w+)\b[\s,.!;:]*)*"
    r"(?:(?:make|say|write|explain|put|give|tell|try|do)(?: me)? (?:it|that|this|them)\s+|"
    r"(?:say|explain|try)\s+)?"
    r"(?:(?:again|a (?:bit|little)|even|much|slightly|still)\s+)*"
    r"(?:(?:more|less|not so)(?! (?:please|about|example|information|info|option|idea|detail)\b)"
    r" \w*[^\Ws]|"
    r"shorter|longer|simpler|easier|nicer|friendlier|funnier|clearer|in other words|"
    r"in (?:(?:very|more|a few|fewer|one|two|three|\d+|plain|simpler?|easy|easier|your own) )+"
    r"(?:words?|sentences?|lines?|english|language|terms)|"
    r"as (?:an? )?(?:bullet )?(?:list|table|points?|bullets|poem|email|message|letter|story)|"
    r"in (?:english|german|french|spanish|italian|portuguese|dutch|hindi|marathi|tamil|telugu|"
    r"bengali|gujarati|punjabi|urdu|arabic|russian|turkish|polish|greek|japanese|korean|chinese))"
    r"(?:\s+(?:please|pls|then|this time|instead|again|now))*[\s.!?]*$",
    re.I,
)


#: "My wifi does not work", "the printer keeps jamming": something to be put right.
_A_FAULT = re.compile(
    r"^(?:(?:hi|hey|hello|ok|so|neo|and|but|please|help)\b[\s,!.]*)*(?:my|our|the|this)\s+"
    r"(?:[\w'-]+\s+){1,4}?(?:"
    r"(?:(?:does|do|did|is|are|will|can|has|was)(?:\s+not|n't)|won't|can't|cannot|never|"
    r"no longer)\s+(?:\w+\s+)?(?:work|start|turn|switch|connect|load|open|charg|respond|boot|"
    r"print|sync|updat|install|play|show|recogni)\w*"
    r"(?! (?:before|until|till|after|at (?!all)|on \w+day))|"
    r"(?:stopped|quit) (?:work|charg|respond|print|load|play)ing|"
    r"keeps? (?!me\b|my\b|a\b|the\b)\w+ing|"
    r"(?:is|are|got|gets|runs?|has become|became)\s+(?:(?:very|so|really|too|super|extremely|"
    r"always|suddenly|all|a bit)\s+)*(?:slow(?:ly)?|broken|stuck|frozen|dead|laggy|overheating|"
    r"cracked|blank|locked|(?:drain|disconnect|lagg|leak|overheat|freez|crash)ing)|"
    r"(?:(?:crash|froze|freezes|broke)\w*|(?:drain|disconnect|lag|leak|overheat)s?))\b"
    r"(?! (?-i:[A-Z]))",
    re.I,
)


#: "My computer says disk full", and not "my boss says no".
_IT_SAYS = re.compile(
    r"^(?:(?:hi|hey|hello|ok|so|neo|and|but|please|help)\b[\s,!.]*)*(?:my|our|the|this)\s+"
    r"(?:\w+\s+){0,2}?(?:computer|laptop|pc|mac|macbook|phone|iphone|tablet|ipad|printer|tv|"
    r"television|car|screen|display|browser|app|router|camera|console|washing machine|dishwasher|"
    r"fridge|oven|windows|android|disk|drive)\s+(?:says?|shows?|is (?:saying|showing)|keeps "
    r"(?:saying|showing))\s+(?:that\s+)?(?:\w+\s+){0,4}?(?:full|error|errors|failed|no|not|low|"
    r"empty|unavailable|expired|denied|offline|corrupt\w*)\b", re.I,
)
#: "Mera phone hang ho raha hai": the same in Hindi written in English letters.
_A_FAULT_HINDI = re.compile(
    r"^(?:mera|meri|mere|hamara|hamari)\s+(?:[\w-]+\s+){1,3}?(?:hang|slow|band|kharab|garam|dheer[ae]|"
    r"nahin?\s+(?:chal|khul|ho|charge|work|on|start)\w*)\b", re.I,
)


def tells_of_a_fault(query: str) -> bool:
    """Something of theirs does not work: they want it to work, without having to ask."""

    said = query[:300].strip().replace("\u2019", "'")
    return any(sign.match(said) for sign in (_A_FAULT, _IT_SAYS, _A_FAULT_HINDI))


_FROM_MEMORY = re.compile(
    r"^(?:(?:ok(?:ay)?|then|so|yes|please|just|well|fine|can you|could you)[\s,]+)*"
    r"(?:answer|say|tell me|try)(?: (?:it|me|that|this|the question))?,? "
    r"(?:(?:from|with|using|by) (?:what you(?: already)? know|your(?: own)? (?:knowledge|memory|"
    r"head))|without (?:the )?(?:web|internet|search(?:ing)?|sources?))"
    r"(?:[\s,]+(?:then|please|instead))*[\s.!?]*$",
    re.I,
)


def from_memory(message: str) -> bool:
    """ "Answer from what you know", after a search that found nothing."""

    return _FROM_MEMORY.match(" ".join(message.split())[:120]) is not None


def another_version(message: str) -> bool:
    """Whether this asks for the last answer once more, done differently: a wish for that
    answer, and none for all that follow."""

    said = " ".join(message.split())
    return 0 < len(said) <= 120 and _ANOTHER.match(said) is not None


_ONE_MORE = re.compile(
    r"^(?:(?:and|ok(?:ay)?|haha+|lol|thanks|nice|good|great|cool|yes|please|now|can you|"
    r"could you)\b[\s,.!]*)*(?:(?:tell|give|show|write)(?: me)? )?(?:(?:just )?(?:one|a few|some|"
    r"two|three) more|another(?: one| (?:joke|riddle|example|idea|fact|story|poem|quote|tip|"
    r"name|version|"
    r"question|suggestion))?|(?:the )?next one|more of (?:these|those|them)|more (?:jokes|riddles|"
    r"examples|ideas|facts|stories|poems|quotes|tips|names|questions|suggestions))"
    r"(?: please| pls)?[\s.!?]*$", re.I,
)


def one_more(message: str) -> bool:
    """"Another one", after a joke: more of what the last answer was."""

    return _ONE_MORE.match(" ".join(message.split())[:120]) is not None


def split(message: str) -> TextTask | None:
    """The text and the task, or ``None`` when the message is not made of these two."""

    said = message.replace("\r\n", "\n").strip()
    if len(said) <= _A_SENTENCE and (found := _QUOTED.match(said)):
        return _made_of(f"{found['task']} {found['rest'].strip(' .!?')}", found["text"])
    if found := _BEFORE.match(said[:_A_LINE]):
        return _made_of(found["task"], said[found.end() :])
    text, _, last = said.rpartition("\n")
    if text and len(last) <= _A_LINE and (found := _AFTER.match(last.strip())):
        return _made_of(found["task"], text)
    if len(said) <= _A_LINE and (found := _INTO.match(said)):
        return _made_of(f"translate {found['rest']}", found["text"], bare=True)
    return None


def _made_of(task: str, text: str, *, bare: bool = False) -> TextTask | None:
    task, text = " ".join(task.split()).strip(" ,.-"), text.strip()
    return None if _about_something_else(task, text, bare=bare) else TextTask(task, text)


def _about_something_else(task: str, text: str, *, bare: bool) -> bool:
    short = len(text) <= _A_LINE
    words = re.findall(r"[^\W_]+", _A_LINK.sub("", text[:_A_LINE]))
    return bool(
        not words or _CODE.search(task) or _LOOKS_LIKE_CODE.search(text)
        or _INTO_A_FILE.search(task)
        or (short and _A_LINK.search(text) and len(words) <= 5)
        or (short and _ELSEWHERE.match(text))
        or (short and len(words) <= 8 and _A_FILE.search(text))
        or (bare and re.match(r"(?:this|that|it|these|the|my|your|from|into)\b", text, re.I))
    )  # fmt: skip
