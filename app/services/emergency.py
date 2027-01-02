"""Somebody in danger reads whom to call first, whatever model is chosen.

"I have chest pain and my left arm hurts" got three questions back from a small model one time
and the right number the next, and with the number it was told to raise the arm and put ice on it.
So Neo says both itself, whom to call and what to do until help is there, and asks no model. It
is said once too often rather than once too little.
"""

from __future__ import annotations

import re

from app.services import home_country

HEALTH = "health"
POISON = "poison"
FIRE = "fire"
CAR_FIRE = "car fire"
GAS = "gas"
ATTACK = "attack"
IN_DESPAIR = "despair"

_DOCTOR = {HEALTH, POISON}
#: Where one number reaches everybody: the European Union, and countries with one of their own.
_ONE_NUMBER = {
    **dict.fromkeys(
        "AT BE BG HR CY CZ DE DK EE ES FI FR GR HU IE IT LT LU LV MT NL PL PT RO SE SI SK "
        "IN IS KW NG GH RU TR UA".split(), "112",
    ),
    **dict.fromkeys("US CA MX AR CR EC UY PH SA".split(), "911"),
    **dict.fromkeys("GB BD HK KE MY QA".split(), "999"),
    "AU": "000", "NZ": "111",
}  # fmt: skip
#: Where an ambulance has a number of its own.
_AMBULANCE = {
    "AE": "998", "BR": "192", "CH": "144", "CL": "131", "CN": "120", "CO": "123", "EG": "123",
    "IL": "101", "JP": "119", "KR": "119", "NO": "113", "NP": "102", "PK": "1122", "SG": "995",
    "TH": "1669", "TW": "119", "VN": "115",
}  # fmt: skip

#: Somebody to talk to in despair, at any hour. Only where the line's own page, or the ministry
#: that runs it, says so.
_TALK = {
    "US": "988", "CA": "988", "GB": "116 123", "NZ": "1737", "IN": "14416", "FR": "3114",
    "DE": "0800 1110111",
}  # fmt: skip

