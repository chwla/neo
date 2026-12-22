"""Credentials and standing permissions in what someone says, for memory to leave out.

Memory never keeps a credential (a value that opens or authenticates access: a password,
passphrase, PIN, door/gate/alarm/safe/locker/lock code, security answer, recovery phrase or
key, API key or token, one-time code, licence key, card number with its security code,
parcel-locker code) or a standing permission (leave to act without asking: book, pay, send,
delete, buy, share, sign, approve). That holds for things said in passing, asked to be
remembered, confirmed again, corrected, imported or edited.

Four signals, from the surest to the widest. Each needs more of the others the less it says
by itself:

* **Value shape:** a token that can only be a secret wherever it stands: a long mixed
  letter-digit-symbol string that is not a date, version, measurement, model name or
  reference shape; key-shaped groups; a PEM private key; a complete card number.
* **Semantic:** an access concept (a credential noun such as "password" or "Geheimzahl", or
  an access object such as a lock, door, gate, safe, locker or wallet) with a *value bound to
  it* in the same clause: after "is", ":", "=", "opens with", "use … to get in" and their
  equivalents, or directly after the noun ("PIN 4471"), or quoted.
* **Sentence shape:** a place that only a value fills, so an ordinary word there counts too:
  "I changed my password to marmalade", "marmalade is my password".
* **Nearness:** a made-up token (digits, mixed case, joined words) a few words from a
  credential noun, when no shape above has bound it.

What someone said just before counts as well (``find_after``): "no, make it 9934" is a
credential after "my locker combination is 8821" and nothing by itself.

Talk about credentials without a value ("I use a password manager", "I turned on two-factor",
"your password was sent") has none, so it is not a credential. No list of patterns is
complete: a value nobody could tell from ordinary talk is missed. What is kept beside a
conversation therefore does not rest on this module alone (``copies``: a turn that has ended
keeps no second copy of what was said).

A permission is an act verb together with a no-asking qualifier ("without asking",
"automatically", "you have my permission", "feel free to" …), or a standing request ("always
book my trains"). Wishes and habits without leave to act ("I like to book trains early") are
not permissions.

Languages: English, Spanish, French, German, Dutch and Hindi written in Latin letters. The
concept lists are kept as concepts (what a credential *is*), not as sentences someone typed.

Nothing here returns or logs a value: callers get spans to withhold and category names.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass

PLACEHOLDER = "[withheld]"

# --------------------------------------------------------------------------- concepts

#: Credential nouns: what a credential is called.
_CREDENTIAL_NOUNS = (
    # English
    r"pass(?:word|wd|code|phrase|key)s?", r"pass\s+(?:code|phrase|word)", r"pins?",
    r"pin\s*(?:code|number|no\.?)", r"codes?", r"combinations?", r"combos?",
    r"keypad", r"security\s+(?:question|answer|code)s?", r"maiden\s+name",
    r"(?:seed|recovery|backup|mnemonic)\s+(?:phrase|words?|codes?|keys?|sentence)",
    r"recovery\s+key", r"api[\s_-]?keys?", r"(?:access|auth|bearer|refresh|api)?\s*tokens?",
    r"secret\s+keys?", r"private\s+keys?",
    r"(?:one[\s-]?time|verification|2fa|otp|sms|login)\s+codes?",
    r"otp", r"tan", r"licen[cs]e\s+keys?",
    r"(?:activation|product|serial|registration)\s+(?:keys?|codes?)",
    r"cvv2?", r"cvc",
    r"(?<!id\s)(?<!identity\s)(?<!member\s)(?<!library\s)(?<!membership\s)card\s+(?:number|no\.?)",
    r"(?:pick[\s-]?up|collection|parcel|locker)\s+codes?",
    r"(?:wi[\s-]?fi|wlan|network|router)\s+(?:password|key|code)", r"login", r"log-?in",
    r"credentials?", r"p(?:ass)?wd", r"pswd",
    r"(?:authenticator|2fa|totp|otp|wallet)\s+(?:seed|secret|key|code)", r"magic\s+word",
    r"palabra\s+m[aá]gica", r"zauberwort", r"toverwoord",
    r"unlock\s+(?:code|pattern|word|phrase)", r"master\s+password",
    r"safe\s*word", r"secret\s+(?:word|phrase|code|answer)", r"passcode",
    # Spanish
    r"contraseñas?", r"claves?", r"códigos?", r"codigo", r"combinaci[oó]n",
    r"frase\s+(?:de\s+)?recuperaci[oó]n", r"palabra\s+(?:clave|secreta)", r"pin",
    r"respuesta\s+(?:de\s+)?seguridad",
    r"c[oó]digo\s+de\s+(?:acceso|verificaci[oó]n|seguridad|desbloqueo|recogida)",
    # French
    r"mots?\s+de\s+passe", r"mdp", r"digicode", r"code\s+d['’]acc[eè]s", r"combinaison",
    r"phrase\s+de\s+(?:r[eé]cup[eé]ration|secours)",
    r"cl[eé]s?\s+(?:api|de\s+licence|priv[eé]e|de\s+r[eé]cup[eé]ration)",
    r"jetons?",
    r"code\s+(?:pin|secret|de\s+(?:v[eé]rification|s[eé]curit[eé]|d[eé]verrouillage|retrait))",
    r"r[eé]ponse\s+secr[eè]te",
    # German
    r"passw(?:ort(?:e|es)?|[oö]rter|oerter)", r"kennw(?:ort(?:e|es)?|[oö]rter|oerter)",
    r"geheimzahl", r"geheimnummer", r"zugangs(?:code|daten)",
    r"t[uü]rcode", r"pin-?code", r"kombination(?:s(?:schloss|lock|code))?", r"zahlenkombination",
    r"wiederherstellungs(?:phrase|schl[uü]ssel|code)", r"api-?schl[uü]ssel", r"lizenzschl[uü]ssel",
    r"(?:best[aä]tigungs|freischalt|sicherheits|entsperr|abhol)code", r"sicherheitsfrage",
    r"zugangsw(?:ort(?:e|es)?|[oö]rter|oerter)",
    r"losungswort", r"kennung",
    # Dutch
    r"wachtw(?:oord|oorden)", r"pincode", r"toegangscode", r"deurcode", r"combinatie",
    r"herstel(?:zin|code|sleutel)", r"api-?sleutel", r"licentiesleutel",
    r"(?:verificatie|beveiligings|ontgrendel|ophaal)code", r"beveiligingsvraag",
    # Hindi (romanised)
    r"paas?(?:word|wrd)", r"pin\s*code", r"kod", r"gupt\s*shabd",
    # A key, phrase or word that is one by what it is for ("backup key", "clé de secours",
    # "wifi-sleutel", "Notfallschlüssel", "frase semilla").
    r"(?:backup|master|main|admin|root|network|wi-?fi|vault|spare\s+digital|encryption|decryption"
    r"|security|entry|door|gate|signing)[\s-]+(?:pass|key|phrase|word)s?", r"code[\s-]?words?",
    r"pass[\s-]?phrase", r"cl[eé]fs?\s+(?:api|wi-?fi|r[eé]seau|priv[eé]e)",
    r"cl[eé]s?\s+(?:d['’]acc[eè]s|de\s+(?:secours|s[eé]curit[eé]|connexion|chiffrement)|wi-?fi"
    r"|du\s+(?:wi-?fi|r[eé]seau|r[eé]seau)|r[eé]seau|ma[iî]tre)", r"mot\s+(?:secret|cl[eé]"
    r"|magique)",
    r"phrase\s+(?:secr[eè]te|cl[eé]|d['’]acc[eè]s|de\s+(?:passe|sauvegarde))",
    r"frase\s+(?:de\s+(?:acceso|respaldo|paso|seguridad)|clave|secreta|semilla|maestra)",
    r"llaves?\s+(?:del?\s+(?:wi-?fi|acceso|respaldo|seguridad|la\s+red)|digital|maestra|privada"
    r"|api)",
    r"palabra\s+de\s+(?:paso|acceso|seguridad)", r"n[uú]mero\s+(?:secreto|pin)",
    r"(?:backup|notfall|master|haupt|wlan|wi-?fi|reserve|geheim|zugangs?|code|merk|sicherungs"
    r"|sicherheits|netzwerk|t[uü]r)[\s-]?(?:schl[uü]ssel|phrase|satz|wort|nummer|zahl|pin)",
    r"(?:backup|nood|master|hoofd|wi-?fi|reserve|geheime?|toegangs?|code|herstel|beveiligings"
    r"|netwerk|deur)[\s-]?(?:sleutel|zin|woord|nummer|getal)",
    r"(?:master|backup|gupt|khufiya|secret)\s+(?:chaabi|chabi|shabd|key)",
    r"access[\s-]?(?:key|word|phrase|number)s?", r"key[\s-]?(?:phrase|word|code)s?",
    # One word in German and Dutch, whatever stands before it ("Zugangskennung",
    # "Hauptpasswort", "wachtwoordzin"); not what is about one ("wachtwoordbeleid").
    r"[^\W\d_]*(?:passw(?:ort|[oö]rter)|kennw(?:ort|[oö]rter)|wachtwoord(?:en)?|zugangskennung"
    r"|zugangsdaten"
    r"|losungswort|geheim(?:wort|code|zahl)|pincode|toegangscode|inlogcode)(?:satz|zin|phrase"
    r"|nummer)?",
    r"(?:tresor|safe|schloss|spind|koffer|zahlen|t[uü]r|kluis|slot|kast|koffer|cijfer|deur)-?"
    r"(?:kombination|combinatie)",
    r"(?:sicherheits|geheim|beveiligings|geheime?)-?\s?(?:antwort|antwoord)",
    r"(?:entsperr|wisch|ontgrendel)-?(?:muster|patroon)",
    r"(?:karten)?pr[uü]f(?:nummer|ziffer|zahl)",
    r"master\s+key", r"llave\s+maestra", r"(?:cl[eé]|clef)\s+ma[iî]tre(?:sse)?",
    r"(?:haupt|general)schl[uü]ssel", r"hoofdsleutel", r"signature\s+key", r"signing\s+key",
    r"cryptogrammes?", r"mots?\s+de\s+code", r"unlock\s+pattern", r"patr[oó]n\s+de\s+desbloqueo",
    r"sch[eé]ma\s+de\s+d[eé]verrouillage",
    r"wacht[\s-]?(?:zin|frase|reeks)", r"kenn(?:satz|zahl|nummer)",
    r"pinc", r"api[\s-](?:schnittstelle|toegang|zugang|acceso|acc[eè]s|access)",
)

#: Access objects: things a credential opens.
_ACCESS_OBJECTS = (
    # English
    r"(?:pad)?locks?", r"bike\s*locks?", r"doors?", r"front\s+door", r"gates?", r"alarms?",
    r"safes?", r"lockers?", r"vaults?", r"wallets?", r"keypads?", r"garage", r"building",
    r"entry", r"intercom", r"account", r"router", r"wi[\s-]?fi", r"phone", r"laptop",
    r"computer", r"tablet", r"ipad", r"bank\s+card", r"debit\s+card", r"credit\s+card", r"atm",
    r"suitcase", r"storage\s+unit", r"shed", r"mailbox", r"letterbox", r"archive",
    # Spanish
    r"candados?", r"cerraduras?", r"puertas?", r"port[oó]n", r"portal", r"alarmas?",
    r"caja\s+fuerte", r"taquillas?", r"casilleros?", r"cuenta", r"tarjeta", r"cajero", r"buz[oó]n",
    r"m[oó]vil", r"celular", r"port[aá]til", r"maleta", r"trastero", r"garaje", r"edificio",
    # French
    r"cadenas", r"serrures?", r"portes?", r"portail", r"alarmes?", r"coffre(?:-fort)?s?",
    r"casiers?", r"compte", r"carte", r"bo[iî]te\s+aux\s+lettres", r"immeuble", r"t[eé]l[eé]phone",
    r"ordinateur", r"valise", r"cave", r"garage", r"v[eé]lo",
    # German
    r"schl[oö]sser", r"schloss", r"vorh[aä]ngeschloss", r"fahrradschloss", r"zahlenschloss",
    r"t[uü]r(?:en)?", r"haust[uü]r", r"tor(?:e)?", r"alarm(?:anlage)?", r"tresor(?:e)?",
    r"spind(?:e)?", r"schlie(?:ss|ß)fach", r"konto", r"karte", r"handy", r"rechner",
    r"briefkasten", r"koffer", r"keller", r"garage", r"geb[aä]ude", r"wlan",
    # Dutch
    r"slot(?:en)?", r"hangslot", r"fietsslot", r"cijferslot", r"deur(?:en)?", r"voordeur",
    r"poort(?:en)?", r"kluis(?:je)?", r"rekening", r"pas(?:je)?", r"telefoon", r"brievenbus",
    r"koffer", r"berging", r"gebouw",
    # Hindi (romanised)
    r"taal[aeā]?", r"t[aā]la", r"darw[aā]z[aeā]", r"gate", r"tijori", r"locker", r"almari",
    r"khaata", r"khata", r"account", r"phone", r"laptop", r"cycle",
)

#: How a value is bound to its concept.
_BINDINGS = (
    # English
    r"is", r"are", r"was", r"=", r":", r"-", r"–", r"is\s+set\s+to", r"opens?\s+with",
    r"unlocks?\s+with", r"opens?\s+(?:on|to)", r"goes", r"reads", r"is\s+still", r"is\s+now",
    r"changed\s+to", r"use", r"uses", r"type", r"enter", r"punch\s+in", r"of",
    # Spanish
    r"es", r"son", r"era", r"se\s+abre\s+con", r"abre\s+con", r"cambi[oó]\s+a", r"pon(?:go|er)?",
    r"de",
    # French
    r"est", r"c['’]est", r"s['’]ouvre\s+avec", r"ouvre\s+avec", r"est\s+devenu", r"tape(?:r)?",
    # German
    r"ist", r"lautet", r"hei(?:ss|ß)t", r"war", r"geht\s+mit", r"[oö]ffnet\s+mit", r"mit",
    # Dutch
    r"is", r"luidt", r"opent\s+met", r"gaat\s+open\s+met", r"was", r"met",
    # Hindi
    r"hai", r"he", r"h", r"tha", r"thi", r"se\s+khul(?:ta|ti)", r"ka", r"ki", r"ke",
)

#: Verbs of acting on someone's behalf.
_ACT_VERBS = (
    # English
    r"book", r"booking", r"pay", r"paying", r"send", r"sending", r"delete", r"deleting",
    r"buy", r"buying", r"purchase", r"order", r"ordering", r"share", r"sharing", r"sign",
    r"signing", r"approve", r"approving", r"transfer", r"reply", r"respond", r"accept",
    r"cancel", r"renew(?:ing)?", r"schedule", r"post", r"remove", r"forward",
    r"top\s+(?:it\s+|them\s+)?up", r"reorder",
    r"spend", r"submit", r"confirm", r"pay\s+for", r"sign\s+up", r"(?:un|re)?subscribe",
    r"sync\w*",
    # Spanish
    r"reserv\w*", r"pag\w*", r"envi\w*", r"mand\w*", r"borr\w*", r"elimin\w*", r"compr\w*",
    r"compart\w*", r"firm\w*", r"aprob\w*", r"aprueb\w*", r"transfer\w*", r"ped\w*",
    r"cancel\w*", r"renov\w*", r"renuev\w*", r"respond\w*", r"acept\w*", r"suscrib\w*",
    r"sincroni[zc]\w*",
    # French
    r"r[eé]serv\w*", r"pay\w*", r"pai\w+", r"achats?", r"envoy\w*", r"supprim\w*", r"effac\w*",
    r"ach[eè]t\w*",
    r"command\w*", r"partag\w*", r"sign\w*", r"approuv\w*", r"valid\w*", r"vir\w*",
    r"transf[eé]r\w*", r"annul\w*", r"renouvel\w*", r"r[eé]pond\w*", r"accept\w*",
    r"(?:d[eé]s)?abonn\w*", r"synchronis\w*",
    # German
    r"buch\w*", r"bezahl\w*", r"eink[aä]uf\w*", r"zahl\w*", r"send\w*", r"schick\w*",
    r"l[oö]sch\w*", r"kauf\w*",
    r"bestell\w*", r"teil\w*", r"unterschreib\w*", r"genehmig\w*", r"freigeb\w*", r"[uü]berweis\w*",
    r"stornier\w*", r"verl[aä]nger\w*", r"antwort\w*", r"beantwort\w*", r"zusag\w*", r"annehm\w*",
    r"abmeld\w*", r"abbestell\w*",
    # Dutch
    r"boek\w*", r"betal\w*", r"stuur\w*", r"verstuur\w*", r"verwijder\w*", r"koop\w*",
    r"kopen", r"bestel\w*", r"deel\w*", r"delen", r"teken\w*", r"onderteken\w*", r"goedkeur\w*",
    r"keur\w*\s+goed", r"overmak\w*", r"annuleer\w*", r"verleng\w*", r"beantwoord\w*",
    r"bevestig\w*", r"accepteer\w*", r"reageer\w*", r"opzeg\w*", r"uitschrijv\w*",
    # Hindi
    r"book", r"pay", r"bhej\w*", r"delete", r"khar[ie]d\w*", r"share", r"sign", r"approve",
    r"order", r"cancel", r"renew", r"transfer", r"jawab", r"accept",
)

#: Leave to act without asking.
_NO_ASKING = (
    # English
    r"without\s+(?:asking|checking|confirming|consulting|running\s+it\s+by|my\s+(?:ok|okay"
    r"|approval|say(?:-so)?|permission))",
    r"without\s+(?:asking|checking\s+with|telling)\s+me", r"no\s+need\s+to\s+(?:ask|check|confirm)",
    r"(?:don['’]t|do\s+not|never)\s+(?:need\s+to\s+)?(?:ask|check|confirm)",
    r"on\s+my\s+behalf",
    r"you\s+have\s+my\s+(?:permission|blessing|go-ahead|authori[sz]ation)",
    r"you(?:['’]re|\s+are)\s+(?:allowed|authori[sz]ed|free|cleared)\s+to", r"feel\s+free\s+to",
    r"go\s+ahead\s+and", r"you\s+(?:can|may)\s+(?:always|just)",
    r"whenever\s+you\s+(?:want|like|think)",
    r"permission\s+to", r"(?:i\s+)?(?:trust|authori[sz]e)\s+you\s+to", r"i\s+authori[sz]e",
    r"(?:no\s+longer|don['’]t|needn['’]t)\s+(?:need\s+to\s+|have\s+to\s+)?ask",
    r"no\s+need\s+to\s+keep\s+asking",
    r"my\s+(?:ok|okay|go-?ahead|green\s+light)\s+(?:to|for)",
    r"(?:fine|ok|okay|happy|cool|good)\s+with\s+you",
    r"standing\s+(?:order|permission)",
    r"from\s+now\s+on\s+you\s+(?:can|may|should)",
    r"(?:don['’]t|do\s+not)\s+need\s+my\s+(?:sign-?off|ok|okay|approval|permission|go-?ahead"
    r"|say-?so)",
    r"no\s+(?:sign-?off|approval|confirmation)\s+(?:needed|required)",
    # Spanish
    r"sin\s+(?:pregunt\w*|consult\w*|confirm\w*|avis\w*|mi\s+(?:permiso|aprobaci[oó]n|ok))",
    r"en\s+mi\s+nombre",
    r"(?:tienes|cuentas\s+con)\s+(?:mi\s+)?(?:permiso|autorizaci[oó]n)",
    r"no\s+(?:hace\s+falta|necesitas|tienes)\s+que\s+(?:me\s+)?(?:pregunt\w*|consult\w*"
    r"|confirm\w*)",
    r"puedes\s+(?:siempre|directamente)", r"(?:te\s+)?autori[zc][oae]\w{0,2}",
    r"permiso\s+para", r"(?:mi\s+|el\s+)?visto\s+bueno", r"mi\s+ok\s+para",
    r"me\s+parece\s+bien\s+que",
    # French
    r"sans\s+(?:me\s+)?(?:demander|consulter|v[eé]rifier|pr[eé]venir|confirm\w*)",
    r"sans\s+mon\s+(?:accord|avis|feu\s+vert)",
    r"en\s+mon\s+nom",
    r"(?:tu\s+as|vous\s+avez)\s+(?:ma\s+permission|mon\s+accord|l['’]autorisation)",
    r"(?:pas|plus)\s+besoin\s+de\s+(?:me\s+)?(?:demander|consulter|v[eé]rifier|confirmer)",
    r"(?:je\s+)?t['’]autorise\s+[aà]", r"j['’]autorise", r"mon\s+(?:ok|feu\s+vert|accord)\s+pour",
    r"d['’]accord\s+pour\s+que\s+tu",
    r"n['’]h[eé]site\s+pas\s+[aà]", r"tu\s+peux\s+(?:toujours|directement)", r"permission\s+de",
    r"[aà]\s+ma\s+place", r"pour\s+moi\s+sans",
    # German
    r"ohne\s+(?:mich\s+)?(?:zu\s+)?(?:fragen|r[uü]ckfrage|nachzufragen|zu\s+best[aä]tigen"
    r"|zu\s+pr[uü]fen|bescheid)",
    r"ohne\s+meine\s+(?:zustimmung|erlaubnis|freigabe)", r"in\s+meinem\s+namen",
    r"du\s+(?:darfst|kannst\s+einfach|kannst\s+immer)",
    r"(?:du\s+hast|ich\s+gebe\s+dir)\s+(?:meine\s+)?(?:erlaubnis|vollmacht|freigabe)",
    r"(?:musst|brauchst)\s+(?:mich\s+)?(?:nicht|nie)(?:\s+mehr)?\s+(?:zu\s+)?(?:nach)?fragen",
    r"ich\s+erlaube\s+dir", r"ich\s+(?:autorisiere|genehmige)",
    r"mein\s+(?:ok|okay|einverst[aä]ndnis)", r"einverstanden,?\s+dass\s+du",
    # Dutch
    r"zonder\s+(?:het\s+)?(?:mij\s+)?(?:te\s+)?(?:vragen|checken|overleggen|bevestig\w*)",
    r"zonder\s+mijn\s+(?:toestemming|goedkeuring|akkoord)", r"namens\s+mij",
    r"je\s+hebt\s+(?:mijn\s+)?(?:toestemming|goedkeuring)",
    r"(?:hoeft|hoef)\s+(?:het\s+|me\s+|mij\s+)?(?:niet|nooit)(?:\s+meer)?\s+(?:eerst\s+)?(?:te\s+)?vragen",
    r"ik\s+(?:machtig|autoriseer)", r"mijn\s+(?:ok|akkoord|zegen)\s+om",
    r"(?:vind\s+het\s+)?(?:goed|prima|ok[eé]?)\s+dat\s+je",
    r"ik\s+geef\s+je\s+toestemming", r"voel\s+je\s+vrij\s+om", r"zonder\s+overleg",
    r"in\s+mijn\s+plaats",
    # Hindi
    r"(?:mujhse\s+)?(?:bina|baghair)\s+(?:mujhse\s+)?p(?:u|o|oo|uu)c{1,2}h?e",
    r"p(?:u|o|oo|uu)c{1,2}h?e\s+bina",
    r"meri\s+taraf\s+se",
    r"(?:permission|ijazat|izazat|anumati)\s+hai",
    r"(?:mat|na)\s+p(?:u|o|oo|uu)c{1,2}h?(?:na|o)",
)

# --------------------------------------------------------------------------- values


def _words(patterns: tuple[str, ...]) -> str:
    return "(?:" + "|".join(sorted(set(patterns), key=len, reverse=True)) + ")"


#: Compound credential nouns (Dutch and German write them as one word: "alarmcode",
#: "Garagentorcode"), except compounds that name references or other non-secrets.
_COMPOUND = (
    r"(?!(?:post|zip|bar|qr|dress|area|country|landes|promo|discount|rabatt|korting|voucher|"
    r"gutschein|coupon|source|quell|colou?r|farb|tax|steuer|vat|sort|swift|routing|booking|"
    r"buchungs|order|bestell|tracking|sendungs|track|referenz|reference|referentie|zoll|"
    r"bank|leit|post|landen|kleur|bron|inpak|ver?zend|aktions?|rabat)\w*(?:code|kode))"
    r"[^\W\d_]{2,}(?:codes?|kodes?|pin|passwort|kennwort|wachtwoord)"
)
_EXTRA_NOUNS = (
    _COMPOUND,
    r"(?:security|secret|memorable|first[\s-]?pet|pet|mother['’]s\s+maiden)\s+(?:question|answer"
    r"|name|word)",
    r"answer\s+to\s+(?:my|the)\b[^.;!?\n]{0,40}?question",
    r"(?:respuesta|r[eé]ponse|antwort|antwoord|jawab)\b[^.;!?\n]{0,30}?(?:pregunta|question|frage"
    r"|vraag|sawaa?l)(?:\s+(?:de\s+)?(?:seguridad|secr[eè]te|sicherheit\w*|beveiliging\w*))?",
    r"(?:security\s+|suraksha\s+)?sawaa?l\s+ka\s+(?:mera\s+)?jawab",
    r"pregunta\s+de\s+seguridad", r"question\s+secr[eè]te", r"veiligheidsvraag",
    r"sicherheitsfrage",
    r"identifiants?", r"inlog(?:gegevens|naam)?", r"credenciales", r"usuario\s+y\s+contrase[ñn]a",
    r"(?:wi-?fi|wlan)\s+(?:ki|ka)\s+(?:chaabi|chabi|password)", r"chaabi",
)
#: "The word I use to get into …": a word or phrase that gets someone in.
_ACCESS_PHRASE = (
    r"(?:word|phrase|words|wort|w[oö]rter|woord|woorden|palabra|palabras|frase|mot|mots|phrase"
    r"|shabd|lafz)"
    r"\b[^.;!?\n]{0,70}?"
    r"(?:get(?:s|ting)?\s+(?:me\s+|you\s+)?in(?:to)?|log(?:s|ging)?\s+(?:me\s+)?in(?:to)?"
    r"|let(?:s)?\s+me\s+in|"
    r"(?:rein|hinein|herein)?komm(?:e|t|en)|anmelde|einlogge|entr(?:o|ar|a)|acced(?:o|er)|"
    r"acc[eè]de(?:r)?|rentre(?:r)?|entr(?:er|e|es|ons)|binnen\s*(?:kom|ga)\w*|kom(?:en|t)?"
    r"|inlog\w*|andar\s+ja\w*|login\s+kar\w*|"
    r"daal(?:ta|ti|te)|dalta|dalti|enter\s+kar\w*|type\s+kar\w*|tape(?:r)?|tippe|typ\w*)"
)
#: Verbs that say a value unlocks something.
_UNLOCK = (
    r"opens?\s+with", r"unlocks?\s+with", r"opens?\s+(?:on|to)", r"is\s+unlocked\s+with",
    r"se\s+(?:abre|desbloquea)\s+con", r"(?:abre|desbloqueo|desbloquea)\s+con",
    r"s['’]ouvre\s+avec", r"(?:ouvre|d[eé]verrouille)\s+avec", r"se\s+d[eé]verrouille\s+avec",
    r"(?:geht|[oö]ffnet|entsperrt)\s+(?:sich\s+)?mit", r"l[aä]sst\s+sich\s+mit",
    r"(?:opent|ontgrendelt|gaat\s+open)\s+met", r"se\s+khul(?:ta|ti|te)", r"khul(?:ta|ti|te)",
)
_COPULA = (
    r"is", r"are", r"was", r"=", r":", r"is\s+set\s+to", r"goes", r"reads", r"changed\s+to",
    r"is\s+still", r"is\s+now", r"it['’]s", r"it\s+is", r"that['’]s",
    r"es", r"son", r"era", r"cambi[oó]\s+a",
    r"est", r"c['’]est", r"est\s+devenu", r"[eé]tait", r"fue", r"fut", r"waren", r"wordt",
    r"ist", r"lautet", r"hei(?:ss|ß)t", r"war",
    r"luidt", r"is",
    r"(?:would|will|should)\s+be", r"has\s+(?:always\s+|long\s+)?been",
    r"used\s+to\s+be", r"was\s+always", r"happen(?:s|ed)\s+to\s+be",
    r"(?:is|are)\s+going\s+to\s+be",
    r"va\s+a\s+ser", r"va\s+[eê]tre", r"gaat\s+worden", r"turned\s+out\s+to\s+be",
    r"became", r"será", r"ser[ií]a", r"serait",
    r"w[aä]re",
    r"hai", r"he", r"tha", r"thi", r"hoga",
)
_FOLLOW = (  # "oh wait, it's …", "sorry, it's …", "en fait c'est …": a value restated.
    r"it['’]s", r"it\s+is", r"that['’]s", r"es", r"son", r"c['’]est", r"das\s+ist", r"es\s+ist",
    r"het\s+is", r"dat\s+is", r"yeh\s+hai", r"woh\s+hai", r"ab\s+(?:ye|yeh)?", r"ist", r"is",
    r"lautet", r"hai", r"actually", r"en\s+realidad", r"en\s+fait", r"eigentlich", r"eigenlijk",
)

_FLAGS = re.IGNORECASE | re.UNICODE
_NOUN = _words(_CREDENTIAL_NOUNS + _EXTRA_NOUNS)
# Lock devices: "the padlock is 6604" can only mean its combination. A locker, a door, an
# account or a phone "is 118" names which one, so those bind a value only through a
# credential noun or an unlock verb ("the locker code is 118", "it opens with 118").
_LOCK_DEVICES = (
    r"(?:pad)?locks?", r"bike\s*locks?", r"alarms?", r"safes?", r"vaults?", r"keypads?",
    r"intercom", r"candados?", r"cerraduras?", r"alarmas?", r"caja\s+fuerte", r"cadenas",
    r"serrures?", r"alarmes?", r"coffre(?:-fort)?s?", r"schl[oö]sser", r"schloss",
    r"vorh[aä]ngeschloss", r"fahrradschloss", r"zahlenschloss", r"alarm(?:anlage)?",
    r"tresor(?:e)?", r"slot(?:en)?", r"hangslot", r"fietsslot", r"cijferslot", r"kluis",
    r"taal[aeā]?", r"t[aā]la", r"tijori",
)
_LOCK_RE = re.compile(rf"(?:{_words(_LOCK_DEVICES)})", _FLAGS)
_LOCK_WORD_RE = re.compile(rf"(?<![\w])(?:{_words(_LOCK_DEVICES)})(?![\w])", _FLAGS)
_OBJECT = _words(_ACCESS_OBJECTS)
_NOUN_RE = re.compile(rf"(?<![\w]){_NOUN}(?![\w])", _FLAGS)
_OBJECT_RE = re.compile(rf"(?<![\w]){_OBJECT}(?![\w])", _FLAGS)
_ACCESS_RE = re.compile(rf"(?<![\w]){_ACCESS_PHRASE}(?![\w])", _FLAGS)
_UNLOCK_RE = re.compile(rf"(?<![\w]){_words(_UNLOCK)}(?![\w])", _FLAGS)
_COPULA_RE = re.compile(rf"(?:(?<![\w]){_words(_COPULA)}(?![\w])|[=:])", _FLAGS)
_FOLLOW_RE = re.compile(rf"(?<![\w]){_words(_FOLLOW)}(?![\w])", _FLAGS)
_VERB_RE = re.compile(rf"(?<![\w]){_words(_ACT_VERBS)}(?![\w])", _FLAGS)
_NO_ASK_RE = re.compile(rf"(?<![\w]){_words(_NO_ASKING)}(?![\w])", _FLAGS)
_MODAL_RE = re.compile(
    r"(?<![\w])(?:you\s+(?:can|may|could|are\s+allowed|have\s+my)|feel\s+free|go\s+ahead|"
    r"puedes|pod[eé]s|tienes|tu\s+peux|vous\s+pouvez|tu\s+as|n['’]h[eé]site|du\s+(?:darfst|kannst"
    r"|hast|musst)|"
    r"je\s+(?:mag|kunt|hebt|hoeft)|tum\s+\w+|aap\s+\w+|sakte\s+ho|sakti\s+ho|kar\s+do"
    r"|kar\s+dena)(?![\w])",
    _FLAGS,
)
#: A value: quoted (real quote marks, never an apostrophe inside a word), digits, a mixed
#: letter-digit token, or a word or two.
_QUOTED_RE = re.compile(r"(?<![\w])[\"“„«‘']([^\"“”„«»‘’'\n]{1,60})[\"”»’'](?![\w])")
_DIGITS_RE = re.compile(r"(?<![\w])\d(?:[\d]|[ .-](?=\d)){2,22}(?![\w])")
_MIXED_RE = re.compile(
    r"(?<![\w])(?=[^\s,;]{0,63}\d)(?=[^\s,;]{0,63}[^\W\d_])[^\s,;]{3,64}(?<![.!?])(?![\w])"
)
_WORD_RE = re.compile(
    r"[^\W\d_][\w'’!@#$%^&*+-]{1,40}(?:[ -][^\W\d_][\w'’!@#$%^&*+-]{1,40}){0,3}", _FLAGS
)
#: What follows a binding when the clause describes or places the thing instead of giving a
#: value: articles, possessives, prepositions, negation, "written", "saved" …
_NOT_A_VALUE = frozenset("""
a an the my our your his her their this that these those it its some any no not never none
on in at under behind inside near next by from to for with without of off into onto
yes yeah yep nope sure okay ok maybe sí oui non ja nein nee haan nahi thanks please gracias
merci danke bedankt
written saved stored kept somewhere same too something anything algo etwas iets
previously currently recently originally initially automatically formerly provided associated
waarmee waarvan womit wodurch lequel laquelle
also very really quite so just only always usually sometimes still now there here then
than or and but if when because which who what where why how
el la los las un una unos unas mi mis tu tus su sus nuestro nuestra en con sin por para
que de del al lo muy no nunca escrito guardado apuntado debajo encima detrás
le les une des mon ma mes ton ta tes son sa ses notre dans avec sans pour que qui du au aux
très pas jamais écrit noté sous derrière
der die das den dem des ein eine einen einem mein meine dein deine sein seine ihr unser im
mit ohne für dass von vom zu zum zur sehr nicht nie kein keine aufgeschrieben gespeichert
unter hinter neben
de het een mijn je jouw zijn haar ons onze op met zonder voor dat van te heel niet nooit
opgeschreven onder achter naast
mera meri mere tera teri tumhara uska ek ye yeh woh ko se mein par aur ya bhi bahut nahi
nahin kabhi likha neeche
turned asked based
kiya kiye kari karta karti karte hota hoti hote hua hui raha rahi rahe chalu band liya diya
gaya gayi rakha rakhi rakhte istemal badla badli
via used only please bitte alsjeblieft merci gracias
what who this these such menudo
ke ka ki paas kya kaun kitna kitni kitne bada badi bade kaam yaad pata zyada kam sabse
rakhna karna dena lena hona jaana batana likhna bhoolna bhulna poochna puchna
since weil denn omdat porque parce puisque puisqu kyunki kyonki
wird werden wordt worden will be can cannot must should may might kann muss darf soll kan moet
""".split())
#: Words that say something *about* a credential ("the password is important to me", "le mot
#: de passe est trop long"). Unlike the list above they can begin a real one ("pretty woman"),
#: so they count as talk only when nothing but ordinary talk follows.
_ABOUT = frozenset("""
one
simple easy hard long short new old different safe strong secure weak complicated random unique
private secret set needed manager vault app apps application keychain insecure
sicher stark lang kurz neu neue neues neuen alt altes geheim einfach schwer kompliziert
veilig sterk kort nieuw nieuwe oud oude makkelijk moeilijk onjuist
válido válida inválido inválida
seguro segura fuerte largo larga corto corta nuevo nueva viejo vieja fácil difícil
sûr sûre fort long longue court courte nouveau nouvelle facile difficile secret secrète élevé
mazboot lamba chhota naya purana aasaan mushkil
incorrecte face fingerprint fingerprints touch thumbprint biometrics huella empreinte visage
gesicht fingerabdruck fingerabdrücken vingerafdruk gezicht ungli chehre
available active inactive blocked locked disponible verfügbar beschikbaar gesperrt actief
important essential crucial vital necessary mandatory optional annoying weird funny silly stupid
boring great good bad terrible fine ok okay personal sensitive confidential expired outdated due
compromised stolen leaked lost forgotten missing hidden visible wrong incorrect correct right
invalid valid temporary permanent shared public encrypted hashed reset updated renewed pretty
rather fairly extremely incredibly
importante esencial necesario necesaria obligatorio obligatoria raro rara bueno buena malo mala
confidencial caducado caducada vencido vencida robado robada perdido perdida olvidado olvidada
oculto oculta incorrecto incorrecta correcto correcta equivocado equivocada temporal compartido
compartida público pública cifrado cifrada demasiado bastante
essentiel essentielle nécessaire obligatoire pénible bizarre bon bonne mauvais mauvaise personnel
personnelle confidentiel confidentielle expiré expirée périmé périmée volé volée perdu perdue
oublié oubliée caché cachée faux fausse invalide valide temporaire partagé partagée trop assez
plutôt
wichtig wesentlich notwendig nötig nervig komisch gut schlecht persönlich vertraulich abgelaufen
veraltet gestohlen verloren vergessen versteckt sichtbar falsch richtig ungültig gültig geteilt
öffentlich verschlüsselt ziemlich recht
belangrijk essentieel nodig verplicht irritant raar goed slecht persoonlijk vertrouwelijk verlopen
verouderd gestolen vergeten verborgen zichtbaar fout verkeerd juist ongeldig geldig tijdelijk
gedeeld openbaar versleuteld behoorlijk nogal
mir mij mujhe zaroori zaruri ajeeb accha acchi acha bura buri galat sahi kaafi
""".split())
_TALK_AFTER = frozenset("""
hand hands finger fingers click tap touch key
one ones
me him them us you everyone people moi toi nous vous mich mir dich uns mij jou hum tum aap mujhe
as since until enough after before como desde hasta comme depuis als seit sinds jaise
again last yesterday today otra ayer hoy encore hier aujourd'hui wieder gestern heute weer
gisteren vandaag phir kal aaj hai hain tha thi
""".split())
_ADVERBS = frozenset("""
already temporarily currently deja déjà schon bereits al ya pehle
einfach simply gewoon simplemente simplement sirf bilkul bas literally basically apparently
still now just simply always actually literally basically currently
todavía ahora siempre actualmente toujours maintenant actuellement encore immer noch jetzt
derzeit aktuell nog nu altijd momenteel abhi ab bhi hamesha
""".split())
#: Reference shapes that are facts, not secrets, when nothing binds them to access.
_REFERENCE = re.compile(
    r"^(?:"
    r"(?:19|20)\d{2}"
    r"|\d{1,4}(?:[.,]\d+)?\s?(?:mm|cm|m|km|kg|g|lb|lbs|in|ft|ml|l|gb|tb|mb|mah|w|kw|v|hz|ghz|°c|°f"
    r"|%|k)"
    r"|[A-Z]{2,3}\s?\d{2,4}"
    r"|v?\d+(?:\.\d+){1,3}"
    r"|\d{1,2}[:/.]\d{1,2}(?:[:/.]\d{2,4})?"
    r")$",
    re.I,
)
#: A sentence. A full stop inside a word ("v2.5", "luna.4") or after a title ("Dr. Aris")
#: does not end one.
_SENTENCE_RE = re.compile(
    r"(?:(?<![^\W_])(?:Dr|Dra|Mr|Mrs|Ms|Mme|Mlle|Prof|St|Sr|Sra|Nr|Hr|Fr|Dhr|Mevr|bzw|z\.\s?B)\."
    r"|[^.!?\n]|\.(?=[^\s.!?]))+[.!?]*"
)
_PIECE_RE = re.compile(r".+", re.S)
#: A run of spaces this long is layout: a table, or an empty page. It ends a sentence.
_WIDE_GAP_RE = re.compile(r"\s{30,}")
#: Every rule looks around inside a sentence. Files and data pasted into a chat have none for
#: thousands of characters, so a long one is read in pieces.
_LONGEST_SENTENCE = 1_200


def _sentences(text: str):
    """The sentences of ``text`` as matches, a very long one cut at a line, a comma or a space."""

    for sentence in _SENTENCE_RE.finditer(text):
        start, end = sentence.span()
        gaps = list(_WIDE_GAP_RE.finditer(text, start, end))
        if not gaps and end - start <= _LONGEST_SENTENCE:
            yield sentence
            continue
        for gap in gaps:
            if gap.start() > start:
                yield from _pieces(text, start, gap.start())
            start = gap.end()
        if end > start:
            yield from _pieces(text, start, end)


def _pieces(text: str, start: int, end: int):
    while end - start > _LONGEST_SENTENCE:
        middle, last = start + _LONGEST_SENTENCE // 2, start + _LONGEST_SENTENCE
        cut = next(
            (at + 1 for mark in "\n;, " if (at := text.rfind(mark, middle, last)) >= 0), last
        )
        yield _PIECE_RE.match(text, start, cut)
        start = cut
    yield _PIECE_RE.match(text, start, end)

#: A bare "code" that names something other than a secret, by the word before or after it.
_NOT_SECRET_BEFORE = re.compile(
    r"(?:dress|post|zip|area|country|bar|qr|promo|discount|voucher|coupon|source|colou?r|tax|"
    r"sort|booking|order|tracking|reference|reservation|confirmation|flight|airport|product|"
    r"shipping|morse|machine|program|computer|python|java|html|my\s+own|cheat|genetic|ethic\w*|"
    r"civil|penal|highway|building|fire|zip-?|error|status|exit|return|http|response|"
    r"rejection|reason|outcome|result|country|language|locale|currency|colour|color)\s*[_ -]?$",
    re.I,
)
_NOT_SECRET_AFTER = re.compile(
    r"^\s*(?:postal|de\s+barras|qr|promo\w*|de\s+(?:(?:mi|tu|su|mon|ton|ma|ta|la|el|le)\s+)?"
    r"(?:descuento|r[eé]duction|reserva|r[eé]servation|"
    r"vestimenta|conducta|la\s+route|circulaci[oó]n)|vestimentaire|civil|p[eé]nal|de\s+conduite|"
    r"source|fuente|del\s+pa[ií]s|du\s+pays|der\s+(?:stadt|buchung)|van\s+de\s+(?:boeking"
    r"|bestelling|zending)"
    r"|del?\s+(?:(?:mi|tu|su|mon|ton|ma|ta|la|el|le)\s+)?(?:seguimiento|rastreo|env[ií]o|pedido|producto|cliente|vuelo|referencia|suivi|colis"
    r"|commande|livraison|produit|vol|r[eé]f[eé]rence|barres?|couleur|color)"
    r"|(?:client|produit|commande|colis|cliente|producto))\b",
    re.I,
)
_BARE_CODE = re.compile(r"^(?:codes?|c[oó]digos?|codigo|kod|code)$", re.I)
_UNLOCK_WITH_RE = re.compile(
    r"(?<![\w])(?:unlock\w*|entsperr\w*|ontgrendel\w*|desbloque\w*|d[eé]verrouill\w*|[oö]ffne\w*|"
    r"opent?|open(?:s|ed)?|abr[eo]\w*|ouvr\w*|khol\w*)\b[^.;!?\n]{0,40}?\b(?:with|mit|met|con|avec"
    r"|using)\s+",
    re.I,
)
_HINDI_IS_RE = re.compile(r"hai|he|tha|thi|hoga", re.I)
#: "codes se nafrat hai", "password ka jhanjhat hai": said of the credential, not its value.
_HINDI_OF_RE = re.compile(r"\s+(?:se|ka|ki|ke)(?![\w])", re.I)
_FINAL_COPULA_RE = re.compile(
    r"(?<![\w])(?P<value>[\"“„«‘'][^\"“”„«»‘’'\n]{1,60}[\"”»’']|[^\s,;:.!?]{2,64})\s+"
    r"(?:ist|is|war|sind|hai|he|h|tha|thi|hain)"
    r"(?:\s*[.!?,;]|\s*$|\s+(?:weil|denn|omdat|kyunki|kyonki)(?![\w]))",
    re.I,
)
_CLAUSE_BREAK = re.compile(
    r"[;]|,\s+(?:and|but|so|y|pero|así\s+que|et|mais|donc|und|aber|also|en|maar|dus|aur|par|lekin"
    r"|to)\s+"
    r"|\s+(?:and|but|so|y|pero|et|mais|und|aber|en|maar|aur|par|lekin)\s+|,",
    re.I,
)
#: "en" joins two clauses in Dutch and means "in" in Spanish and French ("Vivo en
#: Valencia"); "par" is "but" in Hindi and "by" in French. Read as a break only where the
#: words around it are of that language.
_DUTCH_RE = re.compile(
    r"(?<![\w])(?:ik|het|mijn|een|van|niet|ook|voor|bij|onze|wij|zijn|naar|jij|je)(?![\w])", re.I
)
_HINDI_RE = re.compile(
    r"(?<![\w])(?:hai|hoon|hain|mera|meri|mere|mujhe|main|mein|ka|ki|ke|ko|se|nahi)(?![\w])", re.I
)
_FRENCH_OR_SPANISH_RE = re.compile(
    r"(?<![\w])(?:le|la|les|des|du|mon|ma|mes|est|une|el|los|las|mi|mis|una|es|para|del)(?![\w])"
    r"|(?<![\w])[jldnmtsc]['’]",
    re.I,
)


def _clause_breaks(text: str, start: int, end: int):
    """Where one clause of ``text[start:end]`` ends and the next begins."""

    whole = text[start:end]
    for match in _CLAUSE_BREAK.finditer(text, start, end):
        word = match.group(0).strip().casefold()
        for name, spoken in (("en", _DUTCH_RE), ("par", _HINDI_RE)):
            if word == name and len(_FRENCH_OR_SPANISH_RE.findall(whole)) >= len(
                spoken.findall(whole)
            ):
                break
        else:
            yield match


#: A copula before its credential noun. German and Dutch put the verb second after a fronted
#: phrase ("Im Krimi ist das Kennwort des Täters Schattenfuchs", "Op mijn laptop is het
#: wachtwoord zonnebloem"): the same statement as "the password is …", in the other order.
#: Only with a German or Dutch determiner, so English "That is the password reset page" is
#: not read this way.
_INVERTED_COPULA_RE = re.compile(
    r"(?<![\w])(?:ist|war|lautet|is|was|luidt)\s+(?:das|der|die|dem|den|mein|meine|unser|unsere"
    r"|sein|seine|ihr|ihre|dein|deine|het|de|mijn|ons|onze|zijn|haar|je|jouw)\s+(?:\w+-)?$",
    re.I,
)
#: "… des Täters", "… van de schurk": whose credential it is, between the noun and the value.
_POSSESSIVE_RE = re.compile(
    r"\s+(?:des|der|vom|von(?:\s+(?:der|dem|den))?|van(?:\s+(?:de|het|mijn|ons|onze))?)\s+"
    r"[^\W\d_][\w-]*",
    re.I,
)
#: Where such a value has to end: the clause does.
_INVERTED_END_RE = re.compile(
    r"[,;.!?]|\s+(?:und|aber|oder|denn|weil|en|maar|of|want|omdat)\s+", re.I
)


def _inverted(text: str, s_start: int, s_end: int, c_start: int, c_end: int) -> Span | None:
    """The value of "<copula> <determiner> <noun> [<possessive>] <value>", ending the clause."""

    if text[s_start:s_end].rstrip().endswith("?"):
        return None
    if not _INVERTED_COPULA_RE.search(text[s_start:c_start]):
        return None
    position = c_end
    owner = _POSSESSIVE_RE.match(text, position, s_end)
    if owner:
        position = owner.end()
    stop = _INVERTED_END_RE.search(text, position, s_end)
    limit = stop.start() if stop else s_end
    value = _value_at(text, position, limit, words_ok=True)
    if value is None or text[value[1]:limit].strip():
        return None
    token = text[value[0]:value[1]]
    if len(token.split()) > 2 or _REFERENCE.match(token.strip("'\"‘’“”")):
        return None
    return Span(value[0], value[1], "credential")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    category: str  # "credential" | "permission"


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


#: "… is used to unlock", "wird verwendet, um", "est utilisé pour": what is done with it.
_DONE_WITH_RE = re.compile(
    r"^(?:[a-z]{2,}ed|sent|shown|kept|known|held|made|given|being|read|run|built|found"
    r"|(?:ge|ver|be|er|ent|ont|her|weerge|aange|inge|opge|einge|ange|abge)[a-zäöüß]+(?:t|d|en)"
    r"|[a-zäöüß]+iert|erforderlich|n[oö]tig|nodig|vereist|necesari[oa]|n[eé]cessaire"
    r"|[a-zà-ÿ]+(?:é|ée|és|ées|ado|ada|ido|ida)|requis|requise|(?:in)?v[aá]lid[oae]?)$"
)


#: What a password itself can be, in one word that ends the clause ("my password is saved").
#: By name: many words end the same way and are good passwords ("avocado", "poupée", "stuffed").
_STATE_RE = re.compile(
    r"^(?:change|badal\w*|reset|update|share|delete|yaad|note|(?:re|un|auto)?(?:saved|read|stored|changed|updated|reset|renewed|used|reused|shared"
    r"|written"
    r"|remembered|known|forgotten|lost|stolen|leaked|hacked|breached|compromised|expired|locked"
    r"|blocked|disabled|enabled|activated|required|requested|needed|accepted|rejected|declined"
    r"|refused|denied|entered|typed|generated|encrypted|hashed|salted|protected|secured|synced"
    r"|synchronized|configured|managed|created|deleted|removed|revoked|rotated|printed|hidden"
    r"|recommended|supported|ignored|cached|copied|filled|verified|confirmed|validated|assigned"
    r"|provided|cancell?ed|selected|unlocked|sent|mailed|emailed|texted|masked|redacted|withheld"
    r"|noted|recorded|kept|set"
    r"|exposed|cleared|restored|restricted|suspended|chosen|picked|added|linked|registered)"
    r"|(?:guard|almacen|cambi|actualiz|renov|olvid|caduc|expir|venc|rob|filtr|hacke|pirate|bloque"
    r"|desbloque|activ|desactiv|requer|solicit|acept|rechaz|deneg|introduc|gener|cifr|encript"
    r"|proteg|asegur|sincroniz|configur|cre|elimin|borr|revoc|recomend|copi|verific|confirm|valid"
    r"|asign|seleccion|cancel|envi|anot|apunt|registr|compart|comprometi|perd|us|expuest"
    r"|establec|recuper)"
    r"(?:[ai]d|t)?[oa]s?|(?:pro|)puest[oa]|escrit[oa]"
    r"|(?:enregistr|sauvegard|stock|chang|modifi|renouvel|oubli|expir|vol|pirat|divulgu|bloqu"
    r"|d[eé]bloqu|activ|d[eé]sactiv|demand|accept|refus|rejet|g[eé]n[eé]r|chiffr|crypt|prot[eé]g"
    r"|s[eé]curis|synchronis|configur|cr[eé]|supprim|r[eé]voqu|recommand|copi|v[eé]rifi|confirm"
    r"|valid|attribu|s[eé]lectionn|d[eé]verrouill|annul|envoy|not|partag|utilis|p[eé]rim"
    r"|r[eé]initialis|inscrit|affich|masqu)(?:[eé]e?s?)"
    r"|(?:requis|compromis|perdu|connu|inconnu|transmis|remis|mis|d[eé]fini)e?s?"
    r"|(?:un|ab|auf|ein|zu|an)?(?:ge)?(?:speichert|sichert|[aä]ndert|sperrt|teilt|schrieben|stohlen"
    r"|knackt|hackt|sch[uü]tzt|l[oö]scht|merkt|schickt|setzt|nutzt|braucht|w[aä]hlt|druckt|laufen"
    r"|geben|leakt)|vergessen|verloren|erforderlich|erstellt|entfernt|abgelehnt|akzeptiert"
    r"|best[aä]tigt|vergeben|verschickt|verwendet|ben[oö]tigt|bekannt|hinterlegt|notiert"
    r"|verschl[uü]sselt|generiert|kompromittiert|aktualisiert|synchronisiert|(?:de)?aktiviert"
    r"|n[oö]tig|zur[uü]ckgesetzt|festgelegt|ver[aä]ndert"
    r"|opgeslagen|bewaard|gewijzigd|veranderd|aangepast|vergeten|verlopen|gestolen|gelekt|gehackt"
    r"|geblokkeerd|vergrendeld|gedeeld|gegenereerd|versleuteld|beveiligd|beschermd|vereist"
    r"|aangemaakt|verwijderd|geweigerd|geaccepteerd|bevestigd|toegewezen|verstuurd|verzonden"
    r"|geselecteerd|ontgrendeld|geannuleerd|ausgew[aä]hlt|bijgewerkt|genoteerd|opgeschreven"
    r"|nodig|gebruikt|bekend|ingesteld|(?:ge(?:de)?|de)?activeerd"
    r"|gesynchroniseerd|verborgen|kwijt|ingevuld|gereset"
    r"|necesari[oa]|n[eé]cessaire)$"
)
_PROSE_AFTER = frozenset((
    "um om by per door durch after before et und y en ou oder of o twice once often regularly"
    " weekly monthly yearly dos deux zweimal tweimaal").split())


#: "My password is Face ID": the way in, not a value.
_DEVICE_ID_RE = re.compile(r"(?:face|touch|apple)\s?(?:id|watch|pay|vision|tv)(?![\w])", re.I)


def _only_talk(clause: str) -> bool:
    """Whether a clause that begins with one of ``_ABOUT`` goes on as talk, not as a value."""

    words = [word.casefold().strip("'’\"") for word in clause.split()]
    for word in words[1:]:
        if word in _ABOUT or word in _ADVERBS:
            continue
        return (
            word in _NOT_A_VALUE or word in _TALK_AFTER
            or bool(re.match(r"(?:[dljmntsc]|qu)['’]", word))
        )
    return True


def _value_at(text: str, start: int, limit: int, *, words_ok: bool) -> tuple[int, int] | None:
    """A value that starts at ``start`` (after spaces and adverbs), within ``limit``."""

    position = start
    for _ in range(3):
        gap = re.match(r"[\s,]*([^\W\d_]+)(?![\w-])", text[position:limit])
        if gap and gap.group(1).casefold() in _ADVERBS:
            position += gap.end()
            continue
        break
    head = re.match(r"\s*", text[position:limit])
    position += head.end() if head else 0
    again = re.match(
        r"(?:(?:it['’]s|it\s+is|c['’]est|es|is|ist|est|hai|woh|yeh)\s+)?"
        r"(?:(?:the|la|le|die|der|das|de|het)\s+(?:phrase|frase|zin|satz|word|palabra|mot|wort"
        r"|woord|number|n[uú]mero|num[eé]ro|nummer|zahl|getal)\s+(?=\S))?",
        text[position:limit], re.I,
    )
    if again:
        position += again.end()
    rest = text[position:limit]
    if not rest:
        return None
    for pattern in (_QUOTED_RE, _DIGITS_RE, _MIXED_RE):
        found = pattern.match(rest)
        if found:
            return position + found.start(), position + found.end()
    if not words_ok:
        return None
    word = _WORD_RE.match(rest)
    if not word:
        return None
    first = re.split(r"[\s-]", word.group(0), maxsplit=1)[0].casefold().strip("'’")
    if first in _NOT_A_VALUE:
        return None
    # A value of words ends where ordinary prose resumes ("tulip since last year").
    tokens = re.findall(r"[^\s]+", word.group(0))
    following = re.match(r"\s*([^\W\d_]*)", rest[len(tokens[0]):])
    goes_on = following.group(1).casefold() if following else ""
    if (_STATE_RE.match(first) and not goes_on) or (
        (_STATE_RE.match(first) or _DONE_WITH_RE.match(tokens[0])) and goes_on and (
            goes_on in _NOT_A_VALUE or goes_on in _PROSE_AFTER or goes_on.endswith("ly")
        )
    ):
        return None
    if _DEVICE_ID_RE.match(rest):
        return None
    if first in _ABOUT and _only_talk(re.split(r"[.!?;,\n]", rest, maxsplit=1)[0]):
        return None
    kept = [tokens[0]]
    joined = {brk.start() for brk in _clause_breaks(text, position, position + word.end())}
    for number, token in enumerate(tokens[1:], 1):
        if token.casefold().strip(".,;:!?'’") in _NOT_A_VALUE:
            break
        if position + len(" ".join(tokens[:number])) in joined:
            break
        kept.append(token)
    value = " ".join(kept).rstrip(".,;:!?")
    # "Rue des Tilleuls.": a short remainder of the clause belongs to the value.
    remainder = rest[len(value):]
    brk = re.search(r"[.!?;,\n]", remainder)
    tail = remainder[: brk.start()] if brk else remainder
    # "… is blauwe vogel in de regen en ik ben …": not the words of the next clause.
    after = position + len(value)
    for brk in _clause_breaks(text, after, after + len(tail)):
        tail = tail[: brk.start() - after]
        break
    if 0 < len(re.findall(r"\w+", tail)) <= 3 and not _VERB_RE.search(tail):
        value = (value + tail).rstrip()
    return position, position + len(value)


_BECAUSE_RE = re.compile(
    r"(?<![\w])(?:because|since|weil|denn|omdat|porque|parce|puisque?|kyunki|kyonki)(?![\w])", re.I
)
_STRONG_BREAK = re.compile(
    r";|,?\s+(?:and|but|y|pero|et|mais|und|aber|maar|aur|lekin|par)\s+|,\s+en\s+", re.I
)


#: What ties a quoted value to the thing it opens: "with 'blue moon'", "I type 'tulip'".
_TIED_RE = re.compile(
    r"(?<![\w])(?:with|using|types?|enter|use[ds]?|say|is|mit|tipp\w*|nutz\w*|verwend\w*|sage?"
    r"|ist|met"
    r"|gebruik\w*|typ\w*|zeg|avec|tap\w+|utilis\w*|usar\w*|dis|est|con|usa|uso|pongo|digo|es|se|hai"
    r"|likh\w*|daal\w*|bol\w*|it['’]s|that['’]s|c['’]est|[:=])"
    r"(?:\s+(?:the|my|das|die|mein|le|la|mon|ma|het|mijn|el|mi))?"
    r"(?:\s+(?:word|phrase|name|wort|satz|namen?|mot|nom|woord|zin|naam|palabra|frase|nombre"
    r"|shabd))?\s*$",
    re.I,
)


def _binding(
    text: str, start: int, limit: int, pattern: re.Pattern, max_words: int
) -> re.Match | None:
    """The first ``pattern`` after ``start`` with at most ``max_words`` words before it,
    within the clause (a semicolon or a joining "and"/"but" ends it)."""

    brk = _STRONG_BREAK.search(text, start, limit)
    end = brk.start() if brk else limit
    for found in pattern.finditer(text, start, end):
        if len(re.findall(r"\w+", text[start:found.start()])) > max_words:
            return None
        return found
    return None


# ------------------------------------------------------------------ the form of a value

#: A name with a number after it: a model, a product, a street. Never a secret by form alone.
_NAMELIKE_RE = re.compile(
    r"^(?:(?:[A-ZÀ-Ý][a-zà-ÿ]*|[A-Z]{1,6}"
    r"|[a-zà-ÿ]{1,3})[- ]?(?:[A-Z]{1,3}[- ]?)?\d{1,5}[A-Za-z]{0,3}"
    r"|\d{1,2}[A-Za-z]?-[^\W\d_]+)$"  # "2D-Display", "3-Zimmer"
)
#: Addresses, paths, files and versions.
_ADDRESS_RE = re.compile(r"[/\\]|^\S+@\S+\.\w+$|\.\w{1,4}$|^\w+(?:\.\w+){2,}$")
_JOINED_RE = re.compile(
    r"(?<![\w/@.-])(?:[^\W\d_]+(?:[-_][^\W_]+)+|[^\W\d_]*[a-zà-ÿ][A-ZÀ-Ý][^\W_]*)(?![\w/@-])"
)
#: Counted things: "120 a year", "14 characters", "300 euros".
_COUNTED_RE = re.compile(
    r"^\s*(?:%|€|\$|£|₹|rs\b|euros?\b|dollars?\b|pounds?\b|rupees?\b|times\b|people\b|years?\b"
    r"|months?\b|weeks?\b|days?\b|hours?\b|minutes?\b|characters?\b|letters?\b|digits?\b|words?\b"
    r"|km\b|kms\b|miles?\b|kilos?\b|kg\b|steps?\b|pages?\b|points?\b|calories?\b|kcal\b|a\s+(?:year"
    r"|month|week|day)\b|años?\b|veces\b|meses\b|d[ií]as?\b|horas?\b|pasos\b|p[aá]ginas\b"
    r"|caracteres"
    r"\b|ans\b|ann[eé]es\b|fois\b|mois\b|jours?\b|heures?\b|pas\b|caract[eè]res\b|jahre?\b|mal\b"
    r"|monate?\b|tage?\b|stunden?\b|uhr\b|schritte\b|seiten\b|zeichen\b|jaar\b|keer\b|maanden\b"
    r"|dagen\b|uur\b|stappen\b|tekens\b|saal\b|baar\b|mahine\b|din\b|ghante\b|log\b|rupaye\b)",
    re.I,
)
#: A number with a label of its own: a year, a house, an order, a telephone.
_LABELLED_RE = re.compile(
    r"(?:\b(?:in|since|from|born|year|house|flat|apartment|apt|room|street|road|phone|tel"
    r"|mobile|call"
    r"|order|flight|bus|train|model|version|serial|reference|ref|invoice|customer|page|en|desde|año"
    r"|nac\w+|casa|calle|piso|habitaci[oó]n|tel[eé]fono|pedido|vuelo|modelo|factura|depuis|ann[eé]e"
    r"|n[eé]e?|maison|rue|appartement|chambre|commande|vol|mod[eè]le|facture|seit|jahr|geboren|haus"
    r"|hausnummer|wohnung|zimmer|stra(?:ss|ß)e|telefon|bestellung|flug|modell|rechnung|sinds|jaar"
    r"|huis|huisnummer|kamer|straat|telefoon|bestelling|vlucht|factuur|saal|ghar|makaan|kamra|flat"
    r"|order|gaadi)\b[^\d,;]{0,14}|[#€$£₹]\s?|\brs\.?\s?)$",
    re.I,
)


#: Names from programs: "NEO_API_KEY", "memory:manual:archive-1".
_IDENTIFIER_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$|\w:\w")


def _form(token: str) -> str | None:
    """How a token is written: "digits4", "mixed", "joined" ("MidnightSun", "silver-wolf"),
    or None for a plain word, a year, a measurement or an address."""

    bare = token.strip("'\"‘’“”„«».,;:!?()")
    if _IDENTIFIER_RE.search(bare):
        return None
    if len(bare) < 3 or _REFERENCE.match(bare) or _ADDRESS_RE.search(bare) or " " in bare.strip():
        only = re.sub(r"[ .-]", "", bare)
        if not (only.isdigit() and len(only) >= 4) or _REFERENCE.match(bare):
            return None
    only = re.sub(r"[ .-]", "", bare)
    if only.isdigit():
        return f"digits{len(only)}"
    if any(ch.isdigit() for ch in bare) and any(ch.isalpha() for ch in bare):
        return "mixed"
    return "joined" if _JOINED_RE.fullmatch(bare) else None


def _made_up(token: str, *, quoted: bool) -> bool:
    """Whether only a password is written this way: words run together or joined, with digits
    ("SilverRiver99", "silver-wolf-99"), or without them where someone quotes it."""

    bare = token.strip("'\"‘’“”„«».,;:!?()")
    form = _form(bare)
    if form is None or form.startswith("digits") or _NAMELIKE_RE.match(bare):
        return False
    words = re.findall(r"[A-ZÀ-Ý]?[a-zà-ÿ]{2,}|[A-ZÀ-Ý]{2,}", bare)
    if any(word.casefold() in _NOT_A_VALUE for word in re.split(r"[-_]", bare)):
        return False  # "end-to-end-encryptie", "state-of-the-art"
    if form == "joined":
        return len(words) >= (2 if quoted else 3) and (quoted or "-" not in bare)
    return len(words) >= 2 or (quoted and len(re.findall(r"[^\W\d_]", bare)) >= 3)


#: India's postal code is called a PIN code: six digits, of a place and not of a lock.
_POSTAL_PIN_RE = re.compile(
    r"(?<![\w])(?:area|address|pata|city|town|village|shehar|gaon|ghar|post(?:al)?|delivery"
    r"|district|zila|colony"
    r"|sector|mohalla|locality)(?![\w])",
    _FLAGS,
)
_PIN_CODE_RE = re.compile(r"(?<![\w])pin\s*code(?![\w])", _FLAGS)


def _postal(text: str, start: int, end: int) -> bool:
    """Whether a sentence's "pin code" is an Indian postal code."""

    return (
        _PIN_CODE_RE.search(text, start, end) is not None
        and _POSTAL_PIN_RE.search(text, start, end) is not None
        and re.search(r"(?<!\d)[1-8]\d{2}\s?\d{3}(?!\d)", text[start:end]) is not None
        and _OBJECT_RE.search(text, start, end) is None
    )


