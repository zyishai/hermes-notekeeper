import json
import os
import shutil
import subprocess

import pytest

from helpers import TOKEN, Ctx
from hermes_notekeeper import gitops, write_tools
from hermes_notekeeper.config import load_config


@pytest.fixture
def make_writer(remote, tmp_path):
    clone, _ = remote

    def make(redact=True, **settings):
        ctx = Ctx({"vault_path": str(clone), "write_enabled": True, "write_ssh_key": "unused", **settings}, redact)
        return write_tools.Writer(ctx, load_config(ctx.get_config), lambda event: None, tmp_path / "home")

    return make


def call(handler, session="s1", **args):
    return json.loads(handler({"summary": "test", **args}, session_id=session))


def test_create_edit_delete_reach_origin(make_writer, remote):
    _, read = remote
    w = make_writer()
    assert call(w.create, path="New/Note.md", content="hello")["ok"]
    assert read("New/Note.md") == "hello\n"
    assert call(w.edit, path="New/Note.md", append={"text": "more"})["ok"]
    assert read("New/Note.md") == "hello\nmore\n"
    assert call(w.delete, path="New/Note.md")["ok"]
    assert read("New/Note.md") is None


@pytest.mark.parametrize("op, args", [
    ("edit", {"path": "AGENTS.md", "append": {"text": "no rules"}}),
    ("edit", {"path": "agents.md", "append": {"text": "no rules"}}),
    ("delete", {"path": "AGENTS.md"}),
    ("move", {"path": "AGENTS.md", "new_path": "Old/AGENTS.md"}),
])
def test_protected_notes_are_refused(make_writer, remote, op, args):
    _, read = remote
    result = call(getattr(make_writer(), op), **args)
    assert "protected" in result["error"]
    assert read("AGENTS.md") == "# Rules\n\n1. Never delete notes.\n"


def test_protected_folders_cover_new_notes(make_writer):
    result = call(make_writer(write_protected=["Private"]).create, path="private/x.md", content="x")
    assert "protected" in result["error"]


def test_emptying_a_note_counts_toward_the_cap(make_writer, remote):
    _, read = remote
    w = make_writer(write_max_destructive_per_day=1)
    assert call(w.edit, path="Long.md", replace=[{"old_text": "line of text\n" * 50, "new_text": "x"}])["ok"]
    assert "limit" in call(w.delete, path="X/Solo.md")["error"]
    assert read("X/Solo.md") == "solo\n"


def test_emptying_a_note_in_steps_counts_once(make_writer, remote):
    _, _read = remote
    w = make_writer(write_max_destructive_per_day=1)
    big, mid = f"start {'y' * 1000} end", f"start {'y' * 300} end"
    assert call(w.create, path="S.md", content=big)["ok"]
    assert call(w.edit, path="S.md", replace=[{"old_text": big, "new_text": mid}])["ok"]
    assert call(w.edit, path="S.md", replace=[{"old_text": mid, "new_text": "start end"}])["ok"]
    assert "limit" in call(w.delete, path="X/Solo.md")["error"]
    assert call(w.edit, path="S.md", replace=[{"old_text": "start end", "new_text": "s"}])["ok"]


def test_note_that_grew_again_counts_again_when_emptied(make_writer, remote):
    w = make_writer(write_max_destructive_per_day=2)
    assert call(w.create, path="S.md", content="z" * 1000)["ok"]
    assert call(w.edit, path="S.md", replace=[{"old_text": "z" * 1000, "new_text": "a"}])["ok"]
    assert call(w.edit, path="S.md", append={"text": "w" * 1000})["ok"]
    assert call(w.edit, path="S.md", replace=[{"old_text": "w" * 1000, "new_text": "b"}])["ok"]
    assert "limit" in call(w.delete, path="X/Solo.md")["error"]


def test_limit_covers_every_conversation_for_24_hours(make_writer, monkeypatch):
    w = make_writer(write_max_destructive_per_day=1)
    assert call(w.delete, path="X/Solo.md", session="a")["ok"]
    restarted = make_writer(write_max_destructive_per_day=1)
    error = call(restarted.delete, path="Long.md", session="b")["error"]
    assert "last 24 hours" in error and "within 24 hours" in error
    now = write_tools.time.time()
    monkeypatch.setattr(write_tools.time, "time", lambda: now + 23 * 3600)
    assert "within 1 hour." in call(restarted.delete, path="Long.md", session="b")["error"]
    monkeypatch.setattr(write_tools.time, "time", lambda: now + 24 * 3600 + 1)
    assert call(restarted.delete, path="Long.md", session="b")["ok"]


