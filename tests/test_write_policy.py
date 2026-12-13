"""The write tools: refusals, limits, results, and what is logged about a write."""
import json
import os
import unicodedata

import pytest

from helpers import SEED, TOKEN, Ctx, clone_is_clean, git, origin_head
from hermes_notekeeper import gitops, write_tools
from hermes_notekeeper.config import load_config

OPS = {"create": {"path": "New.md", "content": "hello"},
       "edit": {"path": "X/Solo.md", "append": {"text": "more"}},
       "move": {"path": "X/Solo.md", "new_path": "Y/Solo.md"},
       "delete": {"path": "X/Solo.md"}}


@pytest.fixture
def writer(remote, hermetic):
    """writer(**settings) -> Writer with .ctx and .events; call(w.create, ...) returns the parsed result."""
    clone, _ = remote

    def make(redact=True, fork=None, **settings):
        ctx = Ctx({"vault_path": str(clone), "write_enabled": True, "write_ssh_key": "unused", **settings}, redact, fork)
        events = []
        w = write_tools.Writer(ctx, load_config(ctx.get_config), events.append, hermetic / "hermes")
        w.events = events
        return w

    return make


def call(handler, session="s1", **args):
    args.setdefault("summary", "test")
    return json.loads(handler(args, session_id=session, task_id="t", conversation_id="c"))


def refused(result, message):
    assert result == {"error": message, "saved": False}, result
    return True


# ---- policy refusals ---------------------------------------------------------------------------------

@pytest.mark.parametrize("op", sorted(OPS))
@pytest.mark.parametrize("settings, kw, reason, message", [
    ({"write_enabled": False}, {}, "disabled", "Writing to the vault is turned off."),
    ({"write_enabled": "off"}, {}, "disabled", "Writing to the vault is turned off."),
    ({"write_ssh_key": ""}, {}, "not_set_up", "Writing to the vault isn't set up yet (no write key)."),
    ({}, {"turn_origin": "plugin_fork:wisdom"}, "fork", "Notes can't be changed from a background task."),
    ({"_fork": "plugin_fork:wisdom"}, {}, "fork", "Notes can't be changed from a background task."),
])
def test_policy_refusals(writer, remote, op, settings, kw, reason, message):
    clone, read = remote
    before = origin_head(clone)
    settings = dict(settings)
    w = writer(fork=settings.pop("_fork", None), **settings)
    result = json.loads(getattr(w, op)({"summary": "test", **OPS[op]}, session_id="s1", **kw))
    assert refused(result, message)
    (event,) = w.events
    assert (event["event"], event["op"], event["outcome"], event["reason"], event["session_id"]) == (
        "vault_write", op, "refused", reason, "s1")
    assert origin_head(clone) == before and clone_is_clean(clone) and read("X/Solo.md") == "solo\n"
    assert not (clone / ".git" / gitops.LOCK_NAME).exists()                    # refused before touching the clone


@pytest.mark.parametrize("op", sorted(OPS))
@pytest.mark.parametrize("name, value", [
    ("write_protected", '["Private", '), ("write_protected", {"Private": True}), ("write_gitleaks_bin", ["gitleaks"]),
    ("write_branch", ["bot"]), ("write_author_email", "nobody"), ("write_max_destructive_per_day", "few"),
    ("vault_path", "vault"), ("eval_hide", 7),
])
def test_a_broken_setting_stops_writing(writer, remote, op, name, value):
    clone, _ = remote
    before = origin_head(clone)
    w = writer(**{name: value})
    result = json.loads(getattr(w, op)({"summary": "test", **OPS[op]}, session_id="s1"))
    assert refused(result, "Writing to the vault is off until the user fixes these hermes-notekeeper settings, "
                           f"which can't be used as they are: {name}.")
    assert w.events[0]["reason"] == "bad_settings" and origin_head(clone) == before


def test_writing_follows_a_setting_that_breaks_and_is_fixed(writer):
    w = writer(write_protected=["Private/"])
    assert call(w.create, path="A.md", content="x")["ok"]
    w.ctx.settings["write_protected"] = "[broken"
    assert "write_protected" in call(w.create, path="B.md", content="x")["error"]
    w.ctx.settings["write_protected"] = ["Private/"]
    assert call(w.create, path="B.md", content="x")["ok"]


def test_a_broken_setting_that_writing_does_not_use_is_no_reason_to_stop(writer):
    assert call(writer(recall_k="many").create, path="A.md", content="x")["ok"]


def test_a_write_is_logged_with_its_turn(writer):
    w = writer(max_sessions=2)
    call(w.create, path="A.md", content="x")
    w.begin_turn("s1", "t1")
    call(w.create, path="B.md", content="x")
    w.begin_turn("s1", "t2")
    w.carry_over("s1", "s2")
    call(w.create, session="s2", path="C.md", content="x")
    w.begin_turn("s3", "t3")
    w.begin_turn("s4", "t4")                    # only two conversations are remembered
    call(w.create, session="s2", path="D.md", content="x")
    assert [e["turn_id"] for e in w.events] == ["", "t1", "t2", ""]