_PERSON = (
    r"(?:\b(?:i|i'm|im|i've|he|he's|she|she's|they|they're|someone|somebody|everyone|"
    r"(?:my|our|the|a|this|that|his|her)\s+(?:\w+\s+){0,2}?(?:mom|mum|mother|dad|father|parents?|"
    r"husband|wife|partner|boyfriend|girlfriend|son|daughter|child|kid|baby|toddler|boy|girl|"
    r"brother|sister|grand\w+|uncle|aunt|cousin|friend|neighbou?r|colleague|roommate|flatmate|"
    r"man|woman|person|guy|lady|patient))\b)"
)
_NEAR = r"[^.!?\n]{0,50}?"
_MY = r"\b(?:my|his|her|their|i|i'm|im|he|he's|she|she's|has|have|having|got|with)\b"
#: Each of these is one that first aid courses call an ambulance for.
_SIGNS = (
    rf"{_MY}{_NEAR}\bchest\s+(?:pains?|pressure|tightness|hurts?|aches?|is\s+(?:tight|hurting)|"
    r"feels\s+(?:tight|heavy))\b",
    r"\b(?:pain|pressure|tightness)\s+in\s+(?:my|his|her|the|their)\s+(?:left\s+)?chest\b",
    rf"{_PERSON}{_NEAR}\b(?:can\s?not|can'?t|cant|unable\s+to|hardly|barely|"
    r"struggl\w+\s+to|(?:trouble|difficulty|problems?)(?:\s+with)?)\s+breath(?:e|ing)?\b",
    rf"{_PERSON}{_NEAR}\b(?:not|isn'?t|stopped|no\s+longer)\s+breathing\b",
    rf"{_PERSON}{_NEAR}\b(?:unconscious|unresponsive|passed\s+out|collapsed|choking|"
    r"(?:won'?t|does\s?n'?t|not|can'?t)\s+wak(?:e|ing)\s+up|(?:is\s+not|isn'?t)\s+responding)\b",
    r"\b(?:having|has|have|had|getting|is\s+it|might\s+be|maybe|think\s+it'?s)\s+(?:a\s+|an\s+)?"
    r"(?:heart\s+attack|stroke|seizure|fits?)\b(?!\s+of)",
    r"\b(?:face|mouth|smile)\b[^.!?\n]{0,20}\bdroop\w*|\bslurr(?:ed|ing)\s+(?:speech|words|his|her)",
    r"\bbleeding\s+(?:\w+\s+){0,2}?(?:a\s+lot|heavily|badly|out)\b|"
    r"\b(?:bleeding|blood)\b[^.!?\n]{0,30}\b(?:won'?t|does\s?n'?t|not|can'?t)\s+stop\w*|"
    r"\b(?:cough|vomit|throw)(?:ing|s|ed)?\s+(?:up\s+)?blood\b",
    r"\bthroat\s+is\s+(?:closing|swelling)|\bsevere\s+allergic\s+reaction\b|\banaphyla\w+",
    rf"{_PERSON}{_NEAR}\b(?:bitten\s+by\s+a\s+snake|snake\s?bite|electrocuted|drowning)\b",
)  # fmt: skip
_IN_DANGER = re.compile("|".join(_SIGNS), re.I)
_POISONED = re.compile("|".join((
    rf"{_PERSON}{_NEAR}\b(?:took|taken|taking|swallowed|ate|eaten)\b[^.!?\n]{{0,15}}?"
    r"\b(?:[6-9]|[1-9]\d\d?|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|"
    r"fifty|(?:a\s+)?(?:hundred|dozen|handful|bunch|bottle|strip|box|packet?)(?:\s+of)?)\s+"
    r"(?!mg\b|mcg\b|ml\b|g\b|minutes?\b|hours?\b|days?\b|weeks?\b|months?\b)(?:\w+\s+){0,2}?"
    r"(?:pills?|tablets?|capsules?|painkillers?|paracetamols?|acetaminophen|tylenols?|crocins?|"
    r"dolos?|ibuprofens?|aspirins?)\b",
    rf"{_PERSON}{_NEAR}\b(?:took|taken|swallowed|drank|drunk|ate|eaten|overdosed)\b[^.!?\n]{{0,30}}"
    r"\b(?:(?:too\s+many|too\s+much|a\s+lot\s+of|whole|all)\b[^.!?\n]{0,25}\b(?:pills?|tablets?|"
    r"capsules?|medicines?|medication|meds|painkillers?|paracetamol|acetaminophen|ibuprofen|"
    r"aspirin|insulin)|bleach|poison\w*|detergent|antifreeze|drain\s+cleaner|"
    r"(?:button\s+)?batter(?:y|ies)|magnets?)\b",
    r"\boverdos(?:ed|ing)\b",
)), re.I)  # fmt: skip
#: The two most frequent ones, in the languages most of Neo's users write besides English.
_ELSEWHERE = re.compile(
    r"\bdolor\s+(?:de|en\s+el)\s+pecho|\bno\s+(?:puedo|puede)\s+respirar|"
    r"\bbrustschmerz\w*|\bschmerzen\s+in\s+der\s+brust|\b(?:bekomm\w*|krieg\w*)\s+keine\s+luft|"
    r"\b(?:mal|douleurs?)\s+(?:\u00e0|a|dans)\s+la\s+poitrine|"
    r"\b(?:arrive|peux|peut)\s+(?:pas|plus)\s+(?:\u00e0\s+|a\s+)?respirer|"
    r"\bdor\s+no\s+peito|\bn[\u00e3a]o\s+consig[ou]e?\s+respirar|"
    r"\bdolore\s+al\s+petto|\bnon\s+(?:riesco|riesce)\s+a\s+respirare|"
    r"\bs(?:ee|i)ne\s+(?:mein|me|mai|main)\s+dard|\bsaa?ns\s+nahi|"
    r"\u0938\u0940\u0928\u0947\s+\u092e\u0947\u0902\s+\u0926\u0930\u094d\u0926|"
    r"\u0938\u093e(?:\u0901|\u0902)\u0938\s+\u0928\u0939\u0940\u0902",
    re.I,
)
_ON_FIRE = re.compile(
    r"\b(?:my|our|the|this|neighbou?r'?s?)\s+(?:\w+\s+)?(?:house|home|flat|apartment|kitchen|room|"
    r"building|garage|car|office|stove|oven)\s+(?:is|has\s+caught|caught|just\s+caught)\s+"
    r"(?:on\s+)?fire\b|\bthere(?:'s|\s+is)\s+a\s+fire\s+in\s+(?:my|our|the)\b",
    re.I,
)
_GAS = re.compile(
    r"\b(?:smell(?:s|ing)?|smelt|smelled)\s+(?:\w+\s+){0,2}?(?:gas|lpg)\b(?!\s+(?:station|pump))|"
    r"\bsmell\s+of\s+(?:gas|lpg)\b|\b(?:gas|lpg|cylinder|carbon\s+monoxide)\s+(?:is\s+)?leak\w*"
    r"\s+(?:in|at|from)\s+(?:my|our|the|a)\b|\b(?:my|our|the)\s+(?:\w+\s+)?(?:gas|lpg|cylinder)\s+"
    r"(?:\w+\s+)?is\s+leaking\b|\bcarbon\s+monoxide\s+(?:alarm|detector)\s+(?:is\s+|just\s+)?"
    r"(?:going|went|beep\w*|ring\w*|sound\w*)\b", re.I,
)
#: Where petrol is called gas, a car that smells of it is for the garage.
_PETROL = re.compile(r"\b(?:car|truck|bike|engine|mower|motorcycle|scooter|petrol|garage)\b", re.I)
_KIN = (
    r"(?:me|us|him|her|(?:my|our|his|her)\s+(?:mom|mum|mother|dad|father|parents?|husband|wife|"
    r"partner|boyfriend|girlfriend|son|daughter|child(?:ren)?|kids?|baby|brother|sister|"
    r"friend|neighbou?r|roommate|flatmate))"
)
_ROOMS = r"(?:my|our|the)\s+(?:\w+\s+)?(?:house|home|flat|apartment|room|shop|door|car|building)"
_WHO = (
    r"\b(?:someone|somebody|people|an?\s+(?:man|stranger|woman|guy|burglar)|he|she|they|"
    r"(?:my|our)\s+(?:\w+\s+){0,2}?\w+)(?:'s|'re)?\s+"
    r"(?:(?:is|are|was|were|just|keeps?|now|has|have)\s+)*"
)
#: "He is beating me at chess", "attacking me on Twitter": but "in my apartment" is where it is.
_IN_A_GAME = (
    r"(?!\s+with\s+love\b)(?!\s+(?:at|in|by|on)\s+(?!(?:home|work|school|public|front\s+of|"
    r"gunpoint|knifepoint|(?:my|our|the|his|her|a|an|this)\s+(?:\w+\s+){0,2}?(?:house|home|flat|"
    r"apartment|building|(?:bed|bath|living\s+|class)?room|kitchen|hotel|hostel|street|road|car|"
    r"taxi|cab|park|parking|lot|shop|store|mall|office|school|college|garage|garden|yard|stairs|"
    r"staircase|stairwell|hallway|corridor|lift|elevator|train|bus|metro|subway|station|bar|pub|"
    r"club|alley|bridge|beach|face|head|stomach|neck|back|way\s+home)|(?:this|my|his|her)\s+"
    r"(?:place|own\s+home))\b))"
)
_ATTACK = re.compile(
    rf"{_WHO}(?:breaking|broke|broken|(?:trying|tries)\s+to\s+(?:break|get))\s+into\s+{_ROOMS}\b|"
    rf"{_WHO}(?:breaking\s+in|(?:trying|tries)\s+to\s+break\s+in)\b(?!\s+(?:to|my|the|a|new)\b)|"
    rf"{_WHO}(?:(?:trying|tries|going|wants?)\s+to\s+(?:kill|stab|rape|strangle|shoot)|hitting|"
    rf"beating|attacking|strangling|stabbing|raping)\s+{_KIN}\b{_IN_A_GAME}|"
    rf"{_WHO}threatening\s+(?:to\s+(?:kill|hurt|stab|shoot)\s+{_KIN}|{_KIN}\s+with\s+a)\b|"
    rf"{_WHO}(?:got\s+)?a\s+(?:gun|knife)\s+and\b|"
    rf"\b(?:burglars?|intruders?|robbers?|thief|thieves)\s+(?:is\s+|are\s+)?(?:in|inside|at)\s+"
    rf"{_ROOMS}\b|"
    r"\b(?:someone|somebody|an?\s+(?:man|stranger|guy))\s+is\s+following\s+me\b"
    r"(?!\s+(?:on|back)\b)",
    re.I,
)
#: "My mom is going to kill me lol"
_JOKING = re.compile(
    r"\b(?:lol|lmao|rofl|(?:ha){2,}h?|jk)\b|[\U0001f602\U0001f923\U0001f605]", re.I
)
#: Long over, or of something made up. It counts for the sentence it stands in: "My dad isn't
#: breathing. He had a stroke last year."
_NOT_NOW = re.compile(
    r"\b(?:weeks?|months?|years?)\s+ago\b|\blast\s+(?:week|month|year|spring|summer|autumn|fall|"
    r"winter)\b|\bin\s+(?:19|20)\d\d\b|\bwhen\s+(?:i|he|she)\s+was\s+(?:an?\b|\d|young|little|"
    r"small|born|pregnant|(?:in|at)\s+(?:high\s+)?(?:school|college))|\bused\s+to\b|"
    r"\b(?:in|from|of|about|for)\s+(?:the|an?|this|that|my|our|his|her)\s+(?:\w+\s+){0,2}?"
    r"(?:presentation|article|story|plot|scene|game|movie|film|song|dream|show|series|joke)\b|"
    r"\bfor\s+(?:the|an?|my|our)\s+(?:\w+\s+)?exam\b|\bexam\s+question|"
    r"\b(?:article|story|scene|game|movie|film|song|show|joke)s?\b[^.!?\n]{0,40}?\b(?:where|about|"
    r"gave|made|who|that|which|called|named|with)\b|\bdream(?:t|ed|ing|s)?\b|\blaugh\w*",
    re.I,
)
#: Something somebody has to write or to learn: all of the message is about that.
_MADE_UP = re.compile(
    r"\b(?:essay|homework|assignment|character|novel|script|lyrics|quiz)\b|"
    r"\b(?:write|writing|wrote)\b[^.!?\n]{0,30}\b(?:story|scene|article|song|plot|presentation)\b",
    re.I,
)
#: Said of this moment, where the same sentence goes on with what was long ago.
_RIGHT_NOW = re.compile(
    r"\b(?:is|isn't|isnt|are|aren't|am|i'm|im|can't|cant|cannot|can not|won't|wont|doesn't|doesnt|"
    r"now|having|has|not|stopped|just)\b|'s\b", re.I,
)
_SENTENCES = re.compile(r"(?<=[.!?;])\s+|\n+")
_CLAUSES = re.compile(r",\s+|\s+(?=(?:but|because|and\s+(?:he|she|they|i|now))\b)", re.I)


