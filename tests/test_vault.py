"""Reading notes: which paths may be opened, and which part of a note goes into an excerpt."""
import os

import pytest

from helpers import write
from hermes_notekeeper import vault
from hermes_notekeeper.vault import PathRejected

# ---- resolve_note: what vault_read and recall may open ---------------------------------------------

def test_resolve_accepts_relative_paths_and_qmd_uris(vault_dir):
    file = write(vault_dir, "Projects/Garden Plan.md", "x")
    real = file.resolve()
    assert vault.resolve_note(vault_dir, "Projects/Garden Plan.md") == real
    assert vault.resolve_note(vault_dir, "  Projects/Garden Plan.md \n") == real
    assert vault.resolve_note(vault_dir, "qmd://vault/Projects/Garden%20Plan.md") == real
    assert vault.resolve_note(vault_dir, "Projects/../Projects/./Garden Plan.md") == real
    assert vault.resolve_note(vault_dir, "Projects/Garden Plan.MD".replace(".MD", ".md")) == real


@pytest.mark.parametrize("path, message", [
    ("", "empty or invalid path"), (None, "empty or invalid path"), ("   ", "empty or invalid path"),
    ("a\x00.md", "empty or invalid path"),
    ("Missing.md", "note not found"),
    ("qmd://vault", "empty or invalid path"), (".", "path is outside the vault"),
    ("../outside.md", "path is outside the vault"),
    ("Sub/../../outside.md", "path is outside the vault"),
    ("{outside}", "path is outside the vault"),                           # absolute path
    ("qmd://vault/../outside.md", "path is outside the vault"),
    ("qmd://vault/%2e%2e/outside.md", "path is outside the vault"),       # percent-encoded ..
    (".git/config.md", "hidden or .git paths are not readable"),
    (".obsidian/Plugin.md", "hidden or .git paths are not readable"),
    ("Sub/.hidden.md", "hidden or .git paths are not readable"),
    ("Image.png", "only .md notes are readable"), ("Notes.md.bak", "only .md notes are readable"),
    ("Sub", "only .md notes are readable"),
    ("Folder.md", "not a file"),
])
def test_resolve_rejections(vault_dir, tmp_path, path, message):
    outside = write(tmp_path, "outside.md", "outside")
    write(vault_dir, ".git/config.md", "x")
    write(vault_dir, ".obsidian/Plugin.md", "x")
    write(vault_dir, "Sub/.hidden.md", "x")
    write(vault_dir, "Image.png", "x")
    write(vault_dir, "Notes.md.bak", "x")
    (vault_dir / "Folder.md").mkdir()
    if path == "{outside}":
        path = str(outside)
    with pytest.raises(PathRejected, match=f"^{message}$"):
        vault.resolve_note(vault_dir, path)


def test_resolve_follows_links_and_rejects_the_ones_that_leave(vault_dir, tmp_path):
    write(vault_dir, "Real.md", "real")
    write(vault_dir, ".git/HEAD.md", "ref")
    write(tmp_path, "outside.md", "outside")
    write(tmp_path, "outdir/Note.md", "outside too")
    (vault_dir / "Inside.md").symlink_to(vault_dir / "Real.md")
    (vault_dir / "Out.md").symlink_to(tmp_path / "outside.md")
    (vault_dir / "OutDir").symlink_to(tmp_path / "outdir")
    (vault_dir / "Git.md").symlink_to(vault_dir / ".git" / "HEAD.md")
    (vault_dir / "Loop.md").symlink_to(vault_dir / "Loop.md")
    assert vault.resolve_note(vault_dir, "Inside.md") == (vault_dir / "Real.md").resolve()
    for path, message in [("Out.md", "path is outside the vault"), ("OutDir/Note.md", "path is outside the vault"),
                          ("Git.md", "hidden or .git paths are not readable"), ("Loop.md", "note not found")]:
        with pytest.raises(PathRejected, match=message):
            vault.resolve_note(vault_dir, path)


def test_resolve_works_when_the_vault_itself_is_reached_through_a_link(vault_dir, tmp_path):
    write(vault_dir, "A.md", "a")
    (tmp_path / "vault-link").symlink_to(vault_dir)
    assert vault.read_note(tmp_path / "vault-link", "A.md", 100) == {"path": "A.md", "truncated": False, "content": "a"}


