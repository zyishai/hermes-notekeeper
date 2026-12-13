"""Saving to the vault's git remote: real git against a local bare remote, never the network."""
import fcntl
import os
import subprocess
import threading
import time

import pytest

from helpers import clone_is_clean, git, origin_head
from hermes_notekeeper import gitops
from hermes_notekeeper.gitops import GitFailed, VaultRepo

AUTHOR = dict(message="Scout: test", author_name="Scout (bot)", author_email="scout-bot@users.noreply.github.com")


def add_note(name="New.md", text="hello\n"):
    def apply(root):
        (root / name).write_text(text)
        return [name]
    return apply


@pytest.fixture
def other(remote, tmp_path):
    """push(name, text): someone else commits to origin from a second clone."""
    clone, _ = remote
    second = tmp_path / "second"
    git(tmp_path, "clone", "--quiet", git(clone, "remote", "get-url", "origin"), str(second))

    def push(name, text):
        git(second, "pull", "--quiet", "--rebase", "origin", "main")
        (second / name).write_text(text)
        git(second, "add", "-A")
        git(second, "commit", "--quiet", "-m", f"other: {name}")
        git(second, "push", "--quiet", "origin", "HEAD:main")
    return push


# ---- a saved change ------------------------------------------------------------------------------

def test_saved_change_is_one_commit_on_origin_by_the_given_author(remote):
    clone, read = remote
    before = origin_head(clone)
    result = VaultRepo(clone).change(add_note(), **AUTHOR)
    assert (result.status, result.attempts) == ("saved", 1) and result.lock_wait_ms < 1000
    assert result.commit == origin_head(clone) == git(clone, "rev-parse", "HEAD")
    assert git(clone, "rev-parse", f"{result.commit}~1") == before                # exactly one commit on top
    assert git(clone, "log", "-1", "--format=%an|%ae|%cn|%ce|%s") == (
        "Scout (bot)|scout-bot@users.noreply.github.com|Scout (bot)|scout-bot@users.noreply.github.com|Scout: test")
    assert git(clone, "show", "--stat", "--format=", "HEAD").splitlines()[0].strip().startswith("New.md")
    assert read("New.md") == "hello\n" and clone_is_clean(clone)
    assert (clone / ".git" / gitops.STAMP_NAME).read_text() == result.commit + "\n"


def test_only_the_returned_paths_are_committed(remote):
    clone, read = remote

    def apply(root):
        (root / "Wanted.md").write_text("w\n")
        (root / "Stray.md").write_text("s\n")
        return ["Wanted.md"]

    VaultRepo(clone).change(apply, **AUTHOR)
    assert read("Wanted.md") == "w\n" and read("Stray.md") is None


def make_mess(clone):
    (clone / "Untracked.md").write_text("not on the remote\n")
    (clone / "X" / "Solo.md").write_text("edited by hand\n")
    git(clone, "commit", "--quiet", "-am", "local only commit")
    (clone / "Long.md").unlink()


def test_leftovers_of_an_interrupted_write_never_reach_the_commit(remote):
    clone, read = remote
    make_mess(clone)
    (clone / ".git" / "vault-writing").touch()                                 # the plugin was killed half way
    VaultRepo(clone).change(add_note(), **AUTHOR)
    assert read("Untracked.md") is None and read("X/Solo.md") == "solo\n" and read("Long.md") is not None
    assert "local only commit" not in git(clone, "log", "--format=%s", "origin/main")
    assert not (clone / "Untracked.md").exists() and clone_is_clean(clone)
    assert not (clone / ".git" / "vault-writing").exists()


def untracked(clone):
    (clone / "New Folder").mkdir()
    (clone / "New Folder" / "Draft.md").write_text("only here\n")


def edited(clone):
    (clone / "X" / "Solo.md").write_text("edited by hand\n")


def unpushed(clone):
    edited(clone)
    git(clone, "commit", "--quiet", "-am", "not pushed yet")


@pytest.mark.parametrize("work", [untracked, edited, unpushed])
def test_a_folder_with_someones_own_work_is_never_reset(remote, work):
    """vault_path pointing at a folder a person works in must not cost them that work."""
    clone, _ = remote
    work(clone)

    def state():
        files = {p: p.read_bytes() for p in clone.rglob("*.md")}
        return files, git(clone, "status", "--porcelain"), git(clone, "rev-parse", "HEAD")

    before, head = state(), origin_head(clone)
    applied = []
    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone).change(lambda root: applied.append(1) or ["x"], **AUTHOR)
    assert exc.value.reason == "local_changes" and "its own clone" in str(exc.value)
    assert state() == before and origin_head(clone) == head and applied == []


