import pytest

from hermes_notekeeper import _listed, config, notes, telemetry, vault
from hermes_notekeeper.notes import EditRejected


@pytest.mark.parametrize("raw, expected", [("false", False), ("off", False), ("True", True), (True, True)])
def test_switches_read_quoted_values(raw, expected):
    cfg = config.load_config(lambda key, default: raw if key == "write_enabled" else None)
    assert cfg.write_enabled is expected


def test_numbers_are_converted_and_bad_values_keep_the_default():
    values = {"recall_k": "6", "write_push_attempts": "many", "write_protected": "Private"}
    cfg = config.load_config(lambda key, default: values.get(key))
    assert cfg.recall_k == 6
    assert cfg.write_push_attempts == 3
    assert cfg.write_protected == ["Private"]


def test_unknown_switch_value_keeps_writes_off():
    cfg = config.load_config(lambda key, default: "maybe" if key == "write_enabled" else None)
    assert cfg.write_enabled is False


def test_mixed_line_endings_keep_one_frontmatter():
    text = "---\ntitle: x\n---\nbody line\r\nmore\n"
    assert notes.set_properties(text, {"status": "done"}) == "---\ntitle: x\nstatus: done\n---\nbody line\r\nmore\n"


def test_crlf_note_stays_crlf():
    text = "---\r\na: 1\r\n---\r\nbody\r\n"
    assert notes.set_properties(text, {"b": 2}) == "---\r\na: 1\r\nb: 2\r\n---\r\nbody\r\n"


def test_byte_order_mark_is_kept_in_front():
    text = "﻿---\na: 1\n---\nx\n"
    assert notes.set_properties(text, {"b": 2}) == "﻿---\na: 1\nb: 2\n---\nx\n"


def test_append_under_heading_in_crlf_note():
    text = "# Log\r\n- one\r\n\r\n# Next\r\n"
    assert notes.append_text(text, "- two\n", "Log") == "# Log\r\n- one\r\n- two\r\n\r\n# Next\r\n"


def test_replace_that_breaks_frontmatter_is_refused():
    with pytest.raises(EditRejected, match="frontmatter"):
        notes.apply_edits("---\na: 1\n---\nx\n", replace=[{"old_text": "a: 1", "new_text": "a: [1"}])


def test_replace_in_crlf_note_matches_lf_text():
    text = "one\r\ntwo\r\nthree\r\n"
    assert notes.replace_once(text, "one\ntwo", "1\n2") == "1\r\n2\r\nthree\r\n"


@pytest.mark.parametrize("value", ["yes", "No", "on", "1:30", ".inf"])
def test_values_yaml_would_misread_are_quoted(value):
    assert notes.set_properties("", {"k": value}).splitlines()[1] == f'k: "{value}"'


def test_dates_stay_plain():
    assert notes.set_properties("", {"k": "2026-12-10 09:30"}).splitlines()[1] == "k: 2026-12-10 09:30"


def _index(*paths):
    return notes.LinkIndex(paths)


def test_bare_link_is_rewritten_when_the_name_is_unique():
    text = "[[Solo]] [[X/Solo|a]] ![[Solo#Part]] [[Other]]"
    before = _index("X/Solo.md", "Other.md")
    after = _index("Y/New.md", "Other.md")
    assert notes.rewrite_links(text, "X/Solo.md", "Y/New.md", before, after) == (
        "[[New]] [[Y/New|a]] ![[New#Part]] [[Other]]", 3, 0)


def test_link_to_a_shared_name_is_reported_not_rewritten():
    before = _index("A/Idea.md", "B/Idea.md")
    after = _index("A/Plan.md", "B/Idea.md")
    assert notes.rewrite_links("see [[Idea]] and [[A/Idea]]", "A/Idea.md", "A/Plan.md", before, after) == (
        "see [[Idea]] and [[A/Plan]]", 1, 1)


def test_new_name_shared_with_another_note_gets_the_full_path():
    before = _index("X/Solo.md", "A/Idea.md")
    after = _index("Y/Idea.md", "A/Idea.md")
    assert notes.rewrite_links("[[Solo]]", "X/Solo.md", "Y/Idea.md", before, after) == ("[[Y/Idea]]", 1, 0)