def test_the_answer_never_tells_whether_an_outside_file_exists(vault_dir, tmp_path):
    existing = write(tmp_path, "Outside.md", "x")
    for path in (str(existing), str(tmp_path / "Missing.md"), "../Outside.md", "../Missing.md"):
        with pytest.raises(PathRejected, match=r"^path is outside the vault$"):
            vault.resolve_note(vault_dir, path)


def test_missing_vault_folder_is_named(tmp_path):
    with pytest.raises(PathRejected, match=r"no-such-vault was not found; vault_path"):
        vault.resolve_note(tmp_path / "no-such-vault", "A.md")


# ---- read_note ---------------------------------------------------------------------------------------

def test_read_note_returns_path_and_text(vault_dir):
    write(vault_dir, "A/한국어.md", "안녕\n")
    assert vault.read_note(vault_dir, "qmd://vault/A/%ED%95%9C%EA%B5%AD%EC%96%B4.md", 100) == {
        "path": "A/한국어.md", "truncated": False, "content": "안녕\n"}


@pytest.mark.parametrize("size, truncated", [(9, False), (10, False), (11, True), (5000, True)])
def test_read_note_truncates_at_max_bytes(vault_dir, size, truncated):
    write(vault_dir, "Big.md", "x" * size)
    note = vault.read_note(vault_dir, "Big.md", 10)
    assert (note["truncated"], note["content"]) == (truncated, "x" * min(size, 10))


def test_truncation_inside_a_character_does_not_raise(vault_dir):
    write(vault_dir, "K.md", "안녕하세요")                                   # 3 bytes per character
    note = vault.read_note(vault_dir, "K.md", 4)
    assert note["truncated"] and note["content"] == "안"


def test_reading_on_from_the_next_line_gives_the_whole_note(vault_dir):
    text = "".join(f"line {i} 안녕\n" for i in range(50))
    write(vault_dir, "Long.md", text)
    parts, line = [], 1
    while line:
        note = vault.read_note(vault_dir, "Long.md", 100, line)
        parts.append(note["content"])
        line = note.get("next_line")
    assert "".join(parts) == text and len(parts) > 5


def test_reading_past_the_end_is_empty_not_an_error(vault_dir):
    write(vault_dir, "A.md", "one\ntwo\n")
    note = vault.read_note(vault_dir, "A.md", 100, 99)
    assert note["content"] == "" and note["truncated"] is False and "next_line" not in note


def test_read_note_survives_bytes_that_are_not_utf8(vault_dir):
    write(vault_dir, "Latin.md", b"caf\xe9\n")
    assert vault.read_note(vault_dir, "Latin.md", 100)["content"] == "caf�\n"


# ---- excerpt -------------------------------------------------------------------------------------------

NOTE = "---\ntitle: t\n---\n# Top\nintro\n\n## Steps\n1. first\n2. second\n\n## Later\nlater text\n"


@pytest.mark.parametrize("line, heading, text", [
    (8, "## Steps", "## Steps\n1. first\n2. second"),            # inside a section: from its heading to the next one
    (7, "## Steps", "## Steps\n1. first\n2. second"),            # the heading line itself
    (5, "# Top", "# Top\nintro"),
    (12, "## Later", "## Later\nlater text"),
    (999, "## Later", "## Later\nlater text"),                   # past the end: clamps to the last line
    (0, "# Top", "# Top\nintro"), (-5, "# Top", "# Top\nintro"),
    (2, "# Top", "# Top\nintro"),                                # a hit in the frontmatter: the first section instead
])
def test_excerpt_sections(vault_dir, line, heading, text):
    write(vault_dir, "N.md", NOTE)
    assert vault.excerpt(vault_dir, "N.md", line, 1000)[:2] == (heading, text)


def test_excerpt_without_headings_starts_three_lines_above(vault_dir):
    write(vault_dir, "N.md", "".join(f"l{i}\n" for i in range(1, 11)))
    assert vault.excerpt(vault_dir, "N.md", 6, 1000)[:2] == ("", "l3\nl4\nl5\nl6\nl7\nl8\nl9\nl10")


def test_excerpt_stops_at_max_chars_with_a_marker(vault_dir):
    write(vault_dir, "N.md", "# T\n" + "".join(f"line {i:02d}\n" for i in range(30)))
    found = vault.excerpt(vault_dir, "N.md", 3, 40)
    assert found.heading == "# T" and found.text.startswith("# T\nline 00\nline 01\n") and found.text.endswith("\n[…]")
    assert len(found.text) <= 40