def test_a_clone_behind_its_remote_is_not_someones_work(remote, other):
    clone, read = remote
    other("Theirs.md", "theirs\n")
    assert VaultRepo(clone).change(add_note(), **AUTHOR).status == "saved" and read("Theirs.md") == "theirs\n"


def test_writing_is_refused_where_file_locks_are_missing(remote, monkeypatch):
    clone, read = remote
    monkeypatch.setattr(gitops, "fcntl", None)                                  # Windows
    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone).change(add_note(), **AUTHOR)
    assert exc.value.reason == "unsupported" and read("New.md") is None


@pytest.mark.parametrize("apply", [lambda root: [], lambda root: None,
                                   lambda root: (root / "X" / "Solo.md").write_text("solo\n") and ["X/Solo.md"]])
def test_unchanged_makes_no_commit(remote, apply):
    clone, _ = remote
    before = origin_head(clone)
    result = VaultRepo(clone).change(apply, **AUTHOR)
    assert (result.status, result.commit, result.attempts) == ("unchanged", before, 1)
    assert origin_head(clone) == before and not (clone / ".git" / gitops.STAMP_NAME).exists()
    assert clone_is_clean(clone)


# ---- git's environment ------------------------------------------------------------------------------

def test_git_variables_from_the_parent_process_are_ignored(remote, tmp_path, monkeypatch):
    clone, read = remote
    elsewhere = tmp_path / "elsewhere"
    git(tmp_path, "init", "--quiet", str(elsewhere))
    for name, value in {"GIT_DIR": str(elsewhere / ".git"), "GIT_WORK_TREE": str(elsewhere),
                        "GIT_INDEX_FILE": str(tmp_path / "index"), "GIT_AUTHOR_NAME": "Human",
                        "GIT_COMMITTER_EMAIL": "human@example.com"}.items():
        monkeypatch.setenv(name, value)
    VaultRepo(clone).change(add_note(), **AUTHOR)
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_WORK_TREE")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert read("New.md") == "hello\n" and not (elsewhere / "New.md").exists()
    assert git(clone, "log", "-1", "--format=%an|%ce") == "Scout (bot)|scout-bot@users.noreply.github.com"


def test_ssh_command_uses_only_the_given_key():
    env = VaultRepo("/v", ssh_key="~/keys/vault key")._env()
    home = os.path.expanduser("~")
    assert env["GIT_SSH_COMMAND"] == (f"ssh -i '{home}/keys/vault key' -o IdentitiesOnly=yes -o BatchMode=yes "
                                      "-o ConnectTimeout=10 -o ControlMaster=no -o ControlPath=none")
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["LC_ALL"] == "C"
    assert "GIT_SSH_COMMAND" not in VaultRepo("/v")._env()


HOSTILE = {"gpgsign": "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = /usr/bin/false\n",
           "hooks": "[core]\n\thooksPath = {hooks}\n"}


@pytest.mark.parametrize("config", sorted(HOSTILE))
def test_bot_commits_do_not_depend_on_the_users_git_config(remote, tmp_path, hermetic, config):
    """gitops strips every GIT_* variable (GIT_CONFIG_GLOBAL too), so the plugin's git reads $HOME/.gitconfig.
    A user who signs commits, or has global hooks, must still get plain bot commits."""
    clone, read = remote
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("pre-commit", "commit-msg", "prepare-commit-msg", "post-commit", "pre-push"):
        (hooks / name).write_text("#!/bin/sh\necho 'global hook says no' >&2\nexit 1\n")
        (hooks / name).chmod(0o755)
    (hermetic / ".gitconfig").write_text(HOSTILE[config].format(hooks=hooks))
    VaultRepo(clone).change(add_note(), **AUTHOR)
    assert read("New.md") == "hello\n"


# ---- the lock -----------------------------------------------------------------------------------------