@pytest.mark.parametrize("op", sorted(OPS))
@pytest.mark.parametrize("summary", [None, "", "   \n", 7, ["x"]])
def test_summary_is_required(writer, remote, op, summary):
    clone, _ = remote
    before = origin_head(clone)
    w = writer()
    args = {**OPS[op], **({} if summary is None else {"summary": summary})}
    result = json.loads(getattr(w, op)(args, session_id="s1"))
    assert refused(result, "summary is required: one short line for the commit message")
    assert w.events[0]["reason"] == "invalid" and origin_head(clone) == before


def test_summary_becomes_one_short_commit_line(writer, remote):
    clone, _ = remote
    w = writer()
    assert call(w.create, path="N.md", content="x", summary="  first line\n\nsecond\tline " + "y" * 200)["ok"]
    subject = git(clone, "log", "-1", "--format=%s", "origin/main")
    assert subject == "Scout: " + ("first line second line " + "y" * 200)[:120]
    assert git(clone, "log", "-1", "--format=%b", "origin/main") == ""


def test_secret_in_the_summary_or_path_is_refused(writer, remote):
    _clone, read = remote
    w = writer()
    assert "secret" in call(w.create, path="N.md", content="x", summary=f"add {TOKEN}")["error"]
    assert "secret" in call(w.create, path=f"{TOKEN}.md", content="x")["error"]
    assert "secret" in call(w.move, path="X/Solo.md", new_path=f"X/{TOKEN}.md")["error"]
    assert [e["reason"] for e in w.events] == ["secret"] * 3 and read("N.md") is None


def test_a_refused_secret_is_not_logged_either(writer):
    w = writer()
    call(w.create, path=f"{TOKEN}.md", content="x")
    call(w.move, path="X/Solo.md", new_path=f"X/{TOKEN}.md")
    assert len(w.events) == 2 and TOKEN not in json.dumps(w.events)


def test_write_settings_are_read_on_every_call(writer, remote):
    w = writer()
    assert call(w.create, path="One.md", content="1")["ok"]
    w.ctx.settings["write_enabled"] = "false"
    assert refused(call(w.create, path="Two.md", content="2"), "Writing to the vault is turned off.")
    w.ctx.settings.update(write_enabled=True, write_protected=["One.md"])
    assert "protected" in call(w.delete, path="One.md")["error"]
    w.ctx.settings["write_max_note_bytes"] = 3
    assert "too big" in call(w.create, path="Three.md", content="12345")["error"]


def test_a_context_without_fork_origin_is_not_a_fork(writer, remote):
    """Hermes 0.23.2's PluginContext has no fork_origin(); the check must not turn that into a refusal."""
    w = writer()
    w.ctx.fork_origin = lambda: (_ for _ in ()).throw(RuntimeError("no fork support"))
    assert call(w.create, path="N.md", content="x")["ok"]
    del w.ctx.fork_origin
    type(w.ctx).fork_origin, saved = property(lambda self: (_ for _ in ()).throw(AttributeError("fork_origin"))), \
        type(w.ctx).fork_origin
    try:
        assert call(w.create, path="M.md", content="x")["ok"]
    finally:
        type(w.ctx).fork_origin = saved


# ---- arguments of the wrong shape never raise --------------------------------------------------------------

