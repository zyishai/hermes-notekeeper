"""Editing note text: properties, replacements, appends and links."""
import pytest

from hermes_notekeeper import notes
from hermes_notekeeper.notes import EditRejected

FM = "---\ntitle: Tulip\nstatus: lead\ntags:\n  - job\n  - remote\n# keep me\ncreated: 2026-01-02\n---\nbody\n"


# ---- changing and removing keys that already exist -----------------------------------------------------

def test_existing_key_is_replaced_in_place():
    assert notes.set_properties(FM, {"status": "interview"}) == FM.replace("status: lead", "status: interview")


def test_existing_list_is_replaced_whole():
    assert notes.set_properties(FM, {"tags": ["closed"]}) == FM.replace("  - job\n  - remote\n", "  - closed\n")
    assert notes.set_properties(FM, {"tags": []}) == FM.replace("tags:\n  - job\n  - remote\n", "tags: []\n")
    assert notes.set_properties(FM, {"tags": "one"}) == FM.replace("tags:\n  - job\n  - remote\n", "tags: one\n")


def test_scalar_becomes_a_list():
    assert notes.set_properties(FM, {"status": ["a", "b"]}) == FM.replace("status: lead\n", "status:\n  - a\n  - b\n")


def test_remove_takes_the_key_and_its_list_and_nothing_else():
    assert notes.set_properties(FM, remove=["tags", "missing"]) == FM.replace("tags:\n  - job\n  - remote\n", "")
    assert notes.set_properties(FM, remove=["title", "status", "tags", "created"]) == "---\n# keep me\n---\nbody\n"


def test_remove_then_set_in_one_call():
    out = notes.set_properties(FM, {"status": "done"}, ["status"])
    assert out == FM.replace("status: lead\n", "").replace("created: 2026-01-02\n", "created: 2026-01-02\nstatus: done\n")


@pytest.mark.parametrize("block", ["tags:\n- job\n- remote\n",                    # list items at column 0
                                   "tags: [job,\n  remote]\n",                    # flow list over two lines
                                   "tags:\n  - job\n\n  - remote\n",              # blank line inside the list
                                   "tags: |\n  line one\n\n  line two\n"])        # block text with a blank line
def test_multi_line_values_are_replaced_whole(block):
    text = f"---\na: 1\n{block}z: 9\n---\nbody\n"
    assert notes.set_properties(text, {"tags": "x"}) == "---\na: 1\ntags: x\nz: 9\n---\nbody\n"
    assert notes.set_properties(text, remove=["tags"]) == "---\na: 1\nz: 9\n---\nbody\n"


def test_nested_keys_with_the_same_name_are_left_alone():
    text = "---\nmeta:\n  status: inner\nstatus: outer\n---\n"
    assert notes.set_properties(text, {"status": "new"}) == "---\nmeta:\n  status: inner\nstatus: new\n---\n"


def test_note_without_frontmatter():
    assert notes.set_properties("body\n", {"a": 1}) == "---\na: 1\n---\nbody\n"
    assert notes.set_properties("body\n", remove=["a"]) == "body\n"                 # nothing to remove: untouched
    assert notes.set_properties("", {"a": None}) == "---\na:\n---\n"
    assert notes.set_properties("---\n---\nbody\n", {"a": 1}) == "---\na: 1\n---\nbody\n"


def test_document_end_marker_closes_frontmatter():
    assert notes.set_properties("---\na: 1\n...\nbody\n", {"b": 2}) == "---\na: 1\nb: 2\n---\nbody\n"


# ---- how values are written -------------------------------------------------------------------------------