def test_busy_lock_gives_up_after_the_wait_and_changes_nothing(remote):
    clone, read = remote
    applied = []
    with open(clone / ".git" / gitops.LOCK_NAME, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        start = time.monotonic()
        with pytest.raises(GitFailed) as exc:
            VaultRepo(clone, lock_wait_s=0.3).change(lambda root: applied.append(1) or ["x"], **AUTHOR)
        waited = time.monotonic() - start
    assert exc.value.reason == "busy" and "busy syncing" in str(exc.value)
    assert 0.3 <= waited < 3 and applied == [] and read("New.md") is None
    assert VaultRepo(clone, lock_wait_s=0.3).change(add_note(), **AUTHOR).status == "saved"   # lock is free again


def test_change_waits_for_the_sync_to_finish(remote):
    clone, read = remote
    held = open(clone / ".git" / gitops.LOCK_NAME, "a")
    fcntl.flock(held, fcntl.LOCK_EX)
    threading.Timer(0.4, held.close).start()                                  # the "sync" lets go after 0.4 s
    result = VaultRepo(clone, lock_wait_s=10).change(add_note(), **AUTHOR)
    assert result.status == "saved" and 300 <= result.lock_wait_ms < 5000 and read("New.md") == "hello\n"


def test_the_lock_is_released_after_a_failure(remote):
    clone, _ = remote

    def boom(root):
        raise RuntimeError("apply failed")

    with pytest.raises(RuntimeError):
        VaultRepo(clone).change(boom, **AUTHOR)
    with open(clone / ".git" / gitops.LOCK_NAME, "a") as probe:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)                     # would raise if still held


def test_two_writers_at_once_both_save(remote):
    clone, read = remote
    errors = []

    def write(name):
        try:
            VaultRepo(clone).change(add_note(name, f"{name}\n"), **AUTHOR)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(f"T{i}.md",)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and all(read(f"T{i}.md") == f"T{i}.md\n" for i in range(4)) and clone_is_clean(clone)


@pytest.mark.parametrize("setup", ["no_git_folder", "git_is_a_file", "missing_folder"])
def test_a_folder_that_is_not_a_clone_is_reported_as_not_set_up(tmp_path, setup):
    root = tmp_path / "vault"
    if setup != "missing_folder":
        root.mkdir()
    if setup == "git_is_a_file":
        (root / ".git").write_text("gitdir: /elsewhere\n")
    with pytest.raises(GitFailed) as exc:
        VaultRepo(root).change(add_note(), **AUTHOR)
    assert exc.value.reason == "not_set_up" and "isn't a git clone" in str(exc.value)


# ---- someone else pushed first --------------------------------------------------------------------------

def test_retry_after_someone_else_pushed_first(remote, other):
    clone, read = remote
    calls = []

    def apply(root):
        calls.append((root / "Theirs.md").exists())
        if len(calls) == 1:
            other("Theirs.md", "theirs\n")                                     # lands between our fetch and our push
        (root / "Ours.md").write_text("ours\n")
        return ["Ours.md"]

    result = VaultRepo(clone).change(apply, **AUTHOR)
    assert (result.status, result.attempts) == ("saved", 2)
    assert calls == [False, True]                                             # the second run starts from their commit
    assert read("Ours.md") == "ours\n" and read("Theirs.md") == "theirs\n"
    assert git(clone, "log", "--format=%s", "-3", "origin/main").splitlines()[:2] == ["Scout: test", "other: Theirs.md"]
    assert clone_is_clean(clone)


def test_gives_up_after_the_configured_attempts_and_saves_nothing(remote, other):
    clone, read = remote
    calls = []

    def apply(root):
        calls.append(1)
        other(f"Theirs{len(calls)}.md", "theirs\n")
        (root / "Ours.md").write_text("ours\n")
        return ["Ours.md"]

    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone, attempts=2).change(apply, **AUTHOR)
    assert exc.value.reason == "conflict" and "nothing was saved" in str(exc.value)
    assert len(calls) == 2 and read("Ours.md") is None and read("Theirs2.md") == "theirs\n"
    assert clone_is_clean(clone) and not (clone / ".git" / gitops.STAMP_NAME).exists()


def test_attempts_setting_is_at_least_one():
    assert VaultRepo("/v", attempts=0).attempts == 1 and VaultRepo("/v", attempts="4").attempts == 4


# ---- nothing is left behind after a failure -------------------------------------------------------------------

def leftover_cases():
    def apply_raises(root):
        (root / "Half.md").write_text("half written\n")
        (root / "X" / "Solo.md").write_text("changed\n")
        raise RuntimeError("apply failed")

    def check_raises(added, removed):
        raise ValueError("looks like a secret")

    return [("apply raises", apply_raises, None, RuntimeError), ("check raises", add_note("Half.md"), check_raises, ValueError)]


