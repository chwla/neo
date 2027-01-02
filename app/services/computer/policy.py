"""What Neo may do on the person's computer, and when it must ask first.

One place, used by the permission resolver of the agent (``agent_core/permissions.py``) for
every step before it is taken. The answer is one of the resolver's own risk classes:

- ``computer``: an ordinary step. Asked for once per app and task, or not at all in Auto.
- ``computer_careful``: asked for every single time, in Auto too. Anything that may send,
  delete, buy, install or change a setting, and anything Neo cannot tell.
- ``forbidden``: never, whoever asks.

Names decide, because names are what there is. Where a name says nothing Neo asks.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from app.core.paths import path_key
from app.services.computer import choices
from app.services.computer.screen import Screen
from app.services.rules.safety import HARD_FORBIDDEN


@dataclass(frozen=True)
class Ruling:
    risk: str
    why: str = ""


PLAIN = Ruling("computer")
#: The call makes no sense as it stands. It is let through to fail with an explanation, so
#: that nobody is asked to approve something that cannot happen.
BROKEN = Ruling("read")

#: By the start of the id, or by name.
_SECRETS = (
    "com.apple.keychainaccess", "com.apple.passwords", "com.1password", "com.agilebits",
    "com.bitwarden", "com.lastpass", "com.dashlane", "org.keepassxc", "me.proton.pass",
    "in.sinew.enpass", "com.nordpass", "com.keepersecurity", "com.authy", "com.yubico",
    "com.ledger", "io.trezor", "org.electrum", "com.exodus", "org.gnome.seahorse",
    "org.gnome.world.secrets", "org.gnome.passwordsafe", "org.kde.kwallet",
)
_SECRET_NAMES = re.compile(
    r"\b(1password|bitwarden|lastpass|dashlane|keepass\w*|enpass|nordpass|keeper|roboform|"
    r"keychain|passwords?|authenticator|authy|ledger live|trezor|electrum|exodus|wallet|"
    r"\w*bank(ing)?|seahorse|kwallet\w*)\b", re.I,
)
#: They run whatever is typed into them. Neo has commands of its own, kept in a sandbox.
_COMMANDS = (
    "com.apple.terminal", "com.googlecode.iterm2", "dev.warp", "com.mitchellh.ghostty",
    "net.kovidgoyal.kitty", "org.alacritty", "com.github.wez", "co.zeit.hyper", "org.tabby",
    "com.apple.scripteditor2", "com.apple.automator", "com.apple.shortcuts",
    "terminal:",  # Linux: filed under terminals. Windows: a window that takes commands
    "cmd.exe", "powershell", "pwsh.exe", "wt.exe", "windowsterminal", "microsoft.windowsterminal",
    "microsoft.powershell", "regedit.exe", "mmc.exe", "wscript.exe", "cscript.exe", "mshta.exe",
)
_COMMAND_NAMES = re.compile(
    r"\b(terminal|iterm2?|warp|ghostty|kitty|alacritty|wezterm|konsole|xterm|powershell|"
    r"console|ptyxis|tilix|terminator|guake|yakuake|\w+-?term(inal)?|"
    r"command prompt|cmd|windows terminal|script editor|automator|shortcuts|registry editor|"
    r"regedit)\b|^run$", re.I,
)
#: They ask the person for permission themselves. Neo must not be able to answer for them.
_ASSISTANTS = ("com.anthropic", "com.openai", "app.neo")
_ASSISTANT_NAMES = re.compile(r"^(claude|chatgpt|codex|antigravity|neo( helper)?)$", re.I)
_BROWSERS = re.compile(
    r"\b(safari|chrome|chromium|firefox|brave|edge|arc|opera|vivaldi|duckduckgo|zen|orion|"
    r"tor browser|librewolf|waterfox|epiphany|dia|comet|atlas)\b", re.I,
)
#: Every step in these changes how the computer works, or can run code.
_ALWAYS_CAREFUL = re.compile(
    r"\b(system settings|system preferences|settings|control panel|app store|installer|"
    r"einstellungen|systemsteuerung|r[ée]glages|param[èe]tres|panneau de configuration|"
    r"configuraci[óo]n|panel de control|configura[çc][õo]es|painel de controle|impostazioni|"
    r"pannello di controllo|windows.(security|sicherheit)|device manager|computer management|"
    r"ger[äa]te-manager|task-manager|(s[ée]curit[ée]|seguridad|sicurezza|seguran[çc]a) .*windows|"
    r"microsoft store|activity monitor|task manager|disk utility|migration assistant|"
    r"visual studio|code|cursor|windsurf|zed|xcode|intellij|pycharm|webstorm|goland|"
    r"android studio|sublime text|emacs|vim|jupyter\w*|docker desktop|gnome software|"
    r"synaptic|discover|software|gparted|disks|system monitor|dconf editor|extensions|"
    r"extension manager|timeshift|virtual machine manager|virtualbox|boxes)\b", re.I,
)

#: English, German, French, Spanish, Portuguese and Italian.
_CAREFUL_WORDS = re.compile(
    r"\b("
    r"send|reply|post|publish|share|submit|tweet|forward|invite|call|"
    r"delete|remove|erase|trash|discard|clear|reset|destroy|wipe|empty|uninstall|don.?t save|"
    r"buy|pay|purchase|order|checkout|check out|subscribe|donate|transfer|withdraw|book|"
    r"reserve|bid|trade|sell|install|update|upgrade|download|run|execute|"
    r"allow|authorize|authorise|approve|grant|accept|agree|confirm|continue|proceed|ok|okay|yes|"
    r"sign in|sign up|sign out|log in|log out|login|logout|register|unsubscribe|block|report|"
    r"quit|restart|shut down|log off|replace|overwrite|merge|print|apply|"
    r"turn (on|off)|enable|disable|"
    r"senden|antworten|teilen|l[öo]schen|entfernen|verwerfen|leeren|kaufen|bezahlen|bestellen|"
    r"installieren|aktualisieren|erlauben|zulassen|best[äa]tigen|weiter|anmelden|abmelden|"
    r"beenden|ersetzen|drucken|ver[öo]ffentlichen|[üu]berweisen|ja|"
    r"envoyer|r[ée]pondre|partager|supprimer|effacer|vider|acheter|payer|commander|installer|"
    r"autoriser|accepter|confirmer|continuer|publier|quitter|remplacer|imprimer|oui|"
    r"enviar|responder|compartir|compartilhar|eliminar|borrar|excluir|apagar|vaciar|esvaziar|"
    r"comprar|pagar|instalar|permitir|aceptar|aceitar|confirmar|continuar|publicar|"
    r"salir|sair|reemplazar|substituir|imprimir|s[ií]|sim|"
    r"invia|inviare|rispondi|condividi|elimina|cancella|svuota|compra|acquista|paga|ordina|"
    r"installa|consenti|accetta|conferma|continua|pubblica|esci|sostituisci|stampa"
    r")\b", re.I,
)
#: What a button or menu entry with such a name sends stands in the fields around it. "Reply"
#: is not one: in most apps it only opens the page to write on.
_SENDS = re.compile(
    r"\b(send|post|publish|submit|tweet|senden|ver[öo]ffentlichen|envoyer|publier|enviar|"
    r"publicar|invia|inviare|pubblica)\b", re.I,
)
#: These hand in a form. What it says matters as much as the words of a message.
_HANDS_IN = re.compile(
    r"\b(book|reserve|order|buy|purchase|pay|checkout|check out|subscribe|register|sign up|apply|"
    r"donate|confirm|continue|buchen|reservieren|bestellen|kaufen|bezahlen|best[äa]tigen|weiter|"
    r"r[ée]server|commander|acheter|payer|confirmer|continuer|reservar|pedir|comprar|pagar|"
    r"confirmar|continuar|prenota|ordina|acquista|compra|paga|conferma|continua)\b", re.I,
)
#: Fields that belong to the app or the browser, not to what is sent.
_NOT_SENT = re.compile(
    r"search|address bar|location bar|\bsuch|adressleiste|recherch|buscar|pesquisar|\bcerca", re.I
)
#: Nothing in these can do harm, though one of their buttons is called Clear.
_TOYS = re.compile(
    r"^(calculator|rechner|calculette|calculatrice|calculadora|calcolatrice|chess)$", re.I
)
#: Buttons of a page Neo may press without asking. All others on a page are asked for.
_HARMLESS = re.compile(
    r"^(search|find|go back|back|next|previous|prev|close|cancel|dismiss|more|show more|"
    r"see more|show all|see all|read more|menu|open menu|expand|collapse|play|pause|mute|unmute|"
    r"zoom in|zoom out|filter|filters|sort|sort by|details|help|home|reload|stop|"
    r"not now|no thanks|skip|new tab|bookmarks|history|reject all|"
    r"suchen|zur[üu]ck|abbrechen|schlie[ßs]en|mehr|rechercher|retour|annuler|fermer|"
    r"buscar|atr[áa]s|cancelar|cerrar|pesquisar|voltar|fechar|cerca|indietro|annulla|chiudi)$",
    re.I,
)
_CANCEL = re.compile(r"^(cancel|abbrechen|annuler|cancelar|annulla)$", re.I)
_LATIN = re.compile(r"^[\x20-\u024f\u2000-\u206f\u20a0-\u20bf\u2190-\u27bf\ufe00-\ufe0f]*$")

#: Fields only the person fills in.
_PRIVATE_FIELD = re.compile(
    r"(card ?(number|no\b)|credit card|debit card|\bcvv\b|\bcvc\b|security code|expir(y|ation)|"
    r"\biban\b|account number|routing number|sort code|\bifsc\b|\bupi\b|\bssn\b|social security|"
    r"passport|aadhaar|\bpan (number|card)\b|driver.?s? licen[cs]e|\bpin\b|passcode|password|"
    r"passphrase|one.?time|\botp\b|verification code|recovery (code|phrase)|seed phrase|"
    r"kartennummer|kontonummer|passwort|mot de passe|contrase[ñn]a|senha)", re.I,
)
_MONEY_SITES = re.compile(
    r"(^|\.)(paypal|stripe|wise|revolut|venmo|cash|razorpay|paytm|phonepe|coinbase|binance|"
    r"kraken|robinhood|etrade|fidelity|schwab|vanguard|zerodha|groww|upstox|americanexpress|"
    r"chase|wellsfargo|citi|hsbc|barclays|santander|hdfc\w*|icici\w*|onlinesbi|sbi|axisbank|"
    r"monzo|n26|klarna)\.|bank", re.I,
)
#: Keys that only move around, cancel or undo.
_PLAIN_KEYS = frozenset({
    "escape", "esc", "tab", "shift+tab", "left", "right", "up", "down", "home", "end", "pageup",
    "pagedown", "cmd+a", "cmd+c", "cmd+f", "cmd+z", "cmd+shift+z", "cmd+n", "cmd+t", "cmd+l",
    "ctrl+a", "ctrl+c", "ctrl+f", "ctrl+z", "ctrl+y", "ctrl+n", "ctrl+t", "ctrl+l",
})
_RETURN = frozenset({"return", "enter", "shift+return", "shift+enter"})
#: Here Return ends a line or an entry, and never sends anything.
_WRITING = re.compile(
    r"^(notes|reminders|textedit|stickies|contacts|clock|pages|numbers|"
    r"microsoft (word|excel|onenote)|libreoffice( (writer|calc))?|text editor|gedit|mousepad|"
    r"kate|notepad|wordpad)$", re.I,
)
_WRITING_IDS = frozenset({
    "com.apple.notes", "com.apple.reminders", "com.apple.textedit", "com.apple.stickies",
    "com.apple.addressbook", "com.apple.clock", "com.apple.iwork.pages", "com.apple.iwork.numbers",
})


#: What is written here is kept at once, without a button or a key.
_KEEPING = re.compile(r"^(notes|stickies)$", re.I)
_KEEPING_IDS = frozenset({"com.apple.notes", "com.apple.stickies"})


def keeps_by_itself(screen: Screen) -> bool:
    return not screen.address and bool(
        _KEEPING.match(screen.app) or screen.app_id.casefold() in _KEEPING_IDS
    )


def _return_only_writes(screen: Screen | None, app: str) -> bool:
    """Not while the app asks something: there Return is the button it suggests, such as
    Delete."""

    return (
        screen is not None and app.casefold() in {screen.app.casefold(), screen.app_id.casefold()}
        and screen.open and not screen.question and not screen.address
        and bool(_WRITING.match(screen.app) or screen.app_id.casefold() in _WRITING_IDS)
    )


#: Files that open in an app that shows them. Everything else may do more than that.
_DOCUMENTS = frozenset(
    "txt md rtf pdf doc docx odt pages xls xlsx ods csv tsv numbers ppt pptx odp key epub png "
    "jpg jpeg gif webp heic heif tif tiff bmp svg mp3 m4a wav flac aac ogg mp4 mov m4v mkv avi "
    "webm json xml yaml yml log ics vcf eml".split()
)
_PROGRAMS = frozenset(
    "app command sh bash zsh fish py rb pl js jse vbs vbe wsf ps1 psm1 bat cmd com exe scr pif "
    "msi msix appx reg lnk inf hta jar scpt scptd applescript workflow shortcut terminal tool "
    "desktop appimage run bin action prefpane saver kext mobileconfig webloc url".split()
)


#: Folders that a Mac shows as one thing, and that do something when they are opened.
_BUNDLES = frozenset(
    "app appex action workflow prefpane saver kext scptd bundle plugin pkg mpkg wdgt".split()
)


def is_browser(app: str) -> bool:
    return bool(_BROWSERS.search(app))


def _matches(app_id: str, starts: tuple[str, ...]) -> bool:
    return bool(app_id) and app_id.lower().startswith(starts)


def closed_app(name: str, app_id: str = "") -> str:
    """Why Neo never uses this app, or nothing."""

    if _matches(app_id, _SECRETS) or _SECRET_NAMES.search(name):
        return f"Neo never uses apps for passwords, banking or money, such as {name}."
    if _matches(app_id, _COMMANDS) or _COMMAND_NAMES.search(name):
        return f"Neo does not use {name}, because it can run anything typed into it."
    if _matches(app_id, _ASSISTANTS) or _ASSISTANT_NAMES.search(name.strip()):
        return f"Neo does not use {name}, so that it cannot answer questions meant for you."
    return choices.closed(name=name, app_id=app_id)


def _is_this_computer(host: str) -> bool:
    if host in {"localhost", ""} or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return not address.is_global


def closed_page(address: str | None) -> str:
    """Why Neo never uses this page, or nothing. Its own page is one: it could approve itself."""

    if not address:
        return ""
    try:
        parts = urlsplit(address)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "That is not a web address."
    if parts.scheme in {"http", "https"} and _is_this_computer(host):
        return "Neo does not use pages of this computer or its network, its own included."
    if _MONEY_SITES.search(host):
        return f"Neo never uses pages for banking or payments, such as {host}."
    return choices.closed(host=host)


def closed(screen: Screen) -> str:
    return closed_app(screen.app, screen.app_id) or closed_page(screen.address)


def _is_card(text: str) -> bool:
    for run in re.findall(r"(?:\d[ -]?){13,19}", text):
        digits = [int(c) for c in run if c.isdigit()]
        doubled = [d if i % 2 == 0 else sum(divmod(d * 2, 10))
                   for i, d in enumerate(reversed(digits))]
        if 13 <= len(digits) <= 19 and sum(doubled) % 10 == 0:
            return True
    return False


def _signing_in(screen: Screen) -> bool:
    return any(item["role"] == "password field" for item in screen.controls.values())


def _unclear(name: str) -> str:
    if not name:
        return "This control has no name, so Neo cannot tell what it does."
    if not _LATIN.match(name):
        return "Neo cannot judge what this does from its name."
    if _CAREFUL_WORDS.search(name):
        return f"“{name}” may send, change or remove something."
    return ""


def press(screen: Screen, item: dict[str, Any]) -> Ruling:
    name, role = item["name"], item["role"]
    if role == "password field":
        return Ruling("forbidden", "Only you fill in a password.")
    if _ALWAYS_CAREFUL.search(screen.app):
        return Ruling("computer_careful", f"Steps in {screen.app} can change your computer.")
    if _TOYS.match(screen.app):
        return PLAIN
    if screen.question and not _CANCEL.match(name):
        return Ruling("computer_careful", f"{screen.app} is asking a question only you can answer.")
    if role == "words" and not _HARMLESS.match(name):
        return Ruling("computer_careful", _unclear(name) or (
            f"Neo read “{name}” in the window and cannot be sure what pressing it does."
        ))
    if role in {"text field", "text area", "row", "cell", "tabs"}:
        return PLAIN  # the cursor goes there, or it is chosen
    if _signing_in(screen):
        return Ruling("computer_careful", "This page asks for a password.")
    if screen.address and role != "link" and not _HARMLESS.match(name):
        return Ruling("computer_careful", f"“{name}” is a button of a web page."
                      if name else _unclear(name))
    why = _unclear(name)
    return Ruling("computer_careful", why) if why else PLAIN


def sends(name: str) -> bool:
    """Whether a button, or an entry at the end of a menu's path, sends or posts something."""

    return bool(_SENDS.search(_last(name)))