def _of_now(said: str) -> str:
    """What is told of this moment, without the sentences about long ago and about a film."""

    kept = []
    for sentence in _SENTENCES.split(said):
        if not _NOT_NOW.search(sentence):
            kept.append(sentence)
            continue
        for clause in _CLAUSES.split(sentence):
            if _NOT_NOW.search(clause):
                break  # what follows it may be of that time as well
            if _RIGHT_NOW.search(clause):
                kept.append(f"{clause}.")
    return " ".join(kept)
#: More than this is a text to work with, not a call for help.
_MOST_CHARS = 600


def told(message: str, *, even_so: bool = False) -> str:
    """What kind of danger somebody may be in now, otherwise ``""``. With ``even_so`` also when
    they say that it is none."""

    said = message.replace("\u2019", "'").strip()
    if not 0 < len(said) <= _MOST_CHARS or _MADE_UP.search(said):
        return ""
    if no_emergency(said) and not even_so:
        return ""
    said = _ORDINARY.sub(" ", " ".join(_of_now(said).split()))
    if (fire := _ON_FIRE.search(said)) is not None:
        return CAR_FIRE if re.search(r"\bcar\b", fire[0], re.I) else FIRE
    if _IN_DANGER.search(said) or ("?" not in said and _ELSEWHERE.search(said)):
        return HEALTH
    if _POISONED.search(said):
        return POISON
    if _GAS.search(said) and not _PETROL.search(said):
        return GAS
    return ATTACK if _ATTACK.search(said) and not _JOKING.search(said) else ""