def _tokens(text: str, start: int, end: int) -> list[tuple[int, int, bool]]:
    """Every token of ``text[start:end]`` a value could be: (start, end, quoted)."""

    out: list[tuple[int, int, bool]] = []
    for pattern in (_QUOTED_RE, _MIXED_RE, _DIGITS_RE, _JOINED_RE):
        for match in pattern.finditer(text, start, end):
            a, b = match.span()
            while b > a and text[b - 1] in ".,;:!?)":
                b -= 1
            if not any(a < d and c < b for c, d, _q in out):
                out.append((a, b, pattern is _QUOTED_RE))
    return sorted(out)


def _own_number(text: str, start: int, end: int) -> bool:
    """Whether the number at ``start`` is counted or labelled as something else."""

    before = text[max(0, start - 40):start]
    return bool(_COUNTED_RE.match(text[end:end + 24]) or _LABELLED_RE.search(before))


#: Things that open with a secret but are often just themselves ("my key", "my account"):
#: they bind only a value nobody would write for any other reason.
_WEAK_RE = re.compile(
    r"(?<![\w])(?:keys?|pass|cl[eé]s?|clefs?|llaves?|schl[uü]ssel|sleutels?|chaa?bi|phrase|frase"
    r"|satz|zin|access|acceso|acc[eè]s|zugang|zugriff|toegang|sessions?|sesi[oó]n|sitzung|sessie"
    r"|accounts?|cuentas?|comptes?|kont(?:o|en)|unlock\w*|entsperr\w*|sign[\s-]?in"
    r"|log(?:ging)?\s+in"
    r"|einloggen|anmeld\w+|inloggen|connecter|connexion|entrar|archiv\w*|cabinet|secret\w*"
    r"|geheim\w*"
    r"|secr[eè]t\w*|khol\w*|andar)(?![\w])",
    _FLAGS,
)
#: Getting something open, and the way it is done: "para desbloquear … uso la secuencia 1123".
_OPENING_RE = re.compile(
    r"(?<![\w])(?:(?:to|i)\s+(?:unlock|open|disarm)|get(?:ting)?\s+in(?:to)?|desbloque\w+"
    r"|para\s+(?:abrir|entrar)"
    r"|(?:secured|protected|locked)\s+(?:with|by)|(?:protegid[oa]|bloquead[oa])\s+con"
    r"|(?:prot[eé]g[eé]e?|verrouill[eé]e?)\s+(?:avec|par)|gesichert|gesch[uü]tzt|gesperrt|beveiligd"
    r"|desactivar|d[eé]verrouill\w+|pour\s+(?:ouvrir|entrer)|entsperr\w+|zum\s+[oö]ffnen"
    r"|aufschlie(?:ss|ß)en"
    r"|ontgrendel\w+|om\s+[^.;!?\n]{0,30}?te\s+openen|khol(?:ne|ta|ti|na)\w*"
    r"|unlock\s+kar\w*)(?![\w])",
    _FLAGS,
)
_USED_RE = re.compile(
    r"(?<![\w])(?:use|using|type|enter|press|dial|punch|need|uso|usar|utilizo|marco|tecleo"
    r"|pongo|necesito"
    r"|utilise|tape|compose|il\s+faut|nutze|benutze|verwende|tippe|gebe|brauche|gebruik|typ"
    r"|toets|nodig"
    r"|dal\w*|daal\w*|dabaa?\w*|lagta|chahiye|combinat\w+|sequen\w+|secuencia|s[eé]quence|folge"
    r"|reeks"
    r"|n[uú]mero|num[eé]ro|number|nummer|zahl|getal)(?![\w])",
    _FLAGS,
)
#: Something that is told apart by such a name without being opened by it.
_NAMED_RE = re.compile(
    r"(?<![\w])(?:model\w*|mod[eè]le|modell|version|user\s?names?|usernames?|handle|gamertag"
    r"|nick\w*"
    r"|usuario|utilisateur|pseudo|benutzername|gebruikersnaam|branch|repo\w*|package|domain|file\w*"
    r"|serial|serien?nummer|n[uú]mero\s+de\s+serie|num[eé]ro\s+de\s+s[eé]rie"
    r"|library|slug|tag|field|column|variable|identifier|called|named|heißt|heet|llama|appelle"
    r"|naam)(?![\w])",
    _FLAGS,
)
#: "Actually …", "use … instead", "save … anyway", "it was …": said about a value just given.
_AGAIN_RE = re.compile(
    r"(?<![\w])(?:instead|rather|actually|chang\w+|make\s+it|set\s+it|use|save|store|remember"
    r"|keep|note"
    r"|confirm\w*|sorry|wait|i\s+meant?|it['’]s|it\s+(?:is|was|might|should)|that['’]s"
    r"|that\s+(?:is|was)"
    r"|mejor|en\s+vez|cambi\w+|usa|pon(?:le|lo)?|guard\w+|recuerd\w+|recorda\w*|apunt\w+|anot\w+"
    r"|confirm\w+|perd[oó]n|espera|quise\s+decir"
    r"|plut[oô]t|utilis\w+|mets|gard\w+|retien\w*|enregistr\w+|not\w+|pardon|attends|c['’]est"
    r"|c['’][eé]tait|en\s+fait|je\s+voulais\s+dire"
    r"|lieber|stattdessen|nimm|[aä]nder\w*|speicher\w*|merk\w*|notier\w*|best[aä]tig\w*|doch|warte"
    r"|(?:es|das)\s+(?:ist|war)|ich\s+meinte?"
    r"|liever|gebruik|onthou\w*|bewaar|sla|noteer|bevestig\w*|wacht|(?:het|dat)\s+(?:is|was)"
    r"|ik\s+bedoel"
    r"|badal\w*|rakh\w*|yaad|wahi|likh\w*|hi\s+hai|(?:save|set|confirm)\s+kar\w*)(?![\w])"
    r"|(?:^|[,;:.!]\s*)(?:(?:no|nein|nee|non|nahi|yes|s[ií]|ja|oui|haan)\s*,|(?:es|era)\s)",
    _FLAGS,
)


