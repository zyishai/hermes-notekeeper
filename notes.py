"""Text edits behind the write tools: frontmatter properties, exact replace, append, links.

Pure functions on a note's text. Each one raises EditRejected with a message meant
for the model, and never returns a half-edited note.
"""
import importlib
import json
import posixpath
import re
from datetime import datetime

from . import markdown, vault

_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")
_SPECIAL_START = set("-?:,.[]{}#&*!|>'\"%@`")
_YAML_WORDS = {"true", "false", "null", "~", "yes", "no", "on", "off", "y", "n", "=", "<<"}   # not text in YAML 1.1
_BROKEN_FRONTMATTER = "that change would break the note's frontmatter"
_EDIT_SHAPES = {
    "properties": 'properties must look like {"set": {"status": "done"}, "remove": ["draft"]}',
    "replace": 'each replace entry must have exactly "old_text" and "new_text" (use "" to delete the old text)',
    "append": 'append must look like {"text": "...", "heading": "Log"}; heading is optional',
}


class EditRejected(ValueError):
    pass


def _yaml_loader():
    for name in ("hermes_yaml", "yaml"):          # Hermes ships ruamel via hermes_yaml; tests use PyYAML
        try:
            return importlib.import_module(name).safe_load
        except ImportError:
            continue
    return None


load_yaml = _yaml_loader()


def _newline(text: str) -> str:
    """The note's line ending, taken from its first line (notes may mix endings)."""
    first, sep, _ = text.partition("\n")
    return "\r\n" if sep and first.endswith("\r") else "\n"


def _with_newline(text: str, nl: str) -> str:
    return text.replace("\r\n", "\n").replace("\n", nl)


def _split(text: str):
    """(byte-order mark, frontmatter lines or None, body, newline). The lines exclude the --- fences."""
    bom = markdown.BOM if text.startswith(markdown.BOM) else ""
    text = text[len(bom):]
    nl = _newline(text)
    lines = text.split("\n")
    if not markdown.opens_frontmatter(lines):
        return bom, None, text, nl
    end = markdown.frontmatter_end(lines)
    if end is None:
        raise EditRejected("the note's frontmatter has no closing '---' line, so properties can't be edited safely")
    return bom, [line.rstrip("\r") for line in lines[1:end]], "\n".join(lines[end + 1:]), nl


def _join(bom: str, fm, body: str, nl: str) -> str:
    return bom + "---" + nl + "".join(line + nl for line in fm) + "---" + nl + body


def _load_properties(fm):
    """The properties in the frontmatter lines, or None if they can't be read as a property list."""
    try:
        data = load_yaml("\n".join(fm))
    except Exception:
        return None
    if data is None:
        return {}
    return data if isinstance(data, dict) else None


def _yaml_ok(fm) -> bool:
    return load_yaml is None or _load_properties(fm) is not None


def _is_date(s: str) -> bool:
    try:
        datetime.fromisoformat(s)
        return True
    except ValueError:
        return False


def _plain_ok(s: str) -> bool:
    if not s or s != s.strip() or any(ord(c) < 32 for c in s):
        return False
    if _DATE.match(s):
        return _is_date(s)
    if s[0] in _SPECIAL_START or ":" in s or " #" in s or s.lower() in _YAML_WORDS:
        return False
    for parse in (lambda v: int(v, 0), float):
        try:
            parse(s.replace("_", ""))
            return False
        except ValueError:
            pass
    return True


