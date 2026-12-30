"""Text safety helpers shared by every module."""
from __future__ import annotations

import re
import string

_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)?|[P^_X][^\x1b]*(?:\x1b\\)?|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SECRET = re.compile(
    r"\b(?:sk-[\w-]{8,}|ya29\.[\w.-]+|AIza[\w-]{20,})|(?<![\w-])eyJ[\w-]{10,}\.[\w.-]+"
    r"|(?<=[Bb]earer )[\w.~+/=-]{8,}", re.ASCII)
# Capture the setting's context. Only a query value ends at &. A quote can close a label like "password=".
_KEY = re.compile(r'''(((?m:^(?:export )?(?:[\w.]+[._])?)|;[ \t]*|(?P<query>[?&](?=[\w-]+=\S)))?'''
                  r'''(?:\b|(?<=_))(?i:(api[_-]?key|password|client[_-]?secret|access[_-]?token|refresh[_-]?token))'''
                  r'''(?![ \t]*[:=][ \t]*["'](?:[),;<\s]|/>))["']?[ \t]*[:=](?![=>])[ \t]*)(?![),;<\s]|/>)'''
                  r'''("[^"\\\n]*(?:\\.[^"\\\n]*)*"?|'[^'\\\n]*(?:\\.[^'\\\n]*)*'?|'''
                  r'''(?(query)[^\s&#'"]+|(?:(?<=[A-Z]=)(\S+)|[^\s,;()[\]{}'"]+)))''')
_CONDITIONAL = re.compile(r"[ \t]+if[ \t]+[\w.]+[ \t]+else\b")
_WORD = string.ascii_letters + string.digits + string.punctuation
_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)


def clean(text: str) -> str:
    """Drop terminal control sequences so model or CLI output cannot drive the console."""
    return _CONTROL.sub("", _ANSI.sub("", text.replace("\r\n", "\n")))


def trim_message(text: str) -> str:
    """Drop blank opening lines and trailing whitespace, keeping the first line's indentation."""
    return re.sub(r"\A\s*[\r\n]", "", text.rstrip())


def streaming(text: str) -> str:
    """Withhold a possible partial key, never a whole paragraph without spaces."""
    return text.rstrip(_WORD)


def _literal(match):
    """Preserve the assignment and its quotes. A streamed string need not have its closing quote yet."""
    prefix, start, query, key, value, env = match.groups()
    qualified = start and start.endswith((".", "_"))
    quote = value[0] if value[0] in "'\"" else ""
    # A compact uppercase SQL column also matches the .env rule, including the end of the statement.
    body = value[1:].removesuffix(quote) if quote else value.rstrip("'\";)")
    if (not any(c.isalnum() for c in body) or body == "%s"
            or body[0] in ":@" and body[1:].lower() == key.lower()
            or value == key or qualified and value == start.removeprefix("export ") + key
            or re.fullmatch(r"\$(?:\w+|\{[\w.]+\})", body)
            or quote == "'" and body.startswith('"') and body.endswith('"')):
        return match[0]
    if quote:
        return prefix + quote + "<secret>" + (quote if value.endswith(quote) else "")

    # Compact uppercase assignments in .env can contain code punctuation, even parentheses.
    if env:
        # An empty call, an attribute chain or a structured argument marks an expression.
        if re.match(r"\w+\.[^\W\d]\w*[.(\[]|\w+\((?:\)|\w+[.,\[])", value):
            return match[0]
        return prefix + "<secret>"

    # A qualified property must fill its line. A trailing semicolon can end a field assignment in code.
    tail = match.string[match.end():match.end() + 1]
    if start is not None and prefix == start + key + "=" and (
            query or tail in ("", "\n") or tail == ";" and not qualified):
        return prefix + "<secret>"
    if value.startswith("!!") or (value.startswith("!") and value[1:].isidentifier() and key.lower() in value.lower()):
        return match[0]

    # Calls, indexing, references, type annotations and keyword arguments are common in login examples.
    before = match.string[max(0, match.start() - 6):match.start()]
    if (tail in ("(", "[", "{") or _CONDITIONAL.match(match.string, match.end())
            or value in ("await", "new", "null", "undefined", "None", "True", "False", "true", "false")
            or value.lower() in ("str", "string", "bytes")
            or value.isidentifier() and (tail in (")", "]") or before.endswith(("const ", "let ", "var "))
                                         or "=" in prefix and (key.lower() in value.lower() or not any(c.isdigit() for c in value)))
            or re.fullmatch(r"(?:[^\W\d]\w*\.)+[^\W\d]\w*", value)):
        return match[0]
    return prefix + "<secret>" + ("." if value.endswith(".") else "")


def public_text(text: str) -> str:
    """Filter credentials before clipping. Addresses, package versions and IDs are part of the work."""
    return _KEY.sub(_literal, _SECRET.sub("<secret>", clean(text)))


def redact(text: str) -> str:
    """Diagnostics only: hide account details and anything token shaped."""
    return _UUID.sub("<id>", _EMAIL.sub("<account>", public_text(text)))


def one_line(text: str, limit: int = 160) -> str:
    text = " ".join(clean(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def fair_limit(texts, total: int) -> int:
    """The most each text may keep so that all of them fit. Short ones leave their room to the long ones."""
    left = total
    sizes = sorted(map(len, texts))
    for done, size in enumerate(sizes):
        if size * (len(sizes) - done) > left:
            return left // (len(sizes) - done)
        left -= size
    return total


def clip_middle(text: str, limit: int) -> str:
    """Bound text, keep both ends, and say how much was left out."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n…[{len(text) - limit} characters left out]…\n{text[-tail:]}"


def cut(texts, total):
    """Shorten texts so that they share the room. A short one keeps all of its words."""
    texts = list(texts)
    each = max(80, fair_limit(texts, total))
    return [clip_middle(text, each) for text in texts]