@pytest.mark.parametrize("op, args, message", [
    ("create", {"path": "N.md"}, "content must be text"),
    ("create", {"path": "N.md", "content": ["a"]}, "content must be text"),
    ("create", {"path": "N.md", "content": "x", "properties": ["a"]}, "properties must be an object"),
    ("create", {"content": "x"}, "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("create", {"path": 5, "content": "x"}, "only .md notes can be written"),
    ("edit", {"path": "X/Solo.md"}, "give at least one of properties, replace or append"),
    ("edit", {"path": "X/Solo.md", "properties": "a: 1"}, 'properties must look like {"set": {"status": "done"}, "remove": ["draft"]}'),
    ("edit", {"path": "X/Solo.md", "replace": {"old_text": "a"}}, "replace must be a list of {old_text, new_text}"),
    ("edit", {"path": "X/Solo.md", "append": "text"}, 'append must look like {"text": "...", "heading": "Log"}; heading is optional'),
    ("edit", {"path": "X/Solo.md", "replace": [{"old_text": "missing", "new_text": "x"}]},
     "old_text was not found in the note; copy it exactly from vault_read"),
    ("move", {"path": "X/Solo.md"}, "new_path is required"),
    ("move", {"path": "X/Solo.md", "new_path": "X/Solo.md"}, "the note is already at that path"),
    ("delete", {}, "give a vault-relative path such as 'Inbox/Idea.md'"),
])
def test_bad_arguments_are_refused_with_a_message(writer, remote, op, args, message):
    clone, _ = remote
    before = origin_head(clone)
    w = writer()
    assert refused(call(getattr(w, op), **args), message)
    assert w.events[0]["outcome"] == "refused" and w.events[0]["reason"] == "invalid"
    assert origin_head(clone) == before and clone_is_clean(clone)


@pytest.mark.parametrize("args", [None, [], "text", 7])
def test_arguments_that_are_not_an_object(writer, args):
    w = writer()
    result = json.loads(w.create(args, session_id="s1"))
    assert refused(result, "summary is required: one short line for the commit message")


# ---- path rules through the tools -----------------------------------------------------------------------------

@pytest.mark.parametrize("path, message", [
    ("/etc/New.md", "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("../New.md", "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("A/../New.md", "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("A//New.md", "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("A/./New.md", "give a vault-relative path such as 'Inbox/Idea.md'"),
    ("A/New.md/", "give a vault-relative path such as 'Inbox/Idea.md'"),
    (".obsidian/New.md", "hidden or .git paths can't be written"),
    (".git/hooks/New.md", "hidden or .git paths can't be written"),
    ("A/.New.md", "hidden or .git paths can't be written"),
    ("A/New.txt", "only .md notes can be written"), ("A/New", "only .md notes can be written"),
    ("A/New.md.sh", "only .md notes can be written"),
    ("A/Ne:w.md", "names can't contain"), ("A/Ne?w.md", "names can't contain"), ("A/Ne#w.md", "names can't contain"),
    ("A/[New].md", "names can't contain"), ("A/Ne|w.md", "names can't contain"), ("A\\New.md", "names can't contain"),
    ("A/Ne\nw.md", "names can't contain"), ("A/Ne\x7fw.md", "names can't contain"),
    ("A/" + "n" * 253 + ".md", "a file or folder name is too long"),
    ("A/" + "한" * 85 + ".md", "a file or folder name is too long"),                # 255 bytes + .md
    ("X/Solo.md/New.md", "'X/Solo.md' is a file, not a folder"),
    ("x/SOLO.md", "a note named 'X/Solo.md' already exists"),
    ("AGENTS.MD", "a note named 'AGENTS.md' already exists"),
])
def test_create_path_rules(writer, remote, path, message):
    clone, _ = remote
    before = origin_head(clone)
    result = call(writer().create, path=path, content="x")
    assert result["saved"] is False and message in result["error"], result
    assert origin_head(clone) == before and clone_is_clean(clone)


@pytest.mark.parametrize("path", ["A/CON.md", "nul/New.md", "Folder./New.md"])
def test_new_names_must_work_on_windows_too(writer, remote, path):
    _, read = remote
    assert "isn't a valid name on Windows" in call(writer().create, path=path, content="x")["error"] and read(path) is None


def test_new_note_uses_the_existing_folders_spelling(writer, remote):
    _, read = remote
    result = call(writer().create, path="  a/Deeper/New Note.md ", content="x")
    assert result["path"] == "A/Deeper/New Note.md" and read("A/Deeper/New Note.md") == "x\n"
    assert read("a/Deeper/New Note.md") is None


def test_qmd_uri_is_accepted_as_a_path(writer, remote):
    _, read = remote
    assert call(writer().edit, path="qmd://vault/X/Solo.md", append={"text": "more"})["path"] == "X/Solo.md"
    assert read("X/Solo.md") == "solo\nmore\n"


def test_names_are_stored_composed(writer, remote):
    clone, _ = remote
    decomposed = unicodedata.normalize("NFD", "Café/Résumé.md")
    result = call(writer().create, path=decomposed, content="x")
    assert result["path"] == "Café/Résumé.md"
    names = git(clone, "-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", "origin/main").splitlines()
    assert "Café/Résumé.md" in names and decomposed not in names
    assert call(writer().edit, path=decomposed, append={"text": "y"})["path"] == "Café/Résumé.md"


@pytest.mark.parametrize("op", ["edit", "delete", "move"])
def test_missing_note(writer, op):
    args = {**OPS[op], "path": "Nope/Missing.md"}
    assert refused(call(getattr(writer(), op), **args), "note not found")


def test_links_cannot_be_written_through(writer, remote, tmp_path):
    clone, _read = remote
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Target.md").write_text("outside\n")
    os.symlink(outside, clone / "LinkDir")
    os.symlink(outside / "Target.md", clone / "Link.md")
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "links")
    git(clone, "push", "--quiet", "origin", "HEAD:main")
    w = writer()
    message = "paths through links (symlinks) can't be written"
    assert refused(call(w.create, path="LinkDir/New.md", content="x"), message)
    assert refused(call(w.edit, path="Link.md", append={"text": "x"}), message)
    assert refused(call(w.delete, path="Link.md"), message)
    assert refused(call(w.move, path="X/Solo.md", new_path="LinkDir/Solo.md"), message)
    assert (outside / "Target.md").read_text() == "outside\n" and sorted(os.listdir(outside)) == ["Target.md"]


def test_a_folder_named_like_a_note(writer, remote):
    clone, _ = remote
    (clone / "Dir.md").mkdir()
    (clone / "Dir.md" / "Inner.md").write_text("x\n")
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "dir")
    git(clone, "push", "--quiet", "origin", "HEAD:main")
    assert refused(call(writer().delete, path="Dir.md"), "not a note file")
    assert refused(call(writer().edit, path="Dir.md", append={"text": "x"}), "not a note file")


# ---- size limit -----------------------------------------------------------------------------------------------

def test_size_limit_counts_bytes(writer, remote):
    _, read = remote
    w = writer(write_max_note_bytes=10)
    assert call(w.create, path="Fits.md", content="123456789")["ok"]                 # 9 + newline = 10 bytes
    assert refused(call(w.create, path="Big.md", content="1234567890"),
                   "The note would be too big (11 bytes; the limit is 10).")
    assert refused(call(w.create, path="K.md", content="한국어말"),                     # 12 bytes + newline
                   "The note would be too big (13 bytes; the limit is 10).")
    assert refused(call(w.edit, path="Fits.md", append={"text": "x"}), "The note would be too big (12 bytes; the limit is 10).")
    assert read("Fits.md") == "123456789\n" and read("Big.md") is None
    assert [e["reason"] for e in w.events] == ["", "too_big", "too_big", "too_big"]


def test_a_note_already_over_the_limit_can_still_be_moved_and_deleted(writer, remote):
    _, read = remote
    w = writer(write_max_note_bytes=100)
    assert call(w.move, path="Long.md", new_path="Longer.md")["ok"]                  # 650 bytes
    assert "too big" in call(w.edit, path="Longer.md", append={"text": "x"})["error"]
    assert call(w.delete, path="Longer.md")["ok"] and read("Longer.md") is None


# ---- results and events --------------------------------------------------------------------------------------------

def test_results_and_events_of_the_four_operations(writer, remote):
    clone, _ = remote
    w = writer()
    saved = write_tools._SAVED
    created = call(w.create, path="a/New.md", content="private diary text", properties={"type": "idea", "tags": ["x"]})
    assert created == {"ok": True, "path": "A/New.md", "commit": origin_head(clone), "message": saved}
    edited = call(w.edit, path="A/New.md", properties={"set": {"status": "done"}, "remove": ["tags"]},
                  append={"text": "second secret line"})
    assert edited == {"ok": True, "path": "A/New.md", "commit": origin_head(clone), "message": saved}
    moved = call(w.move, path="X/Solo.md", new_path="Y/Single.md")
    assert moved == {"ok": True, "path": "X/Solo.md", "commit": origin_head(clone), "message": saved,
                     "new_path": "Y/Single.md", "links_updated": 3, "notes_updated": ["Refs.md"]}
    deleted = call(w.delete, path="Y/Single.md")
    assert deleted == {"ok": True, "path": "Y/Single.md", "commit": origin_head(clone), "message": saved}

    create, edit, move, delete = w.events
    for event, result, op in zip(w.events, (created, edited, moved, deleted), ("create", "edit", "move", "delete"), strict=True):
        assert (event["event"], event["op"], event["outcome"], event["reason"], event["session_id"]) == (
            "vault_write", op, "saved", "", "s1")
        assert event["commit"] == result["commit"] and event["attempts"] == 1
        assert isinstance(event["duration_ms"], int) and isinstance(event["lock_wait_ms"], int)
    assert (create["path"], create["property_keys"], create["bytes_after"]) == ("A/New.md", ["tags", "type"], 50)
    assert (edit["property_keys"], edit["bytes_before"]) == (["status", "tags"], 50) and edit["bytes_after"] > 50
    assert (move["path"], move["new_path"], move["links_updated"]) == ("X/Solo.md", "Y/Single.md", 3)
    assert (delete["path"], delete["bytes_before"]) == ("Y/Single.md", 5)
    logged = json.dumps(w.events)
    assert "diary" not in logged and "secret line" not in logged and "idea" not in logged      # never note text


def test_create_writes_properties_as_frontmatter(writer, remote):
    _, read = remote
    assert call(writer().create, path="N.md", content="body", properties={"type": "lead", "tags": ["job", "yes"],
                                                                         "score": 3, "done": False})["ok"]
    assert read("N.md") == '---\ntype: lead\ntags:\n  - job\n  - "yes"\nscore: 3\ndone: false\n---\nbody\n'


def test_empty_note_can_be_created(writer, remote):
    clone, _ = remote
    assert call(writer().create, path="Empty.md", content="")["ok"]
    assert git(clone, "cat-file", "-s", "origin/main:Empty.md") == "0"


@pytest.mark.parametrize("edit", [{"replace": [{"old_text": "solo", "new_text": "solo"}]},
                                  {"properties": {"remove": ["missing"]}}])
def test_an_edit_that_changes_nothing_makes_no_commit(writer, remote, edit):
    clone, _ = remote
    before = origin_head(clone)
    w = writer(write_max_destructive_per_day=1)
    assert call(w.edit, path="X/Solo.md", **edit) == {
        "ok": True, "unchanged": True, "path": "X/Solo.md", "message": "Nothing changed: the note already looks like that."}
    assert origin_head(clone) == before and clone_is_clean(clone)
    assert (w.events[0]["outcome"], w.events[0]["commit"]) == ("unchanged", "")
    assert call(w.delete, path="X/Solo.md")["ok"]                                    # it did not use up the limit


# ---- nothing is left in the clone after a refusal or failure ------------------------------------------------------------

def test_refused_secret_is_not_left_in_the_clone(writer, remote):
    """The clone is what vault_read serves and qmd indexes, so 'not on the remote' is not enough."""
    clone, read = remote
    w = writer()
    assert "secret" in call(w.create, path="S.md", content=f"key {TOKEN}")["error"]
    assert "secret" in call(w.edit, path="X/Solo.md", append={"text": f"key {TOKEN}"})["error"]
    assert not (clone / "S.md").exists() and (clone / "X" / "Solo.md").read_text() == "solo\n"
    assert clone_is_clean(clone) and read("S.md") is None
    assert TOKEN not in json.dumps(w.events)


def test_unreachable_remote_is_reported_and_logged(writer, remote):
    clone, _ = remote
    git(clone, "remote", "set-url", "origin", "http://127.0.0.1:9/gone.git")
    w = writer()
    assert refused(call(w.create, path="N.md", content="x"),
                   "Couldn't reach the vault's git remote, so nothing was saved. Try again in a minute.")
    assert (w.events[0]["outcome"], w.events[0]["reason"]) == ("failed", "unreachable")
    assert not (clone / "N.md").exists()


def test_busy_clone_is_reported_and_logged(writer, remote):
    import fcntl
    clone, _ = remote
    w = writer(write_lock_wait_s=0.2)
    with open(clone / ".git" / gitops.LOCK_NAME, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        result = call(w.delete, path="X/Solo.md")
    assert refused(result, "The vault is busy syncing, so nothing was saved. Try again in a minute.")
    assert (w.events[0]["outcome"], w.events[0]["reason"]) == ("failed", "busy")
    assert call(w.delete, path="X/Solo.md")["ok"]                                    # and it did not count toward the cap


def test_an_unexpected_error_never_escapes_the_handler(writer, remote, monkeypatch):
    clone, _ = remote
    w = writer()
    monkeypatch.setattr(write_tools, "_write", lambda *a, **kw: (_ for _ in ()).throw(MemoryError("boom")))
    assert refused(call(w.create, path="N.md", content="x"), "The vault write failed (MemoryError), so nothing was saved.")
    assert (w.events[0]["outcome"], w.events[0]["reason"]) == ("failed", "MemoryError")
    assert clone_is_clean(clone)


def test_vault_that_is_not_a_clone(writer, remote, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "A.md").write_text("a\n")
    w = writer(vault_path=str(plain))
    assert refused(call(w.edit, path="A.md", append={"text": "x"}), f"{plain} isn't a git clone this bot can write to, so nothing was saved.")
    assert (plain / "A.md").read_text() == "a\n"


def test_someone_else_pushing_first_is_retried(writer, remote, tmp_path, monkeypatch):
    clone, read = remote
    second = tmp_path / "second"
    git(tmp_path, "clone", "--quiet", git(clone, "remote", "get-url", "origin"), str(second))
    real_push, pushes = gitops.VaultRepo._push, []

    def push(self, commit):
        pushes.append(commit)
        if len(pushes) == 1:                                                         # they get in just before us
            (second / "Theirs.md").write_text("theirs\n")
            git(second, "add", "-A")
            git(second, "commit", "--quiet", "-m", "theirs")
            git(second, "push", "--quiet", "origin", "HEAD:main")
        return real_push(self, commit)

    monkeypatch.setattr(gitops.VaultRepo, "_push", push)
    w = writer()
    result = call(w.edit, path="X/Solo.md", append={"text": "ours"})
    assert result["ok"] and len(pushes) == 2 and w.events[0]["attempts"] == 2
    assert read("X/Solo.md") == "solo\nours\n" and read("Theirs.md") == "theirs\n"
    assert git(clone, "rev-list", "--count", "origin/main") == "3"                   # seed, theirs, ours: no duplicate


def test_create_in_an_ignored_folder_leaves_nothing_behind(writer, remote):
    clone, _ = remote
    (clone / ".gitignore").write_text("Private/\n")
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "ignore")
    git(clone, "push", "--quiet", "origin", "HEAD:main")
    result = call(writer().create, path="Private/Diary.md", content="dear diary")
    assert result["saved"] is False and "ignore 'Private/Diary.md'" in result["error"]
    assert not (clone / "Private" / "Diary.md").exists()


# ---- notes that are not UTF-8 -----------------------------------------------------------------------------------------

@pytest.fixture
def latin1(remote):
    clone, _ = remote
    (clone / "Latin.md").write_bytes(b"caf\xe9 [[Solo]]\n")
    git(clone, "add", "-A")
    git(clone, "commit", "--quiet", "-m", "latin")
    git(clone, "push", "--quiet", "origin", "HEAD:main")
    return clone


def test_note_that_is_not_utf8_cannot_be_edited(writer, latin1):
    w = writer()
    for edit in ({"append": {"text": "x"}}, {"properties": {"set": {"a": 1}}}, {"replace": [{"old_text": "caf", "new_text": "x"}]}):
        assert refused(call(w.edit, path="Latin.md", **edit), "this note isn't UTF-8 text, so it can't be edited")
    assert git(latin1, "cat-file", "-s", "origin/main:Latin.md") == "14" and (latin1 / "Latin.md").read_bytes() == b"caf\xe9 [[Solo]]\n"


def test_moving_another_note_skips_links_in_a_note_that_is_not_utf8(writer, latin1):
    result = call(writer().move, path="X/Solo.md", new_path="X/Single.md")
    assert result["ok"] and result["notes_updated"] == ["Refs.md"]
    assert (latin1 / "Latin.md").read_bytes() == b"caf\xe9 [[Solo]]\n"                # left exactly as it was


def test_note_that_is_not_utf8_can_be_moved_and_deleted(writer, latin1):
    w = writer()
    assert call(w.move, path="Latin.md", new_path="Old/Latin.md")["ok"]
    assert (latin1 / "Old" / "Latin.md").read_bytes() == b"caf\xe9 [[Solo]]\n"
    assert call(w.delete, path="Old/Latin.md")["ok"]


# ---- eval_hide ------------------------------------------------------------------------------------------------------------

def test_hidden_notes_look_missing_to_the_write_tools(writer, remote):
    clone, read = remote
    before = origin_head(clone)
    w = writer(eval_hide=["X", "B/Idea.md"])
    assert refused(call(w.edit, path="x/solo.md", append={"text": "y"}), "note not found")
    assert refused(call(w.delete, path="X/Solo.md"), "note not found")
    assert refused(call(w.move, path="B/Idea.md", new_path="B/Plan.md"), "note not found")
    assert refused(call(w.create, path="X/New.md", content="x"), "that path isn't available right now")
    assert refused(call(w.move, path="Long.md", new_path="X/Long.md"), "that path isn't available right now")
    assert origin_head(clone) == before and read("X/Solo.md") == "solo\n"


# ---- the 24-hour limit -------------------------------------------------------------------------------------------------------

def test_zero_means_no_limit(writer):
    w = writer(write_max_destructive_per_day=0)
    for name in ("X/Solo.md", "Long.md", "Fm.md", "A/Idea.md"):
        assert call(w.delete, path=name)["ok"]


def test_moves_count_and_refused_or_failed_calls_do_not(writer, remote):
    w = writer(write_max_destructive_per_day=2)
    assert "protected" in call(w.delete, path="AGENTS.md")["error"]
    assert "not found" in call(w.delete, path="Missing.md")["error"]
    assert "Full path required" in call(w.move, path="A/Idea.md", new_path="A/Plan.md")["error"]
    assert call(w.move, path="X/Solo.md", new_path="X/Single.md")["ok"]
    assert call(w.delete, path="Long.md")["ok"]
    error = call(w.move, path="Fm.md", new_path="Fm2.md")["error"]
    assert error == ("2 notes were already moved, deleted or emptied in the last 24 hours, which is the limit. "
                     "Moving, deleting and emptying notes is allowed again within 24 hours.")
    assert w.events[-1]["reason"] == "cap"
    assert call(w.create, path="Still.md", content="creating is not limited")["ok"]
    assert call(w.edit, path="Still.md", append={"text": "nor is a normal edit"})["ok"]


def test_times_are_kept_in_the_bots_home_and_survive_a_restart(writer, hermetic):
    w = writer(write_max_destructive_per_day=5)
    assert call(w.delete, path="X/Solo.md")["ok"]
    saved = json.loads((hermetic / "hermes" / "hermes-notekeeper" / "destructive.json").read_text())
    assert len(saved) == 1 and isinstance(saved[0], float)
    assert sorted(p.name for p in (hermetic / "hermes" / "hermes-notekeeper").iterdir()) == ["destructive.json"]
    assert "1 notes were already" in call(writer(write_max_destructive_per_day=1).delete, path="Long.md")["error"]


@pytest.mark.parametrize("content", ["not json", "[1, \"x\"]", "null", "[]"])
def test_unreadable_times_file_is_ignored(writer, hermetic, content):
    folder = hermetic / "hermes" / "hermes-notekeeper"
    folder.mkdir(parents=True)
    (folder / "destructive.json").write_text(content)
    assert call(writer(write_max_destructive_per_day=1).delete, path="X/Solo.md")["ok"]


def test_the_limit_still_works_when_the_times_cannot_be_saved(writer, hermetic):
    (hermetic / "hermes").mkdir()
    (hermetic / "hermes" / "hermes-notekeeper").write_text("a file where the folder should be")
    result = call(writer(write_max_destructive_per_day=1).delete, path="X/Solo.md")
    assert result["saved"] is False


def test_a_failed_push_gives_the_reservation_back(writer, remote, monkeypatch):
    w = writer(write_max_destructive_per_day=1)
    monkeypatch.setattr(gitops.VaultRepo, "_push", lambda *a: (_ for _ in ()).throw(gitops.GitFailed("rejected", "no")))
    assert call(w.delete, path="X/Solo.md") == {"error": "no", "saved": False}
    monkeypatch.undo()
    assert call(writer(write_max_destructive_per_day=1).delete, path="X/Solo.md")["ok"]


def test_an_unconfirmed_delete_still_counts(writer, remote, monkeypatch):
    w = writer(write_max_destructive_per_day=1)
    with monkeypatch.context() as patch:
        patch.setattr(gitops.VaultRepo, "_push", lambda *a: (_ for _ in ()).throw(gitops.GitFailed("unconfirmed", "maybe")))
        assert call(w.delete, path="X/Solo.md")["error"] == "maybe"
    assert "limit" in call(w.delete, path="Long.md")["error"]


def test_a_move_retried_after_someone_else_pushed_counts_once(writer, monkeypatch, hermetic):
    real_push, pushes = gitops.VaultRepo._push, []
    monkeypatch.setattr(gitops.VaultRepo, "_push",
                        lambda self, commit: False if not pushes.append(1) and len(pushes) == 1 else real_push(self, commit))
    assert call(writer(write_max_destructive_per_day=2).move, path="X/Solo.md", new_path="X/One.md")["ok"]
    assert len(json.loads((hermetic / "hermes" / "hermes-notekeeper" / "destructive.json").read_text())) == 1


def test_sizes_follow_the_conversation_through_compaction(writer):
    w = writer(write_max_destructive_per_day=1)
    big, mid = f"start {'y' * 1000} end", f"start {'y' * 300} end"
    assert call(w.create, session="old", path="S.md", content=big)["ok"]
    assert call(w.edit, session="old", path="S.md", replace=[{"old_text": big, "new_text": mid}])["ok"]
    w.carry_over("old", "new")
    w.carry_over("", "new")
    w.carry_over("new", "new")
    w.carry_over("unknown", "")      # no-ops
    assert call(w.edit, session="new", path="S.md", replace=[{"old_text": mid, "new_text": "start end"}])["ok"]
    assert w.events[-1].get("emptied") is True                                    # 1 KB -> 9 bytes across the two ids
    assert "limit" in call(w.delete, session="new", path="X/Solo.md")["error"]


def test_without_carry_over_a_new_session_starts_from_the_current_size(writer):
    w = writer(write_max_destructive_per_day=1)
    big, mid = f"start {'y' * 1000} end", f"start {'y' * 300} end"
    assert call(w.create, session="old", path="S.md", content=big)["ok"]
    assert call(w.edit, session="old", path="S.md", replace=[{"old_text": big, "new_text": mid}])["ok"]
    assert call(w.edit, session="new", path="S.md", replace=[{"old_text": mid, "new_text": "start " + "y" * 100}])["ok"]
    assert "emptied" not in w.events[-1]


def test_remembered_sizes_are_bounded(writer):
    w = writer(max_sessions=2)
    for session in ("a", "b", "c"):
        assert call(w.edit, session=session, path="Long.md", append={"text": session})["ok"]
    assert list(w._sizes) == ["b", "c"]


# ---- what the step log keeps of a write call -------------------------------------------------------------------------------------

def test_log_args_of_a_direct_call():
    args = {"path": "A.md", "new_path": "B.md", "summary": "s", "content": "secret diary", "properties": {"k": "v"},
            "replace": [{"old_text": "a", "new_text": "b"}], "append": {"text": "x"}}
    assert write_tools.log_args("vault_edit_note", args) == {
        "path": "A.md", "new_path": "B.md", "summary": "s", "content": "[12 chars]", "properties": "[10 chars]",
        "replace": "[36 chars]", "append": "[13 chars]"}
    assert write_tools.log_args("vault_create_note", json.dumps({"path": "A.md", "content": "diary"})) == {
        "path": "A.md", "content": "[5 chars]"}
    assert write_tools.log_args("vault_create_note", {"path": ["not", "text"], "summary": 5}) == {
        "path": "[15 chars]", "summary": "[1 chars]"}


@pytest.mark.parametrize("args, expected", [("not json at all", "[15 chars]"), (None, "[4 chars]"), (["a"], "[5 chars]"),
                                            ('"just a string"', '[15 chars]')])
def test_log_args_of_a_malformed_write_call_is_only_a_size(args, expected):
    assert write_tools.log_args("vault_delete_note", args) == expected


def test_log_args_of_other_tools_are_untouched():
    args = {"command": "ls", "content": "kept"}
    assert write_tools.log_args("terminal", args) is args and write_tools.log_args("vault_search", {"query": "q"}) == {"query": "q"}
    assert write_tools.log_args("tool_call", "text") == "text"


def test_log_args_of_bridged_calls():
    create = {"name": "vault_create_note", "arguments": {"path": "A.md", "content": "secret diary", "summary": "s"}}
    other = {"name": "terminal", "arguments": {"command": "ls"}}
    sized = {"name": "vault_create_note", "arguments": {"path": "A.md", "content": "[12 chars]", "summary": "s"}}
    assert write_tools.log_args("tool_call", {"calls": [create, other]}) == {"calls": [sized, other]}
    assert write_tools.log_args("tool_call", {"calls": json.dumps([create])}) == {"calls": [sized]}
    assert write_tools.log_args("tool_call", {"calls": create}) == {"calls": [sized]}
    assert write_tools.log_args("tool_call", create) == {"calls": [sized]}
    string_args = {"name": " vault_create_note ", "arguments": json.dumps(create["arguments"])}
    assert write_tools.log_args("tool_call", {"calls": [string_args]})["calls"][0]["arguments"] == sized["arguments"]


@pytest.mark.parametrize("args", [{"calls": "not json"}, {"calls": ["text"]}, {"calls": 5}, {"calls": None}])
def test_log_args_of_a_malformed_bridged_call_is_only_a_size(args):
    out = write_tools.log_args("tool_call", args)
    assert isinstance(out, str) and out.startswith("[") and out.endswith(" chars]")


# ---- who the commits are by ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title, profile, expected", [
    ("Research Bot 2", "rb", ("Research Bot 2", "Research Bot 2 (bot)")),
    ("  Atlas \n the  Second ", "y2", ("Atlas the Second", "Atlas the Second (bot)")),
    ("지도", "atlas", ("지도", "지도 (bot)")),
    ("", "atlas", ("Atlas", "Atlas (bot)")),
    (None, "default", ("Hermes", "Hermes (bot)")),
    (None, "custom", ("Hermes", "Hermes (bot)")),
    (None, "", ("Hermes", "Hermes (bot)")),
    ("x" * 100, "p", ("x" * 64, "x" * 64 + " (bot)")),
    ("<Evil> \"quoted\"", "p", ("<Evil> \"quoted\"", "<Evil> \"quoted\" (bot)")),
])
def test_bot_identity(tmp_path, title, profile, expected):
    if title is not None:
        (tmp_path / "profile.yaml").write_text(json.dumps({"ui_meta": {"hermes-bots": {"title": title}}}), encoding="utf-8")
    assert write_tools.bot_identity(tmp_path, profile) == expected


