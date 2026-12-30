"""The words of a text, in any script, and which of them say what it is about.

Finding, comparing and checking memories all read a text through ``lexical_tokens``, so two texts
are compared the same way wherever that happens.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Written without spaces between the words: read as pairs of characters, as search engines do.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+"
)
_ACCENTED = ("LATIN", "GREEK")


def _stem(token: str) -> str:
    """Fold the common English inflections onto a shared stem.

    Recall matched raw tokens, so "podcasting" did not match a memory that said
    "podcasts" and a scoped question returned nothing at all.  This is a
    deliberately small rule set rather than a full stemmer: it only has to make
    the singular, plural and participle forms of the same word agree, and any
    word it does not recognise is left exactly as written.
    """

    # Four-letter words are stemmed: "runs" has to reach "run" for it to agree
    # with "running".  The guard sat at five, which left every four-letter plural
    # unstemmed while its participle was folded.
    if len(token) <= 3 or not token.isascii() or token.isdigit():
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    # An "es" plural, but only after a sibilant -- those are the stems that need
    # it ("sketches", "boxes", "wishes").  Elsewhere the "e" belongs to the stem
    # and only the "s" comes off, so "makes" folds to "make" rather than "mak".
    if token.endswith("es") and token[:-2].endswith(("s", "x", "z", "ch", "sh")):
        return token[:-2]
    for suffix in ("ing", "ed", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return _undouble(token[: -len(suffix)])
    return token


def _undouble(stem: str) -> str:
    """Drop a consonant doubled only to carry a suffix: "runn" -> "run".

    English doubles a final consonant before ``-ing``/``-ed`` after a short
    vowel, so stripping the suffix leaves a letter that was never part of the
    word.  ``s``, ``l``, ``f`` and ``z`` are excluded because they double in the
    stem itself -- undoubling those would turn "passing" into "pas" and
    "falling" into "fal", neither of which matches "pass" or "falls".
    """

    if len(stem) > 3 and stem[-1] == stem[-2] and stem[-1] not in "slfz":
        return stem[:-1]
    return stem


@lru_cache(maxsize=4096)
def _plain(character: str) -> str:
    """One character as it is compared: no accent, a space where it is no part of a word."""

    if unicodedata.category(character)[0] not in "LMN":
        return " "
    base = unicodedata.normalize("NFD", character)[0]
    return base if unicodedata.name(character, "").startswith(_ACCENTED) else character


def _written(value: str) -> list[str]:
    """The words as they stand, lower case and without accents."""

    text = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())
    if text.isascii():
        return re.findall(r"[a-z0-9]+", text)
    words: list[str] = []
    for word in "".join(map(_plain, text)).split():
        at = 0
        for run in _UNSPACED.finditer(word):
            words += [word[at : run.start()]] if run.start() > at else []
            pairs = run.group()
            words += [pairs[i : i + 2] for i in range(max(1, len(pairs) - 1))]
            at = run.end()
        words += [word[at:]] if at < len(word) else []
    return words


def lexical_tokens(value: str) -> tuple[str, ...]:
    return tuple(_stem(word) for word in _written(value))


# Words that hold a sentence together. One of them in common says nothing about the subject.
_FUNCTION_WORDS = tuple(
    frozenset(_stem(word) for word in _written(words))
    for words in (
        # English comes first: it decides when two languages fit equally well.
        "a about after again all also am an and any anyone anything are as at be because been "
        "before being both but by can could d did do does doing don done down during each "
        "either else etc ever every few for from had has have having he her here hers him his "
        "how i if in into is it its itself just let ll m may maybe me might mine more most "
        "much must my myself neither no nor not now of off ok okay on once one only or other "
        "our ours out over own please quite rather re really s same shall she should since so "
        "some someone something still such t than thank thanks that the their them then there "
        "these they this those through to too under until up us ve very was we were what "
        "whatever when where whether which while who whom whose why will with within without "
        "would yes yet you your yours",
        "aber als am an auch auf aus bei bin bis bist da damit dann das dass dein dem den der "
        "des die dies diese dir doch du durch ein eine einem einen einer es fur habe haben "
        "hat hatte ich ihr im in ins ist ja kann kein keine man mein meine meinem meinen "
        "meiner mich mir mit nach nicht noch nur oder ohne sein sich sie sind so uber um und "
        "uns unter vom von vor war was welche welcher welches wenn wer wie will wir wird wo "
        "zu zum zur",
        "a ai as au aux avec ce ces cette comme dans de des du elle en est et eu il ils j je "
        "l la le les leur lui m ma mais me mes moi mon n ne nos notre nous on ont ou par pas "
        "pour qu que quel quelle quels qui s sa se ses si son sont sur t ta te tes toi ton tu "
        "un une vos votre vous y",
        "a al algo como con cual cuando de del donde el ella en era es esta este esto fue ha "
        "hay la las le lo los mas me mi mis muy no nos o para pero por porque que quien se si "
        "sin sobre son soy su sus te tu un una y yo",
        "a ao aos as com como da das de do dos e ela ele em entre era essa esse esta este eu "
        "foi ha isso ja mais mas me meu meus minha minhas muito na nao nas no nos o os ou "
        "para pela pelo por qual quando que quem se sem ser seu sua um uma voce",
        "a ai al alla anche che chi ci come con cosa da dal dei del della di dove e ed gli ha "
        "ho i il in io la le lo ma mi mia miei mio nel nella non o per piu quale quando "
        "questa questo se si sono su suo tra tu un una",
        "aan al als bij dan dat de deze die dit door een en er geen had heb hebben heeft het "
        "hij hoe ik in is je jij kan maar me met mij mijn na naar niet nog of om onder ook op "
        "over te tot uit van voor was wat we wel welke wie wij wordt zal ze zich zij zijn zo",
        "है हैं था थी थे का की के को में से पर और या यह ये वह वे मैं मेरा मेरी मेरे मुझे हम "
        "तुम आप क्या कौन कब कहाँ कैसे क्यों नहीं भी तो ही एक कि जो",
        "а без был была были было быть в во вот вы где да для до если есть ещё же за и из или "
        "их к как какая какие какой когда кто ли меня мне мой моя мы на не нет но о об он она "
        "они от по при с со так то ты у уже что чтобы это я",
    )
)

# Words of the request itself, or so common that one of them in both texts is chance.
_WEAK = frozenset(
    _stem(word)
    for word in _written(
        "able add advice answer ask available bad become bit bring buy call change check "
        "come compare day days describe difference different easy example explain fact find first "
        "fix get give go going good great happen hard help hour idea ideas information keep "
        "kind know last learn less like list little long look lot love make many mean minute month "
        "morning name need new next night nice old open order part people plan play point possible "
        "problem put question read recommend right run say see sentence set short show simple "
        "small start stop story suggest summarise summarize take talk tell text thing things think "
        "time times today tomorrow translate try turn two use user want way week weeks well word "
        "work world write wrong year years"
    )
)


def subject_words(value: str) -> frozenset[str]:
    """The words of ``value`` that say what it is about; empty when it only asks or thanks."""

    words = set(lexical_tokens(value))
    most = max(_FUNCTION_WORDS, key=lambda known: len(words & known))
    return frozenset(
        word for word in words - most if len(word) > 1 or word.isdigit() or not word.isascii()
    )


def search_terms(value: str) -> list[str]:
    """The same words for an index that knows no stems: as they were written, and their stem."""

    about = subject_words(value)
    return sorted(about | {word for word in _written(value) if _stem(word) in about})


def tells_enough(shared: frozenset[str], asked: frozenset[str]) -> bool:
    """Whether the words a memory has in common with what was ``asked`` link the two.

    A common word does so only when it is all that was asked about: "When do I work?".
    """

    return len(shared) > 1 or bool(shared) and (shared == asked or bool(shared - _WEAK))


__all__ = ("lexical_tokens", "search_terms", "subject_words", "tells_enough")