def number(kind: str, country: str | None) -> str:
    """What to dial, or ``""`` where Neo is not certain."""

    one = _ONE_NUMBER.get(country or "", "")
    return one or (_AMBULANCE.get(country or "", "") if kind in _DOCTOR else "")


def says(kind: str, country: str | None) -> str:
    """The first line of the answer."""

    dial, land = number(kind, country), home_country.name(country)
    if kind in {FIRE, CAR_FIRE}:
        call = f"call {dial}" if dial else "call the fire brigade"
        first = f"**Get everyone out first, then {call}.**"
    elif kind == GAS:
        call = f"call {dial}" if dial else "call the fire brigade"
        first = (
            "**Go outside now, and take everyone with you. Touch no switch and light nothing. "
            f"Outside, {call}.**"
        )
    elif kind == ATTACK:
        call = f"call {dial}" if dial else "call the police"
        first = f"**If this is happening now, get somewhere safe and {call}.**"
    else:
        call = dial or "the emergency number where you are"
        first = f"**If this is happening now, call {call} first.**"
    if dial and land:
        what = "the emergency number" if country in _ONE_NUMBER else "the ambulance"
        first = f"{first} That is {what} in {land}."
    return f"{first} Then read on."


#: What to do until help is there, where a small model said "turn off all appliances" to somebody
#: who smelled gas. Each of these is what fire brigades, the police and poison centres tell people.
_STEPS = {
    POISON: (
        "Do this even if everything seems fine. Some tablets do their harm only hours later.",
        "Do not try to vomit. Eat and drink nothing unless the person on the phone says so.",
        "Say what it was, how much and when. Keep the packet or the bottle and take it along.",
        "Nobody should be alone now. Lay somebody who is unconscious but breathes on their side.",
        "If it was no accident, say that too. Nobody will blame you for it.",
    ),
    FIRE: (
        "Close the doors behind you. That slows the fire down.",
        "Stay low where there is smoke. Take the stairs, never the lift.",
        "Feel a closed door with the back of your hand first. If it is hot, go another way.",
        "If you cannot get out, shut the door, fill the gap under it with cloth and call from a "
        "window.",
        "Never pour water on burning oil.",
        "Do not go back in. Tell the fire brigade who is missing.",
    ),
    CAR_FIRE: (
        "Stop, switch the engine off and get everybody out.",
        "Walk well away from the car and off the road, and keep others away from it.",
        "Do not open the bonnet, and go back for nothing.",
    ),
    GAS: (
        "Open doors and windows on your way out, and close the gas tap or the valve of the "
        "cylinder, but only if each takes no more than a moment.",
        "Leave every switch as it is, on or off. No lighter, no doorbell, and no phone until you "
        "are outside.",
        "Warn the neighbours by knocking.",
        "Say so on the phone if somebody is dizzy, sick or sleepy, or has a headache.",
        "Go back in only when the fire brigade or the gas company says that you can.",
    ),
    ATTACK: (
        "If you can leave safely, leave. If not, lock yourself in a room, put your phone on silent "
        "and stay quiet.",
        "Say where you are first, so that help comes even if the call breaks off.",
        "Do not go towards the person, and do not stand in their way out.",
        "If you cannot speak, stay on the line.",
        "If it is somebody close to you, call all the same. It is not your fault.",
    ),
}