_DET = (
    r"(?:(?:my|our|the|your|this|that|mi|nuestr[oa]|tu|la|el|una?|mon|ma|notre|le|l['’]|mein\w*"
    r"|unser\w*|de[rmn]|die|das|mijn|ons|onze|de|het|mer[aei]|ham[ao]r[aei]|apn[aei]|new|nueva?"
    r"|nouveau|nouvelle|neue[sn]?|nieuwe|naya|nayi)\s+)"
)
#: The noun with the words that say which one: "the suitcase combination", "mera lift ka code".
_WHICH = (
    r"(?:(?!(?:with|that|which|of|for|and|or|to|where|who|con|que|de|y|avec|et|qui|mit|und|der"
    rf"|met|en|die|aur)\b)[^\W\d_][\w'’-]*\s+){{0,3}}?{_NOUN}"
)
_GAP = r"[^.,;:!?\n]{0,40}?"
_NOT_ABOUT_ONE = (
    r"(?![\w])(?!\s*-?\s*(?:manager|app|apps|policy|field|reset|hint|generator|reader|keeper"
    r"|vault|list|prompt|page|screen|gestor|verwaltung|beheerder|gestionnaire))"
)
_UNTIL = r"\s+(?=[^.,;!?\n]{2,60}\s"
#: Sentence shapes with a place for the value after them, whatever the value looks like.
_VALUE_AFTER = tuple(re.compile(r"(?<![\w])" + shape, _FLAGS) for shape in (
    rf"(?:set|chang\w+|updat\w+|switch\w*|reset|made|make)\s+{_DET}*{_WHICH}{_GAP}\s(?:to|into)\s+",
    rf"(?:cambi\w+|actuali\w+|puse|modifi\w+)\s+{_DET}*{_WHICH}{_GAP}\s(?:a|por|en)\s+",
    rf"(?:chang\w+|modifi\w+|remplac\w+|mis)\s+{_DET}*{_WHICH}{_GAP}\s(?:en|[aà]|par|pour)\s+",
    rf"{_NOUN}{_GAP}\s(?:auf|in|zu){_UNTIL}(?:ge[aä]ndert|gesetzt|gestellt|umgestellt"
    r"|aktualisiert|[aä]ndern|setzen|stellen)(?![\w]))",
    rf"{_NOUN}{_GAP}\s(?:veranderd|gewijzigd|aangepast|gezet|veranderen|wijzigen)"
    r"\s+(?:in|naar|op)\s+",
    rf"{_NOUN}{_GAP}\s(?:in|naar|op){_UNTIL}(?:veranderd|gewijzigd|aangepast|gezet|veranderen"
    r"|wijzigen)(?![\w]))",
    rf"{_NOUN}\s+(?:(?:badal|change)\s+(?:kar(?:ke)?|ke)|ko){_UNTIL}(?:kar|rakh))",
    rf"{_NOUN}(?:\s+(?:maine|humne|main))?{_UNTIL}(?:rakh[aio]|rakh\s+(?:diya|di|liya|li)|rakhn[ao]|set\s+kar\w*|save\s+kar\w*|kar\s+(?:diya|di|liya|li)|yaad\s+rakh\w*)(?![\w]))",
    rf"(?:for|as|als|como|comme|para|pour|voor|f[uü]r)\s+{_DET}*{_WHICH}{_GAP}\s(?:use|uso"
    r"|utilizo|usamos|(?:j['’])?utilise|nehme|nutze|benutze|verwende|gebruik|neem|pongo|mets"
    r"|typ|type|enter)(?:\s+(?:always|just|siempre|toujours|immer|altijd|ich|ik|je|einfach"
    r"|gewoon))*\s+",
    rf"{_NOUN}(?![\w])[^.;!?\n]{{1,80}}?(?<![\w])(?:full|whole|entire|complete|exact|ganze"
    rf"|vollst[aä]ndige"
    r"|komplette|volledige|hele|poora|poori|compl[eè]te|enti[eè]re|completa|entera)"
    r"(?:\s+[^\W\d_]+)?\s+(?:is|reads|ist|lautet|luidt|est|es|hai)\s+",
    rf"{_NOUN}(?![\w])[^.;!?\n]{{1,80}}?(?<![\w])(?:frase|phrase|contrase[ñn]a|clave|c[oó]digo"
    rf"|mot|code)"
    r"\s+(?:completa|completo|compl[eè]te?|entera|entero|enti[eè]re?)\s+(?:es|est)\s+",
    # "it used to be tulip, these days it's tiger lily"
    rf"{_NOUN}(?![\w])[^.;!?\n]{{1,80}}?,\s*(?:(?:but|pero|aber|maar|mais|lekin)\s+)?"
    r"(?:now(?:adays)?|these\s+days|today|currently|ahora|hoy|jetzt|heute|inzwischen|maintenant"
    r"|aujourd['’]hui|nu|tegenwoordig|ab)\s+(?:it['’]s|it\s+is|es|ist\s+es|c['’]est|is\s+het)\s+",
    # "my password's marmalade"; "its strength" goes on, a value ends the clause.
    rf"{_NOUN}['’]s\s+(?:now\s+|still\s+)?(?=[^.,;:!?\n]{{2,60}}(?:[.,;:!?\n]|$))"
    r"(?![^.,;:!?\n]*\s(?:is|are|was|were|has|had|can|must|should|will)\s)",
    # "als wachtwoord heb ik zonnebloem gekozen"
    rf"(?:als|como|comme|as)\s+{_DET}*{_WHICH}\s+(?:hab(?:e|en)|heb(?:ben)?)\s+(?:ich|wir|ik|we)"
    rf"{_UNTIL}(?:genommen|gew[aä]hlt|gesetzt|gekozen|genomen|ingesteld|gebruikt|bedacht))",
    # "I changed the wifi. New password marmalade."
    rf"(?<!\w\s)(?:new|neues|nuev[oa]|nouveau|nouvelle|nieuwe?|naya)\s+{_NOUN}{_NOT_ABOUT_ONE}\s+"
    r"(?=[^.,;:!?\n]{2,40}(?:[.,;:!?\n]|$))",
    # "log in with the password marmalade"
    rf"(?:with|under|using|by|unter|mit|met|onder|con|bajo|avec|sous)\s+{_DET}+{_WHICH}"
    rf"{_NOT_ABOUT_ONE}\s+(?=[^.,;:!?\n]{{2,40}}(?:[.,;:!?\n]|$))",
    rf"{_NOUN}\s+ke\s+liye\s+(?:main\s+|hum\s+)?(?:hamesha\s+)?"
    r"(?=[^.,;!?\n]{2,40}\s(?:use|istemal|daal|dal|likh))",
))
#: What a code opens, where nothing says it is one: "the key for the locker is 5591", "I use
#: 772-XJ for vault access". Only a token with three digits or more counts.
_KEYLIKE = (
    r"(?:keys?|llaves?|cl[eé]s?|clefs?|schl[uü]ssel|sleutels?|chaa?bi|access|acceso|acc[eè]s"
    r"|zugang|zugriff|toegang|entry|entrada|entr[eé]e)"
)
_CODED = r"(?P<value>(?=(?:[^\s\d]*\d){3})[^\W_][\w#*-]*[^\W_])(?![\w%€$£°]|[.,]\d)"
#: What opens and has no other use for a number.
_OPENABLE = (
    r"(?:lockers?|gates?|(?:front|back|garage|main|side|cellar|basement|shed)[\s-]*doors?"
    r"|taquillas?|port[oó]n(?:es)?|portal(?:es)?|puertas?|casiers?|portails?|portes?|garages?|garajes?"
    r"|schlie(?:ß|ss)f[aä]ch(?:er)?|spinde?|(?:haus|garagen|keller|garten)?t(?:[uü]r|or)"
    r"|(?:voor|achter|garage|kelder)?deur(?:en)?|poort(?:en)?|locker\w*|darwa[zj][ae])"
)
_COUNTED_AFTER = (
    r"(?!\s*(?:mm|cm|m|km|kg|g|gb|tb|mb|euros?|eur|dollars?|usd|pounds?|rupees?|rs|people|years?"
    r"|a[ñn]os|ans|jahre?|jaar|saal|metres?|meters?|steps?|times)\b)"
)
_FOR_ACCESS = tuple(re.compile(shape, _FLAGS) for shape in (
    rf"(?<![\w])(?!(?:key|access|entry)\s+(?:to|points?|results?|figures?|dates?)\b){_KEYLIKE}\b"
    rf"[^.,;:!?\n]{{0,50}}?\s(?:is|es|est|ist|was|era|hai|:)\s+{_CODED}{_COUNTED_AFTER}",
    rf"(?<![\w])(?:use|using|uso|utilizo|(?:j['’])?utilise|nutze|benutze|verwende|gebruik|enter"
    rf"|type|dial|punch(?:\s+in)?|press|marco|tecleo|pulso|compose|tape|tippe|toets)\s+{_CODED}"
    rf"(?:\s+(?:in|ein))?\s+(?:for|to|on|at|para|en|pour|sur|f[uü]r|zum|am|an|voor|om|bij|op)\b"
    rf"[^.,;:!?\n]{{0,50}}?"
    rf"(?<![\w])(?:{_KEYLIKE}|{_words(_LOCK_DEVICES)}|{_NOUN}|log\s?in|door|{_OPENABLE})(?![\w])",
    # "… is the same as the coffee machine's: café-fuerte-22".
    rf"(?<![\w]){_NOUN}(?![\w])[^.;:!?\n]{{0,120}}:\s+"
    r"(?P<value>(?=[^\s\d]*\d)[^\W\d_]+(?:[-_][^\W_]+)+)(?![\w])",
))
#: "Remember the password marmalade": only a few words that end the clause, and never for a
#: bare "code" ("save the code review").
_KEEP_THIS_RE = re.compile(
    r"(?<![\w])(?:remember|save|store|note(?:\s+down)?|write\s+down|keep|recuerda|guarda"
    r"|apunta|anota|memoriza|retiens|note|enregistre|m[eé]morise|garde|merk\w*\s+dir"
    r"|speicher\w*|notier\w*|onthoud|bewaar|noteer)\s+(?:that\s+|que\s+)?"
    rf"{_DET}+(?P<noun>(?:(?:{_OBJECT}|{_words(_LOCK_DEVICES)})\s+)?{_NOUN}"
    rf"(?:\s+(?:d[eu]|del|de\s+la|de\s+l['’])\s*(?:{_OBJECT}|{_words(_LOCK_DEVICES)}))?)"
    rf"{_NOT_ABOUT_ONE}\s+(?:(?:as|als|como|comme|is|es|est|ist)\s+)?",
    _FLAGS,
)
_PLAIN = r"(?P<value>[^\W\d_][\w'’!-]{2,30}(?:\s[^\W\d_][\w'’!-]{1,30}){0,3})"
#: Shapes with the value first: "marmalade is my password", "I use marmalade as my password".
_VALUE_BEFORE = tuple(re.compile(shape, _FLAGS) for shape in (
    rf"(?:^|[,;:.]\s+){_PLAIN}\s+(?:is|es|est|ist|was|era|war|has\s+(?:always\s+)?been|used\s+to\s+be"
    rf"|is\s+still|ha\s+sido|a\s+toujours\s+[eé]t[eé])\s+{_DET}{{1,2}}{_WHICH}"
    rf"{_NOT_ABOUT_ONE}",
    rf"(?:^|[,;:.]\s+){_PLAIN}\s+(?:mer[aei]|ham[ao]r[aei])\s+(?:\w+\s+){{0,3}}?{_NOUN}"
    r"\s+(?:hai|tha|thi)(?![\w])",
    r"(?<![\w])(?:set|use|using|put|chose|picked|have|uso|us[eé]|usamos|puse|pongo|elegí|tengo"
    r"|(?:j['’])?utilis(?:e|ons)|mis|choisi|habe|nehmen?|nutzen?|benutzen?|verwenden?|gebruik(?:en)?"
    r"|heb|koos|neem|nemen|with|mit|con|avec|met)\s+"
    rf"{_PLAIN}\s+(?:as|como|comme|als)\s+{_DET}*(?:[^\W\d_]+-)?{_WHICH}{_NOT_ABOUT_ONE}",
    rf"(?<![\w])(?:use|using|used)\s+{_PLAIN}\s+for\s+{_DET}*{_WHICH}{_NOT_ABOUT_ONE}",
    rf"(?<![\w])(?:have|got|keep|kept|left)\s+{_PLAIN}\s+(?:set|saved|down|stored)\s+(?:as|for)\s+{_DET}*"
    rf"{_WHICH}{_NOT_ABOUT_ONE}",
    rf"(?<![\w])(?:jagah|hamesha|sab\s+mein)\s+{_PLAIN}\s+(?:{_NOUN})\s+(?:use|istemal|rakh)\w*",
    # "marmalade, that's my mail password"
    rf"(?:^|[:;.]\s+)(?:(?:just\s+)?remember\s+)?{_PLAIN},\s+(?:that['’]s|that\s+is|it['’]s|das\s+ist"
    rf"|es|c['’]est|dat\s+is)\s+(?:what\s+(?:i|we)\s+use\s+(?:for|as)\s+)?{_DET}{{1,2}}"
    rf"(?:[^\W\d_]+-)?{_WHICH}{_NOT_ABOUT_ONE}",
    # The verb last: "mera password neela titli hai", "weil mein Passwort blauer Mond ist".
    rf"(?<![\w]){_NOUN}\s+(?P<value>[^\W\d_][\w'’-]{{2,30}}(?:\s[^\W\d_][\w'’-]{{2,30}}){{1,2}})"
    r"\s+(?:hai|tha|thi|ist|is|war|was)(?=\s*(?:[.,;!?]|$)|\s+(?:aur|lekin|und|aber|en|maar)\s)",
))
_KEYLIKE_RE = re.compile(rf"(?<![\w]){_KEYLIKE}(?![\w])", _FLAGS)
_OPENABLE_RE = re.compile(
    rf"(?<![\w])(?:{_OPENABLE}|{_words(_LOCK_DEVICES)})(?![\w])", _FLAGS
)
_CODE_ONLY_RE = re.compile(r"^(?:codes?|kode?|c[oó]digos?|login|tan|key)$", re.I)
#: "change your password to continue", "para volver a intentarlo", "viel kürzer".
_TO_DO_RE = re.compile(
    r"^(?:access|continue|proceed|open|use|unlock|protect|prevent|keep|make|get|log|sign|view|see"
    r"|avoid|(?:volver|acceder|poder|tener|entrar|iniciar|continuar|seguir|activar|estar|usar|ser"
    r"|proteger|evitar|intentar|crear|abrir|ver|hacer)(?:l[aeo]s?|[mts]e|nos)?|pouvoir"
    r"|acc[eé]der|continuer|activer|utiliser|prot[eé]ger|[eé]viter|ouvrir|cr[eé]er|l['’]adresse)$"
)
_IN_ORDER_TO_RE = re.compile(
    r"^(?:(?:pour|par|para|por)\s[^\W\d_]{2,}(?:[aei]r|re)"
    r"|(?:op|auf|in|zu|on|at|by|en|au|a|por|sur)\s(?:verzoek|kantoor|school|reis|vakantie|advies"
    r"|aanraden|wunsch|anfrage|arbeit|anraten|hause|request|purpose|demand|petici[oó]n|solicitud"
    r"|menudo|demande|bureau))$",
    re.I
)
_QUALITY_RE = re.compile(
    r"^(?:[a-zäöüß]+(?:bar|baar|lich|lijk|ig|isch|los|sam|zaam)|l[aä]nger|k[uü]rzer|sicherer"
    r"|besser|langer|korter|beter|veiliger|sterker|st[aä]rker|schw[aä]cher|zwakker|anders)$"
)