def test_partial_path_links_are_rewritten():
    before = _index("Work/Projects/Plan.md", "Home/Plan.md")
    after = _index("Work/Done/Plan.md", "Home/Plan.md")
    text, changed, _ = notes.rewrite_links("[[Projects/Plan]]", "Work/Projects/Plan.md", "Work/Done/Plan.md",
                                           before, after)
    assert (text, changed) == ("[[Work/Done/Plan]]", 1)


def test_links_in_code_are_left_alone():
    text = "`[[Solo]]` [[Solo]]\n```\n[[Solo]]\n```\n"
    before, after = _index("Solo.md"), _index("New.md")
    assert notes.rewrite_links(text, "Solo.md", "New.md", before, after)[0] == (
        "`[[Solo]]` [[New]]\n```\n[[Solo]]\n```\n")


def test_case_only_rename_is_allowed(tmp_path):
    (tmp_path / "X").mkdir()
    (tmp_path / "X" / "solo.md").write_text("x")
    assert vault.writable_note(tmp_path, "X/Solo.md", exists=False, renaming="X/solo.md") == "X/Solo.md"
    with pytest.raises(vault.PathRejected):
        vault.writable_note(tmp_path, "X/Solo.md", exists=False)


def test_excluded_paths_ignore_case():
    assert vault.is_excluded("agents.md", ["AGENTS.md"])
    assert vault.is_excluded("private/x.md", ["Private/"])
    assert not vault.is_excluded("Privately.md", ["Private"])


def test_log_redaction_keeps_keywords():
    out = telemetry.summarize_args({"keywords": "a", "author": "b", "api_key": "c", "apiKey": "d",
                                    "access_token": "e", "githubtoken": "f", "dbpassword": "g",
                                    "sshkey": "h", "privateKeys": "i"},
                                   lambda s: s)
    assert '"keywords": "a"' in out and '"author": "b"' in out
    assert out.count("[redacted]") == 7


def test_false_in_a_text_setting_keeps_the_default():
    cfg = config.load_config(lambda key, default: False if key == "write_gitleaks_bin" else None)
    assert cfg.write_gitleaks_bin == ""


@pytest.mark.parametrize("text, old, new, expected", [
    ("intro\r\n## Log\r\nentry\r\n", "\n## Log", "\n## Journal", "intro\r\n## Journal\r\nentry\r\n"),
    ("a\r\nb\r\n", "\nb", " b", "a b\r\n"),
])
def test_replace_across_a_crlf_line_break(text, old, new, expected):
    assert notes.replace_once(text, old, new) == expected


def test_append_under_the_last_heading_of_a_crlf_note_without_final_newline():
    assert notes.append_text("# Log\r\n- one", "- two", heading="Log") == "# Log\r\n- one\r\n- two"


def test_a_full_path_link_means_that_note():
    index = notes.LinkIndex(["Idea.md", "Archive/Idea.md", "Projects/Plan.md", "Work/Projects/Plan.md"])
    assert index.notes("Idea") == ["Idea.md"]
    assert index.notes("Projects/Plan") == ["Projects/Plan.md"]
    assert sorted(index.notes("Plan")) == ["Projects/Plan.md", "Work/Projects/Plan.md"]


def test_link_the_move_would_make_ambiguous_gets_the_full_path():
    before = notes.LinkIndex(["A/Idea.md", "X/Plan.md"])
    after = notes.LinkIndex(["A/Idea.md", "X/Idea.md"])
    assert notes.rewrite_links("see [[Idea]]\n", "X/Plan.md", "X/Idea.md", before, after)[:2] == ("see [[A/Idea]]\n", 1)


@pytest.mark.parametrize("note", ["\ufeff---\nauto_inject: false\n---\n", "---\nauto_inject: off # private\n---\n"])
def test_recall_opt_out_is_read(note):
    assert vault.frontmatter_value(note, "auto_inject") in config.FALSE_WORDS


def test_protected_list_is_shortened_to_fit():
    text = _listed([f"Folder {i}/" for i in range(40)], 100)
    assert len(text) <= 100 and text.endswith("more")
    assert _listed([], 100) == "none"


@pytest.mark.parametrize("settings, expected", [
    ({"write_max_destructive_per_session": 5}, 5),
    ({"write_max_destructive_per_session": 5, "write_max_destructive_per_day": 8}, 8),
])
def test_old_name_of_the_destructive_limit_still_works(settings, expected):
    cfg = config.load_config(lambda key, default: settings.get(key, default))
    assert cfg.write_max_destructive_per_day == expected