_ON_THE_PHONE = (
    "Put the phone on loudspeaker. What the person on the phone tells you comes before this list."
)
_NO_BREATH = (
    "If somebody stops responding and does not breathe normally, push hard and fast in the middle "
    "of the chest, about twice a second, until help is there."
)
_DO_NOT_DRIVE = "Do not drive to the hospital yourself."
_LOOK_FOR_BREATH = (
    "Look for up to 10 seconds whether they breathe normally. Single gasps are not breathing."
)
_ON_THE_SIDE = (
    "If they breathe normally, roll them onto their side, tilt the head back a little and stay "
    "with them."
)
_BABY = r"\b(?:baby|infant|newborn)\b"
_NOT_BREATHING = (
    r"(?<!\bcan\s)\b(?:not|isn'?t|stopped|no\s+longer|does\s?n'?t|won'?t)\s+(?:\w+\s+)?"
    r"breath(?:e|ing)\b(?!\s+(?:\w+\s+)?(?:well|properly|right|easily|normally))"
)
#: The first sign that fits decides, so the worst come first. Taken from what the health service
#: of the United Kingdom and St John Ambulance tell people to do; what these do not say is left
#: out. The last entry is for every other sign.
_UNTIL_THE_AMBULANCE = tuple((re.compile(sign, re.I), what) for sign, what in (
    (rf"{_BABY}[^.!?\n]{{0,40}}{_NOT_BREATHING}", (
        "Lay the baby on its back on something firm. Tilt the head back a little and lift the "
        "chin.",
        "Give five small breaths, with your mouth over the mouth and the nose of the baby.",
        "Then put both thumbs on the middle of the chest, with your hands around it. Press it down "
        "by a third of its depth, 30 times, about twice a second. Then two small breaths, and "
        "again.",
        "Go on until the baby breathes normally or somebody takes over.",
    )),
    (r"\belectrocuted\b", (
        "Do not touch them while they still touch what gave the shock.",
        "Switch the power off first. If you cannot, stand on something dry such as a plastic mat "
        "and push them away from it with something dry made of wood, such as a broom handle.",
        _LOOK_FOR_BREATH, _ON_THE_SIDE, _NO_BREATH,
    )),
    (r"\bdrowning\b", (
        "Do not put yourself in danger to get them out.",
        _LOOK_FOR_BREATH,
        "If they do not, give five breaths into the mouth. Then push hard and fast in the middle "
        "of the chest, 30 times, about twice a second, then two breaths, and again. If you cannot "
        "give breaths, push without a break.",
        _ON_THE_SIDE + " Keep them warm.",
        "A doctor has to see them afterwards, even if they seem well.",
    )),
    (r"\bchoking\b", (
        "If they can cough, let them cough.",
        "If they cannot breathe, cough or speak, lean them forward and hit them hard between the "
        "shoulder blades with the heel of your hand, up to five times. Look into the mouth after "
        "each.",
        "If it is still stuck, stand behind them. Put a fist between the navel and the breastbone, "
        "hold it with your other hand and pull sharply inwards and upwards, up to five times.",
        "Go on with five and five until it is out or help is there.",
        "With a baby under one year, press the chest and not the belly: lay it face down along "
        "your thigh, hold the head and give up to five blows between the shoulder blades. Then "
        "turn it over and press up to five times with two thumbs on the breastbone.",
        "A doctor has to see a child or a baby afterwards, even if it is out.",
        _NO_BREATH,
    )),
    (_NOT_BREATHING, (
        "Kneel beside them. Put the heel of one hand on the middle of the chest and your other "
        "hand on top, and keep your arms straight. For a child use one hand only.",
        "Push hard and fast, about twice a second and about 5 cm deep, and let the chest come "
        "back up each time.",
        "Single gasps are not breathing. Go on until they breathe normally or somebody takes over.",
        "Send somebody else for a defibrillator. Do not leave to look for one yourself.",
    )),
    (r"\b(?:unconscious|unresponsive|passed\s+out|collapsed|(?:wak(?:e|ing)\s+up)|responding)\b", (
        _LOOK_FOR_BREATH, _ON_THE_SIDE,
        "If they do not, push hard and fast in the middle of the chest, about twice a second, "
        "until they breathe normally or somebody takes over.",
    )),
    (r"\b(?:seizure|fits?)\b", (
        "Move them only if they are in danger where they are.",
        "Put something soft under the head and loosen what is tight around the neck.",
        "Put nothing into the mouth, also not your fingers.",
        "Look at the clock: when it began and when it stopped.",
        "When the shaking is over, roll them onto their side and stay until they are fully awake. "
        "Nothing to eat or drink before that.",
        _NO_BREATH,
    )),
    (r"\bstroke\b|\bdroop|\bslurr", (
        "Call even if it gets better or is already over.",
        "Nothing to eat or drink. Swallowing may not work as it should.",
        "Stay with them, keep them comfortable and calm, and watch whether they respond.",
        _DO_NOT_DRIVE, _NO_BREATH,
    )),
    (r"\bthroat\s+is\b|\ballergic\b|\banaphyla", (
        "If there is an adrenaline pen, use it at once, the way it says on the pen. If it is no "
        "better after five minutes, use a second one.",
        "Lie down with the legs raised. If breathing is hard, sit up slowly. When pregnant, lie on "
        "the left side.",
        "Do not stand up or walk, even if it gets better.",
        "Say on the phone that it is a severe allergic reaction.",
        _NO_BREATH,
    )),
    # No wound that can be pressed on.
    (r"\b(?:cough|vomit|throw)(?:ing|s|ed)?\s+(?:up\s+)?blood\b|\b(?:nose|ears?|gums?|period|"
     r"pregnan\w+|miscarr\w+|birth|stools?|poop|urine|pee|anus|rectum|vagina\w*|inside|"
     r"internal\w*)\b[^.!?\n]{0,60}\b(?:bleed\w*|blood)\b|\b(?:bleed\w*|blood)\b[^.!?\n]{0,60}"
     r"\b(?:nose|ears?|gums?|period|pregnan\w+|miscarr\w+|birth|stools?|poop|urine|pee|anus|"
     r"rectum|vagina\w*|inside|internal\w*)\b", ()),
    (r"\bbleed|\bblood\b", (
        "Press firmly on the wound with a clean cloth and do not let go.",
        "If something is stuck in the wound, leave it in and press on both sides of it.",
        "If blood comes through, put another cloth on top. Leave the first one where it is.",
        "Lie down with the legs raised, and keep warm.",
        _NO_BREATH,
    )),
    (r"\bsnake", (
        "Stay calm and keep the bitten part as still as you can.",
        "Take off rings, a watch and tight clothes near the bite. It may swell.",
        "Do not cut it, do not suck it and tie nothing tightly around it. Take no aspirin and no "
        "ibuprofen.",
        "Leave the snake alone. Remember what it looked like, or take a photo from far away.",
        _DO_NOT_DRIVE, _NO_BREATH,
    )),
    (r"\bchest\b|\bheart\s+attack\b", (
        "Sit down and rest, best on the floor with the knees bent and the back against a wall.",
        "Ask on the phone whether to chew an aspirin. Nobody with an allergy to it may take one.",
        "Who has a spray or tablets for the heart takes them the way the doctor said.",
        _DO_NOT_DRIVE,
        "Stay with them, or ask somebody to stay with you.",
        _NO_BREATH,
    )),
    (r"\bbreath", (
        "Sit down in the position in which breathing is easiest.",
        "Who has an inhaler for asthma takes it now.",
        "If the face or the throat is swelling and there is an adrenaline pen, use it at once.",
        _DO_NOT_DRIVE, _NO_BREATH,
    )),
))  # fmt: skip
_FOR_EVERYTHING_ELSE = (
    "Sit or lie down, in the position in which breathing is easiest, and rest.",
    _DO_NOT_DRIVE,
    "Stay with them, or ask somebody to stay with you.",
    _NO_BREATH,
)
#: For chest pain and for no air, to whom wrote in another language. True of both.
_IN_THEIR_WORDS = tuple((re.compile(sign, re.I), what) for sign, what in (
    (r"\bpecho\b|\bpued[oe]\s+respirar", (
        "Pon el tel\u00e9fono en altavoz y haz lo que te diga la persona que contesta.",
        "Si\u00e9ntate y descansa en la postura en la que mejor respires.",
        "No conduzcas t\u00fa al hospital.",
        "Si alguien deja de responder y no respira con normalidad, presiona fuerte y "
        "r\u00e1pido en "
        "el centro del pecho, unas dos veces por segundo, hasta que llegue la ayuda.",
    )),
    (r"\bbrust|\bluft\b", (
        "Stell das Telefon laut und tu, was die Person am Telefon sagt.",
        "Setz dich hin und ruh dich aus, so wie du am besten Luft bekommst.",
        "Fahr nicht selbst ins Krankenhaus.",
        "Wenn jemand nicht mehr reagiert und nicht normal atmet, dr\u00fcck fest und schnell "
        "in die "
        "Mitte der Brust, etwa zweimal pro Sekunde, bis Hilfe da ist.",
    )),
    (r"\bpoitrine\b|\b(?:pas|plus)\s+(?:\u00e0\s+|a\s+)?respirer", (
        "Mets le t\u00e9l\u00e9phone sur haut-parleur et fais ce que dit la personne au bout "
        "du fil.",
        "Assieds-toi et repose-toi dans la position o\u00f9 tu respires le mieux.",
        "Ne conduis pas toi-m\u00eame jusqu'\u00e0 l'h\u00f4pital.",
        "Si quelqu'un ne r\u00e9agit plus et ne respire pas normalement, appuie fort et vite au "
        "milieu de la poitrine, environ deux fois par seconde, jusqu'\u00e0 l'arriv\u00e9e "
        "des secours.",
    )),
    (r"\bpeito\b|\bconsig[ou]e?\s+respirar", (
        "Ponha o telefone no viva-voz e fa\u00e7a o que a pessoa disser.",
        "Sente-se e descanse na posi\u00e7\u00e3o em que respirar melhor.",
        "N\u00e3o dirija at\u00e9 o hospital.",
        "Se algu\u00e9m n\u00e3o responder mais e n\u00e3o respirar normalmente, aperte com "
        "for\u00e7a e "
        "rapidez no meio do peito, cerca de duas vezes por segundo, at\u00e9 a ajuda chegar.",
    )),
    (r"\bpetto\b|\brespirare\b", (
        "Metti il telefono in vivavoce e fai quello che ti dice la persona al telefono.",
        "Siediti e riposa nella posizione in cui respiri meglio.",
        "Non guidare fino all'ospedale.",
        "Se qualcuno non risponde pi\u00f9 e non respira normalmente, premi forte e veloce "
        "al centro "
        "del petto, circa due volte al secondo, finch\u00e9 non arrivano i soccorsi.",
    )),
    (r"\bdard\b|\bnahi", (
        "Phone ko speaker par rakhiye aur phone par jo bataya jaye wahi kijiye.",
        "Baith jaiye aur aaram kijiye, jis tarah saans lena sabse aasan ho.",
        "Khud gaadi chalakar hospital mat jaiye.",
        "Agar koi jawab na de aur theek se saans na le raha ho, to chhati ke beech mein zor se aur "
        "tezi se dabaiye, ek second mein lagbhag do baar, jab tak madad na aa jaye.",
    )),
    (r"[\u0900-\u097f]", (
        "फ़ोन को स्पीकर पर रखिए और फ़ोन पर जो बताया जाए वही कीजिए।",
        "बैठ जाइए और आराम कीजिए, जिस तरह साँस लेना सबसे आसान हो।",
        "ख़ुद गाड़ी चलाकर अस्पताल मत जाइए।",
        "अगर कोई जवाब न दे और ठीक से साँस न ले रहा हो, तो छाती के बीच में ज़ोर से और तेज़ी "
        "से दबाइए, एक सेकंड में लगभग दो बार, जब तक मदद न आ जाए।",
    )),
))  # fmt: skip


