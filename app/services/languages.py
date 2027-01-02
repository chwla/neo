"""Which language a short message is written in, where a few words tell."""

from __future__ import annotations

import re

#: The most frequent short words of languages written in Latin letters. A word that two of them
#: share counts for both, so the one with more of its own wins.
_OFTEN = {
    "Spanish": frozenset((
        "qué cómo dónde cuándo cuál quién por para una un el la los las del es está son "
        "hago hacer puedo puede quiero tengo mi me de en con y o más muy hay cuánto días "
        "hoy"
    ).split()),
    "Portuguese": frozenset((
        "que como onde quando qual quem por para uma um o a os as do da no na é está são "
        "faço fazer posso pode quero tenho meu minha de em com e ou mais muito não você "
        "hoje dias"
    ).split()),
    "French": frozenset((
        "que quoi comment où quand quel quelle qui pourquoi pour une un le la les des du "
        "est sont fais faire peux peut veux j'ai je mon ma de en avec et ou plus très pas "
        "dans ce c'est vous tu"
    ).split()),
    "Italian": frozenset((
        "che cosa come dove quando quale chi perché per una un il lo la gli le del della "
        "è sono faccio fare posso può voglio ho mio mia di in con e o più molto non oggi "
        "si"
    ).split()),
    "German": frozenset((
        "was wie wo wann welche welcher wer warum für eine ein einen der die das den dem "
        "ist sind mache machen kann kannst will habe mein meine ich du mit und oder mehr "
        "sehr nicht im es zu"
    ).split()),
    "Dutch": frozenset((
        "wat hoe waar wanneer welke wie waarom voor een de het is zijn maak maken kan wil "
        "heb mijn ik je met en of meer heel niet in van op te er"
    ).split()),
    "Hindi": frozenset((
        "kya kaise kahan kab kaun kyun kyu hai hain ka ki ke ko mein mujhe mera meri mere "
        "batao karo karna banate banane nahi nahin se aur tum aap hum yeh woh kitna "
        "chahiye ho raha rahi rahe hota hoti kaisa kaisi aaj kal kar kare karein kuch koi agar "
        "lekin bahut sirf abhi phir liye hoon tha thi apna apni aapka aapki tumhara accha "
        "theek thik namaste kiya gaya gayi diya wala wali bhi ghar saaf rakhe rakhna seekhe "
        "sikhe seekhna jaldi tarika khana neend aati aata paani likh madad zyada kaam"
    ).split()),
}

#: These are English words as well: "a workout at home, no equipment" is not Portuguese.
_ENGLISH_TOO = frozenset((
    "a an as i in is me no on or so do to the am at be by he if it my of up us we was were want "
    "will who what ho chi come con die dim den do dos mine more pour quid son tu van wean wet te "
    "y o e"
).split())


def named(text: str) -> str:
    """Its name in English, or ``""``."""

    said = text.replace("\u2019", "'").lower()
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", said)
    counts = sorted((sum(word in often for word in words), name) for name, often in _OFTEN.items())
    (next_most, _), (most, name) = counts[-2:]
    own = set(words) & _OFTEN[name] - _ENGLISH_TOO
    return name if own and most >= 2 and most > next_most else ""
