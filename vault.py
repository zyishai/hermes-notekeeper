"""Access to note files in the vault, with strict path scoping."""
import os
import re
import unicodedata
import urllib.parse
from pathlib import Path
from typing import NamedTuple

from . import markdown

# Characters that break Obsidian links or a checkout on macOS/Windows.
_UNSAFE_CHARS = set('\\:*?"<>|#^[]')
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"{d}{n}" for d in ("COM", "LPT") for n in range(1, 10))}
_MAX_NAME_BYTES = 255
_EXCERPT_READ_BYTES = 5_000_000
_GAP = "[…]"
_BAD_PATH = "give a vault-relative path such as 'Inbox/Idea.md'"


class PathRejected(ValueError):
    pass


def _from_uri(path: str) -> str:
    """A vault-relative path from a qmd://<collection>/<relative path> URI, or the path unchanged."""
    if path.startswith("qmd://"):
        parts = urllib.parse.unquote(path[len("qmd://"):]).split("/", 1)
        return parts[1] if len(parts) == 2 else ""
    return path


def vault_root(vault: Path) -> Path:
    """The real path of the vault folder, or raise PathRejected if there is no such folder."""
    root = vault.expanduser()
    if not root.is_dir():
        raise PathRejected(f"the vault folder {vault} was not found; vault_path in the plugin settings must point to it")
    return root.resolve()


def _check_readable(root: Path, note: Path) -> None:
    if root not in note.parents:
        raise PathRejected("path is outside the vault")
    if any(part.startswith(".") for part in note.relative_to(root).parts):   # .git, .obsidian, other hidden
        raise PathRejected("hidden or .git paths are not readable")


def resolve_note(vault: Path, path: str) -> Path:
    """Return the real path of a .md note inside the vault, or raise PathRejected.

    Accepts a vault-relative path or a qmd:// URI. The path is checked as written before the disk is
    touched, so the answer never tells whether a file outside the vault exists, and again after symlinks
    are resolved, so a link pointing outside the vault (or into .git) is rejected.
    """
    p = _from_uri(str(path or "").strip())
    if not p or "\x00" in p:
        raise PathRejected("empty or invalid path")
    root = vault_root(vault)
    _check_readable(root, Path(os.path.normpath(root / p)))
    try:
        real = (root / p).resolve(strict=True)
    except (OSError, RuntimeError):
        raise PathRejected("note not found") from None
    _check_readable(root, real)
    if real.suffix.lower() != ".md":
        raise PathRejected("only .md notes are readable")
    if not real.is_file():
        raise PathRejected("not a file")
    return real


