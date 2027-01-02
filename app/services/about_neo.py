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
            rf"what (?:all )?(?:can|could|do|does) {_NEO} (?:all )?do(?: for me)?",
            rf"what (?:are|is) {_NEO} able to do(?: for me)?",
            r"show me what you can do|what (?:things|all things|kind of things) can you do",
            rf"what (?:can|could|should) i (?:do|try|use) (?:with|in) {_NEO}(?: first)?",
            r"what (?:can|could|should) i ask you(?: first)?",
            rf"(?:how|where) (?:do|should|can) i (?:start|begin) with {_NEO}",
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
            rf"(?:do|does|did|will|can|are|is) (?:any of )?(?:{_MY_WORDS}) (?:ever )?(?:being )?"
            r"(?:go(?:es|ing)?(?: out)?|get|gets|leaves?(?: (?:my|this|the) (?:computer|device|mac|"
            r"pc|laptop))?|sent|shared|uploaded|stay|stays|"
            r"kept|stored|saved|end up)(?: (?:sent|shared|uploaded|stored|saved))?(?: (?:to|on|in|"
            r"over|with) (?:the |a |my |this |some |your )?(?:internet|cloud|web|server|servers|"
            r"computer|device|anyone|someone|somebody|company|companies|online))?(?: online)?",
            r"(?:what happens to|what do you do with) my (?:data|chats?|messages|conversations?|"
            r"notes)",
            rf"who (?:can |else can )?(?:sees?|reads?) (?:{_MY_WORDS})",
        ),
        "Your chats, notes and memories are files on your computer. With a model on your "
        "computer, what you write stays there; only search words, opened links and questions "
        "about weather or exchange rates go out. With an online model or a coding app, your "
        "messages go to the company behind it. Settings, \"AI and privacy\" shows what can "
        "leave your computer.",
    ),
    "where": Fact(
        (
            r"(?:where|in which folder|in what folder) (?:is|are|do you (?:keep|store|save|put)|"
            r"does neo (?:keep|store|save|put)) (?:all )?(?:of )?(?:my |the |your )?(?:data|files?|"
            r"chats?|messages|conversations?|notes|memories|documents|everything|it all)"
            rf"(?: (?:stored|saved|kept|located))?(?:{_IN}| on (?:my|this) (?:computer|mac|pc|"
            r"laptop))?",
            rf"where (?:can|do) i find (?:my |the )?(?:data|files|chats|notes){_IN}",
        ),
        "Your chats, notes, memories and the files you gave me are in Neo's own folder on your "
        "computer, not in a cloud. If you used the installer, that is Library/Application "
        "Support/Neo in your home folder on a Mac, AppData\\Local\\Neo on Windows, and "
        ".local/share/neo on Linux. \"Files\" in the side menu shows the files.",
    ),
    "others": Fact(
        (
            r"(?:can|could|will|do|does) (?:other people|others|other users|anyone(?: else)?|"
            r"anybody(?: else)?|someone(?: else)?|somebody(?: else)?|my (?:\w+ )?\w+|people) "
            rf"(?:see|read|access|open|look at|find) (?:{_MY_WORDS})(?:{_IN})?",
        ),
        "Other profiles in Neo cannot see your chats, notes and memories: yours open with your "
        "password. Log out when you leave a shared computer. Nobody on the internet sees them "
        "here either. Only with an online model or a coding app do your messages go to the "
        "company behind it.",
    ),
    "length": Fact(
        (
            rf"{_HOW}(?:make|get|tell|have|ask) {_NEO} (?:to )?(?:answer|reply|write|respond|talk|"
            r"speak|be)(?: to me| me)? (?:\w+ ){0,2}?(?:shorter|longer|briefer|brief|short|shortly|"
            r"briefly|in (?:more|less) detail|detailed|less|more|simpler|simply|formal(?:ly)?|"
            r"friendlier|in (?:hindi|english|spanish|french|german|marathi|tamil|my language))",
            rf"{_HOW}(?:change|set) (?:the |your )?(?:answer (?:style|length)|length of (?:the |"
            rf"your )?answers|tone|way {_NEO} (?:answers?|talks?|writes?))(?:{_IN})?",
        ),
        "Write how you want it, such as: Always answer me briefly. I keep it for "
        "every chat. Under \"Memory\" you can change or delete it. Below the message box you can "
        "also choose \"Quick answer\" or \"Detailed answer\".",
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
    "profile": Fact(
        (
            rf"{_HOW}(?:delete|remove|close|erase|deactivate|cancel) (?:my|this|the) (?:neo )?"
            rf"(?:profile|user|account)(?:{_IN})?",
            rf"{_HOW}(?:delete|remove|close) (?:my|this|an?) profile",
        ),
        "Press the round button at the bottom of the side menu, with your picture or your first "
        "letter, and log out. Choose the profile, open "
        "\"Profile options\" under the password and press \"Delete this profile\". Its chats, "
        "memories, files and settings are then gone from this computer for good.",
    ),
    "switch": Fact(
        (
            rf"{_HOW}(?:log ?out|sign ?out|log off)(?: of (?:my )?(?:profile|{_NEO}))?(?:{_IN})?",
            rf"{_HOW}(?:switch|change) (?:to )?(?:my |the |another |a different )?"
            rf"(?:profiles?|users?)(?:{_IN})?",
            rf"{_HOW}(?:make|create|add) (?:a |an |another |a new |a second )*(?:profile|user)"
            rf"(?: for (?:my |our )?\w+)?(?:{_IN})?",
        ),
        "Press the round button at the bottom of the side menu, with your picture or your first "
        "letter, and log out. There you can choose another profile or press \"Create profile\". "
        "Each has its own chats, memories and password.",
    ),
    "password": Fact(
        (
            rf"{_HOW}(?:change|set|reset|update) (?:my |the |a (?:new )?)?(?:neo |profile )?"
            rf"(?:password|user ?name|display name|(?:profile )?picture|avatar)(?:{_IN})?",
        ),
        "Under Settings, \"Account\": your name, your picture and \"Change password\", which asks "
        "for the current one. Without the current password nobody can open the profile, and I "
        "cannot either.",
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
            r"word files?|excel files?|spreadsheets?|screenshots?)(?: files?)?(?: for me| that i "
            r"(?:send|give|upload|attach)(?: you)?)?",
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
    "chats": Fact(
        (
            rf"{_HOW}(?:save|keep|store|find|rename|delete|archive|pin) (?:this|a|an|the|my|old|"
            r"our|these|past|previous)(?: old)? (?:chats?|conversations?)"
            rf"(?:{_IN})?",
            r"(?:is|are|will) (?:this|my|our|the|these) (?:chats?|conversations?) (?:be )?(?:saved|"
            rf"kept)(?:{_IN})?",
            r"where (?:are|do i find|can i find) (?:my |the )?(?:old|past|previous) (?:chats?|"
            r"conversations?)",
        ),
        "Every chat is kept by itself and stays in the side menu, except for a guest: those are "
        "cleared when the guest leaves or Neo closes. The small menu beside a chat's name "
        "has \"Rename\", \"Pin chat\", \"Archive\" and \"Delete\". To keep one answer as a file, "
        "press \u22ef under it.",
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
            rf"(?:is|are) {_NEO} (?:really |completely )?free(?: to use| of charge)?",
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

#: "Is it free?" means Neo in the first message of a chat and after Neo has told about itself,
#: and anything else otherwise.
_IT = {
    "overview": r"(?:how|where) (?:do|should|can) i (?:start|begin)|what (?:can|could|should) i "
                r"(?:(?:do|ask|try)(?: here)? first|(?:do|ask|try) here)|how does (?:it|this) work|"
                r"how do i use (?:it|this)|what (?:can|does) (?:it|this) do",
    "cost": r"is (?:it|this|that|all (?:this|that|of it)) (?:really |completely |all )?free(?: to "
            r"use| of charge)?|(?:how much|what) does (?:it|this) cost|do i (?:have|need) to pay"
            r"(?: for (?:it|this|that|anything))?",
    "privacy": r"is (?:it|this|that|all (?:this|that)) (?:really |completely )?(?:private|safe|"
               r"secure|confidential)(?: to use)?",
    "offline": r"(?:does|will|can) (?:it|this|that) (?:work|run) (?:offline|without (?:the |an? )?"
               r"(?:internet|wi-?fi|connection))",
    "phone": r"(?:does|will|can) (?:it|this|that) (?:work|run) on (?:my |a )?(?:phone|iphone|ipad|"
             r"android|tablet)",
}  # fmt: skip
#: Told before the question, and no question itself.
_NEW_HERE = re.compile(
    rf"^\W*(?:(?:hi|hey|hello|ok|okay|so|neo)\b[\s,.!]*)*(?:"
    rf"(?:i|we)(?:'ve| have)? (?:just |only just |only )?(?:now )?(?:installed|downloaded|got|"
    rf"set up|started|opened) {_NEO}(?: (?:today|now|yesterday|for the first time))?|"
    rf"(?:i'm|i am|we are|we're) new (?:here|to (?:this|neo|you|ai|all this))|"
    rf"(?:this|it)(?: is|'s) my first time(?: (?:here|(?:using|with|in) {_NEO}))?|"
    rf"nice to meet you)(?:[\s.!,]+(?:and |so )?|$)", re.I,
)  # fmt: skip

_PATTERNS = {
    name: re.compile(
        rf"^\W*{_LEAD}(?:{'|'.join(fact.asked)})(?: please| then| now| exactly)?[\s?!.]*$", re.I
    )
    for name, fact in FACTS.items()
}
_ABOUT_IT = {
    name: re.compile(rf"^\W*{_LEAD}(?:{it})(?: too| as well| then| now)?[\s?!.]*$", re.I)
    for name, it in _IT.items()
}
#: "Who made you and are you ChatGPT?" is two questions.
_BETWEEN = re.compile(
    r"(?<=[?!.])\s+|,?\s+(?:and|or)\s+(?=(?:are|is|can|do|does|how|what|who|where|why)\b)", re.I
)


def asked(message: str, it_is_neo: bool = False) -> list[str]:
    """The names of the facts this message asks for, if all of it is about Neo."""

    text = " ".join(message.replace("\u2019", "'").split())
    if not 0 < len(text) <= _MOST_CHARS:
        return []
    if (new := _NEW_HERE.match(text)) is not None:
        text, it_is_neo = text[new.end() :], True
    found: list[str] = []
    for part in [text] if _named(text, it_is_neo) else _BETWEEN.split(text):
        names = _named(part, it_is_neo)
        if not names and not _HELLO.match(part):
            return []
        found += names
    return list(dict.fromkeys(found))[:_MOST_FACTS]


_HELLO = re.compile(r"^(?:hi|hey|hello|ok|okay|thanks|thank you|good \w+)\b[\w\s,!.]{0,20}$", re.I)


def _named(text: str, it_is_neo: bool) -> list[str]:
    return [name for name, pattern in _PATTERNS.items() if (
        pattern.match(text) or it_is_neo and name in _ABOUT_IT and _ABOUT_IT[name].match(text)
    )]  # fmt: skip


def _shown(says: str) -> str:
    return re.sub(r'"([^"]+)"', r"**\1**", says)


def answer(message: str, before: str | None = None) -> str | None:
    """What is so, or ``None`` for a message that is not about Neo. ``before`` is the answer it
    comes after, and empty for the first message of a chat."""

    it_is_neo = before == "" or before is not None and any(
        _shown(fact.says) in before for fact in FACTS.values()
    )
    return _shown("\n\n".join(FACTS[name].says for name in asked(message, it_is_neo))) or None