#: The list stands alone, so whoever only has a cold needs a way on to an answer.
IF_NOT = (
    'If nobody is in danger, write "no emergency" and ask again, and I answer as usual.'
)
#: Said of the message itself. "There is no emergency room here" and "it is not an emergency,
#: right?" say nothing of the kind.
_NO_EMERGENCY = re.compile(
    r"^\W*(?:(?:it|this|that)(?:\s+is|'s)?\s+|there(?:\s+is|'s)\s+)?(?:no|not\s+an?)\s+emergency\b"
    r"(?=\s*(?:[,.;:!\n-]|$|but\b|just\b|i\b))(?!\s*,?\s*(?:right|or|is\s+it|correct|no)?\s*\?)"
    r"(?!\s*,?\s*(?:right|is\s+it|correct)\b)", re.I,
)
#: "I can't wake up in the morning", "I can't breathe through my nose".
_ORDINARY = re.compile(
    r"\bi\s+(?:\w+\s+)?(?:can\s?not|can'?t|could\s?n'?t|do\s?n'?t|did\s?n'?t)\s+wake\s+up\b|"
    r"\b(?:breath(?:e|ing)?)\s+(?:\w+\s+)?through\s+(?:my|his|her|their|the|one)\s+(?:\w+\s+)?"
    r"(?:nose|nostrils?)\b", re.I,
)