@pytest.mark.parametrize("value, line", [
    (None, "k:"), (True, "k: true"), (False, "k: false"), (3, "k: 3"), (-1.5, "k: -1.5"), ("plain text", "k: plain text"),
    ("C#", "k: C#"), ("v1.2.3", "k: v1.2.3"), ("한국어 메모", "k: 한국어 메모"),
    ("", 'k: ""'), (" padded ", 'k: " padded "'), ("a: b", 'k: "a: b"'), ("a #b", 'k: "a #b"'), ("- dash", 'k: "- dash"'),
    ("[[Link]]", 'k: "[[Link]]"'), ("#tag", 'k: "#tag"'), ("null", 'k: "null"'), ("~", 'k: "~"'), ("TRUE", 'k: "TRUE"'),
    ("123", 'k: "123"'), ("1e5", 'k: "1e5"'), ("0x1F", 'k: "0x1F"'), ("1_000", 'k: "1_000"'), ("nan", 'k: "nan"'),
    ("two\nlines", 'k: "two\\nlines"'), ('say "hi"', 'k: say "hi"'), ("back\\slash", "k: back\\slash"),
    ("2026-12-10", "k: 2026-12-10"), ("2026-12-10T09:30:00", "k: 2026-12-10T09:30:00"),
    ("@mention", 'k: "@mention"'), ("*star", 'k: "*star"'), ("tab\there", 'k: "tab\\there"'),
])
def test_scalar_rendering(value, line):
    out = notes.set_properties("", {"k": value})
    assert out.splitlines()[1] == line
    if notes.load_yaml and isinstance(value, str) and not notes._DATE.match(value):
        assert notes.load_yaml("\n".join(out.splitlines()[1:-1]))["k"] == value   # round-trips as the same text


def test_list_rendering():
    assert notes.set_properties("", {"k": ["a", "yes", 3, True, None, "x: y"]}).splitlines()[1:-1] == [
        "k:", "  - a", '  - "yes"', "  - 3", "  - true", "  -", '  - "x: y"']


@pytest.mark.parametrize("value", [{"nested": 1}, [["nested"]], [{"a": 1}], object()])
def test_values_that_cannot_be_written_are_refused(value):
    with pytest.raises(EditRejected, match="property values must be text, numbers, true/false, empty, or a list of those"):
        notes.set_properties(FM, {"k": value})


def test_equals_sign_is_a_legal_value():
    assert notes.set_properties("---\na: 1\n---\n", {"k": "="}).splitlines()[2] in ('k: "="', "k: =")


# ---- refusals -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["", "1st", "has space", "a:b", "a.b", "-dash", "x" * 65, 5, None, "ключ"])
def test_property_names_are_restricted(key):
    with pytest.raises(EditRejected, match="isn't allowed"):
        notes.set_properties(FM, {key: 1})
    with pytest.raises(EditRejected, match="isn't allowed"):
        notes.set_properties(FM, remove=[key])


@pytest.mark.parametrize("values, remove", [(["a"], None), ("a: 1", None), (None, "a"), (None, {"a": 1})])
def test_properties_must_be_an_object_and_a_list(values, remove):
    with pytest.raises(EditRejected, match="properties needs 'set' as an object and 'remove' as a list of names"):
        notes.set_properties(FM, values, remove)


def test_unclosed_frontmatter_is_refused():
    with pytest.raises(EditRejected, match="no closing '---' line"):
        notes.set_properties("---\na: 1\nbody without a fence\n", {"b": 2})


def test_already_broken_frontmatter_can_still_be_edited():
    broken = "---\na: [1\n---\nbody\n"
    assert notes.set_properties(broken, {"b": 2}) == "---\na: [1\nb: 2\n---\nbody\n"
    assert notes.apply_edits(broken, append={"text": "more"}) == broken + "more\n"


def test_quoted_key_is_not_duplicated():
    out = notes.set_properties('---\n"status": lead\n---\n', {"status": "done"})
    assert out.count("status") == 1, out


@pytest.mark.parametrize("old, new, message", [
    ("", "x", "old_text is empty"), (None, "x", "old_text is empty"), (5, "x", "old_text is empty"),
    ("a", None, "new_text must be text"), ("a", 5, "new_text must be text"),
    ("missing", "x", "old_text was not found in the note; copy it exactly from vault_read"),
    ("o", "x", "old_text matches 2 places; include more surrounding text so it matches once"),
])
def test_replace_refusals(old, new, message):
    with pytest.raises(EditRejected, match=f"^{message}$"):
        notes.replace_once("foo bar\n", old, new)


