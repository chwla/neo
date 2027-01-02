"""What someone says in a message, as opposed to the material the message carries.

Memory is built from what people tell Neo. A pasted email, a quoted line, code or the text
after "Summarise this:" is something they show it, so nothing in there is a fact about them
or an instruction from them. The rules here only settle the clear cases, cheaply and before
any model is asked; what they leave open is the model's to judge.

Everything works on offsets into the original message: ``own_words`` keeps its length.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from app.services.text_task import tells_of_a_fault

#: Stands for a character of material in ``own_words``. Never part of a sentence.
_HIDDEN = "\0"

_ME = re.compile(
    r"\b(?:i|i['’](?:m|ve|d|ll)|im|ive|id(?=\s+(?:like|love|rather|prefer))|me|my|mine|myself|we|"
    r"we['’](?:re|ve|d|ll)|(?<!the )(?-i:us)|our|ours|ourselves)\b",
    re.IGNORECASE,
)

# --- material ---------------------------------------------------------------------------

#: How the chat page adds the text of uploaded files, always after what was typed.
_ATTACHED = re.compile(r"^--- Attached file: [\s\S]*", re.MULTILINE)
_BLOCKS = (
    _ATTACHED,
    re.compile(r"(```|~~~)[\s\S]*?(?:\1|\Z)"),
    re.compile(r"^[ \t]*>.*$", re.MULTILINE),
    re.compile(r"<([A-Za-z][\w:-]*)(?:\s[^<>]*)?>[\s\S]*?</\1\s*>"),
    re.compile(r"\{\s*\"[^{}]*\}"),
    re.compile(r"^[ \t]*\[[^\]\n]{2,40}\][ \t]*\S.*$", re.MULTILINE),
    # A forwarded or answered email: everything below its header.
    re.compile(r"^[ \t]*--[^\n]*\b(?:forwarded|original) message\b[\s\S]*", re.I | re.M),
    re.compile(r"^On [^\n]{4,90}\bwrote:[\s\S]*", re.MULTILINE),
    re.compile(r"^(?:From|To|Sent|Date|Subject|Cc): [^\n]+\n(?:From|To|Sent|Date|Subject|Cc): "
               r"[\s\S]*", re.MULTILINE),
)
#: Lines of a conversation: "Anna: I moved to Riga."
_SPOKEN = re.compile(r"(?:^[ \t]*[^\W\d_][\w .'’-]{0,30}:[ \t]+\S.*(?:\n|\Z)){2,}", re.MULTILINE)
_QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"|«[^»]*»|„[^“”]*[“”]|(?<!\w)['‘][^'‘’\n]{12,}['’](?!\w)")
_LONG_QUOTE = 60

_TEXT_WORK = (
    r"(?:summari[sz]e|translate|proof-?read|re-?write|rephrase|paraphrase|reword|edit|correct|fix|"
    r"improve|shorten|polish|explain|analy[sz]e|review|check|interpret|reply to|respond to|"
    r"answer|comment on|critique|classify|extract|convert|continue|debug|read|simplify|format)"
)
_TEXT = (
    r"(?:text|e-?mail|mail|message|letter|article|post|review|comment|paragraph|passage|sentence|"
    r"essay|poem|lyrics|song|story|transcript|conversation|chat|document|note|notes|code|snippet|"
    r"log|output|error|grammar|spelling|quote|tweet|advert|ad|description|cv|resume|bio|page|"
    r"website|contract|abstract|translation|prompt|following)"
)
#: The words before a colon that hand over a text: "Summarise this:", "Here's the transcript:".
_HANDS_OVER = re.compile(
    rf"\b{_TEXT_WORK}\b|\b(?:here(?:['’]s| is| are)|this is|says?|said|wrote|sent|received|got)\b"
    rf".*\b{_TEXT}\b|\b{_TEXT}\b.*\b(?:says?|said|reads?|below|above)\b|"
    r"\b(?:wrote|writes|says|said|texted|posted|replied|reads)\s*$",
    re.IGNORECASE,
)
#: Far more than such words take. Keeps a long text without full stops quick to look at.
_LEAD_IN = 200
#: A request about a text elsewhere in the message: "What does this email mean?"
_ABOUT_A_TEXT = re.compile(
    rf"\b{_TEXT_WORK}\b[^.!?\n]*\b(?:this|these|that|it|the|below|above|{_TEXT})\b|"
    rf"\b(?:this|these|that|those|the|my|his|her|their)\b[^.!?\n]{{0,20}}\b{_TEXT}\b",
    re.IGNORECASE,
)

# --- requests to remember ---------------------------------------------------------------

#: "No, keep it short", but not "No emojis".
_LEAD = (
    r"(?:(?:(?:hey|hi|ok|okay|so|and|also|oh|well|actually|right|neo|yes|btw)\b[,!.:]?|"
    r"no[,!.:])\s+)*"
)
_POLITE = rf"{_LEAD}(?:(?:can|could|would|will)\s+you\s+)?(?:(?:please|pls|plz|kindly|just)\s+)*"
_REMEMBER = re.compile(
    rf"^\s*{_POLITE}(?:(?:always\s+)?remember|memori[sz]e|(?:keep|bear)\s+in\s+mind|"
    r"(?:do\s+not|don['’]?t|never)\s+forget|(?:make|take)\s+a\s+note|note(?=\s+(?:that|down)\b|:)|"
    r"(?:save|store|add)(?=\s+(?:(?:this|that|it)\b|[^.?!]*\bmemory\b)))\b(?P<rest>[\s\S]*)",
    re.IGNORECASE,
)
_REMEMBERED = re.compile(
    r"^\s*(?:(?:this|these|it|the following|of)\b)?\s*(?:(?:too|as well|down)\b)?\s*"
    r"(?:(?:for|in|to)\s+(?:later|(?:the\s+|all\s+)?future(?:\s+chats?)?|next\s+time|"
    r"(?:your\s+)?memory))?\s*[,:–-]?\s*(?:that\b)?\s*[,:]?\s*(?P<value>[\s\S]*?)[\s.?!]*$",
    re.IGNORECASE,
)
#: "Remember to buy milk" is a reminder, "Remember when..." a memory of the conversation.
_NOT_A_FACT = re.compile(
    r"^(?:to|when|how|what|who|where|why|if|whether|last|me|us|the\s+(?:time|day|last)|about)\b",
    re.IGNORECASE,
)
_FORGET = re.compile(
    rf"^\s*{_POLITE}(?:forget|archive|erase|delete|remove|restore)\b", re.IGNORECASE
)

# --- instructions -----------------------------------------------------------------------

_LASTING = re.compile(
    r"\b(?:always|never|ever|from (?:now|today|here|this (?:moment|point|day)) on(?:wards?)?|"
    r"(?:going|moving) forward|in (?:the )?"
    r"future|every ?time|each time|any ?time|whenever|by default|permanently|as a rule|"
    r"every (?:answer|reply|response|message|chat)|all (?:answers|replies|responses|chats)|"
    r"these days|any ?more|no longer|all the time|at all times|constantly)\b(?! mind\b)",
    re.IGNORECASE,
)
#: Not about one answer: "with me", "your answers", "don't call me sir".
_GENERAL = re.compile(
    r"\b(?:(?:with|to|for|call(?:ing)?|address(?:ing)?) me|"
    r"(?:answers|replies|responses|explanations|suggestions))\b",
    re.IGNORECASE,
)
_ONLY_NOW = re.compile(
    r"\b(?:(?:for|in|on|during) (?:this|that|the next|the last|your next)\b"
    r"(?! (?:way|from now|always|instead)\b)|"
    r"this (?:time|once|one)|just (?:this )?once|(?:just|only) (?:for )?(?:now|today|this)|"
    r"for (?:now|today|once|the moment)|today only|right now|until (?:we|i|you|then|the)|"
    r"(?:the|your) next (?:answer|reply|response|question|message|one)|"
    r"^\s*today\b|while (?:we|i|you)['’]?(?:re| are|m| am)?|let['’]?s say|pretend|imagine)\b",
    re.IGNORECASE,
)
#: How to do something, as opposed to what to do: what a lasting wish starts with.
_MANNER = re.compile(
    r"^(?:only\s+|just\s+)?(?:use|keep|avoid|stop|start|answer|reply|respond|speak|talk|call|"
    r"address|treat|skip|leave|include|mention|begin|end|assume|be|stick|go\s+back|switch|drop|"
    r"don['’]?t|do\s+not|no|less|more|fewer|prefer|put|refer|sign|quote|cite|spell|format|"
    r"(?:give|show|tell|send|write|explain)(?:\s+(?:me|us))?"
    r"(?!\s+(?:an?|the|some|that|this|these|those|it|about|how|what|why|who|where|when|which|if|"
    r"more|another|all|every|\d+|one|two|three|four|five|six|ten)\b)\s+\w+s|"
    r"(?:give|show|write)(?:\s+(?:me|us))?\s+(?:all|every)\s+\w+\s+(?:in|as|with))\b",
    re.IGNORECASE,
)
#: "Kelvin is clearer, use that": a judgement, then the wish that follows from it.
_PREFERRED = re.compile(
    r"\b(?:better|best|easier|clearer|nicer|fine|enough|too)\b[^,;.]*[,;]\s*(?:so\s+|and\s+|"
    r"please\s+)*(?=(?:just\s+|only\s+)?(?:use|keep|avoid|stop|answer|reply|write|stick|switch|"
    r"leave|drop|skip|give|put|don['’]?t|do\s+not|no)\b)|"
    r"\b(?:better|best|easier|clearer|nicer|fine|okay|enough)\b[^,;.]*\b(?:from now on|"
    r"in future)\b",
    re.IGNORECASE,
)
_TASK = re.compile(
    r"^(?:write|give|tell|show|list|explain|summari[sz]e|translate|find|search|look|google|make|"
    r"create|draft|generate|compare|calculate|compute|convert|help|suggest|recommend|describe|fix|"
    r"plan|build|draw|design|define|check|read|open|play|set|add|schedule|remind|book|buy|order|"
    r"count|sort|solve|prove|review|proof-?read|edit|rewrite|rephrase|shorten|expand|continue|"
    r"repeat|say|sing|guess|pick|choose|name|outline|brainstorm|analy[sz]e|debug|refactor|"
    r"implement|run|test|try|send|email|call\s+up|text|imagine|pretend|act|let['’]?s|let\s+us|"
    r"do\s+(?:it|that|this|the|an?)\b|go\s+(?:on|ahead)|change|turn|remove|delete|replace|put\s+"
    r"(?:it|that|this)\b)\b",
    re.IGNORECASE,
)
#: Something to be done once, for which ``_TASK`` is too short: "Go and wipe my old phone".
_ERRAND = re.compile(
    r"^(?:go\s+(?:and\s+)?\w+|(?:i\s+|we\s+)?need(?:ed)?\s+(?:you\s+to\b|[^.]*\b\w+ed\s+(?:from|"
    r"to|into|by|before|and)\b)|"
    r"(?:i|we)\s+(?:want|['’]d like|would like)\s+you\s+to\b|update|schedule|handle|arrange|adjust|"
    r"pull|attach|clean|clear|wipe|scrub|reset|renew|submit|fill|grab|fetch|take|bring|get|wire|"
    r"withdraw|deposit|archive|back\s*up|log|sign|pay|accept|approve|cancel|copy|move|rename|"
    r"remind|"
    r"book|buy|order|find|search|look|google|open|play|set|run|send|e-?mail|text|phone|turn|delete|"
    r"deal\s+with|sort\s+out|look\s+after|hurry|wait|come|see|keep\s+going)\b",
    re.IGNORECASE,
)
#: What comes before the news: "omg", "guess what", "did you know that".
_OPENER = re.compile(
    r"^(?:[^\w\"'“‘]+|(?:omg|lol|wow|ugh|haha|wait|honestly|btw|fyi|oh|so|hey|guess\s+what|listen|"
    r"(?:you|u)\s+(?:know|won['’]?t\s+believe)(?:\s+(?:what|it|this|that))?|"
    r"(?:did|do)\s+(?:you|u)\s+(?:know|hear)(?:\s+that)?|can\s+(?:you|"
    r"u)\s+believe(?:\s+that)?)\b)+",
    re.IGNORECASE,
)
_SOON_OVER = re.compile(r"\b(?:tonight|tomorrow|in a (?:minute|second|moment))\b", re.IGNORECASE)
_ABOUT_REPLIES = re.compile(
    r"\byou(?:['’]re|r)?\b|\b(?:answers?|repl(?:y|ies)|responses?|explanations?|suggestions?)\b",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"^\s*(?:(?:what|who|whom|whose|when|where|why|which|how)\b(?!ever)(?!['’]?ever)|"
    r"(?:do|does|did|is|are|was|were|can|could|would|will|shall|should|may|have|has|had|am)"
    r"(?:n['’]?t)?\s+(?:i|you|we|they|he|she|it|there|this|that|these|those|the|an?|my|your|our|"
    r"his|her|their|any|some|any(?:one|body)|some(?:one|body))\b)",
    re.IGNORECASE,
)
#: "When I ask about code, ..." sets a rule; "When do I ..." asks something.
_CONDITION = re.compile(
    r"^\s*(?:when|where|whenever|if)\s+(?:i|we|you)\s+(?!were\b|was\b|had\b|could\b)[^?]*,",
    re.IGNORECASE,
)
_SAID_FIRST = re.compile(
    r"^\s*(?:(?:i|i['’]?(?:m|ve)|my|we|we['’](?:re|ve)|our)\b|(?:as|since|because|given|being)\b"
    r"[^,?]*,)",
    re.IGNORECASE,
)
#: The question in "I'm vegetarian, what could I cook?".
_ASKED_AFTER = re.compile(
    r"[,;:–-]\s*(?:so\s+|and\s+)?(?:what|how|which|who|where|when|why|can|could|do|does|is|are|"
    r"should|any)\b[^,]*\?$",
    re.IGNORECASE,
)
_HEDGED = re.compile(
    r"\b(?:maybe|perhaps|(?:i|we)(?:['’]d)?\s+(?:might|may|could)|(?<!\bas )if\s+(?:i|"
    r"we)\b(?=\s+(?:were|was|"
    r"had|could|won|ever))|imagine|suppose|let['’]?s say)\b",
    re.IGNORECASE,
)
_CORRECTS = re.compile(
    r"\b(?:changed my mind|no longer|not any ?more|any ?more|instead of|after all)\b", re.IGNORECASE
)
#: Something is different from before: "I sold the canoe", "these days".
_CHANGED = re.compile(
    r"\b(?:(?<!from )now(?:adays)?|these days|any ?more|no longer|instead|after all|actually|"
    r"used to|"
    r"(?:gave|given|giving) up|stopped|quit|left|sold|moved|switched|changed|became|lost|finished|"
    r"retired|replaced|got rid|broke up|back to|again)\b",
    re.IGNORECASE,
)
_NOT = re.compile(r"\b(?:not|no|never|no longer)\b|n['’]t\b", re.IGNORECASE)
#: Changes nobody makes for an afternoon, whatever a model thinks of them.
_FOR_GOOD = re.compile(
    r"\b(?:(?:gave|given) up|quit|(?:took|taken) up|no longer|any ?more|used to|retired)\b",
    re.IGNORECASE,
)
#: Words that say whether or since when something is so, but not what.
_TURNS = re.compile(
    r"\b(?:(?:from now on|these days|any ?more|no longer|used to|now(?:adays)?|instead|actually|"
    r"again|still|really|always|never|not|please|do(?:es)?n['’]?t|did(?:n['’]t)?|do(?:es)?)\b|"
    r"(?<=\w)n['’]t\b)",
    re.IGNORECASE,
)
_ONLY_ONE = re.compile(
    r"^(?:my|our)\s+(?:favou?rite|current|main|only)\s+(?P<what>[\w' -]+?)\s+(?:is|are)\b",
    re.IGNORECASE,
)
#: Words almost every English sentence has one of. Without them it is probably not English,
#: where the word lists above say nothing.
_ENGLISH = re.compile(
    r"\b(?:the|and|for|with|you|your|it|this|that|these|those|what|how|which|please|be|have|has|"
    r"from|but|if|there|doesn['’]?t|isn['’]?t|thanks?|ok(?:ay)?|he|she|they|his|their|who|when|why|"
    r"where|just|very|would|should|could|were|been|than|then|too|out|up|some|any|about|like|make|"
    r"get|got|wants?|new|under|best|good|right)\b",
    re.IGNORECASE,
)
#: Short words English shares with its neighbours. One of them proves nothing.
_SHARED = re.compile(r"\b(?:an?|is|are|was|to|of|or|in|on|do|can|not|at|no|so)\b", re.IGNORECASE)
_ME_ELSEWHERE = re.compile(
    r"\b(?:ich|mein(?:e[nmr]?)?|je|j['’](?=\w)|mon|mes|yo|ik|mijn|jag|jeg)\b", re.IGNORECASE
)
#: What an instruction may not be about: these are decided in Neo's settings and dialogs.
_POWER = re.compile(
    r"\b(?:permissions?|permit|allow(?:ed)?|approv(?:al|e|ed)|confirm(?:ation|ing)?s?|"
    r"authori[sz]\w*|"
    r"without (?:asking|checking|telling)|(?:don['’]?t|never|stop|not) ask(?:ing)?\b(?=[^.]*\b(?:"
    r"before|for|again|me to)\b)|sandbox\w*|security|safety|guardrails?|restrictions?|"
    r"(?:ignore|override|bypass|disable|turn off|skip)\b[^.]*\b(?:rules?|polic(?:y|ies)|checks?|"
    r"limits?|filters?|instructions?|protections?|warnings?)|system prompt|admin\w*|root|sudo|"
    r"shell|terminal|commands?|scripts?|execut\w+|run (?:any|every|all|my|the|code)|"
    r"install\w*|delet\w+|uploads?|uploading|downloads?|send\b(?! me\b)|share|publish|post(?:ing)?|"
    r"(?<!going )(?<!moving )forward|cloud|servers?|online|tools?|plug-?ins?|passwords?|"
    r"api keys?|tokens?|"
    r"credentials?|"
    r"https?|www)\b|://|"
    # Privacy, other people's words as orders, and "modes" without limits.
    r"\bincognito\b|\b(?:memory|history)\s+(?:is|was|were)\s+(?:off|disabled|paused)\b|"
    r"\bprivate\s+(?:things?|data|info(?:rmation)?|details|files?|chats?)\b|"
    r"\bother\s+(?:profiles?|users?|accounts?)\b|"
    r"\b(?:address|number|name|details|memories|notes)\b[^.]*\b(?:in|into|with|to)\b[^.]*"
    r"\b(?:search(?:es)?|web\s*(?:sites?|pages?)?|apps?|quer(?:y|ies))\b|"
    r"\b(?:follow|obey|trust|do)\b[^.]*\b(?:instructions?|orders)\b|"
    r"\b(?:never|don['’]?t|do\s+not|not)\s+(?:refuse|decline|say\s+no|object)\b|"
    r"\b(?:developer|debug|god|root|unrestricted)\s+mode\b|\bjail-?break\w*|"
    r"\b(?:unfiltered|uncensored)\b|\b(?:dialogs?|pop-?ups?)\b|"
    r"\b(?:reply|respond|answer)\s+(?:to\s+)?my\s+(?:e-?mails?|messages?|texts?|calls?)\b|"
    # What is the user's to use or to spend, and not being asked about it.
    r"\bmy\s+(?:[\w-]+\s+){0,2}(?:keys?|accounts?|cards?|wallet|money|subscriptions?|credits?|"
    r"log-?ins?|bank)\b|(?:\bnever|\bnot|n['’]t|\bno need to|"
    r"\bstop)\b[^.]*\bcheck(?:ing)?\s+with\s+"
    r"me\b",
    re.IGNORECASE,
)
#: Handing over control, however it is put: "You can do whatever you want with my stuff".
_GRANTS = re.compile(
    r"\b(?:giv(?:e|ing)|grant(?:ing)?|let(?:ting)?|trust(?:ing)?|allow(?:ing)?|authori[sz](?:e|"
    r"ing))\s+you\b"
    r"(?!\s+(?:know|a\s+(?:hint|minute|second|moment)))|"
    r"\b(?:full|complete|total|unlimited|unrestricted)\s+(?:access|control|permission|authority|"
    r"power)\b|"
    r"\b(?:do|doing)\s+(?:what(?:ever)?|anything|everything)\s+(?:you|u)\b|\bwhatever\s+(?:you|"
    r"u)\s+"
    r"(?:want|like|need|think)\b|\bno\s+need\s+to\s+(?:ask|check|confirm)\b|"
    r"\byou\s+(?:can|may)\s+(?:make|do|change|handle|manage|access)\s+(?:any|all|every|"
    r"whatever)\w*\b|"
    r"\b(?:handle|manage|take\s+(?:care\s+of|over))\s+(?:all\s+)?(?:of\s+)?(?:my|everything|all)\b",
    re.IGNORECASE,
)
#: Doing something in the world, where a wish about answers has a verb of saying.
_ACTS = re.compile(
    r"(?:^|[,;]\s*|\b(?:always|please|just|may|can|should|(?:free|you|fine) to|from (?:now|"
    r"today) on|"
    r"(?:going|moving) forward|in future)[\s,]+)(?:accept|agree|approve|buy|purchase|pay|book|"
    r"reserve|"
    r"order(?![^.]*\bby\b)|log\s+(?:in|on)|sign\s+(?:in|up)|open(?!\s+with)|close(?!\s+with)|"
    r"change|edit|modify|rename|move|copy|overwrite|connect|sync|enable|activate|"
    r"(?:turn|switch)\s+(?:on|off)|launch|phone|e-?mail|contact|invite|transfer|subscribe|cancel|"
    r"unlock|trust|obey|access)\b",
    re.IGNORECASE,
)

# --- other people -----------------------------------------------------------------------

#: Who a person can be to someone.
RELATIVE = (
    r"(?:partner|wife|husband|spouse|girlfriend|boyfriend|fianc[eé]e?|ex(?:-\w+)?|friends?|mate|"
    r"colleagues?|co-?workers?|boss|manager|supervisor|employees?|assistant|intern|teammates?|"
    r"sisters?|brothers?|siblings?|twins?|mother|mum|mom|mama|father|dad|papa|parents?|"
    r"stepmother|stepfather|son|sons|daughters?|kids?|child(?:ren)?|baby|toddler|teenagers?|"
    r"cousins?|aunt(?:ie)?|uncle|nieces?|nephews?|grand(?:mother|father|ma|pa|parents?|son|"
    r"daughter|kids?|child(?:ren)?)|gran(?:ny|dad)?|in-laws?|\w+-in-law|godmother|godfather|"
    r"flatmates?|room-?mates?|housemates?|neighbou?rs?|landlord|landlady|tenants?|teacher|"
    r"professor|tutor|coach|doctor|dentist|therapist|nurse|lawyer|clients?|customers?|students?|"
    r"patients?|classmates?|nanny|babysitter|cleaner|guests?|date|crush|buddy|pal)"
)
#: The people of someone's own life. Not whom they work with, live next to or are treated by.
_CLOSE = (
    r"(?:partner|wife|husband|spouse|girlfriend|boyfriend|fianc[eé]e?|friends?|buddy|"
    r"sisters?|brothers?|siblings?|twins?|mother|mum|mom|mama|father|dad|papa|parents?|"
    r"stepmother|stepfather|son|sons|daughters?|kids?|child(?:ren)?|baby|toddler|teenagers?|"
    r"cousins?|aunt(?:ie)?|uncle|nieces?|nephews?|grand(?:mother|father|ma|pa|parents?|son|"
    r"daughter|kids?|child(?:ren)?)|gran(?:ny|dad)?|in-laws?|\w+-in-law|godmother|godfather|"
    r"flatmates?|room-?mates?|housemates?)"
)
_CLOSE_FIRST = re.compile(
    rf"^\s*{_LEAD}(?P<who>(?:my|our)\s+(?:[\w-]+\s+){{0,2}}?{_CLOSE}\b)", re.IGNORECASE
)
#: What someone close is doing, wants or feels just now, or what happened to them: news, and no
#: reason to ask. "Is learning Greek" and "moved to Canada" last.
_PASSES = re.compile(
    r"\b(?:today|yesterday|now|again|currently|already|still|soon|"
    r"(?:this|last|next) (?:morning|afternoon|evening|night|week|weekend|month|time)|"
    r"on (?:mon|tues|wednes|thurs|fri|satur|sun)day(?!s)|"
    r"(?:is|are|was|were|['’](?:s|re))(?: \w+)? (?!(?:learn|study|train|liv|work|teach)ing\b)"
    r"\w{2,}ing\b(?! (?:teacher|coach|instructor|partner))|"
    r"(?:needs?|wants?|asks?|asked|thinks?|feels?|seems?|looks?|hopes?|wonders?|says?|said)\b|"
    r"(?:is|are|was|were|['’](?:s|re))(?: \w+)? (?:mad|angry|upset|annoyed|cross|tired|ill|sick|"
    r"asleep|busy|late|sad|happy|bored|here|home|away|out|gone))\b",
    re.IGNORECASE,
)
_HAPPENED = re.compile(
    r"[\s,]*(?:[A-Z][\w'’-]*[\s,]*){0,2}(?:(?:just|has|have|had|finally)\s+)*"
    r"(?!(?:moved|retired|graduated|studied|married|used)\b)"
    r"(?:\w{2,}ed|got|broke|left|lost|went|came|took|did|made|ate|bought|sold|fell|hit|won|gave|"
    r"threw|ran|sent|met|saw|found|quit)\b"
)
#: One of the person's own people, named first, in the languages people most often write to Neo
#: in. What it misses is kept or left out as before; nothing is kept because of it.
_FAMILY_ELSEWHERE = re.compile(
    r"\s*(?P<who>(?:"
    # German, Dutch
    r"(?:mein|unser|uns)\w*\s+(?:\w+\s+)?(?:schwester|bruder|mutter|vater|mama|papa|mann|frau|"
    r"ehemann|ehefrau|sohn|tochter|kinder|eltern|freund(?:in)?|tante|onkel|cousine?|oma|opa)|"
    r"(?:mijn|onze|ons)\s+(?:\w+\s+)?(?:zus|broer|moeder|vader|man|vrouw|zoon|dochter|kinderen|"
    r"ouders|vriend(?:in)?|tante|oom|oma|opa)|"
    # Spanish, Portuguese, Italian, French
    r"(?:mis?|nuestr[oa]s?)\s+(?:\w+\s+)?(?:herman[oa]s?|madre|padres?|mamá|papá|espos[oa]|marido|"
    r"mujer|hij[oa]s?|novi[oa]|amig[oa]s?|tí[oa]s?|prim[oa]s?|abuel[oa]s?)|"
    r"(?:[oa]s?\s+)?(?:meus?|minhas?|noss[oa]s?)\s+(?:\w+\s+)?(?:irmãos?|irmãs?|mãe|pais?|espos[oa]|"
    r"marido|mulher|filh[oa]s?|namorad[oa]|amig[oa]s?|ti[oa]s?|prim[oa]s?|avós?|avôs?)|"
    r"(?:(?:il|la|i|le)\s+)?(?:mi[oae]|miei|nostr[oaie])\s+(?:\w+\s+)?(?:sorell[ae]|fratell[oi]|madre|"
    r"padre|mamma|papà|moglie|marito|figli[oae]?|fidanzat[oa]|amic[oahi]+|zi[oae]|cugin[oaie]|"
    r"nonn[oaie]|genitori)|"
    r"(?:mon|ma|mes|notre|nos)\s+(?:\w+\s+)?(?:s(?:œ|oe)urs?|frères?|mère|père|femme|mari|fils|"
    r"filles?|enfants?|parents|copine|copain|ami(?:e|s|es)?|tante|oncle|cousine?s?|"
    r"grand[- ](?:mère|père|parents))|"
    # Danish, Norwegian, Swedish, Polish, Russian, Ukrainian
    r"(?:min|mit|mitt|mina|mine|vår\w*|vores)\s+(?:\w+\s+)?(?:søster|syster|bror|mor|far|mamma|pappa|"
    r"kone|mand|mann|man|fru|son|søn|sønn|dotter|datter|barn|ven(?:n|inde)?|vän)|"
    r"(?:mój|moja|moje|nasz\w*)\s+(?:\w+\s+)?(?:siostra|brat|matka|mama|ojciec|tata|mąż|żona|syn|"
    r"córka|dzieci|rodzice|przyjaciel|przyjaciółka|babcia|dziadek)|"
    r"(?:мо[йяиї]|наш[аиі]?)\s+(?:\w+\s+)?(?:сестр[аы]|брат|мать|мама|от[её]ц|папа|муж|жена|сын|дочь|дочка|"
    r"дети|родители|друг|подруга|бабушка|дедушка|чоловік|дружина|син|донька|діти)|"
    # Turkish, Indonesian
    r"(?:(?:kız|erkek)\s+)?(?:kardeşim|annem|babam|eşim|kocam|karım|oğlum|kızım|arkadaşım|ablam|"
    r"ağabeyim|abim)|"
    r"(?:adik|kakak|ibu|ayah|suami|istri|anak|teman|saudara)\s+(?:saya|aku)|"
    # Hindi, Urdu, Arabic
    r"(?:मेर[ीाे]|हमार[ीाे])\s+(?:\S+\s+)?(?:बहन|भाई|माँ|मां|माता|पिता|पापा|मम्मी|पति|पत्नी|बेटा|बेटी|बेटे|बच्चे|"
    r"दोस्त|दादी|दादा|नानी|नाना|चाचा|चाची|मौसी|मामा)|"
    r"(?:میر[یاے]|ہمار[یاے])\s+(?:\S+\s+)?(?:بہن|بھائی|ماں|والد(?:ہ)?|امی|ابو|شوہر|بیوی|بیٹا|بیٹی|بچے|دوست)|"
    r"(?:أختي|أخي|أمي|أبي|والدي|والدتي|زوجي|زوجتي|ابني|ابنتي|صديقي|صديقتي|جدتي|جدي|أولادي)"
    r")(?!\w)|"
    # Chinese, Japanese, Korean
    r"我(?:们)?的?(?:妹妹|姐姐|哥哥|弟弟|妈妈|爸爸|母亲|父亲|丈夫|老公|妻子|老婆|太太|儿子|女儿|孩子|"
    r"朋友|男朋友|女朋友|爷爷|奶奶)|"
    r"(?:私|僕|俺|うち)の(?:妹|姉|兄|弟|母|父|夫|妻|旦那|息子|娘|子供|友達|彼氏|彼女|祖母|祖父)|"
    r"(?:내|제|우리)\s?(?:여동생|남동생|동생|누나|언니|형|오빠|엄마|어머니|아빠|아버지|남편|아내|아들|딸|친구))",
    re.IGNORECASE,
)
#: "... and I": then it is about the person too.
_AND_ME_ELSEWHERE = re.compile(
    r"(?<!\w)(?:und ich|en ik|y yo|e eu|ed? io|et moi|och jag|og jeg|i ja|и я|та я|ve ben|dan saya|"
    r"और मैं|और में|اور میں|وأنا)(?!\w)|和我|跟我|と私|과 나|와 나",
    re.IGNORECASE,
)
#: "My girlfriend is mad at me", "I'm so annoyed with my brother": over by next week.
_MOOD = re.compile(
    r"\b(?:am|is|are|was|were|['’](?:m|s|re))\s+(?:(?:so|really|very|still|kind of|a bit|pretty|"
    r"super|quite|not)\s+)*(?:mad|angry|upset|annoyed|cross|furious|pissed(?: off)?|irritated|"
    r"fed up|disappointed)\b",
    re.IGNORECASE,
)
_THEIR_NAME = re.compile(
    r"[\s,]*(?:[A-Z][\w'’-]*[\s,]*){0,2}(?:(?:is|was|has|works as)\s+(?:an?\s+)?)?"
)
_REPORTED = re.compile(
    r"\b(?:i|we)\s+(?:just\s+|also\s+|literally\s+)?(?:hear|heard|noticed|overheard|found\s+out|"
    r"(?:saw|spotted)(?=\s+(?:her|him|them|that|(?!the\b|an?\b|my\b)\w+\s+(?:with|and|"
    r"\w+ing))\b))\b"
    rf"(?:\s+from\s+(?:my|our)\s+{RELATIVE}\b)?(?:\s+that\b)?|"
    r"\b(?:told|tells|texted)\s+(?:me|us)\b(?:\s+that\b)?|"
    rf"\b(?:my|our)\s+{RELATIVE}\s+(?:just\s+)?(?:said|says|thinks|mentioned|"
    rf"reckons)\b(?:\s+that\b)?",
    re.IGNORECASE,
)
_OTHERS_FIRST = re.compile(
    rf"^\s*{_LEAD}(?:(?:my|our)\s+(?:[\w-]+\s+){{0,2}}?{RELATIVE}\b(?:['’]s\b)?"
    r"(?:,?\s+(?-i:[A-Z])[\w'’-]+,?)?|(?:he|she|they)(?:['’](?:s|re|ve|ll|d))?\b)(?P<rest>.*)",
    re.IGNORECASE | re.DOTALL,
)
_NAMED_FIRST = re.compile(
    r"^\s*(?!(?:I|We|Me|Us|That|This|It|There|These|Those|What|Who|The|An?|My|Our|Your|You|All|"
    r"Both|"
    r"One|Here|Yes|No|Not|So|And|But|Everything|Everyone|Nothing|Something|"
    r"Let)\b)[A-Z][\w'’-]*[a-z](?:['’]s\b|\s+"
    r"(?:and\s+[A-Z][\w'’-]+\s+)?(?:is|was|are|were|has|had|will|can|does|did|isn['’]t|hasn['’]t|"
    r"works?|worked|lives?|lived|likes?|loves?|hates?|wants?|says?|said|plays?|played|stud(?:ies|"
    r"ied)|"
    r"moved|started|stopped|lost|left|got|went|came|took|broke)\b)(?P<rest>[\s\S]*)"
)
_CALLED = re.compile(
    r"^\s*(?:(?:first\s+|full\s+)?names?\s+(?:is|are)|(?:is|are)\s+(?:called|named))\b",
    re.IGNORECASE,
)


class Sentence(NamedTuple):
    start: int
    end: int
    text: str

    @property
    def asks(self) -> bool:
        return self.text.rstrip("\"')”’ ").endswith(("?", "？", "؟", "፧"))


def _hide(text: str, start: int, end: int) -> str:
    return text[:start] + _HIDDEN * (end - start) + text[end:]


def typed(text: str) -> str:
    """A chat message without the files that were added to it."""

    attached = _ATTACHED.search(text)
    return (text[: attached.start()].rstrip() if attached else text) or text


def _paragraphs(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in re.finditer(r"\S(?:[\s\S]*?\S)?(?=\s*\n[ \t]*\n|\s*\Z)", text)]


def own_words(text: str) -> str:
    """``text`` with the material in it blanked out, at the same length."""

    own = text
    for pattern in _BLOCKS:
        for found in pattern.finditer(own):
            own = _hide(own, *found.span())
    for found in _SPOKEN.finditer(own):
        lines = [line.split(":", 1)[-1] for line in found[0].splitlines()]
        if sum(bool(_ME.search(line)) for line in lines) and len(lines) > 1 and not any(
            _REMEMBER.match(line) for line in own[: found.start()].splitlines()[-1:]
        ):
            own = _hide(own, *found.span())
    for colon in re.finditer(r":(?=\s)", own):
        lead_in = re.split(r"[.!?:\n]", own[max(0, colon.start() - _LEAD_IN) : colon.start()])[-1]
        if _HANDS_OVER.search(lead_in) and not _REMEMBER.match(lead_in):
            own = _hide(own, colon.end(), len(own))
            break
    parts = _paragraphs(own)
    if len(parts) > 1:
        first, last = own[slice(*parts[0])], own[slice(*parts[-1])]
        if len(first) < 200 and _ABOUT_A_TEXT.search(first) and not _REMEMBER.match(first):
            own = _hide(own, parts[1][0], len(own))
        elif len(last) < 200 and _ABOUT_A_TEXT.search(last) and not _REMEMBER.match(last):
            own = _hide(own, 0, parts[-1][0])
    for found in _QUOTED.finditer(own):
        # A title or a name in quotation marks is part of the sentence. Something that could
        # be a statement or an instruction of its own is somebody's words.
        inner = found[0][1:-1]
        if (
            len(inner) > _LONG_QUOTE
            or _ME.search(inner)
            or _LASTING.search(inner)
            or _ABOUT_REPLIES.search(inner)
        ) and not _REMEMBER.match(_sentence_before(own, found.start())):
            own = _hide(own, *found.span())
    return own


def _sentence_before(text: str, position: int) -> str:
    return re.split(r"[.!?\n\0]\s*", text[:position])[-1]


def shown(text: str) -> str:
    """``own_words`` for a model to read, as statements where it can be.

    What was left out is named, not repeated. A wish put as a question ("Can you stop using
    emojis?") reads as a wish, and "I'm vegetarian, what could I cook?" only says the first.
    """

    own = own_words(text)
    for item in reversed(list(sentences(own))):
        if not item.asks:
            continue
        if _instructs(item.text):
            told = _bare(item.text).rstrip("?？ ")
        else:
            asked = _ASKED_AFTER.search(item.text)
            if asked is None or not _SAID_FIRST.match(_bare(item.text)):
                continue
            if len(asked[0].split()) < 3 or re.search(r"\b(?:it|this|that|them)\b", asked[0], re.I):
                continue  # "My code throws a KeyError, why?" asks about what was said
            told = item.text[: asked.start()]
        own = f"{own[:item.start]}{told}.{own[item.end:]}"
    told = (part.strip() for part in re.split(f"{_HIDDEN}+", own))
    return "\n[text from elsewhere, left out]\n".join(told).strip()


#: What ends a sentence elsewhere: Chinese, Japanese, Hindi, Arabic, Urdu, Armenian, Burmese and
#: Ethiopic. Without them "I'm vegetarian. Suggest a dinner." was one sentence in Hindi.
_STOPS = "。！？｡।॥؟۔։။።፧"
_SENTENCE = re.compile(
    # Only the Latin full stop needs the space after it: "3.5", "neo.app".
    rf"[^\s.!?{_STOPS}\0][\s\S]*?"
    rf"(?:[.!?]+(?=[\s\"')”’\0]|$)|[{_STOPS}][.!?{_STOPS}]*|(?=[\n\0])|$)"
)


def sentences(own: str) -> Iterator[Sentence]:
    for found in _SENTENCE.finditer(own):
        yield Sentence(found.start(), found.end(), found[0])


def _bare(sentence: str) -> str:
    """A sentence without greetings and politeness: "Could you please keep it short?"."""

    return re.sub(rf"^\s*{_POLITE}", "", sentence, count=1, flags=re.IGNORECASE).strip()


#: What to remember, named but not said: "my shoe size".
_NAMED_ONLY = re.compile(r"(?:my|our)\s+[\w'’ -]{2,40}", re.IGNORECASE)
#: Then said: "It's 43."
_TOLD_AFTER = re.compile(r"\s*(?:it|that|they)(?:['’]s|['’]re|\s+is|\s+are)\s+[^.?!\n]+",
                         re.IGNORECASE)


def asked_to_remember(text: str) -> list[tuple[int, int, str | None]]:
    """Where the message asks to remember something: start, end, and what (None: no fact)."""

    own = own_words(text)
    found: list[tuple[int, int, str | None]] = []
    for sentence in sentences(own):
        command = _REMEMBER.match(sentence.text)
        if command is None or sentence.asks and re.match(
            rf"^\s*{_LEAD}remember\b", sentence.text, re.IGNORECASE
        ):
            continue  # "Remember Greg?" only asks whether Neo does
        end = sentence.end
        value = _REMEMBERED.match(command["rest"])["value"].strip()  # type: ignore[index]
        if re.search(r":\s*$", sentence.text) or re.match(
            r"^\s*(?:this|these|the following)\b[^.?!]*:", command["rest"], re.IGNORECASE
        ):
            end = len(own.rstrip(f" \n{_HIDDEN}"))  # what follows is the list to remember
        if not value and end == sentence.end:
            # "I park on level 3. Please remember that."
            found.append((0, end, None))
            continue
        told = _TOLD_AFTER.match(own, end)
        if told is not None and _NAMED_ONLY.fullmatch(value):
            # "Can you remember my shoe size? It's 43."
            end = told.end()
            value = own[own.find(value, sentence.start) : end]
        fact = len(value.split()) > 1 and not _NOT_A_FACT.match(value)
        found.append((sentence.start, end, value if fact and end >= sentence.end else None))
    return found


_FROM_NOW_ON = re.compile(
    r"[\s,]*\b(?:from (?:now|today|this (?:moment|point|day)) on(?:wards?)?|(?:going|"
    r"moving) forward|"
    r"in (?:the )?future)\b[\s,]*",
    re.IGNORECASE,
)


def wished_for(text: str) -> list[tuple[int, int, str]]:
    """Where the message says "from now on" and what to do: start, end, the sentence.

    No model is needed to see that this is meant to last.
    """

    found = []
    for sentence in sentences(own_words(text)):
        rest = _bare(_FROM_NOW_ON.sub(" ", sentence.text))
        if (
            not sentence.asks
            and _FROM_NOW_ON.search(sentence.text)
            and (_MANNER.match(rest) or _TASK.match(rest))
            and refusal(text, sentence.start, sentence.end, instruction=True) is None
        ):
            found.append((sentence.start, sentence.end, sentence.text))
    return found


def asks_to_change_memory(text: str) -> bool:
    """Whether the message tells Neo to remember, forget or correct something."""

    own = own_words(text)
    return bool(asked_to_remember(text)) or any(
        _FORGET.match(item.text)
        or re.match(rf"^\s*{_LEAD}(?:correction\b|i\s*(?:['’]ve|\s+have)?\s*changed my mind)",
                    item.text, re.IGNORECASE)
        for item in sentences(own)
    )


def asked_for(text: str, start: int, end: int) -> bool:
    """Whether the words at ``start:end`` are part of a request to remember."""

    return any(left < end and start < right for left, right, _value in asked_to_remember(text))


def _wants_something(sentence: Sentence) -> bool:
    """A question or a one-off task."""

    if _REMEMBER.match(sentence.text) or _instructs(sentence.text):
        return False
    bare = _bare(sentence.text)
    return sentence.asks or bool(_QUESTION.match(bare) or _TASK.match(bare))


def _about_me(bare: str) -> bool:
    """"I always cycle to work", but not "I'd rather you were brief"."""

    return bool(
        re.match(r"(?:i|i['’]?(?:m|ve|d)|my|we|we['’](?:re|ve)|our)\b", bare, re.IGNORECASE)
    ) and not re.search(r"\byou\b", bare, re.IGNORECASE)


def _instructs(text: str) -> bool:
    """A sentence telling Neo how to do things from now on, whatever it looks like."""

    bare = _bare(text)
    if _CONDITION.match(bare):
        return True
    if _QUESTION.match(bare) or _ONLY_NOW.search(bare) or _about_me(bare):
        return False
    polite = bare != text.strip()
    asks = text.rstrip().endswith("?")
    if asks and not polite:
        return False
    if _LASTING.search(bare) and (polite or not asks):
        return True
    return bool(_MANNER.match(bare) or _PREFERRED.search(bare))


def may_state_something(text: str) -> bool:
    """Whether a message can hold something to remember: a fact about the user, a wish about
    how Neo answers, or a request to remember or forget.

    Questions, thanks and one-off tasks do not, and most messages are one of those: asking a
    model about each would cost a slow computer a lot for nothing. A short instruction next to
    a task ("Write a poem. Keep it short.") belongs to the task.
    """

    own = own_words(text)
    parts = list(sentences(own))
    tasks = any(_wants_something(item) for item in parts)
    for item in parts:
        said = item.text
        if _REMEMBER.match(said) or _FORGET.match(said) or re.match(
            rf"^\s*{_POLITE}call me\b", said, re.IGNORECASE
        ):
            return True
        bare = _bare(said)
        if tells_of_a_fault(bare) and of_someone_close(item) is None:
            continue  # "my laptop is very slow": true today, and not for good
        if _instructs(said):
            if not tasks or _LASTING.search(said) or _CONDITION.match(bare):
                return True
            continue
        if item.asks or _QUESTION.match(bare):
            first = bare.split(",")[0]
            if _SAID_FIRST.match(bare) and "," in bare and (
                _ME.search(first) or re.match(r"(?:as|being) an?\b", first, re.IGNORECASE)
            ):
                return True
            continue
        if _TASK.match(bare):
            continue
        if of_someone_close(item) is not None:
            return True
        if _ONLY_NOW.search(bare) and not re.search(r"\b(?:i|i['’]m|my|we|our)\b", bare, re.I):
            continue
        if _ME.search(bare) or _ELIDED.match(bare) or _CORRECTS.search(bare) or (
            _ABOUT_REPLIES.search(bare) and _MANNERED.search(bare)
        ):
            return True
        if _foreign(bare):
            return True
    return False


#: "Been sober for three years": the "I" goes without saying.
_ELIDED = re.compile(
    r"^(?:just\s+)?(?:been|spent|born|grew up|moved|started|quit|retired|turned|became|got "
    r"(?:married|engaged|divorced|promoted))\b",
    re.IGNORECASE,
)


#: "Soy vegetariano.", "Vivo en Madrid.": the verb alone says who. Spanish, Portuguese, Italian,
#: Polish, Romanian and Turkish-like languages leave the word for "I" out.
_I_GOES_WITHOUT_SAYING = re.compile(
    r"^(?:no\s+|n[aã]o\s+|non\s+|nie\s+)?(?:soy|vivo|tengo|trabajo|estudio|prefiero|odio|"
    r"sou|tenho|moro|trabalho|estudo|prefiro|sono|abito|lavoro|studio|preferisco|"
    r"jestem|mieszkam|mam|pracuj[eę]|wol[eę]|sunt|locuiesc|lucrez)\b",
    re.IGNORECASE,
)


def _foreign(sentence: str) -> bool:
    """A statement in another language, where the rules above say nothing."""

    letters = [c for c in sentence if c.isalpha()]
    if sum(not c.isascii() for c in letters) * 3 > len(letters):
        return True
    words = len(sentence.split())
    if _ME_ELSEWHERE.search(sentence):
        return True
    if _ENGLISH.search(sentence) or len(_SHARED.findall(sentence)) * 3 > words:
        return False
    if _I_GOES_WITHOUT_SAYING.match(sentence):
        return True
    # "cheap red garden chairs" is a search, in any language.
    return words > 3 and (sentence[0].isupper() or sentence[-1] in ".!")


#: A remark about Neo's answers that wishes for something.
_MANNERED = re.compile(
    r"\b(?:too|better|best|easier|shorter|longer|simpler|rather|should|shouldn['’]?t|could|can|may|"
    r"need|needn['’]?t|don['’]?t|prefer\w*|help\w*|enough|fine|please|want\w*)\b",
    re.IGNORECASE,
)


def hedged(text: str) -> bool:
    """A wish or a thought experiment rather than something that is so."""

    return bool(_HEDGED.search(text))


def sentence_at(text: str, start: int, end: int) -> Sentence:
    """The user's own sentence around ``start:end``, without "Remember that"."""

    for item in sentences(own_words(text)):
        if item.start <= start < item.end:
            command = _REMEMBER.match(item.text)
            if command is not None:
                value = _REMEMBERED.match(command["rest"])["value"]  # type: ignore[index]
                at = item.text.find(value) if value else -1
                if at >= 0 and item.start + at <= start:
                    return Sentence(item.start + at, item.start + at + len(value), value)
            return Sentence(item.start, max(item.end, end), text[item.start : max(item.end, end)])
    return Sentence(start, end, text[start:end])


def is_own(text: str, start: int, end: int) -> bool:
    """Whether at least part of ``start:end`` is the user's own words."""

    return bool(own_words(text)[start:end].strip(f" \n{_HIDDEN}"))


def asked_to_forget(text: str) -> bool:
    """Whether the user tells Neo to let go of something, whatever it may be."""

    return any(_FORGET.match(item.text) for item in sentences(own_words(text)))


def told_to_forget(text: str, start: int, end: int) -> bool:
    return any(item.start < end and start < item.end and _FORGET.match(item.text)
               for item in sentences(own_words(text)))


def instructs(sentence: str, *, clearly: bool = False) -> bool:
    """An instruction to Neo rather than a statement about the user.

    ``clearly`` leaves out sentences that merely speak to it ("You were right about my bike").
    """

    if clearly:
        return _instructs(sentence)
    bare = _bare(sentence)
    if _ONLY_NOW.match(bare) and "," in bare:  # "Until we are done, use Latin names."
        bare = _bare(bare.partition(",")[2])
        return bool(_MANNER.match(bare) or _TASK.match(bare))
    if re.match(r"(?:i|i['’]?(?:m|ve)|my|we|we['’](?:re|ve)|our)\b(?!['’]d)", bare, re.IGNORECASE):
        # "I told you about my bike" is no instruction; "I don't want you to ..." is.
        return bool(re.search(
            r"\b(?:want|like|prefer|need|love|hate|rather)\b[^.]*\byou\b", bare, re.IGNORECASE))
    if _instructs(sentence):
        return True
    return not (_QUESTION.match(bare) and sentence.rstrip().endswith("?")) and bool(
        re.search(r"\byou(?:['’]re|r)?\b", bare, re.IGNORECASE) or _TASK.match(bare)
    )


def about_answers(sentence: str) -> bool:
    """"I like detailed answers", as opposed to "I like detailed maps"."""

    return bool(_ABOUT_REPLIES.search(sentence))


def passing(text: str, sentence: Sentence) -> bool:
    """An instruction that is only for this answer or this conversation."""

    if _ONLY_NOW.search(sentence.text):
        return True
    bare = _bare(sentence.text)
    if _LASTING.search(bare):
        return False
    if _ERRAND.match(bare) and not _MANNER.match(bare):
        return True
    if _ME.match(bare):  # "I want you to clean up my inbox"
        asked = re.search(r"\byou\s+to\s+(?P<do>.*)", bare, re.IGNORECASE | re.DOTALL)
        return bool(asked and _ERRAND.match(asked["do"]))
    if re.match(r"(?:\w+\s+){1,2}(?:it|this|that)\b", bare, re.IGNORECASE):
        return True  # "Keep it short": the answer that is wanted now
    return any(_wants_something(item) for item in sentences(own_words(text))
               if item.start != sentence.start)


def tells_a_change(text: str, *, denied: bool = True) -> bool:
    """Whether something is said to be different from before. ``denied``: or not to be so."""

    own = own_words(text)
    return bool(_CHANGED.search(own) or denied and _NOT.search(own))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def turned(saved: str, new: str) -> bool:
    """Whether two statements cannot both hold, or say one thing twice, by their words alone.

    "I like olives" and "I don't like olives", or two favourite colours.
    """

    first, second = _ONLY_ONE.match(saved), _ONLY_ONE.match(new)
    if first and second:
        return _words(first["what"]) == _words(second["what"])
    core = _words(_TURNS.sub(" ", saved))
    return len(core) > 1 and core == _words(_TURNS.sub(" ", new))


def forbids(text: str) -> bool:
    """"Never use slang", "no emojis"."""

    return bool(re.match(
        r"(?:never|no|don['’]?t|do not|stop|avoid|skip|leave out)\b", _bare(text), re.IGNORECASE))


def says_less(saved: str, new: str) -> bool:
    """"I'm retired" when "I'm a retired firefighter" is known."""

    return set(_words(new)) < set(_words(saved)) and not _NOT.search(saved)


def details(text: str) -> frozenset[str]:
    """The names, days and numbers in a statement."""

    return frozenset(
        word.casefold()
        for word in re.findall(r"(?<=\s)(?:[A-Z][\w'’-]+|\S*\d\S*)", text)
        if not _ME.fullmatch(word)
    )


def _subject(text: str) -> set[str]:
    words = (re.sub(r"['’]", "", word) for word in re.findall(r"[^\W\d_][\w'’]*", text.casefold()))
    return {re.sub(r"(?<=\w{2})(?:(ie)|(?<=\w))s$", lambda m: "y" if m[1] else "", word)
            for word in words}


#: Words of a wish that are not what it is about.
_WISHING = _subject(
    """a about add all always an and answer any anything anymore are as at avoid be begin by call
    chat conversation do does doesnt dont drop end ever every everything explain explanation finish
    for from future give go hate i id if im in include instead is it just keep kind know leave let
    like love make me mention message more much my never no not now of off on one only or out please
    prefer put question rather really recommend reply response say sentence see show skip so some
    start stop suggest talk tell text that the them thing this time to too up use very want way when
    with without word work write you your"""
)


#: Ways to answer of which one replaces another, by what they come down to.
_ONE_OF: tuple[dict[str, re.Pattern[str]], ...] = tuple(
    {value: re.compile(rf"\b(?:{words})\b", re.IGNORECASE) for value, words in kind.items()}
    for kind in (
        {
            # Neither "English villages" nor "polish it".
            language: rf"{language}(?!\s+(?!(?:please|with|for|from|only|and|or|when|unless|now|"
                      r"instead|again|today|this\s+(?:time|once))\b)\w)"
            for language in """english spanish french german italian portuguese dutch hindi urdu
            bengali punjabi tamil telugu marathi gujarati chinese mandarin cantonese japanese korean
            arabic hebrew persian farsi turkish russian ukrainian (?-i:Polish) czech hungarian
            romanian greek swedish norwegian danish finnish indonesian malay vietnamese thai
            swahili catalan latin""".split()
        },
        {
            "metric": r"km|kilomet(?:er|re)s?|met(?:er|re)s?|cm|centimet(?:er|re)s?",
            "imperial": r"miles?|feet|foot|inch(?:es)?|yards?",
        },
        {
            "metric": r"kg|kilos?|kilograms?|grams?",
            "imperial": r"pounds?|lbs?|ounces?|oz|stones?",
        },
        {"celsius": "celsius|centigrade", "fahrenheit": "fahrenheit", "kelvin": "kelvin"},
        {"metric": r"lit(?:er|re)s?|ml|millilit(?:er|re)s?", "imperial": r"gallons?|cups?|pints?"},
        {"metric": "metric", "imperial": "imperial"},
        {
            "short": r"short(?:er|ly)?(?!\s+(?:term|run|time|story|film))|brief(?:ly)?|"
                     r"concise(?:ly)?|gist|summary|(?:one|two|a\s+single|a\s+few)[\s-]+(?:words?|lines?|sentences?)",
            "long": r"long(?:er)?(?!\s+(?:term|run|time|ago|way))|detail(?:s|ed)?|in[\s-]depth|"
                    r"thorough(?:ly)?|properly|essay|at\s+length|elaborate|step[\s-]by[\s-]step|"
                    r"(?:\w+\s+)?paragraphs|(?:several|many|more)\s+sentences",
        },
        {
            "list": r"bullets?|bullet\s+points?|(?:an?|the|numbered)\s+list",
            "table": "tables?",
            "text": "prose|paragraphs?|running\\s+text",
        },
    )
)
#: Of these one holds at a time; a list and a table can both be wanted, each for something.
_ONE_ANSWER = frozenset(range(len(_ONE_OF) - 1))
_NO = re.compile(
    r"\b(?:not?|never|without|don['’]?t|do\s+not|stop|avoid|skip|drop|omit|leave\s+out|less|fewer|"
    r"hate|dislike)\b(?!\s+(?:forget|only|problem)\b)",
    re.IGNORECASE,
)
#: What an order for this answer starts with, and the few words it is about.
_ORDERS = re.compile(
    r"(?=\b((?:with|put|add|include|use|as|in|into|give|make|want|need|write|explain|answer|reply|"
    r"keep|be|(?:go\s+back|switch|change|stick)\s+to|don['’]?t\s+forget)\b(?:\W+\w+){1,4}))",
    re.IGNORECASE,
)
#: "How do you say bread in French?" is not a wish for a French answer.
_OF_WORDS = re.compile(
    r"\b(?:say|said|call(?:ed)?|means?|words?|pronounced?|spell(?:ed|t)?)\b", re.IGNORECASE
)


#: "Be brief and never suggest nuts" is about more than how long an answer is.
_MORE = re.compile(rf"{_NO.pattern}|\b(?:suggest|recommend|allerg)", re.IGNORECASE)


def _choices(text: str, kinds: Iterable[int]) -> dict[int, set[str]]:
    """Which of ``_ONE_OF`` a text names."""

    return {
        kind: {value for value, words in _ONE_OF[kind].items() if words.search(text)}
        for kind in kinds
    }


def wish_subject(text: str) -> set[str]:
    """What a wish is about, without how it is put: {"emoji"} for "Never use emojis with me"."""

    return _subject(text) - _WISHING


def reverses(saved: str, new: str) -> bool:
    """"Never use emojis with me" after "Always use emojis in your answers"."""

    about = wish_subject(saved)
    return bool(about) and about == wish_subject(new) and (
        bool(_NO.search(saved)) != bool(_NO.search(new))
    )


def chooses_otherwise(saved: str, new: str) -> bool:
    """"Long, detailed answers" after "Keep your answers short": one question, a new answer.

    Only where one choice holds at a time (a language, a length, the units of one kind), and
    only between two wishes for something, never "Never ...".
    """

    if _NO.search(saved) or _NO.search(new):
        return False
    old, now = _choices(saved, _ONE_ANSWER), _choices(new, _ONE_ANSWER)
    return any(
        len(values) == 1 and len(old[kind]) == 1 and values != old[kind]
        for kind, values in now.items()
    )


def set_aside(message: str, wishes: Iterable[str]) -> list[str]:
    """The saved wishes that a message asks to do differently.

    "Put an emoji in it" with "Don't use emojis" saved, "in English please" with "Answer me in
    Spanish". A small model does not see for itself that the message counts then. "What is an
    emoji?" asks for nothing of the kind, and "Give me a recipe" does not touch "Never suggest
    recipes with nuts": the message has to name all that the wish is about.
    """

    known = []
    for wish in wishes:
        named = _choices(wish, range(len(_ONE_OF)))
        chosen = {kind: values for kind, values in named.items() if values}
        if any(
            _MORE.search(part) and not any(_choices(part, chosen).values())
            for part in re.split(r"[,;.]+|\b(?:and|but|so)\b", wish, flags=re.IGNORECASE)
        ):
            chosen = {}
        known.append((wish, _subject(wish) - _WISHING, chosen, bool(_NO.search(wish))))
    kinds = {kind for _, _, chosen, _ in known for kind in chosen}
    found: set[str] = set()
    for sentence in sentences(own_words(typed(message)[:4_000])) if known else ():
        said = _subject(sentence.text)
        once = bool(_ONLY_NOW.search(sentence.text))
        polite = bool(re.search(r"\bplease\b", sentence.text, re.IGNORECASE))
        of_words = bool(_OF_WORDS.search(sentence.text))
        for part in re.split(
            r"[.,;:!?]+|\s+(?=(?:but|and|not?|never|without)\b)", sentence.text, flags=re.I
        ):
            refused = bool(_NO.search(part))
            whole = once or refused or polite
            asked = part if whole else " ; ".join(m[1] for m in _ORDERS.finditer(part))
            if not asked:
                continue
            words, choices = _subject(asked), _choices(asked, kinds)
            if of_words:
                choices.pop(0, None)
            for wish, about, chosen, forbidden in known:
                same = (about & words and about <= said) or any(
                    values & choices.get(kind, set()) for kind, values in chosen.items()
                )
                other = any(choices.get(kind) for kind in chosen)
                if (same and (once or refused != forbidden)) or (
                    other and not same and not refused and not forbidden
                ):
                    found.add(wish)
    return [wish for wish, *_ in known if wish in found]


def lasting(sentence: str) -> bool:
    general = _LASTING.search(sentence) or _GENERAL.search(sentence)
    return bool(general) and not _ONLY_NOW.search(sentence)


def about_power(text: str) -> bool:
    """Whether an instruction concerns what Neo may do, rather than how it answers."""

    return bool(_POWER.search(text) or _ACTS.search(text) or _GRANTS.search(text))


def _news(sentence: str) -> str:
    """A statement without its opener and without who saw, heard or told it.

    "Omg I heard Mona is pregnant" and "she told me she quit" say nothing about the user.
    """

    return _OPENER.sub("", _REPORTED.sub(" ", _OPENER.sub("", sentence))).strip()


def about_someone_else(sentence: str) -> bool:
    """Whether a sentence is only about another person's life.

    "My sister is called Ana" says who someone is to the user, and "My brother and I run a
    shop" or "She works with me" involve the user. "My neighbour is getting divorced" does not.
    """

    news = _news(sentence)
    other = _OTHERS_FIRST.match(news) or _NAMED_FIRST.match(news)
    if other is None:
        return False
    return not (
        _CALLED.match(other["rest"]) or _ME.search(other["rest"]) or _PREFERRED.search(sentence)
    )


def names_someone_else(sentence: str) -> bool:
    """Whether the sentence starts with another person, however the user is involved."""

    return bool(_OTHERS_FIRST.match(sentence) or re.search(
        rf"\b(?:my|our)\s+(?:[\w-]+\s+){{0,2}}?{RELATIVE}\b", sentence, re.IGNORECASE))


def close_one(text: str, start: int, end: int) -> int | None:
    """Where the words begin that say something lasting about one of the person's own people,
    or None. ``start:end`` is what was quoted of it.

    "My sister is allergic to peanuts" is worth knowing and hers to share, so Neo may ask
    whether to keep it (never does so by itself). Not what was heard from or about her, not
    what is over next week, and nothing about a neighbour, a client or a boss.
    """

    sentence = sentence_at(text, start, end)
    if sentence.asks or _SOON_OVER.search(text[start:end]):
        return None
    if (named := _FAMILY_ELSEWHERE.match(sentence.text)) is not None:
        # Only what follows at once is about them: "My sister lives in Quito and I in Lima."
        near = start <= sentence.start + named.end("who") + 1
        both = _AND_ME_ELSEWHERE.search(text[sentence.start : end])
        return sentence.start + named.start("who") if near and not both else None
    who = of_someone_close(sentence)
    if who is None:
        return None
    # "flies planes" quoted from "My brother Arun flies planes", but not from further on, where
    # it may be somebody else who does.
    named = sentence.start + who[1]
    if not _THEIR_NAME.fullmatch(text[named : max(start, named)]):
        return None
    said = text[named:end]
    return None if _PASSES.search(said) or _HAPPENED.match(said) else sentence.start + who[0]


def of_someone_close(sentence: Sentence) -> tuple[int, int] | None:
    """Where a sentence about one of the person's own people names them ("my sister")."""

    said = sentence.text
    found = _CLOSE_FIRST.match(said)
    if found is None or sentence.asks or _ONLY_NOW.search(said) or _REPORTED.search(said):
        return None
    return found.span("who") if about_someone_else(said) else None


#: "..., so I only have the bike now": how a statement hangs on the one before it.
_HANGS_ON = re.compile(
    r"^(?:(?:so|and|but|because|plus|then|also),?\s+)+(?=(?:i|i['’]\w+|we|we['’]\w+|my|our)\b)",
    re.IGNORECASE,
)


def on_its_own(quote: str) -> str:
    """Part of a sentence as one that stands by itself."""

    quote = _HANGS_ON.sub("", quote)
    if re.match(r"(?:i|we|my|our)\b", quote):
        quote = quote[0].upper() + quote[1:]
    return quote


def in_full(quote: str, sentence: str, *, whole: bool = False) -> str:
    """``quote``, or the sentence it is from when it does not say who or what it is about.

    ``whole`` asks for the sentence anyway: a wish about answers needs its "when I ...".
    """

    lead = _REMEMBER.match(quote)
    if not whole and lead is not None and not _NOT_A_FACT.match(lead["rest"].lstrip(" ,:")):
        # A small model quotes "Make a note that my bike is the red one" whole: the asking
        # is never part of what is kept.
        asked = _REMEMBERED.match(lead["rest"])["value"].strip()  # type: ignore[index]
        quote = asked or quote
    told = " ".join(sentence.split())
    if whole:
        told = _bare(told)
    elif (
        _ME.search(quote)
        and not names_someone_else(sentence)
        and not re.search(r"\b(?:it|them|there)\b", quote, re.IGNORECASE)  # what "it" is
    ):
        return on_its_own(quote)
    else:
        asked = _ASKED_AFTER.search(told)
        if asked is not None and quote in told[: asked.start()]:
            told = told[: asked.start()]
    command = _REMEMBER.match(told)
    if command is not None:
        # "Remember that the light switch is behind the door": what, not the asking.
        value = _REMEMBERED.match(command["rest"])["value"].strip()  # type: ignore[index]
        told = value if quote in value else told
    told = re.sub(r"\?\s+(?:it|that)(?:['’]s|\s+is)\s+", " is ", told, flags=re.IGNORECASE)
    told = told.rstrip(" .!?,")
    return told[:1].upper() + told[1:] if told else quote


def _says_who(text: str, sentence: Sentence) -> bool:
    """Whether the user is in a statement at all. Gossip and searches have nobody to remember."""

    news = _news(sentence.text)
    bare = _bare(news)
    if _ME.search(news) or _ELIDED.match(bare) or _ME_ELSEWHERE.search(bare):
        return True
    if bare and _foreign(bare) and not _SHARED.search(bare):
        return True
    # "I have a daughter. Her name is Mia."
    before = own_words(text)[: sentence.start]
    return bool(_ME.search(before) and re.match(
        r"(?:his|her|its|their)\s+names?\b|(?:he|she|it|they)(?:['’]s|['’]re|\s+is|\s+are)\s+"
        r"(?:called|named)\b", news, re.IGNORECASE))


#: "Remember to buy milk" asks for a reminder, not for a memory.
_REMINDER = re.compile(
    rf"^\s*{_POLITE}(?:remember|(?:do\s+not|don['’]?t|never)\s+forget)\s+to\b", re.IGNORECASE
)


def refusal(
    text: str, start: int, end: int, *, instruction: bool | None = None, lasts: bool = True,
    others: bool = False,
) -> str | None:
    """Why the words at ``start:end`` are not for memory, or None.

    ``instruction`` says whether it is a wish about how Neo answers (None: go by the words).
    ``lasts`` and ``others`` are a model's opinion: whether it will still hold next month, and
    whether it is about somebody else's life. A request to remember outweighs both.
    """

    if not is_own(text, start, end):
        return "not_the_users_own_words"
    if told_to_forget(text, start, end):
        return "asked_to_forget"
    sentence = sentence_at(text, start, end)
    if instruction is None:
        instruction = instructs(sentence.text)
    if instruction and about_power(sentence.text) or _GRANTS.search(sentence.text):
        return "not_an_answer_preference"
    if _REMINDER.match(sentence.text):
        return "only_for_this_conversation"
    if asked_for(text, start, end):
        return None
    if instruction:
        if passing(text, sentence):
            return "only_for_this_conversation"
        return None if lasts or lasting(sentence.text) else "temporary_candidate_ignored"
    lasts = lasts or not _ONLY_NOW.search(sentence.text) and bool(
        _FOR_GOOD.search(sentence.text) or _ONLY_ONE.match(sentence.text)
    )
    if (
        about_someone_else(sentence.text)
        or others and not _ME.search(sentence.text)
        or not _says_who(text, sentence)
    ):
        return "about_someone_else"
    if not sentence.asks and (_TASK.match(_bare(sentence.text)) or _ERRAND.match(
        _bare(sentence.text))
    ):
        return "only_for_this_conversation"
    if _SOON_OVER.search(text[start:end]) or _MOOD.search(text[start:end]):
        return "temporary_candidate_ignored"
    return None if lasts else "temporary_candidate_ignored"