def test_a_heading_with_no_text_continues_into_the_next_section(vault_dir):
    write(vault_dir, "N.md", "# Trip\n\n## Packing\nsocks\n\n## Budget\n100\n")
    assert vault.excerpt(vault_dir, "N.md", 1, 1000)[:2] == ("# Trip", "# Trip\n\n## Packing\nsocks")


def test_excerpt_of_crlf_and_empty_notes(vault_dir):
    write(vault_dir, "Crlf.md", "# T\r\nbody\r\n## Next\r\nx\r\n")
    write(vault_dir, "Empty.md", "")
    assert vault.excerpt(vault_dir, "Crlf.md", 2, 100)[:2] == ("# T", "# T\nbody")
    assert vault.excerpt(vault_dir, "Empty.md", 1, 100) == ("", "", 1, "")


def test_excerpt_refuses_what_resolve_refuses(vault_dir, tmp_path):
    write(tmp_path, "outside.md", "x")
    with pytest.raises(PathRejected):
        vault.excerpt(vault_dir, "../outside.md", 1, 100)


def test_excerpt_ignores_hash_lines_inside_code_blocks(vault_dir):
    write(vault_dir, "Code.md", "## Setup\nrun this:\n```bash\n# install deps\npip install x\n```\ndone\n")
    heading, text, *_ = vault.excerpt(vault_dir, "Code.md", 5, 1000)
    assert heading == "## Setup" and text.startswith("## Setup\nrun this:")


def test_excerpt_keeps_the_hit_line_in_a_long_section(vault_dir):
    write(vault_dir, "Log.md", "# Log\n" + "".join(f"entry {i}\n" for i in range(500)))
    assert "\nentry 400\n" in vault.excerpt(vault_dir, "Log.md", 402, 300).text


# ---- frontmatter_value -------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("---\nauto_inject: false\n---\n", "false"),
    ("---\r\nauto_inject: False\r\n---\r\n", "false"),
    ("---\nauto_inject: 'No'\n---\n", "no"), ('---\nauto_inject: "OFF"\n---\n', "off"),
    ("---\nauto_inject:false\n---\n", "false"), ("---\nauto_inject :  0  \n---\n", "0"),
    ("---\ntitle: x\nauto_inject: true\n---\n", "true"),
    ("---\nauto_inject:\n---\n", ""),
    ("---\ntitle: x\n---\nauto_inject: false\n", None),                  # below the closing fence: body text
    ("auto_inject: false\n", None), ("", None),                          # no frontmatter
    ("---\n  auto_inject: false\n---\n", None),                          # nested under another key
    ("---\nnot_auto_inject: false\nauto_inject_x: false\n---\n", None),  # other keys
])
def test_frontmatter_value(text, expected):
    assert vault.frontmatter_value(text, "auto_inject") == expected


def test_frontmatter_key_is_matched_literally():
    assert vault.frontmatter_value("---\na.b: false\naxb: true\n---\n", "a.b") == "false"


# ---- is_excluded ---------------------------------------------------------------------

@pytest.mark.parametrize("path, prefixes, expected", [
    ("A/B/C.md", ["A/B"], True), ("A/B/C.md", ["./A"], True), ("A/B/C.md", ["a/b/"], True), ("A/B/C.md", ["/A/"], True),
    ("A/B/C.md", ["A/B/C.md"], True), ("A/B/C.md", ["B"], False), ("A/BC.md", ["A/B"], False),
    ("A/B/C.md", [], False), ("A/B/C.md", None, False), ("A/B/C.md", ["", " ", "/"], False),
    ("Café/x.md", ["Café"], True),                             # NFD path, NFC setting
    ("STRASSE/x.md", ["straße"], True),                                  # casefold, not lower()
])
def test_is_excluded(path, prefixes, expected):
    assert vault.is_excluded(path, prefixes) is expected


@pytest.mark.skipif(os.path.exists(__file__.upper()) and os.path.exists(__file__.lower()),
                    reason="needs a case-sensitive disk (Linux): there a wrong-case path must be 'note not found'")
def test_read_is_case_sensitive_on_a_case_sensitive_disk(vault_dir):
    write(vault_dir, "Agents.md", "x")
    with pytest.raises(PathRejected, match="note not found"):
        vault.resolve_note(vault_dir, "agents.md")
