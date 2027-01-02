"""What Neo is and where its switches are, for a question about Neo itself.

A model knows nothing of the app it answers in, so it makes up buttons and menus, and a small
one does so even when it is told the facts. Such a question is answered here, without a model.
Names in double quotes are on the screen word for word; a test holds them to it.
"""

from __future__ import annotations

import re
from typing import NamedTuple

#: A question about Neo is short. A long message is about something else.
_MOST_CHARS = 200
_MOST_FACTS = 3

_LEAD = (
    r"(?:(?:hi|hey|hello|ok|okay|so|and|but|please|neo|thanks|wait|btw|also)\b[\s,.!]*)*"
    r"(?:(?:(?:can|could|would) you (?:please )?)?(?:tell|show|explain)(?: to)? me\s+|"
    r"i (?:want|need|would like|am trying) to (?:know )?|i'(?:d like|m trying) to (?:know )?|"
    r"is there (?:a|any) way to\s+|"
    r"i (?:don't|do not|can't|cannot) (?:know|find|see)(?: out)? (?:how to\s+)?)?"
)
_HOW = (
    r"(?:(?:how|where) (?:do|can|could|would|should) (?:i|we)\s+|how to\s+|"
    r"(?:can|could) i\s+|is it possible to\s+)?"
)
#: Neo by a name that means nothing else. "This" alone may be the photo that was attached.
_NEO = r"(?:you|neo|yourself|(?:this|the) (?:app|program|assistant|ai))"
_IN = rf" (?:here|(?:in|on|with|to|from|for|inside|using|of) {_NEO})"
_MY_WORDS = (
    r"(?:my|our|these|this|the)? ?(?:data|chats?|messages?|conversations?|information|history|"
    r"secrets?|files|notes)|what i (?:write|say|type|tell you)|everything|anything|it all"
)


class Fact(NamedTuple):
    asked: tuple[str, ...]
    says: str