def hands_in(name: str) -> bool:
    """The same for a form: "Book", "Order", "Send"."""

    return sends(name) or bool(_HANDS_IN.search(_last(name)))


def not_chosen(screen: Screen, did: list[str]) -> list[str]:
    """The lists to choose from on a page that Neo left as the page had them."""

    done = " ".join(did)
    return [
        f"{item['name']}: {item['value']}" for item in screen.controls.values()
        if screen.address and item["role"] == "menu button" and item["name"] and item.get("value")
        and f"“{item['name']}”" not in done
    ]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _same(one: str, other: str) -> bool:
    """Also "guest" and "guests"."""

    short, long = sorted((one, other), key=len)
    return one == other or (
        len(short) > 3 and long.startswith(short) and len(long) < len(short) + 3
    )


def not_as_asked(left: list[str], request: str) -> list[tuple[str, str]]:
    """Of those lists the ones that the request speaks of, where nothing it says stands in them.

    With the words of the request that are meant: ("People: 1", "a table for 4 people on Friday").
    """

    said, found = list(re.finditer(r"\w+", request)), []
    asked = [word.group().casefold() for word in said]
    for one in left:
        name, _, value = one.partition(": ")
        names = [word for word in _words(name) if len(word) > 2]
        values = [word for word in _words(value) if not any(_same(word, own) for own in names)]
        meant = (n for n, word in enumerate(asked) if any(_same(word, own) for own in names))
        at = next(meant, None)
        if at is None or not values or any(word in asked for word in values):
            continue
        first, last = said[max(0, at - 4)], said[min(len(said) - 1, at + 3)]
        found.append((one, " ".join(request[first.start():last.end()].split())))
    return found


