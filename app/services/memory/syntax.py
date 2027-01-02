"""Recognize syntax in outbound findings. A line's neighbours never vouch for its contents."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator

from app.services.memory import credentials

# The detector reads through double quotes. Keep their positions to distinguish data from code.
_PART = re.compile(
    r"""(?P<comment>//|/\*|<!--|-- |\#[ \t]).*$|(?P<quote>["'`])(?P<body>[^\n]*?)(?P=quote)""",
    re.MULTILINE,
)
_NAME = r"[A-Za-z_$][\w$]{0,99}"
_MEMBER = rf"{_NAME}(?:(?:\.|::|->|\?\.){_NAME}){{0,12}}"
_TYPE = (
    r"(?:str|int|bool|float|bytes|dict|list|tuple|set|object|Any|None|Optional|SecretStr"
    r"|string|number|boolean|null|undefined|void|unknown|any|char|const|unsigned|size_t|auto)"
    r"\b(?:\[[\w., |]{1,80}\])?(?: *\| *None)?"
)
_ANNOTATION = re.compile(rf"{_TYPE}\s*(?P<default>=(?!=)\s*)?")
_EXPRESSION = re.compile(
    rf"(?:(?:await|new) )?{_MEMBER}[(\[]|{_NAME}(?:\.{_NAME}){{1,12}}(?=\s|[,;)\]}}]|$)"
)
_AWAITED = re.compile(rf"(?:await|new|return|yield|typeof) {_NAME}")
_TYPED = re.compile(rf"{_TYPE}\s?[)\],;:]*(?:\s?->\s?(?:{_TYPE}|{_NAME})?:?)?")
_EXPANSION = re.compile(
    r"""\$(?:\w+|\{\w+(?::-)?\}|\([^\n)]{1,200}\)|\{\{[\w .]{1,150}\}\})(?=[\s"'`;,)]|$)"""
)
_STRONG = re.compile(
    r"(?<!\w)(?:(?:sk|pk)[_-][a-zA-Z0-9_-]{10,}|(?:AKIA|AIza|ghp|gho|xox[abp])[\w-]{12,}"
    r"|eyJ[\w-]{5,}\.[\w-]+\.[\w-]+)|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
)
_RANDOM = re.compile(
    r"(?=[\w+-]{12})(?=[\w+-]{0,63}[a-z])(?=[\w+-]{0,63}[A-Z])"
    r"(?=[\w+-]{0,63}\d)[a-zA-Z0-9_+-]+|[a-zA-Z0-9+/]{8,}={1,2}$"
    r"|(?=(?:[a-z]{1,30}[A-Z]{1,8}){4})[A-Za-z]{20,}"
)
_BINDING = re.compile(
    r"""(?<![\w-])(?P<name>[\w-]{2,100})(?:["'`]\]?)?[ \t]*"""
    r"""(?P<op>:=?|=>(?=[ \t]*["'])|=(?![=>]))[ \t]*"""
)
# Read with the words of a name apart ("dbPass" as "db_pass"), so that "bypass" is none.
_SECRET = re.compile(
    r"(?:^|_)(?:pass|pw|psk|pwd|pin|pin_?code|otp|cvv2?|cvc|creds?|credentials?|kennwort|wachtwoord"
    r"|contrase[nñ]a|mot_de_passe|(?:session|master|vault|account)_?key"
    r"|(?:safe|lock|locker|vault)_?combination)$"
    r"|(?:pass(?:word|wd|phrase|code|wort)|pwd|secret|token|authorization"
    r"|(?:api|access|private|secret|signing|encryption|auth|license|recovery)_?key"
    r"|(?:door|gate|lock|locker|safe|alarm|entry|security|verification|unlock|recovery|access)"
    r"_?code)$"
)
_STAGE = re.compile(r"_(?:dev|test|staging|prod|production|\d{1,3})$")
# A secret given without a sign between it and its name.
_GIVEN = re.compile(
    r"""(?:(?<!\S)--|\bENV[ \t]+|\bset_?)(?P<name>[A-Za-z][\w-]{1,60})"""
    r"""(?:[ \t]+(?=[^\s=-])|\(\s{0,8}(?=["'`]))["'`]?"""
    r"""(?P<value>[^\s"'`)$]{3,200}(?<![.,;:!?\]}]))"""
)
_SHELL = re.compile(r"\b(?:export|set|env)\s+$", re.I)
_EXECUTABLE = re.compile(
    r"""(?:\b(?:const|let|var|public|private|static|final)\s+|[({,]\s*["']?|\w\.)$"""
)
_SCHEME = re.compile(r"(?:Bearer|Basic)(?:[ \t]+|$)", re.I)
# "WIFI_PSK is hunter2": only a value no sentence would go on with, unlike "token is missing".
_TOLD = re.compile(
    r"""(?P<name>[A-Za-z][\w-]{1,60})[ \t](?:is|was)[ \t]["'`]?"""
    r"""(?P<value>(?=[^\s"'`]{0,60}\d)[^\s"'`]{4,200}(?<![.,;:!?)\]}]))"""
)
_ESCAPED = re.compile(r"\\[nrt](?=[A-Za-z_])")
_LOCK = re.compile(r"login|code|lock|safe|door|gate|pin", re.I)
_PARAMETER = re.compile(
    r"\bauth\s*=\s*\([^,\n]{1,150},\s*"
    r"|\bmysqli(?:_connect)?\s*\([^,\n]{1,150},[^,\n]{1,150},\s*",
    re.I,
)
_PHRASE = re.compile(
    r"""\b(?:seed|recovery|backup|mnemonic)[ _-](?:phrase|words)\b["']?\s{0,8}"""
    r"""(?:is|was|[:=])\s{0,8}["'`]?(?P<words>[^\W\d_]+(?:[ \t]{1,8}[^\W\d_]{1,40}){4,})""",
    re.I,
)
_TAG = re.compile(r"<(?:[\w-]{1,80}:)?(?P<name>[\w-]{1,100})(?P<attrs>\s[^<>]*|/?)>")
_ATTR = re.compile(
    r"""\b(type|name|value|method|maxlength)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.I,
)
_VALUE = re.compile(r"""[^\s"'\x60,;&()<>\[\]{}]+""")
_UNIT = re.compile(
    r"[-+]?\.?\d[\d_]*(?:\.\d+)?(?:px|r?em|ex|ch|v[hw]|vmin|vmax|fr|deg|turn|m?s|[kmgt]i?b"
    r"|dpi|hz|%|n|f|u|ul|l|j)|#(?:[a-fA-F0-9]{3,4}|[a-fA-F0-9]{6}|[a-fA-F0-9]{8})"
)
# Nobody's code or password looks like these, whatever the rule around them is called.
_SIZE = re.compile(
    r"(?:(?:min|max|calc|clamp)\()?-?\d*\.?\d+(?:px|rem|em|v[hw]|vmin|vmax|fr|deg|dpi)"
    r"|(?:rgb|hsl)a?\(\d{1,3}"
)
_PAINT = re.compile(
    r"(?:color|background|border|outline|fill|stroke|shadow|gradient|--)[\w-]*\s*[:(][^;{}]{0,80}$",
    re.I,
)
_PROPERTY = re.compile(r"(?:var\()?--[a-z][a-z0-9]*(?:-[a-z0-9]{1,12}){1,6}")
_QUERY = re.compile(r"([A-Za-z_]\w{0,40})=\d{1,6}(?=[\s\"'`&)]|$)")
_STATUS = re.compile(r"(?:int\s*=\s*)?[1-5]\d\d(?=\)|,|;|\s|$)")
# {"code": "not_in_trash"}, and the name of a class where a type or a value stands.
_ERROR_NAME = re.compile(r"[a-z]{2,20}(?:_[a-z]{2,20}){1,6}")
_ERROR_KEY = re.compile(r"""(?:[{,(]\s{0,8}|^\s*|\w\.)["']?code["']?\s?[:=]\s?["']$""")
_CLASS = re.compile(r"(?:[A-Z][a-z]{1,20}){2,6}")
_STATUS_NAME = re.compile(r"(?:[,(]\s{0,8}|^\s*|\w\.)(?:status_)?code\s?[:=]\s?$")
_ENCODING = re.compile(
    r"""(?i:utf|iso|latin|ascii|cp|windows|base)[_-]?\d{0,5}(?:-le|-be)?"""
    r"""(?:["']\s*,\s*(?:errors=)?["'](?:replace|ignore|strict))?"""
)
_SVG = re.compile(r"[Mm][\d.-][MmLlHhVvCcSsQqTtAaZz\d.,\s-]+")
_MARKUP = re.compile(r"</?[a-zA-Z][\w-]*[ >]|/>|\)}>\w+")
_CALL = re.compile(rf"!?{_MEMBER}[(\[]")
_ASSIGN = re.compile(
    rf"[-*]{{0,2}}(?P<name>{_NAME})=(?!=)(?:-?\d[\d_.]*(?=[\s,;)\]}}]|$)"
    rf"|(?:True|False|None|true|false|null|lambda)\b|[(\[{{<$&*]|{_MEMBER}[(\[]"
    rf"|{_NAME}(?:\.{_NAME}){{1,12}}(?=[\s,;)\]}}]|$))"
)
_DOTTED = re.compile(rf"[-*&.]{{0,3}}{_NAME}(?:(?:\.|::|->|\?\.){_NAME}){{1,12}}")
_CODE = re.compile(
    r"^\s*(?:(?:async\s+)?(?:def|fn|func|function)\b\s*(?:\*\s*)?(?:\w+\s*)?[(<]"
    r"|(?:class|import|from|const|var|let|raise|return|yield|await|export|package)\s+\w"
    r"|using\s+[\w.]+\s*;|@\w|\$?\w[\w.]*\s*=|</?\w)"
    r"|=>|::|&&|\|\||[!=]==?|\+=|\w\(|\w\[|\w\s*=\s*\w"
)
_PLACEHOLDER = re.compile(r"\{\w+(?::[.\w]+)?\}|%[sd]")
_REGEX = re.compile(r"\\[wWdDsSbB]|\(\?|\[\^|[a-zA-Z0-9]-[a-zA-Z0-9]\]|\]\{\d")
_SQL = re.compile(r"(?:VARCHAR|CHAR|DECIMAL|NUMERIC)\(\d+\)?|busy_timeout=\d+", re.I)
_FORMAT = re.compile(r"[\d)]+\.\w+\(\d*|\$\{\w+\(")
_WEB_PATH = re.compile(r"//[\w.-]+(?::\d{1,5})?/[\w./-]*")
_HEX = re.compile(r"0[xX][\da-fA-F_]+")
_REFERENCE = re.compile(r"(?:self|None|True|False|null|undefined|[a-z]+_\w+|[a-z]+[A-Z]\w*)")


def _names_style(value: str, before: str, after: str) -> bool:
    """A colour where a style rule takes one, or the name of a style variable where it is made
    or used."""

    if re.fullmatch(r"#(?:[a-fA-F0-9]{3,4}|[a-fA-F0-9]{6}|[a-fA-F0-9]{8})", value):
        return _PAINT.search(before) is not None
    if _PROPERTY.fullmatch(value):
        return value.startswith("var(") or before.endswith("var(") or after.startswith(":")
    return False


def secret_name(name: str) -> bool:
    word = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).replace("-", "_").casefold()
    if word in {"code", "codes", "login", "encode", "decode"} or word.endswith("bytecode"):
        return False
    return (
        _SECRET.search(_STAGE.sub("", word)) is not None
        or credentials._NOUN_RE.fullmatch(name) is not None
    )