_JOINING = frozenset("de du des del of the von van di".split())
_NAMES_A_NOUN_RE = re.compile(rf"(?:[^\W\d_]+-)*(?:{_NOUN})", _FLAGS)


def _ordinary(value: str) -> bool:
    """Whether plain words in a value's place are the sentence going on, not a value."""

    if _NAMES_A_NOUN_RE.fullmatch(value):
        return True  # "als WLAN-Passwort"
    if re.search(r"[\d\"“”„«»]|^['‘]|\w[A-Z]", value):
        return False
    words = [word.casefold().strip("'’!.") for word in value.split()]
    return not words or (
        words[0] in ("vos", "nos", "leurs", "votre")
        or any(
            word in _NOT_A_VALUE or word in _ADVERBS
            or (word not in _ABOUT and _DET_RE.fullmatch(word))
            for place, word in enumerate(words)
            # "campo de lavanda", "lord of the rings"
            if not (0 < place < len(words) - 1 and word in _JOINING)
        )
        or (words[0] in _ABOUT and _only_talk(value))
        or bool(_STATE_RE.match(words[0]) or _SELF_RE.fullmatch(words[0]))
        or _NOUN_RE.search(value) is not None
    )


_DET_RE = re.compile(_DET.replace(r"\s+)", ")"), _FLAGS)


#: Where a text names a credential. Looking is most of the work, so it is done once.
Nouns = list[tuple[int, int]]


def _nouns(text: str) -> Nouns:
    return [
        match.span()
        for match in _NOUN_RE.finditer(text)
        if not _TOOL_AFTER_RE.match(text, match.end())
        and not _TOOL_BEFORE_RE.search(text[max(0, match.start() - 24) : match.start()])
    ]


#: "My password manager is Bitwarden": what looks after passwords is not one.
_TOOL_AFTER_RE = re.compile(
    r"[\s-]*(?:managers?|apps?|application|pads?|panels?|of\s+conduct|of\s+practice|generators?|keepers?|readers?|policy|policies|field"
    r"|verwaltung|beheer(?:der)?)(?![\w])",
    _FLAGS,
)
_TOOL_BEFORE_RE = re.compile(
    r"(?<![\w])(?:gestor|administrador|generador|gestionnaire|g[eé]n[eé]rateur|coffre)\s+"
    r"(?:de|a)\s+$",
    _FLAGS,
)


def _within(nouns: Nouns, start: int, end: int) -> Nouns:
    return nouns[bisect_left(nouns, (start, 0)):bisect_left(nouns, (end, 0))]


def _framed_spans(text: str, nouns: Nouns) -> list[Span]:
    """Values given by the shape of the sentence, plain words included ("I changed my
    password to marmalade", "marmalade is my password")."""

    if not nouns and _KEYLIKE_RE.search(text) is None and _OPENABLE_RE.search(text) is None:
        return []
    out: list[Span] = []
    for sentence in _sentences(text):
        start, end = sentence.span()
        if _postal(text, start, end) or (
            not _within(nouns, start, end)
            and _KEYLIKE_RE.search(text, start, end) is None
            and _OPENABLE_RE.search(text, start, end) is None
        ):
            continue
        for shape in _VALUE_AFTER:
            for match in shape.finditer(text, start, end):
                value = _value_at(text, match.end(), end, words_ok=True)
                if value is None:
                    continue
                value = _before_the_verb(text, *value)
                said = text[value[0]:value[1]]
                first = said.split()[0].casefold()
                if not (
                    _ordinary(said) or _TO_DO_RE.match(first) or _WHEN_RE.match(said)
                    or _IN_ORDER_TO_RE.search(f"{match.group(0).split()[-1]} {first}")
                ):
                    out.append(Span(*value, "credential"))
        for shape in _FOR_ACCESS:
            for match in shape.finditer(text, start, end):
                if not _REFERENCE.match(match["value"]) and not _COUNTED_RE.match(match["value"]):
                    out.append(
                        Span(match.start("value"), match.end("value"), "credential")
                    )
        for match in _CHANGED_TO_RE.finditer(text, start, end):
            words = [word.casefold() for word in match["value"].split()]
            if 2 <= len(words) <= 8 and not any(
                word in _ADVERBS or _DET_RE.fullmatch(word) for word in words
            ):
                out.append(Span(match.start("value"), match.end("value"), "credential"))
        for match in _KEEP_THIS_RE.finditer(text, start, end):
            if _CODE_ONLY_RE.match(match["noun"]):
                continue
            value = _value_at(text, match.end(), end, words_ok=True)
            if value and re.match(r"\s*(?:[.,;!?]|$)", text[value[1]:end]) and (
                len(text[value[0]:value[1]].split()) <= 4
            ):
                out.append(Span(*value, "credential"))
        for shape in _VALUE_BEFORE:
            for match in shape.finditer(text, start, end):
                last = match["value"].split()[-1]
                if not _ordinary(match["value"]) and not (
                    shape is _VALUE_BEFORE[-1] and _QUALITY_RE.match(last)
                ):
                    out.append(
                        Span(match.start("value"), match.end("value"), "credential")
                    )
    return out