def nothing_to_send(screen: Screen) -> str:
    """The field for the text, if the window has one and it is still empty."""

    texts = [item for item in screen.controls.values() if item["role"] == "text area"]
    if not texts or any(str(item.get("value") or "").strip() for item in texts):
        return ""
    return texts[0]["name"] or "the text"


def what_goes(screen: Screen) -> str:
    """What stands in the fields of a window, for the person who is asked whether it may go."""

    lines = []
    for item in screen.controls.values():
        said = " ".join(str(item.get("value") or "").split())
        written = item["role"] == "text area"
        # The tabs of a browser are options too, and the one in use is marked as chosen.
        choice = screen.address and not item.get("selected") and (
            item["role"] == "menu button"
            or (item["role"] in {"checkbox", "option", "switch"} and said == "on")
        )
        if not (item["role"] in {"text field", "text area"} or choice) or not (said or written):
            continue
        if _NOT_SENT.search(item["name"]):
            continue
        name = item["name"].rstrip(": ") or "Text"
        short = f"{said[:300]}…" if len(said) > 300 else said
        if _PRIVATE_FIELD.search(item["name"]) or _is_card(said):
            short = "filled in"  # the question is kept, so it repeats no such number
        lines.append(f"{name}: {short or 'nothing, it is empty'}")
    return "\n".join(lines[:12])