#: What is asked (the whole message but for the words around it), and what is so.
FACTS: dict[str, Fact] = {
    "overview": Fact(
        (
            rf"what (?:can|could|do) {_NEO} do(?: for me)?",
            rf"what (?:can|could) {_NEO} help (?:me )?with",
            r"what(?:'s| is| are) (?:you|neo|(?:this|the) app)(?: (?:for|good at|capable"
            r" of))?",
            r"who (?:are|is) (?:you|neo)",
            rf"how (?:does|do) {_NEO} work",
            r"what (?:are|is) your (?:features|abilities|purpose|capabilities|name)",
            r"(?:introduce|describe) yourself",
            rf"how (?:do i|to) (?:get started with|start with|use) {_NEO}",
        ),
        "I'm Neo, an assistant that runs on your own computer. In a chat I answer questions, "
        "look things up on the web with sources, open links you paste, and read documents, "
        "photos and tables you attach with +. In the side menu are \"Memory\", \"Research\" "
        "for reports with sources, \"Notes\", \"Calendar\", \"Workflows\" that run on a "
        "schedule, \"Gallery\" and \"Local Models\". Press \"Task\" under the message box to "
        "let me work on files and code in a folder you choose.",
    ),
    "maker": Fact(
        (
            rf"who (?:made|created|built|developed|owns|designed|trained) {_NEO}",
            r"are you (?:really )?(?:chat ?gpt|gpt|claude|gemini|siri|alexa|openai|copilot|"
            r"a bot|a robot|a human|human|real|an ai)(?: or .{1,30})?",
            rf"is {_NEO} open.?source",
        ),
        "I'm Neo, an app with public source code: https://github.com/chwla/neo. I'm not "
        "ChatGPT, Claude or Gemini. I'm the app around an AI model, and the model that "
        "answers is the one named at the bottom right of the message box.",
    ),
    "privacy": Fact(
        (
            rf"(?:is|are) (?:{_MY_WORDS}|{_NEO}) (?:really |kept |completely )?(?:private|"
            rf"confidential|secure|encrypted|anonymous|safe (?:with|in|on) {_NEO})(?: here)?",
            rf"(?:do|does|can|will) {_NEO} (?:send|share|sell|upload|store|save|collect|keep|"
            rf"track|see|read|log) (?:any of |all )?(?:{_MY_WORDS})(?: .{{1,25}})?",
            rf"(?:do|does|can|will) {_NEO} (?:spy on|listen to|watch|track) me",
            r"(?:what happens to|what do you do with|where (?:is|are|do you (?:keep|store|"
            r"save))) my (?:data|chats?|messages|conversations?|notes)(?: (?:stored|saved|"
            r"kept))?",
            rf"who (?:can |else can )?(?:sees?|reads?) (?:{_MY_WORDS})",
        ),
        "Your chats, notes and memories are files on your computer. With a model on your "
        "computer, what you write stays there; only search words, opened links and questions "
        "about weather or exchange rates go out. With an online model or a coding app, your "
        "messages go to the company behind it. Settings, \"AI and privacy\" shows what can "
        "leave your computer.",
    ),
    "offline": Fact(
        (
            rf"(?:do|does|can|will) {_NEO} (?:work|run|function|be used) (?:offline|without"
            r" (?:an? |the )?(?:internet|wi-?fi|connection)|on a plane)(?: connection)?",
            rf"(?:do|does) {_NEO} need (?:the |an )?(?:internet|wi-?fi)(?: connection)?",
            r"are you offline",
        ),
        "Yes, with a model on your computer I work without internet. Web search, weather, "
        "exchange rates, online models and connected accounts need it.",
    ),
    "memory": Fact(
        (
            rf"{_HOW}(?:make|get|tell|teach|ask) {_NEO} (?:to )?(?:remember|forget)(?: (?:me|"
            r"things?|stuff|facts?|something|this|it))?",
            rf"(?:do|does|can|will) {_NEO} (?:remember|forget) (?:me|things|everything|our "
            r"(?:chats?|conversations?))",
            rf"{_HOW}(?:delete|change|see|edit|turn off|switch off|clear|find|open) your "
            r"(?:memory|memories)",
            rf"{_HOW}(?:delete|change|see|edit|turn off|switch off|clear|find) (?:my |the"
            rf" )?(?:memory|memories){_IN}",
        ),
        "Say \"Remember that\" and the fact, and I keep it for your other chats. \"Memory\" "
        "in the side menu shows everything I remember. You can change or delete it there, "
        "and choose whether I save by myself, ask first or save only when you tell me to.",
    ),
    "model": Fact(
        (
            rf"{_HOW}(?:change|switch|choose|use|get|add|install|download|pick|select|try|"
            r"run) (?:to )?(?:an?|another|the|your|my)? ?(?:better|different|other|bigger|"
            r"smarter|smaller|faster|new|own|local|online|cloud|free|ai)(?: ai| language)?"
            rf" (?:models?|ai|llm|brain)(?:{_IN})?",
            rf"{_HOW}(?:change|switch|choose|use|pick) (?:to )?(?:your|another) (?:ai )?model",
            rf"{_HOW}(?:change|switch|choose|use|add|install|download) (?:the |an?"
            rf" )?models?{_IN}",
            r"(?:what|which) (?:ai |language )?(?:model|ai|llm) (?:are you|do you use|do"
            rf" you run(?: on)?|is {_NEO}(?: using)?)",
            rf"{_HOW}(?:make|get) you (?:smarter|better)",
            rf"{_HOW}(?:use|connect|add|enter) (?:my |an |the )?(?:openai|anthropic|gemini|"
            rf"openrouter|groq|chatgpt|claude)?(?: ?api)? ?key{_IN}",
        ),
        "You choose the model at the bottom right of the message box. \"Local Models\" in "
        "the side menu shows which models fit your computer and downloads them. An online "
        "model with your own key is added under Settings, \"Advanced\", \"Models and "
        "providers\".",
    ),
    "speed": Fact(
        (
            rf"why (?:are|is) (?:{_NEO}|(?:your|the) (?:answers?|repl(?:y|ies))) (?:so |this"
            r" |that )?(?:slow|taking (?:so|this) long)",
            rf"why (?:do|does) {_NEO} take (?:so |this )?long(?: to answer)?",
            rf"{_HOW}(?:make|get) {_NEO} (?:run |go |answer |to be )?(?:faster|quicker)",
            rf"{_HOW}speed {_NEO} up",
        ),
        "How fast I answer depends on the model and your computer. A smaller model from "
        "\"Local Models\" in the side menu is faster, and so is \"Quick answer\" below the "
        "message box compared with \"Detailed answer\". The first answer after a pause takes "
        "longer, because the model is loaded first.",
    ),
    "voice": Fact(
        (
            rf"{_HOW}(?:talk|speak) (?:to|with) {_NEO} (?:with|using|by|in) (?:my |a )?"
            r"(?:voice|microphone|mic)",
            rf"how (?:do|can) i (?:talk|speak) to {_NEO}",
            rf"{_HOW}(?:talk|speak|dictate) (?:instead of typing|with my voice)(?:{_IN})?",
            rf"(?:do|does|can) {_NEO} (?:hear me|understand (?:my voice|speech)|listen)",
            rf"{_HOW}(?:use|turn on|enable|set up|install) (?:my |the )?(?:voice input|"
            rf"dictation|hands.?free|voice(?:{_IN})|microphone(?:{_IN}))",
            rf"(?:can|could|does|will) {_NEO} (?:talk|speak|read (?:.{{1,30}} )?(?:aloud|out"
            r" loud|to me))",
        ),
        "Yes. The microphone in the message box turns what you say into text, on your "
        "computer. It needs one download, with a button under Settings, \"Voice input\". "
        "While it listens, \"Hands-free\" keeps the talk going and reads my answers aloud. "
        "The loudspeaker under an answer reads that one aloud.",
    ),
    "look": Fact(
        (
            rf"{_HOW}(?:change|switch|set|turn|put) {_NEO} (?:on |in)?to (?:the )?(?:light|"
            r"dark|white|black) (?:mode|theme)",
            rf"{_HOW}(?:switch to|turn on|turn off|enable|use|get|go to) (?:the )?(?:light|"
            rf"dark) (?:mode|theme)(?:{_IN})?",
            rf"{_HOW}(?:change|switch|choose|set) (?:your|neo's|the app's) (?:theme|"
            r"colou?rs?|background|scene|look|appearance|wallpaper)",
            rf"{_HOW}(?:change|switch|choose|set) the (?:theme|colou?rs?|background|scene|"
            rf"look|appearance|wallpaper){_IN}",
            rf"(?:do|does) {_NEO} have (?:a )?(?:light|dark) (?:mode|theme)",
        ),
        "Open Settings, \"Appearance\". The themes and the scene behind the chat are there. "
        "\"Paper\" is the light theme, all others are dark.",
    ),
    "google": Fact(
        (
            rf"{_HOW}(?:connect|link|sync) (?:{_NEO} (?:to|with) )?(?:my )?(?:gmail|google|"
            r"google (?:account|calendar|drive|docs|mail)|e-?mails?|inbox)(?: account)?"
            rf"(?:{_IN})?",
            rf"{_HOW}(?:give you access to|add|use|set up) (?:my )?(?:gmail|google "
            rf"(?:account|calendar|drive|docs)|e-?mails?|inbox)(?: account)?{_IN}",
            rf"{_HOW}give you access to my (?:gmail|google (?:account|calendar|drive|docs)|"
            r"e-?mails?|inbox)",
            rf"(?:can|could|do|does) {_NEO} (?:read|see|check|access|open) my (?:gmail|"
            r"e-?mails?|inbox|google (?:calendar|drive|docs))",
        ),
        "Under Settings, \"Connected accounts\" you can connect Google mail, calendar and "
        "documents. It takes a key of your own from Google, which you make once; the four "
        "steps are explained there. Other mail services cannot be connected.",
    ),
    "delete": Fact(
        (
            rf"{_HOW}(?:delete|remove|clear|erase|wipe) (?:all |every )?(?:(?:of )?(?:my|the|"
            rf"these|old|this|our|a) )*(?:chats?|conversations?|chat history)(?:{_IN})?",
        ),
        "Press the three dots beside a chat in the side menu and choose \"Delete\". There is "
        "no button for all chats at once.",
    ),
    "import": Fact(
        (
            rf"{_HOW}(?:import|bring|move|transfer|copy|get) (?:in )?(?:all )?(?:(?:my|the|"
            r"old) )*(?:chats?|conversations?|history)(?: over| here| in)? from (?:chat"
            rf" ?gpt|claude)(?: to {_NEO})?",
            rf"{_HOW}(?:import|bring in) (?:my )?(?:chat ?gpt|claude) (?:chats?|history)"
            rf"(?:{_IN})?",
        ),
        "Open Settings, \"General\", \"Chats from elsewhere\" and choose the file ChatGPT or "
        "Claude sends you when you ask for your data.",
    ),
    "files": Fact(
        (
            rf"(?:can|could|do|does) {_NEO} (?:read|open|see|look at|analy[sz]e|understand|"
            r"view) (?:my |a |an )?(?:pdfs?|files?|documents?|photos?|pictures?|images?|"
            r"word files?|excel files?|spreadsheets?|screenshots?)",
            rf"{_HOW}(?:upload|attach) (?:a |an |my )?(?:pdfs?|files?|documents?|photos?|"
            rf"pictures?|images?|screenshots?)(?:{_IN})?",
            rf"{_HOW}(?:add|send|give|share|show) (?:{_NEO} )?(?:a |an |my )?(?:pdfs?|files?|"
            rf"documents?|photos?|pictures?|images?|screenshots?){_IN}",
            rf"{_HOW}(?:send|give|show) you (?:a |an |my )?(?:pdfs?|files?|documents?|"
            r"photos?|pictures?|images?|screenshots?)",
        ),
        "Yes. Attach documents, tables, scans and photos with + in the message box, or drop "
        "them into the chat. Their text is read on your computer. To describe what a photo "
        "shows, I need a model that can see pictures.",
    ),
    "keep": Fact(
        (
            rf"(?:can|could|do|does) {_NEO} (?:make|create|write|produce|save|export) (?:me )?"
            r"(?:a |an |my |your )?(?:pdfs?|word|excel|files?|documents?|spreadsheets?)"
            r"(?: files?| documents?)?",
            rf"{_HOW}(?:save|export|print|download|keep) (?:a|an|your|the|this|that|one) "
            r"(?:answers?|repl(?:y|ies)|response)(?: (?:as|to|in) (?:a |an )?(?:pdf|word|excel|"
            rf"files?|documents?)(?: files?| documents?)?)?(?:{_IN})?",
        ),
        "Yes. Ask for the text or the table, then press \u22ef under my answer: \"Print or save "
        "as PDF\", \"Save as Word\", or \"Save table for Excel\" when there is a table in it.",
    ),
    "remind": Fact(
        (
            rf"(?:can|could|do|does|will) {_NEO} (?:remind me|set (?:a |an )?(?:reminders?|"
            r"timers?|alarms?))(?: (?:of|about) (?:things|something))?",
            rf"{_HOW}(?:set|make|create|add) (?:a |an )?(?:reminders?|timers?|alarms?){_IN}",
            r"do you (?:have|do) (?:reminders?|timers?|alarms?)",
        ),
        "Yes. Write \"remind me to call Mum at 6pm\" or \"timer for 10 minutes\", look at what "
        "I made of it and accept it. Ask me which reminders you have to see them. I can only ring "
        "while Neo is open in your browser.",
    ),
    "desktop": Fact(
        (
            rf"(?:can|could|do|does|will) {_NEO} (?:control|use|operate|see) (?:my )?"
            r"(?:computer|apps?|screen|mac|pc|laptop|desktop)",
            rf"(?:can|could) {_NEO} open (?:my )?(?:apps|programs)(?: on my .{{1,12}})?",
            rf"{_HOW}(?:let|allow|make) {_NEO} (?:to )?(?:control|use|open) (?:my )?"
            r"(?:computer|apps?|screen|mac|pc|laptop|programs?)",
        ),
        "Yes, once you switch it on under Settings, \"Your computer\". I ask before the "
        "first step in each app, and every time before I send, delete, buy or install "
        "something.",
    ),
    "code": Fact(
        (
            rf"(?:can|could|do|does) {_NEO} (?:write|edit|change|fix|run|work on) (?:code|"
            r"files|my files|my project|programs|projects)",
            rf"{_HOW}(?:use|connect|add) (?:my )?(?:claude code|codex|antigravity)(?: "
            rf"(?:plan|subscription|account))?{_IN}",
            rf"{_HOW}(?:open|choose|add) (?:a |my )?folder{_IN}",
        ),
        "Yes. Press \"Task\" under the message box to let me work on files and code, and "
        "choose the folder under +. I ask before each change unless you set \"Permission\" "
        "otherwise. Your own Claude Code or Codex plan can do the work too, under Settings, "
        "\"Coding apps\".",
    ),
    "remove": Fact(
        (
            rf"{_HOW}(?:uninstall|get rid of|delete|remove) {_NEO}(?: (?:from|on) (?:my |"
            r"this )?(?:computer|mac|pc|laptop|windows))?",
        ),
        "Press \"Quit Neo\" under Settings, \"General\", then delete Neo's folder. Careful: "
        "your chats, notes and memories are in that folder and are deleted too. On a Mac it "
        "is ~/Library/Application Support/Neo, and the shortcut is Neo in ~/Applications. On "
        "Windows it is %LOCALAPPDATA%\\Neo. On Linux it is ~/.local/share/neo. This is for a "
        "Neo that came with the install command.",
    ),
    "update": Fact(
        (
            rf"{_HOW}(?:update|upgrade) {_NEO}(?: to .{{1,20}})?",
            r"(?:is there|are there|do you have) (?:a |an |any )?(?:new(?:er)? version|"
            rf"updates?)(?: of| for) {_NEO}",
            r"are you up.to.date",
            r"(?:what|which) version (?:are you|of neo .{1,20})",
        ),
        "Run the install command again: it updates me and keeps everything. With Settings, "
        "\"General\", \"Look for new versions\" I tell you when there is a new one.",
    ),
    "cost": Fact(
        (
            rf"(?:is|are) {_NEO} (?:really |completely )?free(?: to use)?",
            rf"(?:how much|what) (?:do|does) {_NEO} cost",
            rf"do i (?:have|need) to pay for {_NEO}",
        ),
        "I cost nothing, and neither does a model on your computer. Online models and coding "
        "apps cost what their makers charge.",
    ),
    "calls": Fact(
        (
            r"(?:can you )?(?:call|phone|ring|dial|facetime) (?:up )?(?:(?:my )?(?:mom|mum|mummy|"
            r"mama|mother|dad|papa|father|parents|wife|husband|partner|brother|sister|son|"
            r"daughter|friend|boss|doctor|dentist|grandma|grandpa)|\+?\d[\d\s-]{6,15}\d)"
            r"(?: for me)?",
            rf"(?:can|could|do|does) {_NEO} (?:make|do|place) (?:phone |video )?calls?(?: for me)?",
            rf"(?:can|could) {_NEO} (?:call|phone|ring) (?:people|somebody|someone|anyone)"
            r"(?: for me)?",
        ),
        "I cannot make phone calls. I can help with what to say, or remind you: write \"remind me "
        "to call Mum at 6pm\".",
    ),
    "phone": Fact(
        (
            rf"{_HOW}(?:use|get|install|open|have) {_NEO} on (?:my |an |a )?(?:phone|iphone|"
            r"android|ipad|tablet|mobile)(?: phone)?",
            r"(?:do you have|is there) (?:a|an) (?:phone |mobile |iphone |ios |android"
            r" )?app (?:of|for) (?:you|neo)",
            r"do you have (?:a|an) (?:phone|mobile|iphone|ios|android) app",
        ),
        "I run on computers with macOS, Windows or Linux. There is no app for phones.",
    ),
}