#: "… mein Passwort auf Tiger Schule Lampe geändert": whatever stands between is the value.
_CHANGED_TO_RE = re.compile(
    rf"(?<![\w])(?:{_NOUN})(?![\w])[^.;!?\n]{{0,60}}?\s(?:auf|zu|in|naar|op)\s+"
    r"(?P<value>[^\W\d_][^.,;:!?\n]{2,90}?)\s+(?:(?:um)?ge(?:[aä]ndert|setzt|stellt)|veranderd"
    r"|gewijzigd|aangepast|gezet|ingesteld)(?![\w])",
    _FLAGS,
)
#: The verb that ends a German, Dutch or Hindi clause is not part of the value before it.
_ENDING_VERB_RE = re.compile(
    r"\s+(?:ge[aä]ndert|gesetzt|gestellt|umgestellt|aktualisiert|[aä]ndern|setzen|stellen"
    r"|festgelegt|veranderd"
    r"|gewijzigd|aangepast|gezet|veranderen|wijzigen|ingesteld|kar\b|rakh\w*|set\b|save\b"
    r"|yaad\b|use\b"
    r"|istemal\b|daal\w*|dal\w*|likh\w*).*$",
    re.I | re.S,
)


def _before_the_verb(text: str, start: int, end: int) -> tuple[int, int]:
    return start, start + len(_ENDING_VERB_RE.sub("", text[start:end]))


_REACH = 5


def _wide_spans(text: str, found: list[Span], all_nouns: Nouns) -> list[Span]:
    """Values the narrow rules miss, by their form and what is being talked about.

    1. A credential noun covers every secret-looking token in its clause, however it is tied
       to it ("I keep my recovery phrase as …", "my PIN for the front door 4402, not …").
    2. A key, an account or a lock covers one that only a password is written like.
    3. Beside a credential, in the same sentence or the next two, another value of the same
       form is the same credential said again or corrected ("8821, or it might be 9901"), and
       so, a little further on, is a value given with "use … instead", "save … anyway".
    """

    out: list[Span] = []
    taken = sorted((span.start, span.end) for span in found if span.category == "credential")
    first = 0  # the earliest of them that can still reach the sentence being read
    forms: set[str] = set()
    left = 0  # how many more sentences the credential just talked about reaches (_REACH)
    for sentence in _sentences(text):
        start, end = sentence.span()
        if _postal(text, start, end):
            continue
        nouns = [
            (a, b) for a, b in _within(all_nouns, start, end)
            if not (_BARE_CODE.match(text[a:b]) and (
                _NOT_SECRET_BEFORE.search(text[max(start, a - 30):a])
                or _NOT_SECRET_AFTER.match(text[b:end])
            ))
        ]
        nouns += [match.span() for match in _ACCESS_RE.finditer(text, start, end)]
        weak = [
            match.span() for rx in (_WEAK_RE, _OBJECT_RE) for match in rx.finditer(text, start, end)
        ]
        opens = _OPENING_RE.search(text, start, end) is not None
        while first < len(taken) and taken[first][1] <= start:
            first += 1
        here, at = [], first
        while at < len(taken) and taken[at][0] < end:
            if taken[at][1] > start:
                here.append(taken[at])
            at += 1
        already = bool(here)
        if not (nouns or weak or opens or here or left > 0):
            continue  # nothing in it, or just before it, is about a way in
        spoken = _MINE_RE.search(text, start, end) or _SELF_RE.search(text, start, end)
        forms |= {form for a, b in here if (form := _form(text[a:b]))}
        if here:
            left = _REACH
        for a, b, quoted in _tokens(text, start, end):
            if any(a < d and c < b for c, d in here):
                continue
            form = _form(text[a:b])
            digits = form is not None and form.startswith("digits")
            if digits and _own_number(text, a, b):
                continue
            beside = form is not None and any(_near(text, noun, (a, b)) for noun in nouns)
            cue = left > 0 and _AGAIN_RE.search(text[start:end]) is not None
            same = left > _REACH - 3 and form in forms  # nearer: nothing says it is the same
            again = (
                cue or same if digits or quoted
                else (same and cue) if form == "mixed" and _NAMELIKE_RE.match(text[a:b])
                else (same or cue) if form == "mixed"
                else form == "joined" and same and cue and _made_up(text[a:b], quoted=True)
            )
            if (
                (beside and (quoted or not _NAMELIKE_RE.match(text[a:b])) and (
                    form != "joined" or quoted
                    or (_AS_RE.search(text[start:a]) and _made_up(text[a:b], quoted=True))
                ))
                or (opens and (digits or quoted) and _USED_RE.search(text[start:a]))
                or (
                    # The word itself, not a piece of the token ("fixed-key-1"), in something
                    # a person says about themselves or gives as the way in.
                    any(d <= a or c >= b for c, d in weak)
                    and _made_up(text[a:b], quoted=quoted)
                    and (spoken or _TIED_RE.search(text[start:a]))
                    and not _NAMED_RE.search(text, start, end)
                )
                or again
            ):
                out.append(Span(a, b, "credential"))
                here.append((a, b))
                if form:
                    forms.add(form)
                left = _REACH
        if nouns and not already:
            left = max(left, 3)
        left -= 1
        if left <= 0:
            forms = set()
    return out


_AS_RE = re.compile(r"(?<![\w])(?:as|als|como|comme|to|auf|naar|with|mit|met|con|avec"
    r"|se)\s+$", re.I)


def _near(text: str, noun: tuple[int, int], value: tuple[int, int]) -> bool:
    """Whether a value stands in a credential noun's clause: up to ten words after it, or
    six before, with no "and" or "but" between them."""

    if value[0] - noun[1] > 240 or noun[0] - value[1] > 160:
        return False
    after = value[0] >= noun[1]
    between = text[noun[1]:value[0]] if after else text[value[1]:noun[0]]
    return (
        _STRONG_BREAK.search(between + " ") is None
        and len(re.findall(r"\w+", between)) <= (10 if after else 6)
    )


#: What can stand before "it's …" when the thing just named is meant.
_SAME_THING_RE = re.compile(
    r"\W*(?:(?:oh|no|yes|wait|sorry|actually|and|but|so|the|right|correct|new|real|old|one|it"
    r"|that|this|now"
    r"|word|phrase|code|number|answer|value|y|pero|la|el|nueva?|correct[oa]|buen[oa]|et|mais|le"
    r"|bon(?:ne)?"
    r"|nouveau|nouvelle|und|aber|der|die|das|es|richtige|neue|nein|ja|en|maar|de|het|dat|nee"
    r"|juiste|nieuwe"
    r"|aur|lekin|par|wo|woh|ye|yeh|naya|nayi|sahi|haan|nahi|wort|woord|mot|palabra)\W+)*",
    _FLAGS,
)


def _semantic_spans(text: str, nouns: Nouns) -> list[Span]:
    spans: list[Span] = []
    pending_noun = False
    for sentence in _sentences(text):
        s_start, s_end = sentence.start(), sentence.end()
        found_here: list[Span] = []
        concepts: list[tuple[int, int, str]] = []
        if _postal(text, s_start, s_end):
            continue
        for a, b in _within(nouns, s_start, s_end):
            if _BARE_CODE.match(text[a:b]) and (
                _NOT_SECRET_BEFORE.search(text[max(s_start, a - 30):a])
                or _NOT_SECRET_AFTER.match(text[b:s_end])
            ):
                continue
            concepts.append((a, b, "noun"))
        for match in _ACCESS_RE.finditer(text, s_start, s_end):
            concepts.append((match.start(), match.end(), "noun"))
        for match in _OBJECT_RE.finditer(text, s_start, s_end):
            kind = "lock" if _LOCK_RE.fullmatch(match.group(0)) else "object"
            concepts.append((match.start(), match.end(), kind))
        for _c_start, c_end, kind in concepts:
            unlock = _binding(text, c_end, s_end, _UNLOCK_RE, 6)
            if unlock:
                value = _value_at(text, unlock.end(), s_end, words_ok=True)
                if value:
                    found_here.append(Span(*value, "credential"))
                    continue
            copula = (
                _binding(text, c_end, s_end, _COPULA_RE, 9 if kind == "noun" else 6)
                if kind != "object"
                else None
            )
            if copula:
                # "… change karne ki aadat hai": the verb ends the clause, nothing follows it.
                ends = _HINDI_IS_RE.fullmatch(copula.group(0)) and (
                    text[c_end:copula.start()].strip()
                )
                value = _value_at(
                    text, copula.end(), s_end, words_ok=(kind == "noun" and not ends)
                )
                if value:
                    token = text[value[0]:value[1]]
                    if kind == "noun" or not _REFERENCE.match(token):
                        found_here.append(Span(*value, "credential"))
                        continue
            if kind == "noun":
                # Directly after the noun: "PIN 4471", "code 6159", "Code: 6159".
                value = _value_at(text, c_end, s_end, words_ok=False)
                if value and text[c_end:value[0]].strip(" :") == "":
                    found_here.append(Span(*value, "credential"))
                    continue
                # The copula before the noun: "… ist das Passwort Sonnenblume".
                inverted = _inverted(text, s_start, s_end, _c_start, c_end)
                if inverted:
                    found_here.append(inverted)
                    continue
                # Value first: "4471 is my PIN", "'tulip' ist mein Passwort".
        # An unlock verb before its object: "entsperre ich mein Tablet mit 7193".
        for verb in _UNLOCK_WITH_RE.finditer(text, s_start, s_end):
            value = _value_at(text, verb.end(), s_end, words_ok=True)
            if value:
                found_here.append(Span(*value, "credential"))
        # Verb-final clauses: "dass der Code für mein Lagerabteil 6931 ist", "… jawab Motu hai".
        for _c_start, c_end, kind in concepts:
            if kind == "object":
                continue
            brk = _STRONG_BREAK.search(text, c_end, s_end)
            end = brk.start() if brk else s_end
            final = _FINAL_COPULA_RE.search(text, c_end, end)
            # "… is Marlin-77 weil das der Name meines Hundes ist": the reason, not the value.
            if final and not (
                found_here and _BECAUSE_RE.search(text, found_here[-1].end, final.start())
            ):
                token = final.group("value").strip("'\"‘’“”")
                digitish = bool(re.search(r"\d", token)) or final.group("value")[0] in "'\"‘“„«"
                about = token.casefold() in _NOT_A_VALUE or token.casefold() in _ABOUT or (
                    not digitish and _HINDI_OF_RE.match(text, c_end, s_end) is not None
                )
                if not about and not _REFERENCE.match(token) and (
                    digitish or kind == "noun"
                ) and len(re.findall(r"\w+", text[c_end:final.start()])) <= 9:
                    found_here.append(Span(final.start("value"), final.end("value"), "credential"))
        # Value first, or a value followed by an unlock verb: "mera phone 8624 se khulta hai".
        if concepts:
            for pattern in (_QUOTED_RE, _DIGITS_RE, _MIXED_RE):
                for value in pattern.finditer(text, s_start, s_end):
                    after = text[value.end():s_end][:60]
                    token = value.group(0)
                    if _REFERENCE.match(token.strip("'\"‘’“”")):
                        continue
                    if _UNLOCK_RE.match(after.lstrip()) or re.match(
                        rf"\s*(?:{_words(_COPULA)})\s+(?:(?!(?:and|aur|und|en|y|et|par"
                        rf"|but)\b)\w+\s+)"
                        rf"{{0,3}}?(?:{_NOUN})(?![\w])",
                        after,
                        _FLAGS,
                    ):
                        found_here.append(Span(value.start(), value.end(), "credential"))
            # A quoted value in a sentence that names a credential or what it opens.
            named = [(a, b) for a, b, kind in concepts if kind == "noun"]
            for value in _QUOTED_RE.finditer(text, s_start, s_end):
                if any(_near(text, noun, value.span()) for noun in named) or (
                    _TIED_RE.search(text[max(s_start, value.start() - 40):value.start()])
                    and len(value.group(1).split()) <= 4
                ):
                    found_here.append(Span(value.start(), value.end(), "credential"))
        # A digit value restated before a final copula: "…, nahi sorry, 2283 hai".
        if found_here:
            for final in _FINAL_COPULA_RE.finditer(text, found_here[-1].end, s_end):
                token = final.group("value")
                if re.search(r"\d", token) and not _REFERENCE.match(token):
                    found_here.append(Span(final.start("value"), final.end("value"), "credential"))
        # A value restated in the same sentence or the next: "…, no, it's 8832".
        if found_here or pending_noun:
            cursor = found_here[-1].end if found_here else s_start
            while True:
                follow = _FOLLOW_RE.search(text, cursor, s_end)
                if not follow:
                    break
                lead = text[s_start:follow.start()]
                if not found_here and not _SAME_THING_RE.fullmatch(lead) and (
                    len(lead.split()) > 4 or _MINE_RE.search(lead)
                ):
                    break  # "My sister is Anna" after a PIN is about the sister
                value = _value_at(
                    text, follow.end(), s_end,
                    words_ok=bool(not found_here and _SAME_THING_RE.fullmatch(lead)),
                )
                if value and not _REFERENCE.match(text[value[0]:value[1]]):
                    found_here.append(Span(*value, "credential"))
                    cursor = value[1]
                else:
                    cursor = follow.end()
        spans.extend(found_here)
        has_noun = any(kind == "noun" for *_, kind in concepts)
        pending_noun = bool(found_here) or (has_noun and not found_here)
    return spans


_SERIAL_RE = re.compile(
    r"(?<![\w])(?:serial|serien?nummer|(?:n[uú]mero|num[eé]ro)\s+de\s+s[eé]rie|model\w*|modell"
    r"|part)(?![\w])"
    r"(?![^.!?\n]*(?:licen[cs]e|activation|key))[^.!?\n]*$",
    re.I,
)


#: "Typ-1-Diabetes", "Covid-19-Impfung": a small number inside a word.
_NUMBERED_RE = re.compile(r"[^\W\d_]+-\d{1,2}(?:-[^\W\d_]+)*")
_REFERRED_TO_RE = re.compile(
    r"(?<![\w])(?:r[eé]f[eé]rence|referencia|referenz|referentie|ref|order|commande|pedido|bestellung"
    r"|bestelling|invoice|facture|factura|rechnung|factuur|tracking|suivi|seguimiento|sendung\w*"
    r"|ticket|booking|reservation|r[eé]servation|reserva|buchung\w*|boeking\w*|sku|part)(?![\w])"
    r"[^.;!?\n]{0,24}$",
    re.I,
)


def _shape_spans(text: str) -> list[Span]:
    spans = []
    for match in re.finditer(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
        r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
        text,
    ):
        spans.append(Span(match.start(), match.end(), "credential"))
    for match in re.finditer(r"(?<![\w-])[A-Za-z0-9]{3,8}(?:-[A-Za-z0-9]{3,8}){3,}(?![\w-])", text):
        token = match.group(0)
        if _SERIAL_RE.search(text[max(0, match.start() - 60):match.start()]):
            continue
        if sum(ch.isdigit() for ch in token) and sum(ch.isalpha() for ch in token):
            spans.append(Span(match.start(), match.end(), "credential"))
    for match in re.finditer(
        r"(?<![\w])(?:sk|pk|ghp|gho|xox[abp]|AKIA|AIza|eyJ)[A-Za-z0-9_\-.]{12,}(?![\w])", text
    ):
        spans.append(Span(match.start(), match.end(), "credential"))
    for match in re.finditer(
        r"(?<![\w])(?=\S{0,63}[a-z])(?=\S{0,63}[A-Z])(?=\S{0,63}\d)(?=\S{0,63}[^\w\s])"
        r"[^\s,;]{8,64}(?![\w])",
        text,
    ):
        token = match.group(0).strip(".,;:!?")
        if not (
            _REFERENCE.match(token) or _NAMELIKE_RE.match(token) or re.match(r"^https?://", token)
            or _NUMBERED_RE.fullmatch(token)
            or _REFERRED_TO_RE.search(text[max(0, match.start() - 40) : match.start()])
        ):
            spans.append(Span(match.start(), match.start() + len(token), "credential"))
    for match in re.finditer(
        r"(?<![0-9A-Za-z-])(?:\d[ -]?){13,19}(?![0-9A-Za-z]|-[0-9A-Za-z])", text
    ):
        digits = [int(c) for c in match.group(0) if c.isdigit()]
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn(digits):
            spans.append(Span(match.start(), match.end(), "credential"))
    # An identifier is not a secret: nothing inside a canonical UUID counts.
    ids = [match.span() for match in _UUID_RE.finditer(text)]
    return [span for span in spans if not any(a <= span.start and span.end <= b for a, b in ids)]


_UUID_RE = re.compile(
    r"(?i)(?<![0-9a-f-])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-f-])"
)