def type_text(
    screen: Screen, item: dict[str, Any], text: str, enter: bool, replaces: bool = False,
    whole: str = "",
) -> Ruling:
    """``replaces``: a text that Neo did not write itself would be gone. ``whole``: all that
    stands there afterwards, because a card number can be written in two pieces."""

    name = item["name"]
    pieces = _is_card(whole) and not _is_card(str(item.get("value") or ""))
    if (
        item["role"] == "password field" or _PRIVATE_FIELD.search(name) or _is_card(text) or pieces
    ):
        return Ruling(
            "forbidden", "Neo never types passwords, codes, card or ID numbers. Only you do."
        )
    if _ALWAYS_CAREFUL.search(screen.app):
        return Ruling("computer_careful", f"Steps in {screen.app} can change your computer.")
    if enter and not (item.get("search") and not screen.address) and not (
        _return_only_writes(screen, screen.app)
    ):
        return Ruling("computer_careful", "Pressing Return after this may send it.")
    if replaces:
        start = " ".join(str(item["value"]).split())[:80]
        return Ruling("computer_careful", f"This writes over what is there now: “{start}”")
    return PLAIN


def _pressed(keys: str) -> str:
    return "+".join(part.strip() for part in keys.lower().replace("command", "cmd").replace(
        "control", "ctrl").split("+"))


