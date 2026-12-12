"""Validate a Nexus skill package using Python stdlib only.

Checks YAML frontmatter in SKILL.md, explicit invocation metadata in
agents/openai.yaml, local referenced resources, and accidental scaffold or
private repo artifacts. Optional art/icons and README files are not required.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from .util import decode_text

_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_KEY_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?:\s+(.*)|\s*)$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_SCAFFOLD_TEXT_RE = re.compile(
    r"\b(?:TODO|FIXME|TBD|REPLACE_ME|YOUR_SKILL(?:_NAME)?|INSERT_[A-Z0-9_]+)\b"
    r"|example-skill|Lorem ipsum|\{\{\s*[A-Za-z0-9_.-]+\s*\}\}"
)
_SCAFFOLD_FILE_RE = re.compile(
    r"(?:^|[._-])(template|stub|todo|placeholder)(?:[._-]|$)", re.IGNORECASE
)
_FORBIDDEN_DIRS = {".git", ".runtime", ".state", "inputs", "tests", ".venv"}
_FORBIDDEN_FILE_RE = re.compile(
    r"^(?:\.env(?:\..+)?|.*\.pem|.*\.key|id_rsa.*|id_ed25519.*)$", re.IGNORECASE
)


def _is_reparse_link(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            tag = getattr(st, "st_reparse_tag", 0)
            if tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT, 0):
                return True
    return False


def _is_within(path: Path, root: Path) -> bool:
    base = os.path.normcase(os.path.realpath(str(root)))
    target = os.path.normcase(os.path.realpath(str(path)))
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def _strip_inline_comment(raw: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
            continue
        if in_single:
            if ch == "'":
                in_single = False
            continue
        if ch == '"':
            in_double = True
        elif ch == "'":
            in_single = True
        elif ch == "#" and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].rstrip()
    return raw.rstrip()


def _parse_scalar(raw: str, line_no: int, rel_path: str, errors: list[dict]) -> tuple[object, bool]:
    text = _strip_inline_comment(raw.strip())
    if not text:
        return "", False
    if text[0] == '"':
        if len(text) < 2 or text[-1] != '"':
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: unterminated double-quoted string"})
            return text, False
        inner = text[1:-1]
        out: list[str] = []
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\":
                if i + 1 >= len(inner):
                    errors.append({"code": "INVALID_YAML", "path": rel_path,
                                   "message": f"line {line_no}: trailing backslash in double-quoted string"})
                    return text, False
                nxt = inner[i + 1]
                esc = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
                if nxt not in esc:
                    errors.append({"code": "INVALID_YAML", "path": rel_path,
                                   "message": f"line {line_no}: unsupported escape \\{nxt}"})
                    return text, False
                out.append(esc[nxt])
                i += 2
                continue
            if ch == '"':
                errors.append({"code": "INVALID_YAML", "path": rel_path,
                               "message": f"line {line_no}: unescaped quote in double-quoted string"})
                return text, False
            out.append(ch)
            i += 1
        return "".join(out), True
    if text[0] == "'":
        if len(text) < 2 or text[-1] != "'":
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: unterminated single-quoted string"})
            return text, False
        inner = text[1:-1]
        i = 0
        out = []
        while i < len(inner):
            if inner[i] == "'":
                if i + 1 < len(inner) and inner[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                errors.append({"code": "INVALID_YAML", "path": rel_path,
                               "message": f"line {line_no}: unescaped single quote"})
                return text, False
            out.append(inner[i])
            i += 1
        return "".join(out), True

    low = text.lower()
    if low == "true":
        return True, False
    if low == "false":
        return False, False
    if low in ("null", "~"):
        return None, False
    if re.match(r"^-?[0-9]+$", text):
        return int(text), False
    return text, False


def _parse_yaml_mapping(text: str, rel_path: str) -> tuple[dict, set[str], list[dict]]:
    """Parse a small YAML mapping subset (nested dicts, scalars, block strings, simple lists)."""
    lines = text.splitlines()
    root: dict = {}
    quoted: set[str] = set()
    errors: list[dict] = []
    # Stack entries: (parent_key_indent, expected_child_indent, container, dotted_prefix)
    stack: list[tuple[int, int | None, dict, str]] = [(-1, 0, root, "")]
    idx = 0
    total = len(lines)

    while idx < total:
        raw_line = lines[idx]
        line_no = idx + 1
        idx += 1
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line.lstrip(" ").startswith("\t"):
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: tabs are not allowed for YAML indentation"})
            continue
        lead = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line[lead:].strip()
        while len(stack) > 1 and lead <= stack[-1][0]:
            stack.pop()
        p_indent, expected, parent, prefix = stack[-1]
        if expected is None:
            stack[-1] = (p_indent, lead, parent, prefix)
        elif lead != expected:
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: inconsistent indentation (got {lead}, expected {expected})"})
            continue

        m = _KEY_LINE_RE.match(stripped)
        if not m:
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: expected 'key: value' mapping entry"})
            continue

        key = m.group(1)
        val_raw = (m.group(2) or "").strip()
        dotted = f"{prefix}.{key}" if prefix else key
        if key in parent:
            errors.append({"code": "INVALID_YAML", "path": rel_path,
                           "message": f"line {line_no}: duplicate key {dotted!r}"})
            continue

        if val_raw in ("|", "|-", ">", ">-"):
            block_lines: list[str] = []
            block_indent: int | None = None
            while idx < total:
                nxt = lines[idx]
                if not nxt.strip():
                    block_lines.append("")
                    idx += 1
                    continue
                nxt_lead = len(nxt) - len(nxt.lstrip(" "))
                if nxt_lead <= lead:
                    break
                if block_indent is None:
                    block_indent = nxt_lead
                block_lines.append(nxt[min(block_indent, nxt_lead):])
                idx += 1
            while block_lines and block_lines[-1] == "":
                block_lines.pop()
            joiner = "\n" if val_raw.startswith("|") else " "
            parent[key] = joiner.join(block_lines).strip()
            continue

        val_clean = _strip_inline_comment(val_raw)
        if not val_clean:
            # Look ahead to determine nested mapping vs simple list vs empty value.
            look = idx
            while look < total and (not lines[look].strip() or lines[look].lstrip().startswith("#")):
                look += 1
            if look < total:
                nxt = lines[look]
                nxt_lead = len(nxt) - len(nxt.lstrip(" "))
                if nxt_lead > lead:
                    if nxt[nxt_lead:].startswith("- "):
                        items: list = []
                        while idx < total:
                            lraw = lines[idx]
                            if not lraw.strip() or lraw.lstrip().startswith("#"):
                                idx += 1
                                continue
                            llead = len(lraw) - len(lraw.lstrip(" "))
                            if llead < nxt_lead:
                                break
                            if llead != nxt_lead or not lraw[llead:].startswith("- "):
                                errors.append({"code": "INVALID_YAML", "path": rel_path,
                                               "message": f"line {idx + 1}: invalid list item"})
                                idx += 1
                                continue
                            val, _ = _parse_scalar(lraw[llead + 2:], idx + 1, rel_path, errors)
                            items.append(val)
                            idx += 1
                        parent[key] = items
                        continue
                    child: dict = {}
                    parent[key] = child
                    stack.append((lead, None, child, dotted))
                    continue
            parent[key] = ""
            continue

        parsed, is_quoted = _parse_scalar(val_raw, line_no, rel_path, errors)
        parent[key] = parsed
        if is_quoted:
            quoted.add(dotted)

    return root, quoted, errors


def _split_frontmatter(text: str) -> tuple[str | None, str, str | None]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text, "MISSING_FRONTMATTER"
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:]), None
    return None, "", "UNCLOSED_FRONTMATTER"


def _strip_code_blocks(markdown: str) -> str:
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in markdown.splitlines():
        s = line.lstrip()
        if fence_char is None:
            m = re.match(r"^(`{3,}|~{3,})", s)
            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                continue
            out.append(_INLINE_CODE_RE.sub("", line))
        else:
            if s.startswith(fence_char * fence_len) and s.strip(fence_char).strip() == "":
                fence_char = None
                fence_len = 0
    return "\n".join(out)


def _clean_link_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        target = target[1:target.index(">")].strip()
    else:
        # Strip optional markdown link title: path "title" or path 'title'
        parts = re.split(r"\s+(?=[\"'])", target, maxsplit=1)
        target = parts[0].strip()
    return target


def _extract_local_links(markdown: str) -> list[str]:
    clean = _strip_code_blocks(markdown)
    found: list[str] = []
    for m in _MD_LINK_RE.finditer(clean):
        raw = _clean_link_target(m.group(1))
        if not raw or raw.startswith("#") or _SCHEME_RE.match(raw):
            continue
        path_only = raw.split("#", 1)[0].split("?", 1)[0].strip()
        if path_only:
            found.append(path_only)
    return found


def _read_utf8(path: Path, rel: str, errors: list[dict], warnings: list[dict]) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        errors.append({"code": "UNREADABLE_FILE", "path": rel, "message": str(exc)})
        return None
    if raw.startswith(b"\xef\xbb\xbf"):
        warnings.append({"code": "UTF8_BOM", "path": rel, "message": "file contains UTF-8 BOM"})
    try:
        return decode_text(raw)
    except UnicodeDecodeError as exc:
        errors.append({"code": "INVALID_UTF8", "path": rel, "message": str(exc)})
        return None


def validate(skill_dir: Path | str) -> dict:
    """Validate a skill directory and return a JSON-safe report {ok, ...}."""
    root = Path(skill_dir).expanduser().resolve()
    errors: list[dict] = []
    warnings: list[dict] = []
    frontmatter: dict = {}
    metadata: dict = {}
    checked_refs: list[dict] = []
    skill_name: str | None = None
    allow_implicit: object = None

    if not root.exists():
        errors.append({"code": "SKILL_DIR_MISSING", "path": str(root), "message": "skill directory does not exist"})
        return {"ok": False, "skill_dir": str(root), "name": None, "invocation": {},
                "frontmatter": {}, "metadata": {}, "referenced_resources": [],
                "errors": errors, "warnings": warnings}
    if not root.is_dir():
        errors.append({"code": "SKILL_DIR_NOT_DIRECTORY", "path": str(root), "message": "skill path is not a directory"})
        return {"ok": False, "skill_dir": str(root), "name": None, "invocation": {},
                "frontmatter": {}, "metadata": {}, "referenced_resources": [],
                "errors": errors, "warnings": warnings}

    # 1. SKILL.md & YAML frontmatter
    skill_md = root / "SKILL.md"
    skill_body = ""
    if not skill_md.is_file():
        errors.append({"code": "MISSING_SKILL_MD", "path": "SKILL.md", "message": "required SKILL.md is missing"})
    elif _is_reparse_link(skill_md) or not _is_within(skill_md, root):
        errors.append({"code": "PATH_ESCAPE_LINK", "path": "SKILL.md", "message": "SKILL.md escapes skill directory"})
    else:
        text = _read_utf8(skill_md, "SKILL.md", errors, warnings)
        if text is not None:
            fm_text, skill_body, fm_err = _split_frontmatter(text)
            if fm_err:
                errors.append({"code": fm_err, "path": "SKILL.md",
                               "message": "SKILL.md must begin with valid YAML frontmatter delimited by ---"})
            elif fm_text is not None:
                frontmatter, _, fm_parse_errors = _parse_yaml_mapping(fm_text, "SKILL.md")
                errors.extend(fm_parse_errors)
                raw_name = frontmatter.get("name")
                raw_desc = frontmatter.get("description")
                if not isinstance(raw_name, str) or not raw_name.strip():
                    errors.append({"code": "MISSING_FRONTMATTER_NAME", "path": "SKILL.md",
                                   "message": "frontmatter must define a non-empty string 'name'"})
                elif not _SLUG_RE.match(raw_name.strip()):
                    errors.append({"code": "INVALID_FRONTMATTER_NAME", "path": "SKILL.md",
                                   "message": f"frontmatter name {raw_name!r} must be a lowercase slug"})
                else:
                    skill_name = raw_name.strip()
                if not isinstance(raw_desc, str) or not raw_desc.strip():
                    errors.append({"code": "MISSING_FRONTMATTER_DESCRIPTION", "path": "SKILL.md",
                                   "message": "frontmatter must define a non-empty string 'description'"})
                elif _SCAFFOLD_TEXT_RE.search(raw_desc):
                    errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": "SKILL.md",
                                   "message": "frontmatter description contains scaffold placeholder text"})
            if len(skill_body.strip()) < 40:
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": "SKILL.md",
                               "message": "SKILL.md body is empty or too short to be complete"})
            elif _SCAFFOLD_TEXT_RE.search(skill_body):
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": "SKILL.md",
                               "message": "SKILL.md contains scaffold placeholder text"})

    # 2. agents/openai.yaml metadata & explicit invocation policy
    openai_yaml = root / "agents" / "openai.yaml"
    if not openai_yaml.is_file():
        errors.append({"code": "MISSING_OPENAI_YAML", "path": "agents/openai.yaml",
                       "message": "required agents/openai.yaml is missing"})
    elif _is_reparse_link(openai_yaml) or not _is_within(openai_yaml, root):
        errors.append({"code": "PATH_ESCAPE_LINK", "path": "agents/openai.yaml",
                       "message": "agents/openai.yaml escapes skill directory"})
    else:
        raw_yaml = _read_utf8(openai_yaml, "agents/openai.yaml", errors, warnings)
        if raw_yaml is not None:
            if _SCAFFOLD_TEXT_RE.search(raw_yaml):
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": "agents/openai.yaml",
                               "message": "agents/openai.yaml contains scaffold placeholder text"})
            metadata, quoted_keys, yaml_errors = _parse_yaml_mapping(raw_yaml, "agents/openai.yaml")
            errors.extend(yaml_errors)

            iface = metadata.get("interface")
            if not isinstance(iface, dict):
                errors.append({"code": "MISSING_INTERFACE_METADATA", "path": "agents/openai.yaml",
                               "message": "agents/openai.yaml must contain an 'interface' mapping"})
            else:
                for field in ("display_name", "short_description", "default_prompt"):
                    val = iface.get(field)
                    if not isinstance(val, str) or not val.strip():
                        errors.append({"code": "MISSING_REQUIRED_METADATA", "path": "agents/openai.yaml",
                                       "message": f"interface.{field} must be a non-empty string"})
                    elif f"interface.{field}" not in quoted_keys:
                        warnings.append({"code": "UNQUOTED_UI_STRING", "path": "agents/openai.yaml",
                                         "message": f"interface.{field} should be a quoted string"})
                token = f"${skill_name or 'nexus'}"
                dp = iface.get("default_prompt")
                if isinstance(dp, str) and dp.strip() and token not in dp:
                    errors.append({"code": "DEFAULT_PROMPT_MISSING_TOKEN", "path": "agents/openai.yaml",
                                   "message": f"interface.default_prompt must explicitly mention {token}"})
                for icon_key in ("icon_small", "icon_large"):
                    icon_val = iface.get(icon_key)
                    if isinstance(icon_val, str) and icon_val.strip():
                        icon_path = root / icon_val
                        if not _is_within(icon_path, root) or not icon_path.is_file():
                            errors.append({"code": "BROKEN_RESOURCE", "path": "agents/openai.yaml",
                                           "message": f"interface.{icon_key} target not found: {icon_val}"})

            pol = metadata.get("policy")
            if not isinstance(pol, dict) or "allow_implicit_invocation" not in pol:
                errors.append({"code": "MISSING_INVOCATION_POLICY", "path": "agents/openai.yaml",
                               "message": "policy.allow_implicit_invocation is required"})
            else:
                allow_implicit = pol.get("allow_implicit_invocation")
                if allow_implicit is not False:
                    errors.append({"code": "INVALID_INVOCATION_POLICY", "path": "agents/openai.yaml",
                                   "message": "policy.allow_implicit_invocation must be boolean false for explicit invocation"})

    # 3. Local referenced resources (SKILL.md + transitive local markdown references)
    md_queue: list[tuple[Path, str]] = []
    visited_md: set[str] = set()
    if skill_md.is_file() and _is_within(skill_md, root) and not _is_reparse_link(skill_md):
        md_queue.append((skill_md, "SKILL.md"))

    refs_dir = root / "references"
    if refs_dir.is_dir() and not _is_reparse_link(refs_dir):
        for entry in sorted(refs_dir.iterdir()):
            if entry.is_file() and entry.suffix.lower() == ".md":
                rel = entry.relative_to(root).as_posix()
                md_queue.append((entry, rel))

    while md_queue:
        cur_path, cur_rel = md_queue.pop(0)
        key = os.path.normcase(str(cur_path))
        if key in visited_md:
            continue
        visited_md.add(key)
        text = _read_utf8(cur_path, cur_rel, errors, warnings)
        if text is None:
            continue
        body = _split_frontmatter(text)[1] if cur_rel == "SKILL.md" else text
        if cur_rel != "SKILL.md":
            if len(body.strip()) < 20:
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": cur_rel,
                               "message": "reference document is empty or too short"})
            elif _SCAFFOLD_TEXT_RE.search(body):
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": cur_rel,
                               "message": "reference document contains scaffold placeholder text"})

        for link in _extract_local_links(body):
            norm = link.replace("\\", "/")
            if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
                errors.append({"code": "BROKEN_RESOURCE", "path": cur_rel,
                               "message": f"local reference must be relative, got {link!r}"})
                checked_refs.append({"source": cur_rel, "target": link, "exists": False})
                continue
            target = cur_path.parent / norm
            inside = _is_within(target, root)
            reparse = _is_reparse_link(target)
            exists = inside and not reparse and target.exists()
            checked_refs.append({"source": cur_rel, "target": link, "exists": bool(exists)})
            if not inside or reparse:
                errors.append({"code": "PATH_ESCAPE_LINK", "path": cur_rel,
                               "message": f"local reference escapes skill directory: {link!r}"})
            elif not exists:
                errors.append({"code": "BROKEN_RESOURCE", "path": cur_rel,
                               "message": f"broken local resource reference: {link!r}"})
            elif target.is_file() and target.suffix.lower() == ".md":
                t_rel = target.resolve().relative_to(root).as_posix()
                md_queue.append((target.resolve(), t_rel))

    # 4. Walk skill_dir for scaffold filler, symlink escapes, or private repo artifacts
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            dp = cur_dir / d
            rel = dp.relative_to(root).as_posix()
            if d in _FORBIDDEN_DIRS:
                errors.append({"code": "FORBIDDEN_ARTIFACT", "path": rel,
                               "message": f"forbidden directory inside skill package: {rel}"})
                continue
            if _is_reparse_link(dp) or not _is_within(dp, root):
                errors.append({"code": "PATH_ESCAPE_LINK", "path": rel,
                               "message": f"symlink or junction inside skill package: {rel}"})
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for f in sorted(filenames):
            fp = cur_dir / f
            rel = fp.relative_to(root).as_posix()
            if _is_reparse_link(fp) or not _is_within(fp, root):
                errors.append({"code": "PATH_ESCAPE_LINK", "path": rel,
                               "message": f"symlink file inside skill package: {rel}"})
                continue
            if _FORBIDDEN_FILE_RE.match(f):
                errors.append({"code": "FORBIDDEN_ARTIFACT", "path": rel,
                               "message": f"forbidden secret or private file inside skill package: {rel}"})
            if not rel.startswith("scripts/runtime/") and _SCAFFOLD_FILE_RE.search(f):
                errors.append({"code": "INCOMPLETE_SCAFFOLD", "path": rel,
                               "message": f"accidental scaffold/template file inside skill package: {rel}"})

    return {
        "ok": len(errors) == 0,
        "skill_dir": str(root),
        "name": skill_name,
        "invocation": {
            "allow_implicit_invocation": allow_implicit,
            "explicit_token": f"${skill_name}" if skill_name else None,
        },
        "frontmatter": frontmatter,
        "metadata": metadata,
        "referenced_resources": checked_refs,
        "errors": errors,
        "warnings": warnings,
    }