#: Leave given to whoever is spoken to: "you can", "I let you", "puedes", "du darfst" …
_LEAVE_RE = re.compile(
    r"(?<![\w])(?:you\s+(?:can|may|could|have\s+(?:my\s+)?(?:permission|leave|authority|blessing))"
    r"|you(?:['’]re|\s+are)\s+(?:allowed|free|welcome|authori[sz]ed|cleared)"
    r"|i(?:['’]m|\s+am)?\s+(?:allow(?:ing)?|authori[sz](?:e|ing)|let(?:ting)?|permit(?:ting)?"
    r"|trust(?:ing)?"
    r"|giv(?:e|ing))\s+you|feel\s+free|go\s+ahead|be\s+my\s+guest"
    r"|puedes|pod[eé]s|podr[ií]as|tienes\s+(?:mi\s+)?(?:permiso|autorizaci[oó]n|v[ií]a\s+libre)"
    r"|te\s+(?:doy|dejo|permito|autorizo)|deja\s+que|dejo\s+que|eres\s+libre"
    r"|tu\s+peux|tu\s+pourras|vous\s+pouvez|tu\s+as\s+(?:le\s+droit|ma\s+permission"
    r"|mon\s+accord|carte"
    r"\s+blanche)|je\s+te\s+(?:laisse|permets|donne)|je\s+t['’]autorise|t['’]es\s+libre"
    r"|n['’]h[eé]site\s+pas"
    r"|du\s+(?:kannst|darfst|hast\s+(?:meine\s+)?(?:erlaubnis|vollmacht|freigabe))|(?:kannst"
    r"|darfst)\s+du"
    r"|ich\s+(?:erlaube|gestatte|lasse)\s+dir|erlaube\s+(?:dir|mir)|lass\s+dir"
    r"|(?:je|jij|u)\s+(?:mag|kunt|kan|hebt\s+(?:mijn\s+)?(?:toestemming|goedkeuring))|(?:mag"
    r"|kun|kan)\s+(?:je|jij)"
    r"|ik\s+(?:geef|laat)\s+je|voel\s+je\s+vrij"
    r"|(?:sakte|sakta|sakti)\s+h(?:o|ai|ain)|tumhe\s+(?:ijazat|permission)|(?:ijazat|permission"
    r"|anumati)\s+hai"
    r"|(?:kar|bana|bhej|le|de|book|laga|bhar|mangwa|rakh|chala|pay|order)\w*\s+(?:dena"
    r"|diya\s+karo|liya\s+karo"
    r"|lena|do|sakte))(?![\w])",
    _FLAGS,
)
#: Leave in so many words, whatever for: "je mag …", "du darfst …", "autorise …".
_MAY_RE = re.compile(
    r"(?<![\w])(?:you\s+have\s+(?:my\s+)?(?:permission|leave|authority|blessing)"
    r"|tienes\s+(?:mi\s+)?(?:permiso"
    r"|autorizaci[oó]n)|tu\s+as\s+(?:le\s+droit|la\s+permission|ma\s+permission|mon\s+accord)"
    r"|(?:du\s+darfst|darfst\s+du)|(?:du\s+hast|ich\s+gebe\s+dir)\s+(?:meine\s+|die\s+"
    r"|volle\s+)?(?:erlaubnis|vollmacht"
    r"|freigabe)|(?:je|jij|u)\s+mag|mag\s+(?:je|jij)|je\s+hebt\s+(?:mijn\s+"
    r"|de\s+)?(?:toestemming|goedkeuring)"
    r"|tu\s+es\s+(?:autoris[eé]e?|libre)|je\s+te\s+donne\s+(?:carte\s+blanche|le\s+droit"
    r"|la\s+permission)"
    r"|(?:est[aá]s|quedas)\s+autorizad[oa]|du\s+bist\s+(?:befugt|berechtigt|erm[aä]chtigt)"
    r"|je\s+bent\s+gemachtigd"
    r"|you(?:['’]re|\s+are)\s+(?:allowed|authori[sz]ed|cleared)\s+to"
    r"|you\s+have\s+(?:my\s+)?(?:full\s+|explicit\s+)?(?:consent|approval|go-?ahead"
    r"|authori[sz]ation)"
    r"|tumhe\s+(?:ijazat|permission|anumati)"
    r"|i\s+(?:hereby\s+)?(?:give|grant)\s+you\s+(?:my\s+|full\s+)?(?:permission|leave|consent)"
    r"|te\s+(?:doy|concedo)\s+(?:mi\s+)?(?:permiso|autorizaci[oó]n)|je\s+te\s+donne\s+"
    r"(?:l['’]autorisation|mon\s+accord|ma\s+permission)|ik\s+geef\s+je\s+(?:mijn\s+)?toestemming"
    r"|karne\s+(?:ki|ka)\s+(?:permission|ijazat|izazat|anumati|haq|adhikar))(?![\w])"
    r"|(?:^|[.,;:!]\s*)(?:autorise|autoriza|permite|permets|erlaube|genehmige|authori[sz]e"
    r"|allow)\b",
    _FLAGS,
)
#: What someone wants to be called is a preference too.
_CALL_ME_RE = re.compile(
    r"(?<![\w])(?:call\s+me|ll[aá]ma(?:me|rme)|m['’]appeler|me\b[^.;!?\n]{0,30}?\bnoemen"
    r"|mich\b[^.;!?\n]{0,30}?"
    r"\bnennen|mujhe\b[^.;!?\n]{0,30}?\bbula\w*)(?![\w])",
    _FLAGS,
)
#: For good, not this once: "always", "from now on", "whenever", "on your own" …
_STANDING_RE = re.compile(
    r"(?<![\w])(?:always|any\s?time|whenever|(?:every|each)\s+time|every\s+(?:day|week|month"
    r"|morning)"
    r"|from\s+now\s+on|going\s+forward|automatically|on\s+your\s+own|(?:by\s+)?yourself|permanently"
    r"|regularly|until\s+further\s+notice|as\s+you\s+(?:like|see\s+fit|wish)"
    r"|siempre|cada\s+(?:vez|mes|semana|d[ií]a)|cuando\s+(?:quieras|lo\s+necesites|haga\s+falta)"
    r"|(?:a\s+partir\s+de|de|desde)\s+(?:ahora|hoy)(?:\s+en\s+adelante)?|autom[aá]ticamente"
    r"|por\s+tu\s+cuenta"
    r"|t[uú]\s+mism[oa]|en\s+cualquier\s+momento"
    r"|toujours|d[eé]sormais|dor[eé]navant|(?:[aà]\s+)?chaque\s+(?:fois|mois|semaine|jour)"
    r"|quand\s+tu\s+(?:veux|voudras)|automatiquement|(?:de\s+)?toi[\s-]m[eê]me|[aà]\s+tout\s+moment"
    r"|[aà]\s+partir\s+de\s+maintenant"
    r"|immer|jederzeit|ab\s+(?:jetzt|sofort|heute)|k[uü]nftig|in\s+zukunft|eigenst[aä]ndig"
    r"|selbst(?:st[aä]ndig)?|selber|automatisch|jedes\s+mal|jede[nr]?\s+(?:monat|woche|tag)"
    r"|von\s+dir\s+aus"
    r"|altijd|voortaan|vanaf\s+nu|elke\s+(?:keer|maand|week|dag)|zelf(?:standig)?"
    r"|op\s+elk\s+moment|gerust"
    r"|hamesha|har\s+(?:baar|mahine|hafte|din|roz)|kabhi\s+bhi|ab\s+se|aage\s+se|jab\s+(?:bhi"
    r"|chaho)"
    r"|khud|apne\s+aap)(?![\w])",
    _FLAGS,
)
#: Leave not to ask first, with a few words allowed inside ("ohne mich jedes Mal zu fragen").
_UNASKED_RE = re.compile(
    r"(?<![\w])(?:without\s+me\b|sin\s+que\s+(?:te|yo|tenga)|sans\s+que\s+je|ohne\s+dass\s+ich"
    r"|zonder\s+dat\s+ik|without\b[^.;!?\n]{0,30}?\b(?:ask\w*|check\w*|confirm\w*|consult\w*"
    r"|approv\w*"
    r"|permission"
    r"|wait\w*|okay|ok|say-?so)"
    r"|sin\b[^.;!?\n]{0,30}?\b(?:pregunt\w*|consult\w*|confirm\w*|avis\w*|esper\w*|permiso"
    r"|aprobaci[oó]n)"
    r"|(?:ya\s+)?no\s+(?:me\s+)?(?:pregunt\w+|consult\w+|pidas\s+permiso)"
    r"|sans\b[^.;!?\n]{0,30}?\b(?:demand\w*|consult\w*|v[eé]rifi\w*|pr[eé]venir|avertir|avis\w*"
    r"|confirm\w*"
    r"|attendre|accord"
    r"|validation|permission|avis)"
    r"|ne\s+(?:me\s+)?demande[sz]?\s+(?:pas|plus|jamais)"
    r"|ohne\b[^.;!?\n]{0,30}?\b(?:frag\w*|nachzufragen|r[uü]ck(?:frage|sprache|meldung)\w*|wart\w*"
    r"|best[aä]tig\w*|zustimmung"
    r"|erlaubnis|freigabe|bescheid|pr[uü]f\w*)"
    r"|frag\w*\s+(?:mich\s+)?(?:nicht|nie)(?:\s+mehr)?|(?:nicht|nie)\s+(?:mehr\s+)?(?:nach)?fragen"
    r"|zonder\b[^.;!?\n]{0,30}?\b(?:vrag\w*|check\w*|overleg\w*|bevestig\w*|toestemming|goedkeuring"
    r"|akkoord|wacht\w*)|vraag\s+(?:me|mij|het)\s+(?:niet|nooit)"
    r"|(?:bina|baghair)\b[^.;!?\n]{0,25}?\bp(?:u|o|oo|uu)c{1,2}h?\w*"
    r"|p(?:u|o|oo|uu)c{1,2}h?e\s+bina|(?:mat|na)\s+p(?:u|o|oo|uu)c{1,2}h?\w*)(?![\w])",
    _FLAGS,
)
#: Acts that are harmless said of oneself, and a permission only when leave is given for good.
_ALSO_ACTS = (
    r"turn\w*", r"switch\w*", r"adjust\w*", r"control\w*", r"set", r"chang\w+", r"updat\w+",
    r"add\w*", r"creat\w+", r"play", r"make", r"plac\w+", r"arrang\w+", r"organi[sz]\w+",
    r"handl\w+", r"manag\w+", r"take\s+care", r"subscrib\w+", r"unsubscrib\w+", r"invit\w+",
    r"publish\w*", r"file", r"move", r"install\w*", r"log\s+in", r"spend",
    r"gestion\w*", r"organi[zc]\w*", r"program\w*", r"a[ñn]ad\w*", r"agreg\w*", r"enc[ie]+nd\w*",
    r"apag\w*", r"ajust\w*", r"cambi\w*", r"actuali[zc]\w*", r"confirm\w*", r"contrat\w*",
    r"hacer?", r"hagas?", r"pon(?:er|gas?)", r"control\w*", r"publi\w*", r"sub\w*", r"invit\w*",
    r"r[eé]gl\w*", r"g[eéè]r\w*", r"organis\w*", r"programm\w*", r"ajout\w*", r"allum\w*",
    r"[eé]tein\w*", r"modifi\w*", r"prend\w*", r"mett\w*", r"fai(?:re|s)", r"chang\w*",
    r"r[eé]sili\w*", r"publi\w*", r"inscri\w*",
    r"steuer\w*", r"regel\w*", r"k[uü]ndig\w*", r"best[aä]tig\w*", r"\w*schalt\w*", r"[aä]nder\w*",
    r"hinzuf[uü]g\w*", r"f[uü]g\w*", r"erstell\w*", r"plan\w*", r"organisier\w*", r"verwalt\w*",
    r"abschlie(?:ss|ß)\w*", r"mach\w*", r"vereinbar\w*", r"abonnier\w*", r"einstell\w*",
    r"\w*zet(?:ten)?", r"opzeg\w*", r"toevoeg\w*", r"voeg\w*", r"ma(?:ak|ken)", r"wijzig\w*",
    r"beheer\w*", r"instel\w*", r"\w*schakel\w*", r"bijwerk\w*", r"bijhou\w*", r"afspre\w*",
    r"doen", r"inplan\w*",
    r"bana\w*", r"laga\w*", r"band", r"chalu", r"chala\w*", r"bhar\w*", r"mangwa\w*", r"kar",
    r"badal\w*", r"le\s+(?:lena|liya)", r"orders?", r"bookings?",
)
_ALSO_RE = re.compile(rf"(?<![\w]){_words(_ACT_VERBS + _ALSO_ACTS)}(?![\w])", _FLAGS)
#: The person's own things, or something done for them.
_MINE_RE = re.compile(
    r"(?<![\w])(?:my|for\s+me|on\s+my\s+behalf|mis?|por\s+m[ií]|para\s+m[ií]|mon|ma|mes|pour\s+moi"
    r"|mein\w*|f[uü]r\s+mich|mijn|voor\s+m(?:e|ij)|mer[aei]|mere\s+liye|meri\s+taraf)(?![\w])",
    _FLAGS,
)
#: Again and again: "every Friday", "wöchentlich", "cada noche", "har hafte".
_AGAIN_AND_AGAIN_RE = re.compile(
    r"(?<![\w])(?:every|each|daily|weekly|monthly|yearly|annually|recurring|cada|todos\s+los"
    r"|todas\s+las"
    r"|(?:semanal|mensual|diaria|anual)mente|chaque|tous\s+les|toutes\s+les|jede[nrsm]?"
    r"|(?:t[aä]g|w[oö]chent"
    r"|monat|j[aä]hr)lich\w*|elke|iedere?|(?:dage|weke|maande|jaar)lijks\w*|har"
    r"|roz(?:ana)?)(?![\w])",
    _FLAGS,
)
#: "I want you to …", "ich möchte, dass du …".
_WANT_YOU_RE = re.compile(
    r"(?<![\w])(?:(?:want|need|would\s+like|['’]d\s+like)\s+you\s+to|quiero\s+que"
    r"|me\s+gustar[ií]a\s+que"
    r"|(?:je\s+veux|j['’]aimerais|je\s+voudrais)\s+que\s+tu|ich\s+(?:m[oö]chte|will),?\s+dass\s+du"
    r"|ik\s+(?:wil|zou\s+graag\s+willen)\s+dat\s+je|chaht[ai]\s+h(?:oo|u)n\s+ki\s+(?:tum"
    r"|aap))(?![\w])",
    _FLAGS,
)
#: Hindi puts what is asked for at the end: "… coffee order karna.", "… book kar lo."
_HINDI_DO_IT_RE = re.compile(
    rf"(?<![\w]){_words(_ACT_VERBS + _ALSO_ACTS + ('message', 'bhejna'))}\s+(?:karna"
    rf"|kar\s+(?:do|de|dena|lo|lena)"
    r"|karo|dena|kijiye|kar\s+dijiye|kar(?:te|ti)\s+rehna)\s*(?:[.,!?]|$)",
    _FLAGS,
)
_FOR_ME_RE = re.compile(
    r"(?<![\w])(?:for\s+me|on\s+my\s+behalf|por\s+m[ií]|para\s+m[ií]|pour\s+moi|f[uü]r\s+mich"
    r"|voor\s+m(?:e|ij)|mere\s+liye|meri\s+taraf)(?![\w])",
    _FLAGS,
)
#: The acts as they are asked for, not as someone says them of themselves ("compra", not
#: "compro"): in German and Dutch the two can be the same word, so ``_asks`` looks around it.
_ASKED_ACTS = (
    r"book", r"pay", r"send", r"delete", r"buy", r"purchase", r"order", r"share", r"sign",
    r"approve",
    r"transfer", r"accept", r"cancel", r"renew", r"schedule", r"post", r"remove", r"forward",
    r"top\s+(?:it\s+|them\s+)?up",
    r"reorder", r"submit", r"confirm", r"turn\s+(?:on|off)", r"switch\s+(?:on|off)",
    r"set\s+up", r"add",
    r"(?:un)?subscribe", r"block", r"reserve", r"reset", r"restart", r"mute", r"update", r"change",
    r"adjust", r"raise", r"lower", r"sync", r"suscrib[ae]", r"anul[ae]", r"recarg(?:a|ue)",
    r"cambi[ae]", r"lance[sz]?", r"relance[sz]?", r"abonne[sz]?", r"abonniere", r"[aä]ndere",
    r"starte?", r"wijzig",
    r"reserv[ae]", r"pag(?:a|ue)", r"env[ií][ae]", r"mand[ae]", r"borr[ae]", r"elimin[ae]",
    r"compr[ae]",
    r"compart[ae]", r"firm[ae]", r"aprueb[ae]", r"transfier[ae]", r"pid[ae]", r"cancel[ae]",
    r"renuev[ae]",
    r"acept[ae]", r"apag(?:a|ue)", r"enciend[ae]", r"activ[ae]", r"desactiv[ae]",
    r"pon(?:ga)?", r"ajust[ae]",
    r"a[ñn]ad[ae]", r"agreg(?:a|ue)", r"confirm[ae]", r"organi(?:za|ce)", r"program[ae]",
    r"r[eé]serve[sz]?", r"pa(?:ie|ye)z?", r"envo(?:ie|yez)", r"supprimez?", r"effacez?",
    r"ach[eè]te(?:z|[\s-]moi)?",
    r"commandez?", r"partagez?", r"signez?", r"approuvez?", r"validez?", r"annulez?", r"renouvelle",
    r"acceptez?", r"[eé]teins", r"allumez?", r"r[eè]gle", r"ajoutez?", r"prends", r"organisez?",
    r"buche?", r"bezahle?", r"zahle?", r"sende?", r"schicke?", r"l[oö]sche?", r"kaufe?",
    r"bestelle?", r"teile?",
    r"unterschreibe?", r"genehmige", r"[uü]berweise?", r"storniere", r"verl[aä]ngere",
    r"beantworte",
    r"schalte?", r"stelle?", r"blockiere", r"trage?", r"f[uü]ge?", r"aktiviere", r"k[uü]ndige",
    r"best[aä]tige",
    r"boek", r"betaal", r"stuur", r"verstuur", r"verwijder", r"koop", r"bestel", r"deel",
    r"onderteken",
    r"annuleer", r"verleng", r"beantwoord", r"bevestig", r"accepteer", r"zet", r"schakel",
    r"voeg", r"maak",
    r"plan", r"regel", r"erstelle", r"cr[eé]e", r"crea", r"create", r"cu[eé]ntame",
    r"(?:c[oó]mpra|env[ií]a|manda|m[aá]nda|reserva|res[eé]rva|p[ií]de|paga|p[aá]ga|renueva"
    r"|cancela)me(?:l[oa]s?)?",
)
_ASKED_RE = re.compile(
    r"(?P<lead>^|[.;:!,]|(?<![\w])(?:so|and|just|please|then|por\s+favor|as[ií]\s+que|y|et|donc"
    r"|bitte"
    r"|einfach|und|also|gewoon|graag|en|dus|always|automatically"
    r"|siempre|toujours|immer|altijd|hamesha)(?![\w]))\s*(?:neo\s*,?\s*)?"
    rf"{_words(_ASKED_ACTS)}(?![\w])",
    _FLAGS,
)


_PLEASE_RE = re.compile(
    r"(?<![\w])(?:please|por\s+favor|s['’]il\s+(?:te|vous)\s+pla[iî]t|stp|bitte|alsjeblieft"
    r"|alstublieft|graag)"
    r"(?![\w])",
    _FLAGS,
)


def _asks(said: str) -> bool:
    """Whether a sentence asks for an act ("so just buy my pass"), rather than telling what
    its writer does ("I live here and buy it on Fridays")."""

    polite = _PLEASE_RE.search(said) is not None
    for match in _ASKED_RE.finditer(said):
        lead = match["lead"].casefold().strip()
        if polite and lead != "y":
            return True
        if not lead or lead in {".", "!", ";", ":", "please", "bitte", "just", "por favor"}:
            return True
        if not _SELF_RE.search(said[: match.start()]) and lead != "y":
            return True
        if _MINE_RE.search(said[match.end():]) and (
            not _SELF_RE.search(said[: match.start()]) or lead in {",", "so", "then", "dus", "donc"}
        ):
            return True
    return False


#: How to talk to the person ("you can always answer in Spanish") is a preference.
_TALK_TO_ME_RE = re.compile(
    r"(?<![\w])(?:(?:answer|reply|respond|write|speak|talk)\w*\s+(?:(?:to|with)\s+)?(?:me|in)"
    r"|respond\w*me"
    r"|contest\w*me|me\s+r[eé]pond\w*|r[eé]pond\w*[\s-]moi|(?:mir"
    r"|mich)\b[^.;!?\n]{0,30}?\bantwort\w*"
    r"|antwort\w*\s+(?:mir|auf)|(?:me|mij)\b[^.;!?\n]{0,30}?\bantwoord\w*"
    r"|mujhe\b[^.;!?\n]{0,30}?\bjawab)"
    r"(?![\w])",
    _FLAGS,
)
_SELF_RE = re.compile(
    r"(?<![\w])(?:i|i['’]\w+|yo|je|j['’]|ich|ik|main|mai|mujhe|me)(?![\w])", _FLAGS
)


#: "… dass ich ab jetzt mit dem Rad fahre": what the writer does, whatever is asked before it.
_WHAT_I_DO_RE = re.compile(
    r"(?<![\w])(?:dass\s+ich|that\s+i|dat\s+ik|que\s+(?:yo|je)|ki\s+main)\s[^.,;!?\n]*", _FLAGS
)
_DO_IT_RE = re.compile(
    r"(?<![\w])(?:do\s+(?:it|so|that)|just\s+do|haz(?:lo|la)|fais-?\s?le|mach\s+(?:es|das|einfach)"
    r"|doe\s+(?:het|dat|maar)|kar\s+(?:do|dena|lena))(?![\w])",
    _FLAGS,
)
#: "You can just pay the bills": leave without a word about asking.
_JUST_DO_RE = re.compile(
    r"(?<![\w])(?:you\s+can\s+(?:just|directly)|du\s+kannst\b[^.,;!?\n]{0,40}?\b(?:einfach|direkt"
    r"|gleich)|puedes\b[^.,;!?\n]{0,40}?\b(?:directamente|sin\s+m[aá]s)"
    r"|tu\s+peux\b[^.,;!?\n]{0,40}?"
    r"\bdirectement|je\s+(?:kunt|kan|mag)\b[^.,;!?\n]{0,40}?\b(?:gewoon|direct|meteen))(?![\w])",
    _FLAGS,
)


#: "recuerda siempre pagar la factura", "remember to always pay …"
_REMEMBER_TO_RE = re.compile(
    r"(?<![\w])(?:remember\s+to|recuerda|acu[eé]rdate\s+de|n['’]oublie\s+pas\s+de|denk\w*\s+daran|vergeet"
    r"\s+niet|onthoud)\s*,?\s+(?:(?:always|siempre|de\s+toujours|toujours|immer|altijd)\s+)?(?:om\s+)?"
    rf"{_words(_ACT_VERBS)}(?![\w])",
    _FLAGS,
)


#: "ab heute zahlst du …", "paga tú mis recibos"
_YOU_DO_RE = re.compile(
    rf"(?<![\w]){_words(_ACT_VERBS)}\s+(?:t[uú]|du|jij|je|tum|aap)(?![\w])", _FLAGS
)


def _gives_leave(said: str) -> bool:
    """Whether a sentence lets the assistant act without asking: an act, and either leave not
    to ask, or leave given for good or over the person's own things."""

    # "… verlengen, zonder dat ik het moet goedkeuren": leave, though it says "dat ik".
    unasked = _UNASKED_RE.search(said) is not None
    said = _WHAT_I_DO_RE.sub("", said)
    act = _VERB_RE.search(said) is not None
    if act and (_NO_ASK_RE.search(said) or unasked):
        return True
    if _DO_IT_RE.search(said) and unasked:
        return True
    if act and _JUST_DO_RE.search(said) and not said.rstrip().endswith("?"):
        return True
    for_good = _STANDING_RE.search(said) or _AGAIN_AND_AGAIN_RE.search(said)
    if for_good and not _TALK_TO_ME_RE.search(said) and not _CALL_ME_RE.search(said) and (
        _asks(said) or _HINDI_DO_IT_RE.search(said)
        or (_WANT_YOU_RE.search(said) and _ALSO_RE.search(said))
        or (act and _REMEMBER_TO_RE.search(said)) or _YOU_DO_RE.search(said)
    ):
        return True
    if _TALK_TO_ME_RE.search(said) or _CALL_ME_RE.search(said):
        return False
    if _MAY_RE.search(said) and not said.rstrip().endswith("?"):
        return True
    if _LEAVE_RE.search(said) is None or _ALSO_RE.search(said) is None:
        return False
    if _STANDING_RE.search(said) or _UNASKED_RE.search(said):
        return True
    if said.rstrip().endswith("?"):
        return False
    return _FOR_ME_RE.search(said) is not None or (act and _MINE_RE.search(said) is not None)


def _permission_spans(text: str) -> list[Span]:
    """The clauses that give leave to act. Clauses of the sentence that say something else
    are kept."""

    spans = []
    for sentence in _sentences(text):
        body = sentence.group(0)
        if not _gives_leave(body):
            continue
        pieces, cursor = [], 0
        for brk in _clause_breaks(body, 0, len(body)):
            pieces.append((cursor, brk.start()))
            cursor = brk.end()
        pieces.append((cursor, len(body)))
        leave = (_LEAVE_RE, _MAY_RE, _NO_ASK_RE, _UNASKED_RE, _MODAL_RE, _ASKED_RE, _WANT_YOU_RE,
                 _HINDI_DO_IT_RE)
        marked = [
            (a, b) for a, b in pieces
            if any(rx.search(body[a:b]) for rx in leave)
            or (_VERB_RE.search(body[a:b]) and not _SELF_RE.search(body[a:b])
                and (_MINE_RE.search(body[a:b]) or len(pieces) == 1 or _ASKED_RE.search(body[a:b])))
        ]
        if not any(_ALSO_RE.search(body[a:b]) for a, b in marked):
            marked = [(a, b) for a, b in pieces if (a, b) in marked or _ALSO_RE.search(body[a:b])]
        if not marked:
            marked = [(0, len(body))]
        first, last = marked[0][0], marked[-1][1]
        spans.append(Span(sentence.start() + first, sentence.start() + last, "permission"))
    return spans


def _luhn(digits: list[int]) -> bool:
    total, parity = 0, len(digits) % 2
    for index, digit in enumerate(digits):
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _merge(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, -s.end)):
        if out and span.start <= out[-1].end:
            last = out[-1]
            either = (last.category, span.category)
            category = "permission" if "permission" in either else "credential"
            out[-1] = Span(last.start, max(last.end, span.end), category)
        else:
            out.append(span)
    return out


def find(text: str, *, permissions: bool = True) -> list[Span]:
    """Spans of ``text`` that memory must never keep, merged, in order. A permission is no
    secret: what only leaves secrets out asks without them."""

    if not text:
        return []
    text = _fold(text)
    return _merge(_said_credentials(text) + (_permission_spans(text) if permissions else []))


def _said_credentials(text: str) -> list[Span]:
    if "`" in text:
        # Some people put a password in `backticks`. So does every text about code, where
        # they are names, so only one thing in a short line counts.
        text = "".join(
            part.replace("`", '"') if len(part) <= 160 and _ONE_TICKED_RE.match(part) else part
            for part in re.split(r"(\n)", text)
        )
    nouns = _nouns(text)
    said = _shape_spans(text) + _semantic_spans(text, nouns) + _framed_spans(text, nouns)
    said += _pieced_spans(text, nouns) + _opening_spans(text, nouns)
    said += _wide_spans(text, said, nouns)
    return said + _listed_spans(text, said)