def only_moves(keys: str) -> bool:
    return _pressed(keys) in _PLAIN_KEYS


def copies(keys: str) -> bool:
    return _pressed(keys) in {"cmd+c", "ctrl+c"}


def pastes(keys: str) -> bool:
    return _pressed(keys) in {"cmd+v", "ctrl+v"}


def writes(keys: str | None, path: str | None) -> bool:
    """Whether a key or a menu puts something into the field the cursor is in."""

    if keys:
        return _pressed(keys) not in _PLAIN_KEYS | _RETURN
    return bool(_CLIPBOARD.search(_last(path or "")))


def is_it(screen: Screen, kind: str, target: str) -> bool:
    """Whether this is the page or the file that was opened, and not one that was open before."""

    if kind == "file":
        # Its name is a part of the title by itself: "a.txt" is not in "Private plans".
        title, path = (screen.window or "").casefold(), Path(target)
        name = "|".join(re.escape(one.casefold()) for one in (path.name, path.stem))
        dash = r"[-\u2013\u2014]"
        alone = rf"(?:^|\s{dash}\s+|[:*•●]\s*)(?:{name})(?=$|\s+{dash}|\s*[(\[*•●])"
        return bool(re.search(alone, title))
    try:
        asked, shown = urlsplit(target), urlsplit(screen.address or "")
        here, there = (
            (one.hostname or "").lower().removeprefix("www.") for one in (asked, shown)
        )
    except ValueError:
        return False
    return (
        bool(here and there)
        and (here == there or here.endswith(f".{there}") or there.endswith(f".{here}"))
        and unquote(asked.path).rstrip("/") == unquote(shown.path).rstrip("/")
        and set(parse_qsl(asked.query)) <= set(parse_qsl(shown.query))
    )