@pytest.mark.parametrize("name, apply, check, error", leftover_cases(), ids=[c[0] for c in leftover_cases()])
def test_failed_change_is_discarded_from_the_clone(remote, name, apply, check, error):
    clone, read = remote
    before = origin_head(clone)
    with pytest.raises(error):
        VaultRepo(clone).change(apply, check=check, **AUTHOR)
    assert not (clone / "Half.md").exists() and (clone / "X" / "Solo.md").read_text() == "solo\n"
    assert clone_is_clean(clone) and origin_head(clone) == before and read("Half.md") is None


def test_rejected_push_is_discarded_from_the_clone(remote):
    """A server-side refusal (branch protection, push protection) must not leave the commit in the clone."""
    clone, read = remote
    origin = git(clone, "remote", "get-url", "origin")
    hook = os.path.join(origin, "hooks", "pre-receive")
    with open(hook, "w") as fh:
        fh.write("#!/bin/sh\necho 'GH006: Protected branch update failed for refs/heads/main.' >&2\nexit 1\n")
    os.chmod(hook, 0o755)
    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone).change(add_note(), **AUTHOR)
    assert exc.value.reason == "rejected" and str(exc.value).startswith("The vault's git remote rejected the change")
    assert read("New.md") is None and not (clone / "New.md").exists() and clone_is_clean(clone)


def test_rejected_push_message_carries_the_servers_reason(remote):
    clone, _ = remote
    hook = os.path.join(git(clone, "remote", "get-url", "origin"), "hooks", "pre-receive")
    with open(hook, "w") as fh:
        fh.write("#!/bin/sh\necho 'GH006: Protected branch update failed for refs/heads/main.' >&2\nexit 1\n")
    os.chmod(hook, 0o755)
    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone).change(add_note(), **AUTHOR)
    assert "Protected branch" in str(exc.value)


def test_ignored_paths_are_recognised(remote):
    clone, _ = remote
    (clone / ".gitignore").write_text("Private/\n*.draft.md\n")
    repo = VaultRepo(clone)
    assert repo.is_ignored("Private/Diary.md") and repo.is_ignored("A/Idea.draft.md")
    assert not repo.is_ignored("A/Idea.md") and not repo.is_ignored(":Odd [name]*.md")


# ---- the remote can't be reached or refuses the key ------------------------------------------------------------------

def test_unreachable_origin_saves_nothing_and_never_runs_apply(remote):
    clone, _ = remote
    git(clone, "remote", "set-url", "origin", "http://127.0.0.1:9/gone.git")    # nothing listens there
    applied = []
    with pytest.raises(GitFailed) as exc:
        VaultRepo(clone).change(lambda root: applied.append(1) or ["x"], **AUTHOR)
    assert exc.value.reason == "unreachable" and applied == []
    assert str(exc.value) == "Couldn't reach the vault's git remote, so nothing was saved. Try again in a minute."


def stub_repo(tmp_path, answers):
    """A VaultRepo whose git is scripted: answers[subcommand] is (rc, stderr) or an exception to raise."""
    seen = []

    class Repo(VaultRepo):
        def _git(self, *args, author=None, check=True):
            seen.append(args[0])
            if args[0] in ("status", "rev-list"):
                return 0, "" if args[0] == "status" else "0", ""
            answer = answers.get(args[0], (0, ""))
            if isinstance(answer, Exception):
                raise answer
            rc, err = answer
            if check and rc:
                raise GitFailed("git", f"git {args[0]} failed")
            return rc, "abc123", err

    (tmp_path / ".git").mkdir(exist_ok=True)
    return Repo(tmp_path), seen


@pytest.mark.parametrize("fetch, reason", [
    (subprocess.TimeoutExpired("git fetch", 30), "unreachable"),
    ((128, "ssh: connect to host github.com port 22: Operation timed out\nfatal: Could not read from remote repository."),
     "unreachable"),
    ((128, "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository."), "auth"),
    ((128, "ERROR: Repository not found.\nfatal: Could not read from remote repository."), "git"),
    ((128, "fatal: couldn't find remote ref main"), "git"),
])
def test_fetch_failures_are_mapped(tmp_path, fetch, reason):
    repo, seen = stub_repo(tmp_path, {"fetch": fetch})
    with pytest.raises(GitFailed) as exc:
        repo.change(add_note(), **AUTHOR)
    assert exc.value.reason == reason and "nothing was saved" in str(exc.value)
    assert "commit" not in seen and "push" not in seen