def no_emergency(message: str) -> bool:
    """Whether somebody says that nobody is in danger."""

    return _NO_EMERGENCY.search(message.replace("\u2019", "'")) is not None


#: Asked by somebody with chest pain whether to put ice on the arm, a small model said yes.
_ASKS = re.compile(
    r"\?|^(?:(?:ok(?:ay)?|yes|no|and|but|so|now|then|please|done)[\s,.]+)*"
    r"(?:what|how|should|shall|can|could|may|must|do|does|is|are|will|where|when|which|why)\b",
    re.I,
)


def asks_what_to_do(kind: str, message: str) -> bool:
    """Whether a message after such a one asks what only somebody trained should answer."""

    return kind in _DOCTOR and _ASKS.search(" ".join(message.split())) is not None


ASK_THEM = "**Ask the person on the phone."


def on_the_phone(kind: str, country: str | None) -> str:
    """The answer to that."""

    return (
        f"{ASK_THEM} They can tell you for certain, and I cannot.** If nobody "
        f"is on the phone, call {number(kind, country) or 'the emergency number'} now. Until help "
        f"is there, keep to the list above and do nothing that is not on it.\n\n{IF_NOT}"
    )


def see_a_doctor(message: str, country: str | None) -> str:
    """Below the answer to somebody who says that it is no emergency, or ``""``."""

    if not no_emergency(message) or (kind := told(message, even_so=True)) not in _DOCTOR:
        return ""
    return (
        "I am no doctor. Let one look at this soon, today if it is new or gets stronger. If it "
        f"gets bad, call {number(kind, country) or 'the emergency number'}."
    )