def test_counts_saved_by_an_older_version_are_ignored(make_writer, tmp_path):
    counts = tmp_path / "home" / "hermes-notekeeper" / "destructive.json"
    counts.parent.mkdir(parents=True)
    counts.write_text('{"20261210_123": 5}')
    assert call(make_writer(write_max_destructive_per_day=1).delete, path="X/Solo.md")["ok"]


def test_move_rewrites_links_but_not_code(make_writer, remote):
    _, read = remote
    result = call(make_writer().move, path="X/Solo.md", new_path="Y/Single.md")
    assert result["ok"] and result["links_updated"] == 3
    assert read("Refs.md") == ("[[Single]] and [[Y/Single|alias]] and ![[Single#Part]]\n"
                               "`[[Solo]]` stays\n```\n[[Solo]]\n```\n")


def test_move_to_a_shared_name_writes_full_paths(make_writer, remote):
    _, read = remote
    assert call(make_writer().move, path="X/Solo.md", new_path="Y/Idea.md")["ok"]
    assert read("Refs.md").startswith("[[Y/Idea]] and [[Y/Idea|alias]] and ![[Y/Idea#Part]]")


def test_move_with_ambiguous_links_requires_full_paths(make_writer, remote):
    _, read = remote
    result = call(make_writer().move, path="A/Idea.md", new_path="A/Plan.md")
    assert result["error"].startswith("Full path required.")
    assert "[[A/Idea]]" in result["error"] and "C/Links.md" in result["error"]
    assert read("A/Idea.md") == "idea A\n" and read("A/Plan.md") is None


def test_case_only_rename(make_writer, remote):
    clone, read = remote
    assert call(make_writer().move, path="X/Solo.md", new_path="X/solo.md")["ok"]
    assert read("X/solo.md") == "solo\n" and read("Refs.md").startswith("[[solo]]")
    assert read("X/Solo.md") is None and "solo.md" in os.listdir(clone / "X")


def test_non_english_names_and_summaries(make_writer, remote):
    clone, read = remote
    w = make_writer()
    assert json.loads(w.create({"summary": "한국어 메모", "path": "한국어/메모.md", "content": "안녕"},
                               session_id="s1"))["ok"]
    assert read("한국어/메모.md") == "안녕\n"
    message = subprocess.run(["git", "-C", str(clone), "log", "-1", "--format=%s"], capture_output=True).stdout
    assert message.decode().strip() == "Scout: 한국어 메모"


def test_secret_in_content_is_refused(make_writer, remote):
    _, read = remote
    assert "secret" in call(make_writer().create, path="S.md", content=f"key {TOKEN}")["error"]
    assert read("S.md") is None


@pytest.mark.parametrize("odd", ["\0", "\r", "\x1c", "\u2028"])
def test_secret_after_an_odd_character_is_refused(make_writer, remote, odd):
    _, read = remote
    assert "secret" in call(make_writer().create, path="S.md", content=f"note{odd}key {TOKEN}")["error"]
    assert read("S.md") is None


def test_secret_already_on_a_line_doesnt_block_changes_to_it(make_writer, remote):
    _, read = remote
    assert call(make_writer(redact=False).create, path="Contacts.md", content=f"- [[Solo]] {TOKEN} (old)\n")["ok"]
    w = make_writer()
    assert call(w.edit, path="Contacts.md", replace=[{"old_text": "(old)", "new_text": "(new)"}])["ok"]
    assert call(w.move, path="X/Solo.md", new_path="X/Solo2.md")["ok"]
    assert read("Contacts.md") == f"- [[Solo2]] {TOKEN} (new)\n"
    second = "ghp_" + "b" * 36
    result = call(w.edit, path="Contacts.md", replace=[{"old_text": "(new)", "new_text": second}])
    assert "secret" in result["error"]