def _scalar(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return value if _plain_ok(value) else json.dumps(value, ensure_ascii=False)
    raise EditRejected("property values must be text, numbers, true/false, empty, or a list of those")


def _render(key: str, value) -> list:
    if isinstance(value, list):
        if not value:
            return [f"{key}: []"]
        return [f"{key}:"] + [f"  - {_scalar(v)}".rstrip() for v in value]
    text = _scalar(value)
    return [f"{key}: {text}" if text else f"{key}:"]


def _block_end(fm, start: int) -> int:
    """Index after the lines that belong to the key on line `start`: indented lines and list items,
    with the blank lines and comments between them."""
    end = start + 1
    for i in range(start + 1, len(fm)):
        line = fm[i]
        if line.strip() and line.startswith((" ", "\t", "-")):
            end = i + 1
        elif line.strip() and not line.startswith("#"):
            break
    return end


def _key_of(line: str):
    """The property name on a top-level `name: value` line, without quotes, or None."""
    name, colon, value = line.partition(":")
    name = name.rstrip()
    if not colon or not name or name[0] in " \t#-" or (value and not value[0].isspace()):
        return None
    if len(name) > 2 and name[0] == name[-1] and name[0] in "\"'":
        return name[1:-1]
    return name


def _find_key(fm, key: str):
    for i, line in enumerate(fm):
        if _key_of(line) == key:
            return i, _block_end(fm, i)
    return None


def _check_only_changed(before, after, rendered, touched) -> None:
    """Raise unless `after` is `before` with just the `touched` properties changed to `rendered`."""
    old, new, wanted = _load_properties(before), _load_properties(after), _load_properties(rendered)
    if new is None or wanted is None:
        raise EditRejected(_BROKEN_FRONTMATTER)
    expected = {**{k: v for k, v in old.items() if k not in touched}, **wanted}
    for key in {*expected, *new}:
        if key not in new or key not in expected or repr(new[key]) != repr(expected[key]):
            raise EditRejected(f"changing the properties would damage '{key}'; use replace on the exact text instead")


def set_properties(text: str, values=None, remove=None) -> str:
    """Set and remove frontmatter keys, keeping every other line as it was."""
    values, remove = values or {}, remove or []
    if not isinstance(values, dict) or not isinstance(remove, list):
        raise EditRejected("properties needs 'set' as an object and 'remove' as a list of names")
    for key in [*values, *remove]:
        if not isinstance(key, str) or not _KEY.match(key):
            raise EditRejected(f"property name {key!r} isn't allowed: use letters, digits, _ or -, starting with a letter")
    bom, original, body, nl = _split(text)
    was_valid = original is None or _yaml_ok(original)
    if not was_valid and not any(_key_of(line) for line in original):
        raise EditRejected("this note starts with '---' but has no property list there, so properties can't be set")
    fm, rendered = list(original or []), []
    for key in remove:
        found = _find_key(fm, key)
        if found:
            del fm[found[0]:found[1]]
    for key, value in values.items():
        lines = _render(key, value)
        rendered += lines
        found = _find_key(fm, key)
        if found:
            fm[found[0]:found[1]] = lines
        else:
            fm.extend(lines)
    if original is None and not fm:
        return text
    if was_valid and load_yaml:
        _check_only_changed(original or [], fm, rendered, {*values, *remove})
    return _join(bom, fm, body, nl)


def frontmatter_ok(text: str) -> bool:
    try:
        fm = _split(text)[1]
    except EditRejected:
        return False
    return fm is None or _yaml_ok(fm)


def replace_once(text: str, old: str, new: str) -> str:
    """Replace `old` with `new`; `old` must occur exactly once."""
    if not isinstance(old, str) or not old:
        raise EditRejected("old_text is empty")
    if not isinstance(new, str):
        raise EditRejected("new_text must be text")
    if "\n" in old and _with_newline(old, "\r\n") in text:
        old, new = _with_newline(old, "\r\n"), _with_newline(new, "\r\n")
    elif _newline(text) == "\r\n":
        new = _with_newline(new, "\r\n")
    count = text.count(old)
    if count == 0:
        raise EditRejected("old_text was not found in the note; copy it exactly from notes_read")
    if count > 1:
        raise EditRejected(f"old_text matches {count} places; include more surrounding text so it matches once")
    return text.replace(old, new, 1)


def _headings(lines) -> list:
    """(index, level, title) of each heading outside frontmatter and code blocks."""
    end = markdown.frontmatter_end(lines)
    in_code = markdown.code_lines(lines)
    found = ((i, markdown.heading(lines[i])) for i in range(0 if end is None else end + 1, len(lines)) if not in_code[i])
    return [(i, *h) for i, h in found if h]


def append_text(text: str, addition: str, heading=None) -> str:
    """Add text at the end of the note, or at the end of the section under `heading`."""
    if not isinstance(addition, str) or not addition.strip():
        raise EditRejected("there is no text to append")
    nl = _newline(text)
    add = _with_newline(_with_newline(addition, "\n").rstrip("\n"), nl)
    if not heading:
        return (text if not text or text.endswith("\n") else text + nl) + add + nl
    lines = text.split("\n")
    headings = _headings(lines)
    want = str(heading).strip()
    want = (markdown.heading(want) or (0, want))[1]

    def titled(title):
        return [h for h in headings if vault.same_name(h[2]) == vault.same_name(title)]

    hits = titled(want) or titled(want.lstrip("#").strip())
    if not hits:
        names = ", ".join(h[2] for h in headings[:20]) or "none"
        raise EditRejected(f"heading '{want}' was not found; headings in this note: {names}")
    if len(hits) > 1:
        raise EditRejected(f"heading '{want}' appears {len(hits)} times; use replace with nearby text instead")
    index, level, _ = hits[0]
    end = next((i for i, lvl, _ in headings if i > index and lvl <= level), len(lines))
    pos = end
    while pos - 1 > index and not lines[pos - 1].strip():
        pos -= 1
    cr = nl[:-1]
    block = [line + cr for line in add.split(nl)]
    if pos == len(lines):           # the section ends the note and its last line has no line ending
        lines[-1] += cr
        block[-1] = block[-1].removesuffix(cr)
    lines[pos:pos] = block
    return "\n".join(lines)


def _check_shape(field: str, value, allowed: set, required=frozenset()) -> None:
    if not isinstance(value, dict) or not required <= set(value) <= allowed:
        raise EditRejected(_EDIT_SHAPES[field])


def apply_edits(text: str, properties=None, replace=None, append=None) -> str:
    """Properties, then each replace in order, then append. Any failure raises before returning."""
    if not (properties or replace or append):
        raise EditRejected("give at least one of properties, replace or append")
    frontmatter_was_ok = frontmatter_ok(text)
    if properties:
        _check_shape("properties", properties, {"set", "remove"})
        text = set_properties(text, properties.get("set"), properties.get("remove"))
    if replace:
        if not isinstance(replace, list):
            raise EditRejected("replace must be a list of {old_text, new_text}")
        for r in replace:
            _check_shape("replace", r, {"old_text", "new_text"}, {"old_text", "new_text"})
            text = replace_once(text, r["old_text"], r["new_text"])
    if append:
        _check_shape("append", append, {"text", "heading"}, {"text"})
        text = append_text(text, append["text"], append.get("heading"))
    if frontmatter_was_ok and not frontmatter_ok(text):
        raise EditRejected(_BROKEN_FRONTMATTER)
    return text


def without_md(path: str) -> str:
    return path[:-3] if path.lower().endswith(".md") else path


class LinkIndex:
    """Which notes a link target can mean. As in Obsidian, a target is a note's path
    without .md, or the end of one ('Idea', 'Ideas/Idea'), ignoring case."""

    def __init__(self, paths):
        self._notes = {}
        for path in paths:
            parts = without_md(path).split("/")
            for i in range(len(parts)):
                self._notes.setdefault(vault.same_name("/".join(parts[i:])), []).append(path)

    def notes(self, target: str) -> list:
        """The notes `target` can mean. A note whose full path is the target wins."""
        key = vault.same_name(without_md(target.strip()))
        return self.exact(target) or self._notes.get(key, [])

    def exact(self, path: str) -> list:
        """The notes whose full path is `path`, with or without .md."""
        key = vault.same_name(without_md(path.strip()))
        return [p for p in self._notes.get(key, []) if vault.same_name(without_md(p)) == key]


def _swap_targets(line: str, swap) -> str:
    """Replace the target of each [[link]] in a line, skipping links inside inline code.

    `swap(target)` returns the new target, or None to leave the link alone."""
    spans = iter(markdown.code_spans(line))
    span = next(spans, None)
    out, copied, pos = [], 0, 0
    while (start := line.find("[[", pos)) != -1:
        while span and span[1] <= start:
            span = next(spans, None)
        if span and span[0] <= start:
            pos = span[1]
            continue
        end = line.find("]]", start + 2)
        if end == -1:
            break
        begin = line.rfind("[[", start, end) + 2
        pos = end + 2
        cut = next((i for i in range(begin, end) if line[i] in "#|"), end)
        if line[cut] == "|" and line[cut - 1] == "\\":      # [[Note\|text]] inside a table
            cut -= 1
        new = swap(line[begin:cut])
        if new is not None and new != line[begin:cut]:
            out += [line[copied:begin], new]
            copied = cut
    return "".join([*out, line[copied:]])


def rewrite_links(text: str, old_rel: str, new_rel: str, before: LinkIndex, after: LinkIndex, *, rel: str = ""):
    """Point [[wikilinks]] and ![[embeds]] at a moved note.

    `rel` is the path, before the move, of the note that holds `text`. `before` and `after` index the
    vault's notes before and after the move. Returns (text, links changed, links left alone because
    their target matches several notes). A link written as a bare name stays a bare name when the new
    name is unique; otherwise it gets the full path. A link to another note whose meaning the move would
    change gets that note's full path. Links relative to the note's folder stay relative.
    """
    new_path = without_md(new_rel)
    new_name = new_path.rsplit("/", 1)[-1]
    short_ok = after.notes(new_name) == [new_rel]
    folder_before = posixpath.dirname(rel)
    folder_after = posixpath.dirname(new_rel if rel == old_rel else rel)
    changed = ambiguous = 0

    def anchored(core):
        """The new form of a link that starts at the vault root (/) or at the note's folder (./ or ../)."""
        root = core.startswith("/")
        matches = before.exact(core[1:] if root else posixpath.normpath(posixpath.join(folder_before, core)))
        if len(matches) != 1 or (matches[0] != old_rel and (root or rel != old_rel)):
            return None
        target = new_path if matches[0] == old_rel else without_md(matches[0])
        if root:
            return "/" + target
        target = posixpath.relpath("/" + target, "/" + folder_after)
        return target if target.startswith("../") else "./" + target

    def by_name(core):
        nonlocal ambiguous
        matches = before.notes(core)
        if old_rel in matches:
            if len(matches) > 1:
                ambiguous += 1
                return None
            return new_name if "/" not in core and short_ok else new_path
        if len(matches) == 1 and after.notes(core) != matches:
            return without_md(matches[0])
        return None

    def swap(target):
        nonlocal changed
        stripped = target.strip()
        core = without_md(stripped)
        new = (anchored if core.startswith(("/", "./", "../")) else by_name)(core)
        if new is None or new == core:
            return None
        changed += 1
        return new + stripped[len(core):]

    lines = text.split("\n")
    in_code = markdown.code_lines(lines)
    text = "\n".join(line if code else _swap_targets(line, swap) for line, code in zip(lines, in_code, strict=True))
    return text, changed, ambiguous