@pytest.mark.parametrize("yaml_text", ["ui_meta: [not, a, mapping]", "just text", "ui_meta:\n  hermes-bots: {}", ": bad: yaml: ["])
def test_bot_identity_with_an_odd_profile_file(tmp_path, yaml_text):
    (tmp_path / "profile.yaml").write_text(yaml_text)
    assert write_tools.bot_identity(tmp_path, "atlas")[0] == "Atlas"


def test_commit_author_comes_from_the_profile_title(writer, remote, hermetic):
    clone, _ = remote
    (hermetic / "hermes").mkdir()
    (hermetic / "hermes" / "profile.yaml").write_text("ui_meta:\n  hermes-bots:\n    title: Research Bot\n")
    assert call(writer().create, path="N.md", content="x", summary="add note")["ok"]
    assert git(clone, "log", "-1", "--format=%an <%ae> %cn <%ce> | %s", "origin/main") == (
        "Research Bot (bot) <bot@hermes-notekeeper.invalid> "
        "Research Bot (bot) <bot@hermes-notekeeper.invalid> | Research Bot: add note")


def test_the_commit_email_can_be_set(writer, remote):
    clone, _ = remote
    assert call(writer(write_author_email="bots@example.com").create, path="N.md", content="x")["ok"]
    assert git(clone, "log", "-1", "--format=%ae %ce", "origin/main") == "bots@example.com bots@example.com"


def test_seed_is_what_the_other_tests_assume():
    assert len(SEED["Long.md"].encode()) == 650 and SEED["X/Solo.md"] == "solo\n"