def same_name(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _entry_named(folder: Path, name: str):
    """The entry in `folder` with this name, ignoring case and Unicode form, or None."""
    try:
        entries = os.listdir(folder)
    except OSError:
        return None
    if name in entries:
        return name
    key = same_name(name)
    return next((e for e in sorted(entries) if same_name(e) == key), None)


def _check_parts(parts) -> None:
    if any(not part or part in (".", "..") for part in parts):
        raise PathRejected(_BAD_PATH)
    for part in parts:
        if part.startswith("."):
            raise PathRejected("hidden or .git paths can't be written")
        if any(ord(c) < 32 or ord(c) == 127 or c in _UNSAFE_CHARS for c in part):
            raise PathRejected('names can\'t contain control characters or any of \\ : * ? " < > | # ^ [ ]')
        if len(part.encode()) > _MAX_NAME_BYTES:
            raise PathRejected("a file or folder name is too long")
    if not parts[-1].lower().endswith(".md"):
        raise PathRejected("only .md notes can be written")


def _check_new_names(parts) -> None:
    """Refuse new names that Git for Windows can't check out."""
    for part in parts:
        if part.endswith((".", " ")) or part.split(".")[0].strip().upper() in _WINDOWS_DEVICES:
            raise PathRejected(f"'{part}' isn't a valid name on Windows, so the vault couldn't be checked out there")


def writable_note(vault: Path, path: str, *, exists: bool, renaming: str = "") -> str:
    """Vault-relative path of a note the write tools may change, or raise PathRejected.

    exists=True: the note must exist. exists=False: no note of that name may exist,
    ignoring case and Unicode form (the vault is also checked out on case-insensitive
    disks), except `renaming`, the note being renamed, so its name's case can change.
    Existing folders keep their on-disk names, new parts are NFC. No part of the path
    may be a symlink.
    """
    p = unicodedata.normalize("NFC", _from_uri(str(path or "").strip()))
    if not p or p.startswith("/"):
        raise PathRejected(_BAD_PATH)
    parts = p.split("/")
    _check_parts(parts)
    current = vault_root(vault)
    out = []
    for i, part in enumerate(parts):
        found = _entry_named(current, part)
        if found is None:
            if exists:
                raise PathRejected("note not found")
            _check_new_names(parts[i:])
            return "/".join(out + parts[i:])
        entry = current / found
        out.append(found)
        if entry.is_symlink():
            raise PathRejected("paths through links (symlinks) can't be written")
        if i < len(parts) - 1:
            if not entry.is_dir():
                raise PathRejected(f"'{'/'.join(out)}' is a file, not a folder")
            current = entry
        elif not exists:
            if renaming and "/".join(out) == renaming:
                return "/".join([*out[:-1], part])
            raise PathRejected(f"a note named '{'/'.join(out)}' already exists")
        elif not entry.is_file():
            raise PathRejected("not a note file")
    return "/".join(out)


def read_note(vault: Path, path: str, max_bytes: int, first_line: int = 1) -> dict:
    """The note's text from `first_line` on, up to `max_bytes`. When more text follows, `truncated` is
    true and `next_line` is the line to continue from. A single line over the limit is cut."""
    real = resolve_note(vault, path)
    taken, size, next_line = [], 0, None
    with open(real, "rb") as fh:
        for number, raw in enumerate(fh, 1):
            if number < first_line:
                continue
            if size + len(raw) > max_bytes:
                next_line = number
                if not taken:
                    taken.append(raw[:max_bytes].decode("utf-8", errors="ignore").encode())
                    next_line += 1
                break
            taken.append(raw)
            size += len(raw)
    note = {"path": real.relative_to(vault_root(vault)).as_posix(), "truncated": next_line is not None,
            "content": b"".join(taken).decode("utf-8", errors="replace")}
    if next_line:
        note["next_line"] = next_line
    return note


def frontmatter_value(text: str, key: str):
    """Value of `key:` in a leading YAML frontmatter block, lowercased, or None."""
    lines = text.split("\n")
    if not markdown.opens_frontmatter(lines):
        return None
    for line in lines[1:markdown.frontmatter_end(lines)]:
        name, colon, value = line.partition(":")
        if colon and name.rstrip().strip("'\"") == key:
            return re.split(r"\s#", " " + value, maxsplit=1)[0].strip().strip("'\"").lower()
    return None


class Excerpt(NamedTuple):
    heading: str
    text: str            # empty when there are only headings or properties from the hit on
    line: int            # where the text around the hit starts (1-indexed)
    note: str            # the whole note


def excerpt(vault: Path, rel_path: str, line: int, max_chars: int) -> Excerpt:
    """The section around `line` (1-indexed), cut to about `max_chars` around that line.

    The section starts at the nearest heading at or above the line and ends at the next heading. A
    heading with no text under it continues into the sections below. Raises PathRejected or OSError if
    the note is unreadable.
    """
    with open(resolve_note(vault, rel_path), "rb") as fh:
        note = fh.read(_EXCERPT_READ_BYTES).decode("utf-8", errors="replace")
    lines = [ln.rstrip("\r") for ln in note.split("\n")]
    fm_end = markdown.frontmatter_end(lines)
    body = 0 if fm_end is None else fm_end + 1
    hit = max(min(line, len(lines)) - 1, body)
    in_code = markdown.code_lines(lines)
    headings = [i for i in range(body, len(lines)) if not in_code[i] and markdown.heading(lines[i])]
    heading_lines = set(headings)
    above = [i for i in headings if i <= hit]
    start = above[-1] if above else max(hit - 3, body)
    has_text = (i for i in range(start, len(lines)) if lines[i].strip() and i not in heading_lines)
    first_text = next(has_text, None)
    if first_text is None:
        return Excerpt("", "", hit + 1, note)
    end = next((i for i in headings if i > max(hit, first_text)), len(lines))
    text, first = _around(lines[start:end], hit - start, max_chars, has_heading=bool(above))
    return Excerpt(lines[start].strip() if above else "", text, start + first + 1, note)


def _around(lines: list, hit: int, max_chars: int, has_heading: bool):
    """(text, index of its first line): all of `lines` if they fit in `max_chars`, else the heading and
    the lines around `hit`. Left-out text is marked with […]."""
    if len("\n".join(lines)) <= max_chars:
        return "\n".join(lines).strip(), 0
    top = 1 if has_heading and hit > 0 else 0
    room = max_chars - sum(len(ln) + 1 for ln in lines[:top]) - 2 * (len(_GAP) + 1)
    kept = [lines[hit][:max(room, 0)]]
    cut = len(kept[0]) < len(lines[hit])
    room -= len(kept[0]) + 1
    low, high = hit, hit + 1
    grew = not cut
    while grew:
        grew = False
        if high < len(lines) and len(lines[high]) < room:
            kept.append(lines[high])
            room -= len(lines[high]) + 1
            high += 1
            grew = True
        if low > top and len(lines[low - 1]) < room:
            low -= 1
            kept.insert(0, lines[low])
            room -= len(lines[low]) + 1
            grew = True
    if not cut and high < len(lines) and room > 0:
        kept.append(lines[high][:room])
    before = [_GAP] if low > top else []
    after = [_GAP] if cut or high < len(lines) else []
    return "\n".join([*lines[:top], *before, *kept, *after]).strip(), low if before else 0


def is_excluded(rel_path: str, prefixes) -> bool:
    """True if the path is one of `prefixes` or inside one, ignoring case and Unicode form."""
    path = same_name(rel_path)
    for prefix in prefixes or []:
        prefix = same_name(str(prefix).strip().removeprefix("./").strip("/"))
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            return True
    return False