def key(app: str, keys: str, screen: Screen | None = None) -> Ruling:
    """``screen``: what Neo saw last, which may be another app."""

    if _ALWAYS_CAREFUL.search(app):
        return Ruling("computer_careful", f"Steps in {app} can change your computer.")
    pressed = _pressed(keys)
    if pressed in _PLAIN_KEYS or pressed in _RETURN and _return_only_writes(screen, app):
        return PLAIN
    return Ruling("computer_careful", f"The key {keys} may send, change or remove something.")


def menu(app: str, path: str) -> Ruling:
    if _ALWAYS_CAREFUL.search(app):
        return Ruling("computer_careful", f"Steps in {app} can change your computer.")
    name = _last(path)
    why = _unclear(name)
    if not why and _CLIPBOARD.search(name):  # the same as the keys for it
        why = f"“{name}” puts in what you copied last, or takes something out."
    return Ruling("computer_careful", why) if why else PLAIN


def _last(path: str) -> str:
    return path.replace("›", ">").split(">")[-1].strip()


_CLIPBOARD = re.compile(
    r"^(paste|cut|einf[üu]gen|einsetzen|ausschneiden|coller|couper|pegar|cortar|colar|recortar|"
    r"incolla|taglia)\b", re.I,
)


def open_file(path: Path) -> Ruling:
    names = {path_key(part) for part in path.parts}
    if names & {path_key(name) for name in HARD_FORBIDDEN} or path_key(".ssh") in names:
        return Ruling("forbidden", "Neo does not open files that hold keys or passwords.")
    ending = path.suffix.lower().lstrip(".")
    if path.is_dir() and ending not in _BUNDLES:
        return PLAIN
    if ending in _PROGRAMS or ending in _BUNDLES or not ending:
        return Ruling("forbidden", "Neo does not start programs or scripts this way.")
    if ending not in _DOCUMENTS:
        return Ruling("computer_careful", f"Opening a .{ending} file may do more than show it.")
    return PLAIN


def open_page(address: str) -> Ruling:
    if not re.match(r"https?://[^/\s]+", address, re.I):
        return BROKEN
    why = closed_page(address)
    return Ruling("forbidden", why) if why else PLAIN