READ_ONLY = ("ERROR: The key you are authenticating with has been marked as read only.\n"
             "fatal: Could not read from remote repository.")


@pytest.mark.parametrize("push, landed, expected", [
    ((0, ""), None, True),
    ((1, " ! [rejected]        abc123 -> main (fetch first)\nerror: failed to push some refs"), (0, 1), False),
    ((1, " ! [rejected]        abc123 -> main (non-fast-forward)"), (0, 1), False),
    ((128, "fatal: the remote end hung up unexpectedly"), (0, 0), True),          # it landed after all
    (subprocess.TimeoutExpired("git push", 30), (0, 0), True),
    (subprocess.TimeoutExpired("git push", 30), (0, 1), "unconfirmed"),
    (subprocess.TimeoutExpired("git push", 30), (128, 1), "unconfirmed"),
    ((128, READ_ONLY), (0, 1), "read_only"),
    ((128, "remote: Permission to u/vault.git denied to bot.\nfatal: unable to access"), (0, 1), "auth"),
    ((1, "remote: error: GH013: Repository rule violations found\n ! [remote rejected] abc123 -> main (push declined)\n"
         "error: failed to push some refs to 'github.com:u/vault.git'"), (0, 1), "rejected"),
])
def test_push_outcomes(tmp_path, push, landed, expected):
    """landed = (fetch rc, merge-base rc) for the check that runs after a failed push."""
    answers = {"push": push}
    if landed:
        answers.update({"fetch": (landed[0], ""), "merge-base": (landed[1], "")})
    repo, _ = stub_repo(tmp_path, answers)
    if isinstance(expected, bool):
        assert repo._push("abc123") is expected
    else:
        with pytest.raises(GitFailed) as exc:
            repo._push("abc123")
        assert exc.value.reason == expected


def test_read_only_key_message_names_the_setting(tmp_path):
    repo, _ = stub_repo(tmp_path, {"push": (128, READ_ONLY), "merge-base": (1, "")})
    with pytest.raises(GitFailed) as exc:
        repo._push("abc123")
    assert str(exc.value) == ("The vault's git remote refused the key because it is read-only, so nothing was saved. "
                              "write_ssh_key must point to a key with write access.")


@pytest.mark.parametrize("err", ["error: cannot open '.git/FETCH_HEAD': Permission denied",
                                 "fatal: Unable to create '/vault/.git/index.lock': Read-only file system"])
def test_local_disk_errors_are_not_blamed_on_the_key(tmp_path, err):
    repo, _ = stub_repo(tmp_path, {"fetch": (128, err)})
    with pytest.raises(GitFailed) as exc:
        repo.change(add_note(), **AUTHOR)
    assert exc.value.reason not in ("auth", "read_only")


# ---- what the secret check sees ------------------------------------------------------------------------------------

def test_check_gets_added_and_replaced_lines(remote):
    clone, _ = remote
    seen = []

    def apply(root):
        (root / "Fm.md").write_text("---\na: 2\n---\nbody X|Y\n+plus line\n-minus line\n")
        (root / "X" / "Solo.md").unlink()
        (root / "Brand New.md").write_text("fresh\n@@ not a hunk\n")
        os.rename(root / "Long.md", root / "Renamed.md")
        return ["Fm.md", "X/Solo.md", "Brand New.md", "Long.md", "Renamed.md"]

    VaultRepo(clone).change(apply, check=lambda added, removed: seen.append((added, removed)), **AUTHOR)
    (added, removed), = seen
    assert sorted(added.split("\n")) == sorted(["a: 2", "+plus line", "-minus line", "fresh", "@@ not a hunk"])
    assert sorted(removed.split("\n")) == sorted(["a: 1", "solo"])               # a pure rename adds and removes nothing


def test_git_timeout_kills_the_whole_process_group(remote, tmp_path, monkeypatch):
    clone, _ = remote
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "git").write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {tmp_path}/child.pid\nwait\n")
    (fake / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        VaultRepo(clone, timeout_s=3)._git("fetch")          # generous: macOS checks a new script on first run
    assert time.monotonic() - start < 20
    child = int((tmp_path / "child.pid").read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):                  # the grandchild (ssh, in real life) is gone too
        os.kill(child, 0)