_PATTERNS = {
    name: re.compile(
        rf"^\W*{_LEAD}(?:{'|'.join(fact.asked)})(?: please| then| now| exactly)?[\s?!.]*$", re.I
    )
    for name, fact in FACTS.items()
}
#: "Who made you and are you ChatGPT?" is two questions.
_BETWEEN = re.compile(
    r"(?<=[?!.])\s+|,?\s+(?:and|or)\s+(?=(?:are|is|can|do|does|how|what|who|where|why)\b)", re.I
)


def asked(message: str) -> list[str]:
    """The names of the facts this message asks for, if all of it is about Neo."""

    text = " ".join(message.replace("\u2019", "'").split())
    if not 0 < len(text) <= _MOST_CHARS:
        return []
    found: list[str] = []
    for part in [text] if _named(text) else _BETWEEN.split(text):
        names = _named(part)
        if not names and not _HELLO.match(part):
            return []
        found += names
    return list(dict.fromkeys(found))[:_MOST_FACTS]


_HELLO = re.compile(r"^(?:hi|hey|hello|ok|okay|thanks|thank you|good \w+)\b[\w\s,!.]{0,20}$", re.I)


def _named(text: str) -> list[str]:
    return [name for name, pattern in _PATTERNS.items() if pattern.match(text)]


def answer(message: str) -> str | None:
    """What is so, or ``None`` for a message that is not about Neo."""

    names = asked(message)
    return re.sub(r'"([^"]+)"', r"**\1**", "\n\n".join(FACTS[name].says for name in names)) or None