def test_replace_keeps_crlf_when_only_the_new_text_has_line_breaks():
    assert notes.replace_once("one\r\ntwo\r\n", "two", "2\n3") == "one\r\n2\r\n3\r\n"


def test_replace_can_delete_text():
    assert notes.replace_once("keep drop keep2\n", " drop", "") == "keep keep2\n"


# ---- append ----------------------------------------------------------------------------------------------------

DOC = "---\nt: 1\n---\n# Top\nintro\n\n## Log\n- one\n\n### Detail\nd\n\n## Next\nn\n"


def test_append_at_the_end():
    assert notes.append_text("a\n", "b") == "a\nb\n"
    assert notes.append_text("a", "b\n\n") == "a\nb\n"                               # missing final newline is added
    assert notes.append_text("", "b") == "b\n"
    assert notes.append_text("a\r\n", "b\nc") == "a\r\nb\r\nc\r\n"


def test_append_under_a_heading_goes_to_the_end_of_its_section_including_subsections():
    assert notes.append_text(DOC, "- two", "Log") == DOC.replace("### Detail\nd\n", "### Detail\nd\n- two\n")
    assert notes.append_text(DOC, "- two", " ## log ") == DOC.replace("### Detail\nd\n", "### Detail\nd\n- two\n")
    assert notes.append_text(DOC, "x", "Next") == DOC + "x\n"
    assert notes.append_text(DOC, "x", "Top") == DOC + "x\n"


def test_headings_inside_code_blocks_and_frontmatter_do_not_count():
    text = "---\n# not a heading: 1\n---\n# Real\n```\n# Fake\n```\ntext\n"
    assert notes.append_text(text, "x", "Real") == text + "x\n"
    with pytest.raises(EditRejected, match="heading 'Fake' was not found; headings in this note: Real"):
        notes.append_text(text, "x", "Fake")


def test_append_refusals():
    with pytest.raises(EditRejected, match="heading 'Nope' was not found; headings in this note: Top, Log, Detail, Next"):
        notes.append_text(DOC, "x", "Nope")
    with pytest.raises(EditRejected, match="heading 'Log' appears 2 times; use replace with nearby text instead"):
        notes.append_text("# Log\na\n# Log\nb\n", "x", "Log")
    with pytest.raises(EditRejected, match="heading 'Log' was not found; headings in this note: none"):
        notes.append_text("no headings\n", "x", "Log")
    for nothing in ("", "  \n", None, 5):
        with pytest.raises(EditRejected, match="there is no text to append"):
            notes.append_text(DOC, nothing)


# ---- apply_edits -------------------------------------------------------------------------------------------------

def test_edits_run_in_order_properties_replace_append():
    out = notes.apply_edits("---\ns: a\n---\nbody\n", properties={"set": {"s": "b"}},
                            replace=[{"old_text": "s: b", "new_text": "s: c"}, {"old_text": "body", "new_text": "text"}],
                            append={"text": "end"})
    assert out == "---\ns: c\n---\ntext\nend\n"


def test_a_failing_step_changes_nothing():
    text = "---\ns: a\n---\nbody\n"
    with pytest.raises(EditRejected, match="old_text was not found"):
        notes.apply_edits(text, properties={"set": {"s": "b"}}, replace=[{"old_text": "missing", "new_text": "x"}])
    with pytest.raises(EditRejected, match="give at least one of properties, replace or append"):
        notes.apply_edits(text)
    with pytest.raises(EditRejected, match="give at least one"):
        notes.apply_edits(text, properties={}, replace=[], append={})