class CodeText:
    """Track literal bindings separately, since one finding can include surrounding syntax."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._parts = list(_PART.finditer(text))
        self._starts = [part.start() for part in self._parts]
        self._covered: list[tuple[int, int]] = []
        self._values: list[str] = []

    def _part(self, pos: int) -> re.Match[str] | None:
        i = bisect_right(self._starts, pos) - 1
        if i >= 0 and self._parts[i].end() > pos:
            return self._parts[i]
        return None

    def talk(self) -> Iterator[tuple[int, int]]:
        """A call's punctuation can hide a sentence that binds a value at its very end."""

        for part in self._parts:
            if part["comment"]:
                a, b = part.end("comment"), part.end()
                if part["comment"] in {"/*", "<!--"}:
                    close = "*/" if part["comment"] == "/*" else "-->"
                    stop = self.text.find(close, a, b)
                    if stop >= 0:
                        b = stop
            else:
                a, b = part.span("body")
            if " " in self.text[a:b] and b - a >= 8:
                yield a, b

    def _literal(self, start: int, end: int, label: int) -> None:
        value = self.text[start:end].strip()
        if value and value != credentials.PLACEHOLDER:
            self._values.append(value)
        self._covered.append((label, end))

    def _binding(self, match: re.Match[str]) -> None:
        text = self.text
        label, start = match.span()
        name = match["name"]
        before = text[max(0, label - 100) : label].rsplit("\n", 1)[-1]
        shell = bool(_SHELL.search(before))
        part = self._part(label)
        embedded = part is not None and part.end() > start
        typed = _ANNOTATION.match(text, start) if match["op"] == ":" else None
        if typed and not typed["default"] and (embedded or before.endswith(('"', "'"))):
            typed = None
        if typed:
            start = typed.end()
            if not typed["default"]:
                self._covered.append((label, start))
                return
        if start >= len(text):
            return
        prefixed = text[start] in "frb" and text[start + 1 : start + 2] in ('"', "'")
        if prefixed:
            start += 1
        quote = text[start] if text[start] in "\"'`" else ""
        if quote:
            start += 1
            end = text.find(quote, start, start + 2048)
            if end < 0:
                return
        else:
            end = start
        if name.lower().endswith("authorization"):
            scheme = _SCHEME.match(text, start, end if quote else len(text))
            if scheme:
                start = scheme.end()
        if not quote:
            token = _VALUE.match(text, start)
            end = token.end() if token else start
        value = text[start:end]
        if text.startswith(credentials.PLACEHOLDER, start):
            self._covered.append((label, start + len(credentials.PLACEHOLDER)))
            return
        expansion = _EXPANSION.match(text, start)
        if expansion and (not quote or (quote == '"' and (shell or name.isupper()))):
            self._covered.append((label, expansion.end()))
            return
        if prefixed and _PLACEHOLDER.fullmatch(value):
            self._covered.append((label, end))
            return
        if name == "credentials" and value in {"include", "omit", "same-origin"}:
            self._covered.append((label, end))  # What a page tells fetch() about cookies.
            return
        declaration = _EXECUTABLE.search(before)
        standalone = not before.strip() and not name.isupper() and match["op"] == "="
        if not quote and not shell and not embedded and (typed or declaration or standalone):
            expression = _EXPRESSION.match(text, start)
            reference = (declaration or match[0].endswith(" ")) and _REFERENCE.fullmatch(value)
            identifier = re.fullmatch(_NAME, value) and (typed or value == name or reference)
            if (expression or identifier) and not _RANDOM.fullmatch(value):
                if expression:
                    end = max(end, expression.end())
                self._covered.append((label, end))
                return
        if value:
            self._literal(start, end, label)

    def _markup(self, tag: re.Match[str]) -> None:
        name = tag["name"].lower()
        if name in {"form", "input"}:
            attrs = {
                attr[1].lower(): attr for attr in _ATTR.finditer(self.text, *tag.span("attrs"))
            }
            method = attrs.get("method")
            if method and method[method.lastindex or 1].lower() in {"get", "post"}:
                self._covered.append(method.span())
            kind = attrs.get("type")
            if kind and kind[kind.lastindex or 1].lower() == "password":
                for key in ("name", "type", "maxlength", "value"):
                    if attr := attrs.get(key):
                        a, b = attr.span(attr.lastindex or 1)
                        reference = attr[4] and re.fullmatch(rf"\{{{_MEMBER}\}}", attr[4])
                        if key == "value" and not reference:
                            self._literal(a, b, a)
                        self._covered.append(attr.span())
        elif secret_name(tag["name"]):
            end = self.text.find("<", tag.end(), tag.end() + 2048)
            if end > tag.end():
                self._literal(tag.end(), end, tag.start())

    def settings(self, assignments: set[int]) -> list[str]:
        for match in _BINDING.finditer(self.text):
            name = match["name"]
            if self.text[max(0, match.start() - 2) : match.start()] == "${":
                continue
            quoted = self.text[match.end() : match.end() + 1] == '"'
            if match.end() + int(quoted) in assignments or secret_name(name):
                self._binding(match)
        for pattern in (_GIVEN, _TOLD):
            for match in pattern.finditer(self.text):
                if secret_name(match["name"]):
                    self._literal(*match.span("value"), match.start("name"))
        for match in _PARAMETER.finditer(self.text):
            if self.text[match.end() : match.end() + 1] in ('"', "'", "`"):
                start = match.end() + 1
                end = self.text.find(self.text[start - 1], start, start + 2048)
                if end > start:
                    self._literal(start, end, start)
        for match in _PHRASE.finditer(self.text):
            self._literal(*match.span("words"), match.start())
        for tag in _TAG.finditer(self.text):
            self._markup(tag)
        self._covered.sort()
        return self._values

    def explains(self, start: int, end: int, *, assigned: bool = False) -> bool:
        """Only exempt a finding when its own spelling and position establish syntax."""

        text = self.text
        # Code inside JSON has its line breaks spelled out, and they stick to the next word.
        while _ESCAPED.match(text, start, end):
            start += 2
        value = text[start:end].strip()
        if _STRONG.search(value):
            return False
        i = bisect_right(self._covered, (start, len(text))) - 1
        if i >= 0 and start < self._covered[i][1]:
            tail = text[self._covered[i][1] : end]
            if not tail.strip("\"'`):;,.]{} >\t/") or tail.startswith(("(", "[", "&", "</")):
                return True
            if _ATTR.match(tail.lstrip()) and tail.endswith(">"):
                return True
            if re.fullmatch(r"\)\s*(?:->|:)[\s\w.|\[\],:]*", tail):
                return True  # The rest of a function's head.
            if text[self._covered[i][1] - 1] in "([":
                return True
            return False
        if assigned:
            return False
        before = text[max(0, start - 160) : start].rsplit("\n", 1)[-1]
        after = text[end : end + 120].split("\n", 1)[0]
        line = before + value + after
        part = self._part(start)
        if before.endswith(("http:", "https:")) and _WEB_PATH.fullmatch(value):
            return True
        bare = value.strip("()[]{},;: ")
        if _SIZE.fullmatch(bare) or _names_style(bare, before, after):
            return True
        if (
            credentials._NOUN_RE.search(before)
            or credentials._OBJECT_RE.search(before)
            or credentials._ACCESS_RE.search(before)
        ) and re.search(r"[^\W\d_]\s+$", before):
            return False
        if part and part["body"] and _SVG.fullmatch(part["body"]):
            return True
        if _MARKUP.search(value) and "<" in line:
            # What stands between the tags is no syntax: a word is let go, a code is not.
            return not re.search(r"\d", re.sub(r"</?[a-zA-Z][^<>]*>?|^[^<>]*>", "", value))
        if _SQL.fullmatch(value) or _FORMAT.match(value):
            return True
        if _REGEX.search(value) and re.search(r"""\b(?:r|rf|fr)["']""", line):
            return True
        if _PLACEHOLDER.search(line) and before.endswith("{") and after.startswith("}"):
            return True
        if _RANDOM.fullmatch(value):
            return False
        query = _QUERY.match(value) if before.endswith(("?", "&")) else None
        if query and not secret_name(query[1]):
            return True
        if _STATUS.match(value) and _STATUS_NAME.search(before[-40:]):
            return bool(_CODE.search(line)) and not part
        if _UNIT.fullmatch(value) or _ENCODING.fullmatch(value.strip("\"'")):
            if before.rstrip("\"'").endswith((".encode(", ".decode(", "encoding=")):
                return True
            return not (credentials._NOUN_RE.search(line) or credentials._OBJECT_RE.search(line))
        named = credentials._NOUN_RE.search(before) or credentials._OBJECT_RE.search(before)
        if _ERROR_NAME.fullmatch(bare) and (
            _ERROR_KEY.search(before) or before.endswith(".") or (_CODE.search(line) and not named)
        ):
            return True
        if part:
            return False
        if _CLASS.fullmatch(bare) and not named and re.search(r"[:=(\[|>]\s?$", before):
            return True
        if _DOTTED.fullmatch(bare) and (
            _CODE.search(line) or re.match(r"\s*(?:except|with|assert)\s", before)
        ):
            return True
        if _AWAITED.fullmatch(bare) and re.match(r"[.(\[]", after):
            return True
        if _TYPED.fullmatch(value) and before.rstrip().endswith(":") and _CODE.search(line):
            return True
        if _HEX.fullmatch(value) and _CODE.search(line):
            return True
        if not _CODE.search(line):
            return False
        if _CALL.match(value):
            return True
        if given := _ASSIGN.match(value):  # An expression, or a plain number under a plain name.
            number = re.search(r"=-?(\d[\d_.]*)", value)
            if not number:
                return True
            words = re.sub(r"[_-]+", " ", given["name"])
            if words.endswith("code") and re.fullmatch(r"[1-5]\d\d", number[1]):
                return True
            return not (
                secret_name(given["name"])
                or credentials._NOUN_RE.search(words)
                or (_LOCK.search(words) and re.fullmatch(r"\d{4,8}", number[1]))
            )
        if re.fullmatch(_NAME, bare):
            return bool(
                re.search(r"\b(?:const|var|let|def|class|return)\s+$", before)
                or re.match(r"\s*[(.\[:=]", after)
                or (before.endswith(("(", "=", ", ")) and _REFERENCE.fullmatch(bare))
            )
        return False


__all__ = ["CodeText"]