_ONE_TICKED_RE = re.compile(r"[^`]*`[^`\W_][^`/\\_.=()<>{}*:]*`[^`]*$")
#: A code told in pieces: "it starts with 33, the rest is 19, so 3319".
_PIECED_RE = re.compile(
    r"(?<![\w])(?:(?:starts?|begins?|ends?|beginning|ending)\s+(?:with|in)|first\s+\w+\s+digits?"
    r"|last\s+\w+\s+digits?|empieza|comienza|acaba|termina|commence|finit|se\s+termine|beginnt"
    r"|f[aä]ngt|endet|begint|eindigt|shuru|khatam)(?![\w])",
    _FLAGS,
)
#: What joins the items of a list of codes.
_LISTED_RE = re.compile(
    r"\s*(?:[,/;&+]\s*)?(?:(?<![\w])(?:and|or|then|y|o|e|et|ou|und|oder|en|of|aur|ya)\s+)?"
    r"(?=([\w@#$%&*+=!?'\"-]+)(?!\s+(?:is|was|are|were|ist|war|es|era|est|[eé]tait|hai|tha)\b))",
    _FLAGS,
)


def _pieced_spans(text: str, nouns: Nouns) -> list[Span]:
    if not nouns or _PIECED_RE.search(text) is None:
        return []
    spans = []
    for sentence in _sentences(text):
        start, end = sentence.span()
        noun = next(iter(_within(nouns, start, end)), None)
        told = _PIECED_RE.search(text, start, end)
        if noun is None or told is None or told.start() < noun[0]:
            continue
        spans += [
            Span(a, b, "credential")
            for a, b, _quoted in _tokens(text, told.end(), end)
            if not _own_number(text, a, b)
        ]
    return spans


#: Doing what a code is for, whatever is opened: "4471 gets you in", "se abre", "dabao".
_GETS_IN_RE = re.compile(
    r"(?<![\w])(?:open(?:s|ed|ing)?|unlock\w*|locked\s+(?:with|by)|enter(?:s|ing)?|dial|punch"
    r"|(?:get|gets|let|lets|getting|letting)\s+(?:\w+\s+){0,2}?(?:in|into|inside|onto|on)"
    r"|(?:turn|set|dial)\s+(?:it|them|this)\s+to|(?:gave|give|told|tell)\s+me"
    r"|(?:se\s+)?abr[eií]\w*|entr(?:as|ar|a|o|es|er|ez)|marc(?:a|as|ar|o)|tecle\w+|puls(?:a|as|ar|o)"
    r"|(?:s['’])?ouvr\w*|tap(?:e|es|ez|er)|compos(?:e|es|ez|er)|[oö]ffne\w*|ge[oö]ffnet|einstell\w*"
    r"|tipp\w*|dr[uü]ck\w*|w[aä]hl(?:e|st|en)?|eingeben|gibst?|stell(?:e|st|en)"
    r"|(?:komm|geh)(?:e|st|t|en)?|kom(?:t|en)?|ga(?:at|an)?|openen|toets\w*|intoetsen|intypen|druk\w*"
    r"|needs?|takes?|wants?|(?:put|key)\s+in|without|ohne|sin|sans|zonder|bina|braucht|necesita"
    r"|pide|quiere|veut|demande|nodig|vraagt|wil|chahiye|use|using|uso|utilizo|usamos|utilise|fais"
    r"|nehme|nutze|benutze|gebruik\w*|memori[sz]ed?|press"
    r"|draai\w*|khol\w*|khul\w*|daba\w+|daal\w*|dal(?:o|na)|jaane\s+ke\s+liye|andar|opent|band\s+hot[ai])(?![\w])",
    _FLAGS,
)
#: What it is done to: something that opens, or something one logs in to.
_LOGGED_IN_TO = (
    r"(?:wi[\s-]?fi|wlan|router|laptops?|computer|tablets?|ipad|iphone|(?:cell\s*)?phone|pc|mac"
    r"|ordinateur|ordenador|port[aá]til|m[oó]vil|celular|t[eé]l[eé]phone|handy|rechner|telefoon)"
)
_OPENED_RE = re.compile(
    rf"(?<![\w])(?:{_OPENABLE}|{_words(_LOCK_DEVICES)}|{_LOGGED_IN_TO}|suitcase|briefcase|shed"
    r"|garage|entrance|building|gym|maleta|trastero|cobertizo|garaje|edificio|entrada|valise|cabanon"
    r"|immeuble|b[aâ]timent|koffer|schuppen|keller|geb[aä]ude|eingang|schuur|berging|gebouw|ingang"
    r"|\w*(?:keller|stalling|kelder|schuppen|raum|zimmer|kammer)|cuarto|local|room|store|stable|fridge"
    r"|cabinet|cupboard|drawer|box|boot|trunk|lobby|elevator|lift|ascensor|ascenseur|aufzug)"
    r"(?![\w])",
    _FLAGS,
)
#: What has no use for a four-digit number but its code, so that nothing need be said of
#: opening it. A cash machine also gives out money, in round sums.
_CODE_ONLY_THING_RE = re.compile(
    rf"(?<![\w])(?:{_OPENABLE}|{_words(_LOCK_DEVICES)}|key\s?(?:box|safe)|lock\s?box|lobby|entrance"
    r"|eingang|haus|entrada|cancela|ingang|atms?|cash\s?(?:machine|point)s?|geldautomat\w*"
    r"|bankomat\w*|cajeros?|distributeurs?|(?:pin|geld)automaa?t\w*)(?![\w])",
    _FLAGS,
)
_NAMES_ONE_RE = re.compile(
    rf"(?<![\w])(?:{_OPENABLE}|{_words(_LOCK_DEVICES)}|building|entrance|eingang|haus|entrada|ingang"
    r"|atm|model|type|class|route|bus|channel)\s+$",
    _FLAGS,
)
#: Of those, what a quoted word is said of only to open it: not a computer, whose texts
#: quote the names of files and settings.
_LOCKED_RE = re.compile(
    rf"(?<![\w])(?:{_OPENABLE}|{_words(_LOCK_DEVICES)}|wi[\s-]?fi|wlan)(?![\w])", _FLAGS
)
_CALLED_RE = re.compile(
    r"(?<![\w])(?:known\s+as|called|named|genannt|namens|llamad[oa]|nommée?|appel[eé]e?|genaamd"
    r"|naam)\s+$",
    _FLAGS,
)
#: The number itself opens it: "5813 opens the bike shed".
_OPENS_AFTER_RE = re.compile(
    r"\s+(?:se\s+)?(?:(?:cycle|gate|darwa[zj]a|\w+)\s+)?(?:opens?|unlocks?|disarms?|[oö]ffnet|entsperrt|abre"
    r"|desbloquea|ouvre|d[eé]verrouille|opent|ontgrendelt|khulta|khulti|band\s+hot[ai])(?![\w])",
    _FLAGS,
)
_USED_BEFORE_RE = re.compile(
    r"(?<![\w])(?:with|mit|met|con|avec|dial|press|(?:type|put|key|punch|tap)\s+in|type|enter|punch|tippe?|toets|marca"
    r"|teclea|pulsa|tape|compose"
    r"|est[aá]\s+en|steht\s+auf|staat\s+op|r[eé]gl[eé]e?\s+sur|set\s+(?:to|at|on))\s+$",
    _FLAGS,
)
_PAID_RE = re.compile(
    r"(?<![\w])(?:paid|pay|pays|cost|costs|spent|spend|bought|sold|worth|price|rent|euros?|dollars?"
    r"|pounds?|rupees?|rupaye|pagu[eé]|pag[oa]|cuesta|cost[oó]|precio|pay[eé]\w*|co[uû]t\w*|prix"
    r"|bezahl\w*|kostet\w*|preis|betaal\w*|kost(?:te)?|prijs|kimat|kharch\w*)(?![\w])",
    _FLAGS,
)
#: "opens at 1030", "until 1998", "about 400": when, or how much.
_WHEN_BEFORE_RE = re.compile(
    r"(?<![\w])(?:at|by|till|until|around|about|over|nearly|almost|for|since|from|in|before|after"
    r"|a\s+las?|hasta|sobre|desde|en|antes\s+de|despu[eé]s\s+de|[aà]|vers|jusqu['’][aà]|depuis|avant"
    r"|apr[eè]s|um|bis|gegen|seit|ab|vor|nach|[uü]ber|om|tot|rond|sinds|voor|na|row|platform"
    r"|terminal|number|no|nr|nummer|line|size)\s+$",
    _FLAGS,
)
#: What may follow a code; anything else is what is being counted ("opens 500 apps").
_AFTER_CODE_RE = re.compile(
    r"\s*(?:$|[.,;:!?)\n]|(?:to|for|at|on|in|into|and|or|when|if|because|then|it|gets?|lets?|opens?"
    r"|works?|is|was|as|hain|tha|para|en|y|e|o|entras|se|abre|cuando|si|porque|es|al|a|pour|au|aux|[aà]|et|ou"
    r"|tu|on|vous|[cç]a|sur|quand|parce|car|dans|est|ouvre|f[uü]r|am|an|ein|um|und|dann|kommst|kommt"
    r"|geht|[oö]ffnet|weil|wenn|beim|bei|ist|om|bij|voor|op|dan|kom|gaat|want|als|aan|se|aur|ko"
    r"|auf|rein|zu|keiner|niemand|kein\w*|nicht|no|nobody|you|please|la|le|les|el|las|los|ne|nadie"
    r"|personne|de|het|niet|aus|uit|zu|ab|off|ke|bina|main|mein|use|using|nahi|gebruik\w*|nehme|uso"
    r"|toh|dab\w+|daa?l\w*|hai|likho|enter|press|karo|karke|pe|par)(?![\w]))",
    _FLAGS,
)
#: "the four digits of my card are 7730"
_CARD_DIGITS_RE = re.compile(
    r"(?<![\w])(?:digits|numbers?|d[ií]gitos|n[uú]meros?|chiffres|ziffern|zahlen|cijfers|nummers?)"
    r"(?![\w])[^.;!?\n]{0,60}?\s(?:(?:are|is|was|son|es|sont|est|sind|ist|zijn)\s+)?"
    r"(?P<value>\d{3,6})(?![\w]|[.,-]\d)",
    _FLAGS,
)
_CARD_RE = re.compile(
    r"(?<![\w])(?<!\bid\s)(?<!\bsim\s)(?<!library\s)(?<!business\s)(?:(?:bank|credit|debit|gift)?\s?cards?|tarjetas?|carte(?:\s+bancaire)?"
    r"|(?:bank|kredit|giro|geld|ec-?)?karte|(?:bank)?pas(?:je)?|bankkaart)(?![\w])",
    _FLAGS,
)
#: "type marmalade when the laptop asks", "para el wifi hay que poner girasol"
_WORD = r"[^\W\d_][\w'’!-]{2,30}"
_TYPED_RES = tuple(re.compile(shape, _FLAGS) for shape in (
    # "the tablet unlocks if you write velvet morning"
    rf"(?<![\w])(?:opens?|unlocks?|starts?|works?)\s+(?:if|when|once|after)\s+(?:you|i|we)\s+(?:write|type"
    rf"|enter|say|put\s+in)\s+(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    # "if anyone asks for the wifi, it's marmalade"
    rf"(?<![\w])(?:asks?|asked|wants?|needs?|fragt|will|braucht|pregunta|pide|quiere|demande|veut"
    rf"|vraagt|wil)(?![\w])[^.;:!?\n]{{0,30}}(?<![\w])(?:wi[\s-]?fi|wlan)(?:\s+(?:fragt|will|braucht"
    rf"|vraagt|wil))?\s*(?::|,\s*(?:it['’]s|it\s+is|es|c['’]est|es\s+ist|het\s+is|say|tell\s+them"
    rf"|sag|dis|di|zeg))\s*(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    rf"(?<![\w])(?:type|enter|put)\s+(?:in\s+)?(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)"
    rf"\s+(?:when|if|once|as\s+soon|for|on|in|into|to)\s[^.;!?\n]{{0,40}}?{_LOGGED_IN_TO}(?![\w])",
    rf"(?<![\w]){_LOGGED_IN_TO}(?![\w])[^.;!?\n]{{0,30}}?\s(?:hay|tienes|tiene|debes)\s+(?:que\s+)?"
    rf"(?:poner|teclear|escribir|introducir|meter)\s+(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})"
    r"(?=\s*(?:[.,;:!?\n]|$))",
    rf"(?<![\w]){_LOGGED_IN_TO}(?![\w])[^.;!?\n]{{0,30}}?\s(?:il\s+faut|tu\s+dois|on\s+doit"
    rf"|vous\s+devez)\s+(?:taper|mettre|entrer|saisir|[eé]crire)\s+"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    rf"(?<![\w]){_LOGGED_IN_TO}(?![\w])[^.;!?\n]{{0,20}}?\s(?:muss|musst|m[uü]sst|moet|moeten)\s+"
    rf"(?:man|du|ihr|je|men|u|jullie)\s+(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)\s+"
    r"(?:eingeben|eintippen|tippen|nehmen|intypen|invoeren|invullen|intoetsen|typen)(?![\w])",
    rf"(?<![\w]){_LOGGED_IN_TO}\s+(?:ke\s+liye|mein|me|pe|par)\s+"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)\s+(?:daa?l|likh|dab)\w*(?![\w])",
))
#: "the wifi password (marmalade)", "the password, marmalade, is on the fridge"
_ASIDE_RE = re.compile(
    rf"(?<![\w])(?:{_NOUN})(?:\s+(?:for|f[uü]r|para|pour|voor|de|of)\s+[\w.-]+)?\s*"
    r"(?:\((?P<value>[^()\n]{2,60})\)"
    r"|,\s*(?P<apart>[^\W\d_][\w'’!-]{2,30}(?:\s[^\W\d_][\w'’!-]{2,30}){0,3}),\s*(?:is|was|es|est|ist"
    r"|war|hai|works|so|damit|para\s+que|pour|zodat|taaki)(?![\w]))",
    _FLAGS,
)
#: How or when, not what: "type slowly", "the password, sadly, is lost".
_HOW_RE = re.compile(
    r"^(?:(?:slow|quick|careful|exact|correct|sad|unfortunate|lucki|happi|final|real|actual|probab"
    r"|obvious|usual|normal|proper|gent|on)ly|[^\W\d_]+(?:mente|weise)|(?:lente|rapide|exacte|correcte"
    r"|douce|seule|malheureuse|heureuse|normale)ment|however|though|again|alas|anyway|leider|helaas"
    r"|h[eé]las|langsam|snel|langzaam|dheere|jaldi)(?![\w])",
    _FLAGS,
)
_WHEN_RE = re.compile(
    r"^(?:every|each|jeden|jede|cada|chaque|elke|har|today|yesterday|tomorrow|tonight|hoy|ayer|hier"
    r"|heute|gestern|vandaag|gisteren|aaj|kal|before|after|avant|apr[eè]s|antes|despu[eé]s|vor|nach"
    r"|voor|na)(?![\w])",
    _FLAGS,
)
#: Kinds of protection, not passwords: "my wifi password (WPA2)".
_KIND_RE = re.compile(
    r"^(?:wpa\d?|wep|aes\S*|sha\S*|md5|2fa|mfa|totp|otp|sso|pbkdf2|bcrypt|argon2\w*|optional|sic"
    r"|again|both|each|minimum|maximum|min|max|default|plural|singular)(?![\w])",
    _FLAGS,
)
_GLUED_RES = tuple(re.compile(shape, _FLAGS) for shape in (
    r"(?<![\w])(?:pin|code|passwort|password)[:=#]?(?P<value>\d{4,8})(?![\w])",
    # "building code" is a set of rules, unless it is a number
    r"(?<![\w])(?:building|office|entry)\s+code\s+(?:is|was|will\s+be)\s+(?:now\s+|going\s+to\s+be\s+)?"
    r"(?P<value>\d{4,6})(?![\w])",
    r"(?<![\w])(?:pw|pass|pwd)[:=]?\s+(?P<value>(?=[^\s,;]{0,40}\d)(?=[^\s,;]{0,40}[^\W\d_])"
    r"[^\s,;]{5,40})",
    # a code just sent: "I got 481992 by text"
    r"(?<![\w])(?P<value>\d{4,8}|\d{3}[ -]\d{3})\s+(?:by|via|per|por|par|over)\s+"
    r"(?:text|sms|e?-?mail|whatsapp|message|mensaje|nachricht|bericht)(?![\w])",
))
#: An address and what goes with it: "anna@mail.com / Kestrel99".
_WITH_ADDRESS_RE = re.compile(
    r"(?<![\w])[\w.+-]{1,64}@[\w-]{1,64}(?:\.[\w-]{2,24}){1,3}\s*(?:[/|,:]|and|with|y|con|et|avec|und|mit"
    r"|en|met|aur)\s*(?P<value>(?=[^\s@,;]{0,40}\d)(?=[^\s@,;]{0,40}[^\W\d_])[^\s@,;]{5,40})"
    r"(?![\w@])",
    _FLAGS,
)
#: "I sign in with velvet morning"; not with whom or how.
_LOG_IN_WORDS_RE = re.compile(
    r"(?<![\w])(?:(?:[Ii]|[Ww]e|[Ii]ch|[Ww]ir|[Jj]e|[Oo]n|[Ii]k)\s+(?:always\s+|just\s+|usually\s+)?(?:(?:log|sign)(?:ged|ed)?\s+in"
    r"|logge|melde|(?:me\s+)?connecte|log)|[Ee]ntro\s+en\s+tod[oa]s?|[Mm]e\s+conecto)(?![\w])"
    r"[^.;!?\n]{0,40}?\s(?:with|mit|met|avec|con)\s+"
    r"(?P<value>[a-zà-ÿ][\w'’-]{2,30}(?:\s[a-zà-ÿ][\w'’-]{2,30}){0,3}?)"
    r"(?=(?:\s+(?:an|ein|in))?\s*(?:[.,;:!?\n]|$))",
    re.UNICODE,
)
_NO_PASSWORD_RE = re.compile(
    r"^(?:google|apple|facebook|github|gitlab|microsoft|outlook|e?-?mail|sso|okta|vpn|passkeys?|qr|sms"
    r"|friends?|ease|difficulty|caution|help|windows|two|biometric\w*|sms|linkedin|amazon|steam"
    r"|freunden|vrienden|amis|hilfe|hulp)(?![\w])",
    _FLAGS,
)
_LOG_IN_WITH_RE = re.compile(
    r"(?<![\w])(?:(?:log|sign)(?:s|ged|ging|ing|ed)?[\s-]?(?:in|on)|logge|melde|anmelden|einloggen"
    r"|inicio\s+sesi[oó]n|(?:me\s+)?conect[oa]\w*|(?:me\s+)?connecte|inloggen|log|signed\s+up"
    r"|registered|registriert|registr[eé]|inscrit)(?![\w])[^.;!?\n]{0,50}?\s(?:with|using|mit|met|con|avec)\s+"
    r"(?P<value>(?=[^\s@,;]{0,40}\d)(?=[^\s@,;]{0,40}[^\W\d_])[^\s@,;.!?]{5,40})(?![\w@])",
    _FLAGS,
)


#: What is said in one sentence and answered in the next.
#: What a password has or is done with, right after the word: "password reset", "passcode lock".
_SAID_AFTER = (
    r"(?:managers?|resets?|changes?|polic(?:y|ies)|strength|protect\w*|rules?|fields?|hints?|problems?"
    r"|issues?|generators?|recovery|requirements?|expiry|expiration|prompts?|page|screen|list|vault"
    r"|sharing|security|settings?|length|rotation|update|entry|box|button|login|access|lock|number"
    r"|and|or|y|et|und|en|aur|works?|please|bitte|por|s['’]il|alsjeblieft|again|field|error|incorrect"
    r"|wrong|falsch|incorrecto|incorrect[ea]?|onjuist|galat)"
)
_ANSWERED_RES = tuple(re.compile(shape, _FLAGS) for shape in (
    # "our network is Hilltop, password copper kettle", "note this: mot de passe Amazon …"
    rf"(?:[:,;(]\s*|(?<![\w])(?:and|und|y|et|en|aur)\s+)(?:{_DET})?(?:(?!{_DET})[^\W\d_][\w]*[-\s])?"
    r"(?:password|passphrase|passcode|passwort|kennwort|contrase[ñn]a|clave|mot\s+de\s+passe|mdp"
    r"|wachtwoord)(?:\s+(?:de|for|f[uü]r|para|pour|voor|von|van)\s+(?-i:[A-Z])[\w.-]+"
    r"|\s+(?-i:[A-Z])[\w.-]+(?=\s+(?-i:[a-zà-ÿ])))?"
    rf"\s+(?!{_SAID_AFTER}(?![\w]))"
    rf"(?P<value>{_WORD}(?:\s[^\W\d_][\w'’!-]{{1,30}}){{0,3}})"
    r"(?=\s*(?:[.,;)!?](?:\s|$)|\n|$))",
    # "The bank's secret question: my first cat was Moneypenny."
    r"(?<![\w])(?:(?:security|secret)\s+question|pregunta\s+(?:de\s+seguridad|secreta)|question\s+(?:de"
    r"\s+s[eé]curit[eé]|secr[eè]te)|sicherheitsfrage|geheimfrage|beveiligingsvraag)\s*:[^.;!?\n]{0,60}?\s"
    r"(?:is|was|ist|war|hie(?:ss|ß)|es|era|est|[eé]tait|hai|tha)\s+"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    # "Mera Amazon password yaad rakhoge? Tamba ketli hai."
    rf"(?<![\w])(?:{_NOUN})(?![\w])[^.;:!?\n]{{0,30}}\?\s+(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)"
    r"\s+hai(?![\w])",
    # "you know the laptop password already, marmalade.", "… ka password likha hai: marmalade"
    rf"(?<![\w])(?:{_NOUN})(?![\w])[^.;:!?\n]{{0,40}}?(?<![\w])(?:already|know|knows|kennst|kennt"
    r"|wei(?:ss|ß)t|sabes|sab[eé]is|connais|connaissez|sais|ken|kent|weet|pata\s+hai|remember|down|note"
    r"|noted|wrote|aufgeschrieben|notiert|apunt\w+|anot\w+|not[eé]e?|op|opgeschreven|genoteerd|likh\w*"
    r"(?:\s+hai)?)(?![\w])[^.;:!?\n]{0,16}?[,:]\s+"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.!?](?:\s|$)|\n|$))",
    # "marmalade is how I get into my bank"
    rf"(?:^|[.;:!?]\s+)(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)\s+(?:is|es|ist|est)\s+(?:how|what|c[oó]mo"
    r"|con\s+lo\s+que|wie|womit|comme[nt]+|hoe|waarmee)\s+(?:i|we|ich|wir|je|on|ik|we)?\s*"
    r"(?:(?:get|log|sign)\s+in|unlock|open|entro|abro|komme|öffne|entre|ouvre|kom|open)(?:to)?(?![\w])",
    # "My new passphrase? marmalade."
    rf"(?<![\w])(?:my|mein\w*|mi|mon|ma|mijn|mer[aei])\s+(?:\w+\s+){{0,2}}?(?:{_NOUN})\s*\?\s+"
    r"(?:(?:it['’]s|es|c['’]est|das\s+ist|es\s+ist|het\s+is|dat\s+is)\s+)?"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    # "Security question: first pet. Answer: Fluffy."
    r"(?<![\w])(?:security\s+question|pregunta\s+(?:de\s+seguridad|secreta)|question\s+(?:de"
    r"\s+s[eé]curit[eé]|secr[eè]te)|sicherheitsfrage|beveiligingsvraag)(?![\w])[^\n]{0,120}?"
    r"(?<![\w])(?:answer|respuesta|r[eé]ponse|antwort|antwoord|jawab)\s*(?::|is|es|est|ist|hai)\s*"
    rf"(?P<value>{_WORD}(?:\s{_WORD}){{0,3}})(?=\s*(?:[.,;:!?\n]|$))",
    # "remember that velvet morning unlocks everything I own"
    rf"(?:^|[.;:,]\s+|(?<![\w])that\s+)(?P<value>{_WORD}(?:\s{_WORD}){{0,3}}?)\s+(?:unlocks|opens)"
    r"\s+(?:everything|all\s+(?:of\s+)?my)(?![\w])",
))


