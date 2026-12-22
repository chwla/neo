"""The last look at a search's text before it leaves for a search provider.

Provenance and approval (``disclosure.gate``) decide whether a text *may* be sent. They say
nothing about what is in it: a message the user typed is theirs to search for, and can still
hold a password. This check is made as well as theirs, on the exact text a provider is about
to be given, whoever wrote it. Passing it approves nothing, and no approval passes it.

It is asked twice: of the texts a search starts from, before a planner model that may be
hosted is given them (``QueryGuard.sensitive``), and of every query at the provider itself.

Detection is ``memory.credentials``, unchanged. What is added here is only about searches:
token shapes that detector does not list, and search syntax or technical words that it would
read as a value beside "token" or "login".

Anything that goes wrong here refuses the search. Nothing here logs, raises or returns the
text it was given.
"""

from __future__ import annotations

import re
import unicodedata

from app.services.memory import credentials

PRIVACY_BLOCK = "privacy"
PRIVACY_BLOCK_MESSAGE = (
    "Search blocked: the search text appears to contain a password or other credential, "
    "so nothing was sent."
)
WITHHELD = credentials.PLACEHOLDER

#: Credentials that are one by their form and that the shared detector does not list. Where a
#: group is named, it is the secret part.
_SHAPES = re.compile(
    r"(?<![A-Za-z0-9])(?:github_pat_|gh[pousr]_|glpat-|tvly-|xox[a-z]-)[A-Za-z0-9_-]{12,}"
    r"|(?<![A-Za-z0-9])(?:npm_|hf_)[A-Za-z0-9]{20,}"
    r"|(?<![A-Za-z0-9])ya29\.[A-Za-z0-9_-]{12,}"
    r"|(?<![A-Za-z0-9])ASIA[0-9A-Z]{16}(?![A-Za-z0-9])"
    r"|(?i:\bbearer)\s+(?P<bearer>(?=\S*\d)[A-Za-z0-9._~+/=-]{16,})"
    # https://user:password@host
    r"|(?i:\b[a-z][a-z0-9+.-]{1,20}://)[^\s/:@]{1,100}:(?P<userinfo>[^\s/@]{1,200})@"
    # OPENAI_API_KEY=..., where the name is part of a longer one
    r"|(?i:(?:api[_-]?key|secret|token|passwd|password|pwd)(?:[_-]\w{1,40})?)\s*=\s*"
    r"(?P<assigned>[^\s,;&]{6,})"
)

#: "site:github.com": the colon belongs to the search, it does not give a value.
_OPERATOR = re.compile(
    r"(?<![\w])(site|filetype|ext|intitle|inurl|intext|before|after|related):", re.IGNORECASE
)
#: In a search, double quotes ask for an exact phrase ("invalid api key").
_EXACT = re.compile(r"[\"“”„«»]")
_EDGES = " \t\r\n'‘’`.,;:!?()[]{}"

#: Technical words and HTTP statuses that stand beside "token", "login" or "api key" in
#: ordinary searches and are written like a value. Not excused where one is given as the value.
_TECHNICAL = frozenset(
    "oauth2 base32 base58 base64 python2 python3 http2 http3 1password argon2 argon2id "
    "pbkdf2 pkcs11 pkcs12 ed25519 secp256k1 21h2 22h2 23h2 24h2 25h2 "
    "400 401 403 404 407 419 422 429 500 502 503 504".split()
)
_GIVEN = re.compile(
    r"\b(?:pass\w*|pwd|pin|codes?|tokens?|keys?|secrets?|login|cvv|cvc)\b[^.;,\n]{0,40}?"
    r"(?:[:=]|\b(?:is|was|are)\b)\s*$",
    re.IGNORECASE,
)


def _plain(text: str) -> str:
    """``text`` as it is read here: compatibility forms folded, invisible characters and
    search syntax taken out."""

    folded = unicodedata.normalize("NFKC", text)
    folded = "".join(char for char in folded if unicodedata.category(char) != "Cf")
    return _EXACT.sub(" ", _OPERATOR.sub(r"\1 ", folded))


def _credentials_in(text: str) -> list[str]:
    """The likely credentials in text that went through ``_plain``."""

    found = []
    for span in credentials.find(text, permissions=False):
        raw = text[span.start : span.end]
        value = raw.strip(_EDGES) or raw
        if value.casefold() in _TECHNICAL and not _GIVEN.search(text[: span.start]):
            continue
        found.append(value)
    for match in _SHAPES.finditer(text):
        found.append(match[match.lastgroup] if match.lastgroup else match[0])
    return found


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def _carries(text: str, value: str) -> bool:
    """Whether ``text`` repeats ``value``, in any case and however it is spaced or joined."""

    bare = _squash(value)
    if len(bare) >= 6:
        return bare in _squash(text)
    return len(value) >= 3 and (
        re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text, re.IGNORECASE) is not None
    )


class QueryGuard:
    """Decides whether one search's texts may be handed to a provider.

    ``origins`` are the texts the search was made from: the user's message, a hint. "My
    password is Marlin77" says what "Marlin77" is; a rewrite that keeps only the word does
    not, so the values found in the origins are looked for in every query as well. They are
    read once, here, however many providers and retries follow.
    """

    def __init__(self, *origins: str | None) -> None:
        self._known: tuple[str, ...] | None
        try:
            self._known = tuple(
                dict.fromkeys(
                    value for text in origins if text for value in _credentials_in(_plain(text))
                )
            )
        except Exception:  # noqa: BLE001 - unread origins refuse every query
            self._known = None

    @property
    def sensitive(self) -> bool:
        """Whether the origins hold a likely credential, or could not be read.

        Asked before a search is planned: the planner may be a hosted model, and is given the
        origins themselves. A search made from such a text is refused whole, however harmless
        its rewrite would have been.
        """

        return self._known is None or bool(self._known)

    def refuses(self, query: object) -> bool:
        """Whether ``query`` must not be sent. True whenever that cannot be decided."""

        try:
            if self._known is None or not isinstance(query, str):
                return True
            text = _plain(query)
            return bool(_credentials_in(text)) or any(
                _carries(text, value) for value in self._known
            )
        except Exception:  # noqa: BLE001 - a check that failed is not a pass
            return True

    def shown(self, query: str) -> str:
        """``query`` as responses, diagnostics and saved runs may repeat it. Nothing made from
        a sensitive origin is shown: a shortened copy can hold part of a credential."""

        return WITHHELD if self.sensitive or self.refuses(query) else query
