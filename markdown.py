"""The small part of Markdown the plugin has to understand: frontmatter, headings and code."""
import re
from bisect import bisect_right

BOM = "\ufeff"
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_BACKTICKS = re.compile(r"`+")


def opens_frontmatter(lines) -> bool:
    return bool(lines) and lines[0].removeprefix(BOM).rstrip() == "---"


def frontmatter_end(lines):
    """Index of the line that closes the leading frontmatter, or None if there is no closed frontmatter."""
    if not opens_frontmatter(lines):
        return None
    return next((i for i in range(1, len(lines)) if lines[i].rstrip() in ("---", "...")), None)


def heading(line: str):
    """(level, title) of a '# Title' line, or None."""
    line = line.removeprefix(BOM)
    level = len(line) - len(line.lstrip("#"))
    rest = line[level:]
    if not 1 <= level <= 6 or not rest[:1].isspace():
        return None
    title = rest.strip()
    unclosed = title.rstrip("#")
    if not unclosed or unclosed[-1].isspace():          # '## Title ##', but not '## C#'
        title = unclosed.rstrip()
    return (level, title) if title else None


def code_lines(lines) -> list:
    """For each line, True if it belongs to a fenced code block (the fences included)."""
    flags, fence = [], ""
    for line in lines:
        m = _FENCE.match(line)
        if fence:
            flags.append(True)
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not line[m.end():].strip():
                fence = ""
            continue
        opens = bool(m) and not (m[1][0] == "`" and "`" in line[m.end():])
        fence = m[1] if opens else ""
        flags.append(opens)
    return flags


def code_spans(line: str) -> list:
    """(start, end) of each `inline code` span: a run of backticks up to the next run of the same length."""
    runs = [m.span() for m in _BACKTICKS.finditer(line)]
    same_length = {}
    for i, (start, end) in enumerate(runs):
        same_length.setdefault(end - start, []).append(i)
    spans, i = [], 0
    while i < len(runs):
        start, end = runs[i]
        candidates = same_length[end - start]
        later = bisect_right(candidates, i)
        if later < len(candidates):
            i = candidates[later]
            spans.append((start, runs[i][1]))
        i += 1
    return spans