def test_link_whose_text_would_not_change_is_not_counted():
    before = notes.LinkIndex(["A/Note.md"])
    after = notes.LinkIndex(["B/Note.md"])
    assert notes.rewrite_links("[[Note]] and [[note|x]]", "A/Note.md", "B/Note.md", before, after) == (
        "[[Note]] and [[Note|x]]", 1, 0)


def test_an_edit_that_would_damage_another_property_is_refused():
    text = '---\na: "one\ntwo: 3"\nb: x\n---\nbody\n'                             # `two: 3"` is still part of a
    with pytest.raises(notes.EditRejected):
        notes.set_properties(text, {"a": "new"})


# ---- arguments of the wrong shape --------------------------------------------------------------------------

@pytest.mark.parametrize("edit", [
    {"properties": {"status": "done"}},                                        # forgot "set": nothing would change
    {"properties": {"set": {"a": 1}, "delete": ["b"]}},
    {"replace": [{"old_text": "body"}]},                                       # would silently delete the text
    {"replace": [{"old_text": "body", "new": "x"}]},
    {"append": {"text": "x", "under": "Log"}},                                 # would land at the end of the note
    {"append": {"heading": "Log"}},
])
def test_misspelled_or_missing_fields_are_refused(edit):
    with pytest.raises(notes.EditRejected, match="must"):
        notes.apply_edits("body\n", **edit)


# ---- headings -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["C#", "#tag", "Q&A?"])
def test_append_finds_headings_with_hash_signs(title):
    text = f"## {title}\nfirst\n\n## Other\nx\n"
    assert notes.append_text(text, "second", title) == f"## {title}\nfirst\nsecond\n\n## Other\nx\n"


# ---- links ------------------------------------------------------------------------------------------------------

def move(text, old, new, *others, rel=""):
    """(new text, links changed, unclear links) after moving `old` to `new` in a vault that also has `others`."""
    paths = [old, *others]
    after = [new if p == old else p for p in paths]
    return notes.rewrite_links(text, old, new, notes.LinkIndex(paths), notes.LinkIndex(after), rel=rel)


@pytest.mark.parametrize("text, expected", [
    ("| [[Solo\\|text]] | x |", "| [[New\\|text]] | x |"),                    # inside a table the | is escaped
    ("[[Solo|a ] b]]", "[[New|a ] b]]"), ("[[Solo#Part|x]]", "[[New#Part|x]]"), ("![[Solo#^block]]", "![[New#^block]]"),
    ("[[Solo|`code`]]", "[[New|`code`]]"), ("`x` [[Solo]] `[[Solo]]`", "`x` [[New]] `[[Solo]]`"),
    ("[[Solo.md]]", "[[New.md]]"), ("[[solo]]", "[[New]]"),
    ("~~~\n```\n[[Solo]]\n~~~\n[[Solo]]", "~~~\n```\n[[Solo]]\n~~~\n[[New]]"),
])
def test_links_in_every_form_follow_the_note(text, expected):
    assert move(text, "Solo.md", "New.md")[0] == expected


def test_links_relative_to_the_folder_follow_the_note():
    assert move("[[./Solo]] [[../X/Solo]]", "X/Solo.md", "Y/Solo.md", "X/Refs.md", rel="X/Refs.md") == (
        "[[../Y/Solo]] [[../Y/Solo]]", 2, 0)
    assert move("[[/X/Solo]]", "X/Solo.md", "Y/New.md", "Refs.md", rel="Refs.md")[0] == "[[/Y/New]]"


def test_relative_links_in_the_moved_note_keep_their_targets():
    text, changed, _ = move("[[./Other]]", "X/Solo.md", "Y/Deep/Solo.md", "X/Other.md", rel="X/Solo.md")
    assert (text, changed) == ("[[../../X/Other]]", 1)


def test_a_path_written_in_full_wins_over_a_longer_one():
    """[[A/Idea]] means A/Idea.md even when Z/A/Idea.md exists."""
    assert move("[[A/Idea]]", "A/Idea.md", "B/Plan.md", "Z/A/Idea.md") == ("[[B/Plan]]", 1, 0)