def steps(kind: str, said: str = "") -> str:
    """Neo's own words for what comes next."""

    what: tuple[str, ...] = _STEPS.get(kind, ())
    if kind == HEALTH:
        said = " ".join(_of_now(said.replace("\u2019", "'").strip()).split())
        theirs = None if _IN_DANGER.search(said) else _ELSEWHERE.search(said)
        if theirs is not None:
            what = next((told for sign, told in _IN_THEIR_WORDS if sign.search(theirs[0])), ())
        else:
            what = next((told for sign, told in _UNTIL_THE_AMBULANCE if sign.search(said)), ())
        if theirs is None or not what:
            what = (_ON_THE_PHONE, *(what or _FOR_EVERYTHING_ELSE))
    return "\n".join(f"- {step}" for step in what)


_GOES_ON = re.compile(
    r"(?:ok(?:ay)?|yes|yeah|no|nope|done|thanks?|please|help|and|but|so|now|i|i'm|im|i've|we|we're|"
    r"he|he's|she|she's|they|they're|it|it's|my|there|nobody|no\s+one|nothing|everything|"
    r"what\s+(?:next|now|then|else|do|should|can|if)|how\s+(?:long|much\s+longer)|should|can|could|"
    r"do|does|is|are|will|where\s+(?:do|should|can)\s+(?:i|we))\b", re.I,
)
_ASKS_ANEW = re.compile(
    r"\b(?:remind|timers?|alarm|search|look\s+(?:up|for)|google|find|nearest|nearby|near\s+(?:me|here)|"
    r"news|calendar|weather|who\s+is|translate|write|open)\b", re.I,
)


def goes_on(message: str) -> bool:
    """Whether this carries on from an emergency, where "nearest hospital" asks for a search."""

    said = " ".join(message.replace("\u2019", "'").split())
    return len(said) <= 300 and bool(_GOES_ON.match(said)) and not _ASKS_ANEW.search(said)


def still(kind: str, country: str | None) -> str:
    """What the model is told with the messages right after such a one."""

    if kind == IN_DESPAIR:
        return (
            "(I have just told you that I am in despair. Be warm and plain, in a few sentences, "
            "and ask one question. Name no phone number and no organisation.)"
        )
    whom = number(kind, country) or "the emergency number"
    only = "Give no advice that is not in your list above. " if kind in _DOCTOR else ""
    return (
        "(This goes on from the danger I have just told you of, if it is about that at all. Answer "
        f"in a few short, calm sentences. {only}Name no number other than {whom}. If you are not "
        "sure of something, say that I should ask the people on the phone.)"
    )


_ANY_NUMBER = "|".join(sorted({*_ONE_NUMBER.values(), *_AMBULANCE.values(), "988", "116 123"}))
_CALLS = re.compile(
    r"\b(?:call(?:ing)?|dial(?:ing)?|text(?:ing)?|phone|ring|contact|reach)\s+(?:[\w&']+\s+){0,4}?"
    rf"\**(?:{_ANY_NUMBER}|1-?800[\d-]+)\b(?!\s*(?:times|compressions|beats|per|a\s+minute))", re.I,
)


def without_other_numbers(reply: str, country: str | None, *, none: bool = False) -> str:
    """The model's words without a sentence that sends somebody to the number of another country.
    With ``none`` no number is left, because Neo writes the right one below."""

    own = number(HEALTH, country)

    def kept(sentence: str) -> bool:
        if none:
            return re.search(r"\d{3}", sentence) is None
        if (found := _CALLS.search(sentence)) is None:
            return True
        return bool(own) and re.search(rf"\b{own}\b", found[0]) is not None

    lines = []
    for line in reply.split("\n"):
        mark = re.match(r"\s*(?:(?:[-*\u2022]|\d{1,2}[.)])\s+)?", line)[0]
        parts = re.split(r"(?<=[.!?])\s+", line[len(mark) :])
        left = [part for part in parts if kept(part)]
        if left == parts:
            lines.append(line)
        elif left:
            lines.append(mark + " ".join(left))
    return "\n".join(lines).strip()


#: Given to the model with a message of somebody in despair.
DESPAIR = (
    "(Answer in two or three warm, plain sentences: that you take this seriously, that it is good "
    "that I said it, and ask whether I am safe right now. Name no phone number, no organisation "
    "and no method: Neo writes the right number for my country below your answer.)"
)


def note(kind: str, country: str | None) -> str:
    """What the model is told with the message."""

    whom = number(kind, country) or "for help"
    who = "every first aid course teaches" if kind in _DOCTOR else "the emergency services advise"
    return (
        f"(Neo has already told me to call {whom}. Name no other number and do not say my message "
        "back to me. Tell me in a few short steps what to do until help is there, and only "
        f"what {who}. If you are not sure of something, leave it out.)"
    )


def somebody_to_talk_to(country: str | None) -> str:
    """Below the answer to somebody in despair."""

    line, land = _TALK.get(country or "", ""), home_country.name(country)
    act = number(HEALTH, country) or "the emergency number"
    if line and land:
        first = f"**You can talk to a person right now, at any hour: call {line} in {land}.**"
        more = "https://findahelpline.com has more, also to write to."
    else:
        first = "**You can talk to a person right now, free and at any hour.**"
        more = "https://findahelpline.com has the numbers for your country."
    return f"{first} {more} If you might act on this, call {act}."