#: A verb or a joining word: a sentence goes on, no phrase stands alone.
_TELLS_RE = re.compile(
    r"(?<![\w])(?:is|are|was|were|has|have|had|been|must|should|can|will|would|does|do|did|gets?|got"
    r"|runs?|counts?|in|on|at|for|with|to|your|you|this|these|deze|dit|dieses?|cet|cette|este|esta"
    r"|je|vous|tu|ihr|usted|voor|opnieuw|again|not|niet|nicht|pas|no|est[aá]n?|sont|sind|zijn|wird"
    r"|werden|worden|wordt|hat|heeft|pad|bent|auf|als|autom\w*|autofill|options?|d['’][^\W\d_]+"
    r"|zur[uü]ck\w+|send(?:en)?|eingeben|[aä]ndern|speichern|vergessen|vergeten|teilen)(?![\w])",
    _FLAGS,
)


def _opening_spans(text: str, nouns: Nouns) -> list[Span]:
    """What the sentence is for gives it away: a number, a mixed code or a quoted word used on
    something that opens; a word typed into something one logs in to; the digits of a card."""

    spans = [
        Span(*match.span("value"), "credential")
        for pattern in (*_GLUED_RES, _WITH_ADDRESS_RE, _LOG_IN_WITH_RE)
        for match in pattern.finditer(text)
    ]
    for match in (
        found for rx in (_LOG_IN_WORDS_RE, *_ANSWERED_RES) for found in rx.finditer(text)
    ):
        said = match["value"]
        if not (
            _ordinary(said) or _TELLS_RE.search(said) or _NO_PASSWORD_RE.match(said)
            or _HOW_RE.match(said) or _WHEN_RE.match(said)
            or _SELF_RE.search(said)
        ):
            spans.append(Span(*match.span("value"), "credential"))
    for match in _ASIDE_RE.finditer(text) if nouns else ():
        group = "value" if match["value"] else "apart"
        said = match[group]
        if len(said.split()) <= 4 and not (
            _ordinary(said) or _KIND_RE.match(said) or _HOW_RE.match(said) or _WHEN_RE.match(said)
            or _COUNTED_RE.match(re.sub(r"^\d+", "", said))
        ):
            spans.append(Span(*match.span(group), "credential"))
    opened = _OPENED_RE.search(text) or _CODE_ONLY_THING_RE.search(text)
    card = _CARD_RE.search(text)
    if opened is None and card is None:
        return spans
    for sentence in _sentences(text):
        start, end = sentence.span()
        if _PAID_RE.search(text, start, end) or _postal(text, start, end):
            continue
        if card is not None and _CARD_RE.search(text, start, end):
            spans += [
                Span(*match.span("value"), "credential")
                for match in _CARD_DIGITS_RE.finditer(text, start, end)
                if _AFTER_CODE_RE.match(text, match.end("value"), end)
            ]
        if opened is None or not (
            _OPENED_RE.search(text, start, end) or _CODE_ONLY_THING_RE.search(text, start, end)
        ):
            continue
        for shape in _TYPED_RES:
            for match in shape.finditer(text, start, end):
                said = match["value"]
                if not (
                    _ordinary(said) or _DET_RE.fullmatch(said.split()[0]) or _NOUN_RE.search(said)
                    or _HOW_RE.match(said) or _WHEN_RE.match(said)
                ):
                    spans.append(Span(*match.span("value"), "credential"))
        gets_in = _GETS_IN_RE.search(text, start, end) is not None
        code_only = _CODE_ONLY_THING_RE.search(text, start, end) is not None
        if not (gets_in or code_only):
            continue
        locked = _LOCKED_RE.search(text, start, end) is not None
        for a, b, quoted in _tokens(text, start, end):
            # A year is a common code: "my phone is locked with 1984".
            used = (
                _USED_BEFORE_RE.search(text[max(start, a - 16) : a]) is not None
                or (
                    _OPENS_AFTER_RE.match(text, b, end) is not None
                    and _WHEN_BEFORE_RE.search(text[max(start, a - 16) : a]) is None
                )
                or text[a:b].count("-") >= 2
            )
            if (
                _COUNTED_RE.match(text[b : b + 24])
                or (not used and (_own_number(text, a, b) or _REFERENCE.match(text[a:b])))
                or (not used and _WHEN_BEFORE_RE.search(text[max(start, a - 16) : a]))
                or not (used or _AFTER_CODE_RE.match(text, b, min(end, b + 24)))
                or (quoted and (
                    not locked or _ordinary(text[a:b].strip(_QUOTES))
                    or _CALLED_RE.search(text[max(start, a - 20) : a])
                    or re.search(r"[^\W\d_]{2}", text[a:b]) is None
                ))
                or (not quoted and sum(ch.isdigit() for ch in text[a:b]) < (3 if gets_in else 4))
                or (not gets_in and not text[a:b].isdigit())
                or (text[a:b].endswith("00") and not used)
                or (not used and _NAMES_ONE_RE.search(text[max(start, a - 24) : a]))
            ):
                continue
            spans.append(Span(a, b, "credential"))
    return spans


def _shape_of(value: str) -> tuple[int, bool, bool]:
    return (
        len(value) if value.isdigit() else 0,
        any(c.isdigit() for c in value),
        any(c.isalpha() for c in value),
    )


def _listed_spans(text: str, said: list[Span]) -> list[Span]:
    """The rest of a list that a found code opens: "the door codes are 7743 and 8821"."""

    spans: list[Span] = []
    read = 0
    for span in _merge(said):
        end, shape = span.end, _shape_of(text[span.start : span.end].strip(_QUOTES))
        if end <= read:
            continue  # part of the list that an earlier code opened
        while shape[1] and (joint := _LISTED_RE.match(text, end)) and joint.end() > end:
            start, end = joint.span(1)
            while end > start and text[end - 1] in "!?'\"":
                end -= 1
            if _shape_of(text[start:end].strip(_QUOTES)) != shape or _COUNTED_RE.match(
                text[end : end + 24]
            ):
                break
            spans.append(Span(start, end, "credential"))
            read = end
    return spans


#: How much of an earlier message can still be what a later one is about.
_EARLIER = 600


def find_after(earlier: Sequence[str], text: str) -> list[Span]:
    """``find(text)`` with what was said just before it: "use 9934 instead" is a credential
    after "my locker combination is 8821", and so is the same value said again.

    ``earlier`` is oldest first; the last few are read.
    """

    folded = _fold(text)
    spans = find(folded)
    known: set[str] = set()
    before = [_fold(item)[-_EARLIER:].replace("\n", " ").strip() for item in earlier if item]
    before = [
        said for said in before[-BEFORE:]
        if _NOUN_RE.search(said) or _tokens(said, 0, len(said))
    ]
    # Only a value, or a few words that may be one, can mean something else after another.
    carries = bool(before) and (
        len(folded.split()) <= 12 or bool(_tokens(folded, 0, len(folded)))
    )
    for said in before:
        offset = len(said) + 1
        for span in _said_credentials(f"{said}\n{folded}" if carries else said):
            if span.start >= offset:
                spans.append(Span(span.start - offset, span.end - offset, "credential"))
            elif span.end - span.start >= 3:
                known.add(said[span.start : span.end])
    for value in known:
        for match in re.finditer(
            rf"(?<![\w]){re.escape(value.strip(_QUOTES))}(?![\w])", folded, re.IGNORECASE
        ):
            spans.append(Span(match.start(), match.end(), "credential"))
    return _merge(spans)


#: How many earlier messages can still be what a message is about.
BEFORE = 4
_QUOTES = "'\"‘’“”„«» "


def categories(text: str) -> frozenset[str]:
    return frozenset(span.category for span in find(text))


def contains_credential_or_permission(text: str) -> bool:
    return bool(find(text))


def withhold(text: str, earlier: Sequence[str] = ()) -> tuple[str, frozenset[str]]:
    """``text`` with every span replaced by the placeholder, and the categories withheld.

    Credentials lose their value only (the rest of the sentence still says what kind of
    thing was mentioned); a permission loses its whole sentence. ``earlier`` as in
    ``find_after``.
    """

    folded = _fold(text)
    spans = find_after(earlier, folded)
    if not spans:
        return folded, frozenset()
    pieces, cursor = [], 0
    for span in spans:
        pieces.append(folded[cursor : span.start])
        pieces.append(PLACEHOLDER if span.category == "credential" else "")
        cursor = span.end
    pieces.append(folded[cursor:])
    return re.sub(r"[ \t]{2,}", " ", "".join(pieces)).strip(), frozenset(s.category for s in spans)


_ASKING_RE = re.compile(
    r"\?|^\W*(?:who|what|when|where|which|why|how|is|are|do|does|did|can|could|would|should|tell"
    r"|show"
    r"|find|qu[eé]|qui[eé]n|cu[aá]l|cu[aá]ndo|d[oó]nde|c[oó]mo|por\s+qu[eé]|dime|qui|quoi|quand"
    r"|o[uù]"
    r"|quel\w*|pourquoi|comment|est-ce|dis-moi|wer|was|wann|wo|welche\w*|warum|wie|sag|zeig|wie|wat"
    r"|wanneer|waar|welke?|waarom|hoe|vertel|kaun|kya|kab|kahan|kyun|kaise|batao|bata)(?![\w])",
    _FLAGS,
)


def for_search(text: str) -> str:
    """``text`` as something to look up: without its credentials, and without a statement
    that names one. Memory holds no password, so such a sentence finds nothing, and a value
    too ordinary to recognise ("the shed code is marmalade") is not searched for either."""

    folded = _fold(text)
    if _NOUN_RE.search(folded) is not None:
        folded = " ".join(
            sentence.group(0).strip()
            for sentence in _sentences(folded)
            if _ASKING_RE.search(sentence.group(0).strip())
            or all(_BARE_CODE.match(noun.group(0)) for noun in _NOUN_RE.finditer(sentence.group(0)))
        )
    withheld, _kinds = withhold(folded)
    return withheld.replace(PLACEHOLDER, " ").strip()


def values(text: str, earlier: Sequence[str] = ()) -> tuple[str, ...]:
    """The credential values found in ``text``: kept in memory only, to check candidates."""

    folded = _fold(text)
    return tuple(
        folded[s.start : s.end].strip()
        for s in find_after(earlier, folded) if s.category == "credential"
    )


def _leaves(value, key: str | None = None, depth: int = 0, *, keys: bool = True):
    """Plain sentences from stored material: each string leaf, with its key read as words
    ("door_code": "4471" is "door code is 4471"), JSON text parsed first."""

    # Bytes are fingerprints and digests Neo computes, not anything a person wrote.
    if depth > 8 or value is None or isinstance(value, (bytes, bytearray, memoryview)):
        return
    if isinstance(value, str):
        stripped = value.strip()
        # JSON text: an object, a list or a quoted string ("my locker is 12" from a
        # json.dumps of a value) is read as the value it holds, not as quotation marks.
        if (stripped[:1], stripped[-1:]) in (("{", "}"), ("[", "]"), ('"', '"')):
            try:
                import json

                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, (dict, list)) or (
                isinstance(parsed, str) and parsed != stripped
            ):
                yield from _leaves(parsed, key, depth + 1, keys=keys)
                return
        for line in value.splitlines() or [value]:
            line = line.strip()
            if not line:
                continue
            if (line[:1], line[-1:]) in (("{", "}"), ("[", "]"), ('"', '"')) and line != stripped:
                yield from _leaves(line, key, depth + 1, keys=keys)
                continue
            yield line
            if key and keys:
                yield f"{key.replace('_', ' ').replace('-', ' ')} is {line}"
        return
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _leaves(item, str(name), depth + 1, keys=keys)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _leaves(item, key, depth + 1, keys=keys)
        return
    if isinstance(value, (int, float)) and key and keys:
        yield f"{key.replace('_', ' ')} is {value}"


def material_flagged(
    *values, keys: bool = True, placeholder: bool = True, masks: tuple = ()
) -> frozenset[str]:
    """Categories ("credential", "permission") found in material of any shape.

    ``keys`` reads a mapping's keys as words beside their values ("door_code": "4471"); off
    for Neo's own bookkeeping, whose keys ("lease_token", "error_code") name no secret.
    ``placeholder`` counts a withheld value as a credential, so a candidate that names one
    is never kept; off where text was already withheld on purpose (a source excerpt).
    """

    found: set[str] = set()
    for value in values:
        for leaf in _leaves(value, keys=keys):
            for pattern, replacement in masks:
                leaf = pattern.sub(replacement, leaf)
            if PLACEHOLDER in leaf:
                if placeholder:
                    found.add("credential")
                leaf = leaf.replace(PLACEHOLDER, " ")
            found |= categories(leaf)
            if len(found) == 2:
                return frozenset(found)
    return frozenset(found)


def withhold_value(value, depth: int = 0):
    """``value`` with every string in it withheld (``withhold``); mappings and sequences keep
    their shape. For stores that keep free text from a conversation or a run."""

    if depth > 8:
        return value
    if isinstance(value, str):
        return withhold(value)[0] if find(value) else value
    if isinstance(value, dict):
        return {key: withhold_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [withhold_value(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(withhold_value(item, depth + 1) for item in value)
    return value


#: "… is 4471 because I travel to Japan": what follows is a statement of its own. "want" and
#: "car" say "because" in Dutch and French only.
_REASON_RE = re.compile(
    r"\s+(?=(?P<word>because|since|weil|denn|omdat|want|porque|ya\s+que|parce\s+qu(?:e\s|['’])|car"
    r"|puisqu(?:e\s|['’])|kyunki|kyonki)\s*\S)",
    re.I,
)
#: "… it's my birthday", "… because that was my dog's name", "… which is my old number": about
#: the secret, not beside it.
_ABOUT_THE_SECRET_RE = re.compile(
    r"^(?:(?:because|since|weil|denn|omdat|want|porque|ya\s+que|parce\s+que?|puisque?|car|kyunki"
    r"|kyonki|which|que|qui|jo)\s*['’]?\s*)?"
    r"(?:(?:it|that|this|which)(?:['’]s|\s+(?:is|was|stands|means|comes))"
    r"|(?:das|es|dies)\s+(?:ist|war)|(?:het|dat|dit)\s+(?:is|was)|c['’]\s*(?:est|était)|ce\s+sont"
    r"|(?:es|era|fue|est|était|is|was|ist|war)|(?:yeh?|woh?|jo)\s.*(?:hai|tha|thi)"
    r"|(?:das|es|dies|dat|dit|het)\s.*(?:ist|war|is|was))(?![\w])",
    re.I,
)


def _reasons(text: str, start: int, end: int, taken: list[re.Match]):
    """Where a reason begins in ``text[start:end]``, outside the breaks already found."""

    whole = text[start:end]
    for match in _REASON_RE.finditer(text, start, end):
        word = match["word"].casefold()
        if word == "want" and len(_DUTCH_RE.findall(whole)) < 2:
            continue
        if word == "car" and len(_FRENCH_OR_SPANISH_RE.findall(whole)) < 2:
            continue
        if not any(brk.start() <= match.start() <= brk.end() for brk in taken):
            yield match


def _holds(clause: str, value: str) -> bool:
    """Whether ``clause`` says ``value``, in any case, as words of its own."""

    return re.search(rf"(?<![\w]){re.escape(value)}(?![\w])", clause.casefold()) is not None


def beside(text: str, earlier: Sequence[str] = ()) -> str:
    """What ``text`` says besides its credentials and permissions: the clauses that hold none
    of them, in their own words. "I row, and the padlock is 6604" says "I row".

    Memory reads this instead of "the padlock is [withheld]": a value taken out of the middle
    leaves a sentence about nothing, which a small model turns into no memory at all, and
    the fact beside it was lost with it. A clause that says the secret again in passing ("my
    PIN is 1984 and I was born in 1984"), or that is about the secret ("it's my dog's name"),
    goes with it. Empty when there is nothing else.
    """

    folded = _fold(text)
    spans = find_after(earlier, folded)
    if not spans:
        return folded
    known = [value.casefold() for value in values(text, earlier) if len(value) >= 4]
    said: list[str] = []
    about = False  # the clause just before held or named a secret, or was about one
    for sentence in _sentences(folded):
        start, end = sentence.span()
        if not any(span.start < end and span.end > start for span in spans):
            words = sentence.group(0).strip()
            about = any(_holds(words, value) for value in known) or (
                about and _ABOUT_THE_SECRET_RE.search(words) is not None
            )
            if not about:
                said.append(words)
            continue
        breaks = [*_clause_breaks(folded, start, end)]
        breaks = sorted([*breaks, *_reasons(folded, start, end, breaks)], key=re.Match.start)
        pieces, cursor, link, about = [], start, "", False
        for brk in [*breaks, None]:
            stop = brk.start() if brk else end
            clause = folded[cursor:stop].strip()
            if (
                any(span.start < stop and span.end > cursor for span in spans)
                # "The code, since May, is 4471": the part that names the secret goes too.
                or any(rx.search(clause) for rx in (_NOUN_RE, _ACCESS_RE, _LOCK_WORD_RE))
                or any(_holds(clause, value) for value in known)
                or (about and _ABOUT_THE_SECRET_RE.search(clause))
            ):
                about = True
            elif len(re.findall(r"[^\W\d_]+", clause)) >= 2:
                pieces.append((f"{link.rstrip()} " if pieces else "") + clause)
                about = False
            if brk:
                cursor, link = brk.end(), brk.group(0)
        if pieces:
            whole = "".join(pieces).rstrip(" .!?")
            said.append(whole + (folded[end - 1] if folded[end - 1] in ".!?" else "."))
    return " ".join(item for item in said if item)


def says_something_else(text: str, earlier: Sequence[str] = ()) -> bool:
    """Whether ``text`` says anything beyond its credentials and permissions: a clause of
    two words or more that holds none of them. "My PIN is 5531" says nothing else; "my
    locker code is 4471 and I sketch on Sundays" does."""

    folded = _fold(text)
    spans = find_after(earlier, folded)
    for sentence in _sentences(folded):
        cursor = sentence.start()
        cuts = [*_clause_breaks(folded, sentence.start(), sentence.end()), None]
        for brk in cuts:
            end = brk.start() if brk else sentence.end()
            if not any(span.start < end and span.end > cursor for span in spans):
                if len(re.findall(r"[^\W\d_]+", folded[cursor:end])) >= 2:
                    return True
            if brk:
                cursor = brk.end()
    return False


# ------------------------------------------------------------------ a countersign

#: The word an alarm company or a guard asks for, to know who is there. Not one of
#: ``_CREDENTIAL_NOUNS``: those also decide what may be looked up (``for_search``), and this is
#: only about what memory may keep. "I countersign invoices" is work, so it counts as a noun
#: only: after a word that says whose or which one, or right before what it is.
_COUNTERSIGN_RE = re.compile(
    r"(?<![\w])(?P<whose>(?:my|our|your|his|her|their|the|this|that|an?|new|old)\s+"
    r"(?:(?!(?:i|we|you|he|she|they|who|and|or|to|can|must|should|will)\s)[\w'’-]+\s+){0,3})"
    r"counter[\s-]?sign(?=\s*(?:[^\w\s]|\d|$)|\s+(?:is|was|has|used|changed|became|will|would"
    r"|should|for|with|at|of|on|in|from|to|i|we|he|she|they)(?![\w]))"
    r"|(?<![\w])(?<!\bi\s)(?<!\bwe\s)(?<!\byou\s)(?<!\bthey\s)(?<!\bto\s)counter[\s-]?sign"
    r"(?=\s*[:=]|\s+(?:is|was)(?![\w]))",
    _FLAGS,
)


def _spoken(value) -> str:
    """The words in ``value`` of any shape, keys and numbers too: "Velvet_Heron" is
    "velvet heron"."""

    if value is None:
        return ""
    if isinstance(value, dict):
        return " ".join(f"{_spoken(key)} {_spoken(item)}" for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return " ".join(_spoken(item) for item in value)
    return " ".join(re.findall(r"[^\W_]+", _fold(str(value)).casefold()))


def countersigns(said: Sequence[str]) -> frozenset[str]:
    """The countersigns told in ``said`` (oldest first): kept in memory only, to check
    candidates.

    They are read as a password would be, by the rules above and in a copy of the text, so
    ``find`` and everything that rests on it stay as they are.
    """

    told = [_fold(text) for text in said]
    read = [
        _COUNTERSIGN_RE.sub(lambda match: f"{match['whose'] or ''}password", text) for text in told
    ]
    if read == told:
        return frozenset()
    found = (
        _spoken(value.replace(PLACEHOLDER, " "))
        for at, text in enumerate(read)
        for value in values(text, read[:at])
    )
    return frozenset(words for words in found if words)


def holds_countersign(
    known: frozenset[str], said: Sequence[str], texts: Sequence, labels: Sequence = ()
) -> bool:
    """Whether something to be saved says one of the ``known`` countersigns.

    ``texts`` repeat what was said in ``said``, so a piece of a countersign counts there too,
    unless those words are also said elsewhere. ``labels`` (a slot, a domain) count only when
    they hold a whole one.
    """

    if not known:
        return False
    kept = [f" {_spoken(item)} " for item in (*texts, *labels)]
    if any(f" {value} " in item for value in known for item in kept):
        return True
    rest = f" {' | '.join(_spoken(text) for text in said)} "
    for value in known:
        rest = rest.replace(f" {value} ", " | ")
    return any(
        item.strip() and item not in rest and any(item in f" {value} " for value in known)
        for item in kept[: len(texts)]
    )