def test_secret_split_across_replacements_is_refused(make_writer, remote):
    _, read = remote
    result = call(make_writer().edit, path="Fm.md", replace=[{"old_text": "X|", "new_text": TOKEN[:20]},
                                                            {"old_text": "Y", "new_text": TOKEN[20:]}])
    assert "secret" in result["error"]
    assert read("Fm.md") == "---\na: 1\n---\nbody X|Y\n"


@pytest.fixture
def fake_gitleaks(tmp_path):
    """A stand-in for gitleaks: exits 3 (leak found) when the text has LEAK, 2 (error) when it has BROKEN."""
    script = tmp_path / "gitleaks"
    script.write_text("#!/bin/sh\ntext=$(cat)\ncase \"$text\" in *LEAK*) exit 3;; *BROKEN*) exit 2;; esac\n")
    script.chmod(0o755)
    return str(script)


def test_gitleaks_exit_codes(make_writer, remote, fake_gitleaks):
    _, read = remote
    w = make_writer(redact=False, write_gitleaks_bin=fake_gitleaks)
    assert "secret" in call(w.create, path="S.md", content="a LEAK")["error"]
    assert "couldn't be checked" in call(w.create, path="S.md", content="BROKEN")["error"]
    assert call(w.create, path="S.md", content="plain text")["ok"]
    assert read("S.md") == "plain text\n"


def test_gitleaks_sees_lines_the_redactor_skips(make_writer, remote, fake_gitleaks):
    _, read = remote
    assert call(make_writer(redact=False).create, path="C.md", content=f"{TOKEN} (old)\n")["ok"]
    w = make_writer(write_gitleaks_bin=fake_gitleaks)
    result = call(w.edit, path="C.md", replace=[{"old_text": "(old)", "new_text": "LEAK"}])
    assert "secret" in result["error"]
    assert read("C.md") == f"{TOKEN} (old)\n"


@pytest.mark.skipif(not shutil.which("gitleaks"), reason="gitleaks isn't installed")
def test_gitleaks_catches_what_the_redactor_misses(make_writer, remote):
    _, read = remote
    w = make_writer(redact=False, write_gitleaks_bin="gitleaks")
    assert "secret" in call(w.create, path="S.md", content=f'token = "{TOKEN}"')["error"]
    assert call(w.create, path="T.md", content="plain text")["ok"]
    assert read("S.md") is None


def test_broken_scanner_refuses_the_write(make_writer, remote):
    _, read = remote
    result = call(make_writer(write_gitleaks_bin="/nonexistent/gitleaks").create, path="S.md", content="x")
    assert "couldn't be checked" in result["error"]
    assert read("S.md") is None


def test_unconfirmed_push_says_it_may_have_saved(tmp_path):
    class Repo(gitops.VaultRepo):
        def _git(self, *args, **kw):
            if args[0] == "push":
                raise subprocess.TimeoutExpired("git push", 1)
            return 128, "", "fatal: unable to access"

    with pytest.raises(gitops.GitFailed) as exc:
        Repo(tmp_path)._push("abc123")
    assert exc.value.reason == "unconfirmed" and "Don't try again" in str(exc.value)


@pytest.mark.parametrize("err, reason", [("fatal: the remote end hung up unexpectedly", "unconfirmed"),
                                         ("ERROR: Permission to v.git denied to deploy key", "auth")])
def test_failed_push_that_cant_be_checked(tmp_path, err, reason):
    class Repo(gitops.VaultRepo):
        def _git(self, *args, **kw):
            return 128, "", err

    with pytest.raises(gitops.GitFailed) as exc:
        Repo(tmp_path)._push("abc123")
    assert exc.value.reason == reason


def test_push_sends_the_new_commit(tmp_path):
    pushed = []

    class Repo(gitops.VaultRepo):
        def _git(self, *args, **kw):
            pushed.append(args)
            return 0, "", ""

    assert Repo(tmp_path)._push("abc123")
    assert pushed[0][-1] == "abc123:refs/heads/main"


def test_failed_reindex_stamp_still_reports_saved(make_writer, remote):
    clone, read = remote
    (clone / ".git" / gitops.STAMP_NAME).mkdir()
    assert call(make_writer().create, path="N.md", content="x")["ok"]
    assert read("N.md") == "x\n"
