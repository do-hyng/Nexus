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
# A template with spaces must be read as one value, including in a string of settings.
_TEMPLATE = r"\$?\{\{[ \t]*[\w.-]+[ \t]*\}\}"
_PLACEHOLDER = re.compile(_TEMPLATE + r"|%s|%\w+%|\$\{[\w.-]*\}|\{(?![\w.-]*\d)[\w.-]*\}"
                          r"|\$(?:\w+:)?\w+|<[^<>\n]+>|\*{3,}")
# A name such as x-access-token in a URL can look like a setting. Read just the
# login so a separate password in the query still gets its own check.
_HOST = r"""(?=@[^/?#\s'"])"""
_REFERENCE = r"""(?<=://)[^:/?#@\s'"]*:(?:""" + _PLACEHOLDER.pattern + ")" + _HOST
# Capture the setting's context. Only a query value ends at &. A quote can close a label like "password=".
_KEYS = r"api[_-]?key|password|client[_-]?secret|access[_-]?token|refresh[_-]?token"
_NAME = (r'''(((?m:^(?:export )?(?:[\w.]+[._])?)|;[ \t]*|(?P<query>[?&](?=[\w-]+=\S)))?'''
         rf'''(?:\b|(?<=_))(?i:({_KEYS}))''')
_VALUE = (r'''["']?[ \t]*[:=](?![=>])[ \t]*)(?![),;<\s]|/>)'''
          r'''(?P<value>"[^"\\\n]*(?:\\.[^"\\\n]*)*"?|'[^'\\\n]*(?:\\.[^'\\\n]*)*'?|''')
_KEY = re.compile(_REFERENCE + "|" + _NAME + r'''(?![ \t]*[:=][ \t]*["'](?:[),;<\s]|/>))''' + _VALUE
                  + r'''(?(query)[^\s&#'"]+|(?:(?<=[A-Z]=)(\S+)|[^\s,;()[\]{}'"]+)))''')
# Helper excerpts hide a whole word. Blanks in quotes, braces and templates belong to it.
_INSIDE = {'"': re.compile(r'(?:\\.|""|[^"\\\n])*+'), "'": re.compile(r"(?:\\.|''|[^'\\\n])*+")}
_QUOTED = "|".join(q + body.pattern + q for q, body in _INSIDE.items())
_GROUP = r"\{\{[^{}\n]*\}\}|\{(?:[^{}\n]|\}\})*\}"
_LOGIN = rf'''(?:{_GROUP}|[^:/?#@\s'"])*+:'''
_SETTING = rf'''(?:\b|(?<=_))(?P<key>(?i:{_KEYS}|pwd|pgpassword|passwd))["']?[ \t]*[:=](?![=>])[ \t]*'''
_OPTION = rf'''(?<!\S)--(?i:{_KEYS}|pwd|passwd)[ \t]++(?!--)'''
_AUTH = (r'''(?:(?P<header>(?i:\bauthorization["']?[ \t]*[:=][ \t]*))|(?<!\S)(?:-u[ \t]+|--user[ =]))'''
         rf'''(?P<quote>["'])?(?(header)(?i:(?:basic|bearer)[ \t]+)|{_LOGIN})''')
_PART = rf'''{_QUOTED}|{_GROUP}|\\.'''
_SHELL_WORD = re.compile(rf'''{_QUOTED}|(?:{_PART}|\S)++''')
_URL_WORD = rf'''(?:(?:{_PART}|[^@/\s])++|[^@/\s]++){_HOST}'''
_CREDENTIAL = re.compile(rf'''{_SETTING}|{_OPTION}|://{_LOGIN}(?=(?P<url>{_URL_WORD}))|{_AUTH}''')
_BLOCK = re.compile(r"[|>](?:[+-]?[1-9]?|[1-9][+-])[ \t]*(?:#.*)?(?=\n)")
_YAML_INDENT = re.compile(r" *(?:- +)*+")
_YAML_LINE = re.compile(r"\n( *)(.*)")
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


def _reference(body, key):
    return (not body or body == "?" or _PLACEHOLDER.fullmatch(body)
            or key and body[0] in ":@" and body[1:].lower() == key.lower())


def _literal(match):
    """Preserve the assignment and its quotes. A streamed string need not have its closing quote yet."""
    prefix, start, query, key, value, env = match.groups()
    if not value:
        return match[0]
    qualified = start and start.endswith((".", "_"))
    quote = value[0] if value[0] in "'\"" else ""
    # A compact uppercase SQL column also matches the .env rule, including the end of the statement.
    body = value[1:].removesuffix(quote) if quote else value.rstrip("'\";,)")
    if _reference(body, key):
        return match[0]
    if (not any(c.isalnum() for c in body)
            or value == key or qualified and value == start.removeprefix("export ") + key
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


def _yaml_value(text, setting, block):
    """Keep reading past blanks until the next key at the same or lower indentation."""
    start = text.rfind("\n", 0, setting.start()) + 1
    indent = _YAML_INDENT.match(text, start).end() - start
    end = block.end()
    for line in _YAML_LINE.finditer(text, end):
        if not line[2]:
            continue
        if len(line[1]) <= indent:
            break
        end = line.end()
    return text[block.start():end]


def _excerpt(text):
    # Start with all the display filter's redactions. Keep their coordinates until
    # the end: one redaction may cover the opening quote or name of the next value.
    hidden = []
    for m in _KEY.finditer(text):
        if _literal(m) != m[0]:
            hidden.append(m.span("value"))

    end = 0
    for m in _CREDENTIAL.finditer(text):
        start = m.end()
        if start < end and text[start] not in "'\"{":
            continue  # already inside a compact word
        if m["url"]:
            value = m["url"]
        elif m["key"] and m[0].rstrip().endswith(":") and (block := _BLOCK.match(text, start)):
            value = _yaml_value(text, m, block)
        else:
            rule = _INSIDE.get(m["quote"], _SHELL_WORD)
            word = rule.match(text, start)
            if not word:
                continue
            value = word[0]
        quoted = len(value) > 1 and value[0] in "'\"" and value.endswith(value[0])
        body = value[1:-1] if quoted else value.rstrip("'\";,)")
        if not _reference(body, m["key"]):
            end = max(end, start + len(value))
            hidden.append((start, end))

    parts, end = [], 0
    for start, stop in sorted(hidden):
        if start >= end:
            parts.append(text[end:start])
            quote = text[start] if text[start] in "'\"" else ""
            parts.append(quote + "<secret>" + (quote if text[stop - 1] == quote else ""))
        end = max(end, stop)
    return "".join((*parts, text[end:]))


def public_text(text: str, *, strict=False) -> str:
    """Filter credentials before clipping. Addresses, package versions and IDs are part of the work."""
    text = _SECRET.sub("<secret>", clean(text))
    return _excerpt(text) if strict else _KEY.sub(_literal, text)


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
