"""Commit and push vault changes from the mirror clone, one writer at a time.

A sync job resets the same clone (see deploy/hermes-notekeeper-sync.sh), so that job and this module both hold
.git/vault-git.lock (flock) while they touch the working tree. A change counts as saved only once
the remote has it; anything else is reset back to origin.
"""
import os
import shlex
import signal
import subprocess
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

try:
    import fcntl
except ImportError:                     # Windows: reading still works, writing is refused in _locked
    fcntl = None

LOCK_NAME = "vault-git.lock"
STAMP_NAME = "vault-written"            # a sync job can watch this file to re-index right away
_BUSY_NAME = "vault-writing"            # exists while a change is being made, so leftovers of a crash are recognised
_UNREACHABLE = "Couldn't reach the vault's git remote, so nothing was saved. Try again in a minute."
_UNCONFIRMED = ("The vault's git remote didn't confirm the save, so it may or may not have been saved, and notes_read "
                "may not show it yet. Don't try again now, so the change isn't made twice; tell the user instead.")
_LOCAL_CHANGES = ("The vault folder has changes that aren't on its git remote, so nothing was saved: saving would erase "
                  "them. The plugin needs its own clone of the vault, not a folder that people edit. Tell the user.")
_NETWORK_ERRORS = ("could not resolve host", "couldn't resolve host", "temporary failure in name resolution",
                   "connection refused", "connection timed out", "connection reset", "connection closed",
                   "operation timed out", "network is unreachable", "no route to host", "failed to connect",
                   "couldn't connect", "remote end hung up", "early eof")
_AUTH_ERRORS = ("permission denied (", "denied to", "authentication failed", "marked as read only", "key is read only",
                "read-only key", "access denied")


class GitFailed(RuntimeError):
    """A change that was not saved. `reason` is a short code for telemetry."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class Result:
    status: str                         # saved | unchanged
    commit: str
    attempts: int
    lock_wait_ms: int


class VaultRepo:
    def __init__(self, root, *, branch="main", ssh_key="", timeout_s=30.0, attempts=3, lock_wait_s=30.0):
        self.root = Path(root).expanduser()
        self.branch = branch
        self.ssh_key = ssh_key
        self.timeout_s = float(timeout_s)
        self.attempts = max(1, int(attempts))
        self.lock_wait_s = float(lock_wait_s)

    def change(self, apply, *, message: str, author_name: str, author_email: str, check=None) -> Result:
        """Run `apply(root)` on a fresh copy of origin, then commit and push what it changed.

        `apply` returns the vault-relative paths it touched (an empty list means no change)
        and is run again from scratch if someone else pushed first. `check(added, removed)` gets
        the lines the change adds and the lines it replaces, and may raise to stop it before the commit.
        """
        with self._locked() as lock_wait_ms:
            self._refuse_local_changes()
            busy = self.root / ".git" / _BUSY_NAME
            busy.touch()
            saved = False
            try:
                for attempt in range(1, self.attempts + 1):
                    self._reset_to_origin(fetch=True)
                    paths = apply(self.root) or []
                    if not paths or not self._stage(paths):
                        return Result("unchanged", self._head(), attempt, lock_wait_ms)
                    if check:
                        check(*self._staged_lines())
                    self._git("commit", "--no-verify", "--quiet", "-m", message,
                              author=(author_name, author_email))
                    commit = self._head()
                    if self._push(commit):
                        saved = True
                        self._stamp(commit)
                        return Result("saved", commit, attempt, lock_wait_ms)
                raise GitFailed("conflict", "Others kept changing the vault at the same moment, "
                                            "so nothing was saved. Try again.")
            finally:
                if saved or self._discard():
                    busy.unlink(missing_ok=True)

    def is_ignored(self, rel: str) -> bool:
        """True if the vault's git settings ignore this path, so a note there could never be saved."""
        return self._git("check-ignore", "--quiet", "--", f"./{rel}", check=False, pathspecs=())[0] == 0

    # ---- steps --------------------------------------------------------------

    @contextmanager
    def _locked(self):
        if fcntl is None:
            raise GitFailed("unsupported", "Writing to the vault isn't supported on Windows.")
        start = time.monotonic()
        try:
            fh = open(self.root / ".git" / LOCK_NAME, "a")  # noqa: SIM115 (closed by the `with` below)
        except OSError:
            raise GitFailed("not_set_up", f"{self.root} isn't a git clone this bot can write to, so nothing was "
                                          "saved.") from None
        with fh:
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - start >= self.lock_wait_s:
                        raise GitFailed("busy", "The vault is busy syncing, so nothing was saved. "
                                                "Try again in a minute.") from None
                    time.sleep(0.1)
            try:
                yield int((time.monotonic() - start) * 1000)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _refuse_local_changes(self) -> None:
        """Every change starts from a hard reset, so stop if that would erase someone's work."""
        if (self.root / ".git" / _BUSY_NAME).exists():
            return
        rc, unpushed, _ = self._git("rev-list", "--count", "HEAD", "--not", "--remotes=origin", check=False)
        if self._git("status", "--porcelain", "--untracked-files=all")[1] or (rc == 0 and unpushed != "0"):
            raise GitFailed("local_changes", _LOCAL_CHANGES)

    def _reset_to_origin(self, fetch: bool) -> None:
        if fetch:
            try:
                rc, _, err = self._git("fetch", "--quiet", "origin", self.branch, check=False)
            except subprocess.TimeoutExpired:
                raise GitFailed("unreachable", _UNREACHABLE) from None
            if rc != 0:
                raise self._failure(err)
        self._git("reset", "--quiet", "--hard", f"origin/{self.branch}")
        self._git("clean", "-fdq")

    def _stage(self, paths) -> bool:
        """Put exactly these paths in the index as they are on disk. Dropping them first makes a rename that
        only changes upper and lower case work on disks that ignore case."""
        self._git("rm", "--cached", "--quiet", "--ignore-unmatch", "--", *paths)
        present = [rel for rel in paths if (file := self.root / rel).name in _listing(file.parent)]
        if present:
            self._git("add", "--", *present)
        return self._git("diff", "--cached", "--quiet", check=False)[0] == 1

    def _staged_lines(self):
        """(added, removed): the lines the staged change adds and the ones it replaces or deletes.
        Renamed notes count only for what changed in them."""
        diff = self._git("diff", "--cached", "-U0", "-M", "--text", "--no-textconv", "--no-color",
                         "--no-ext-diff")[1]
        lines, in_hunk = {"+": [], "-": []}, False
        for line in diff.split("\n"):
            if line.startswith("diff --git "):
                in_hunk = False
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line[:1] in lines:
                lines[line[0]].append(line[1:])
        return "\n".join(lines["+"]), "\n".join(lines["-"])

    def _push(self, commit: str) -> bool:
        """True once origin has the commit; False if someone else pushed first."""
        try:
            rc, _, err = self._git("push", "--no-verify", "--quiet", "origin",
                                   f"{commit}:refs/heads/{self.branch}", check=False)
        except subprocess.TimeoutExpired:
            rc, err = None, ""
        if rc == 0:
            return True
        landed = self._landed(commit)
        if landed:
            return True
        if "[rejected]" in err or "non-fast-forward" in err or "fetch first" in err:
            return False
        failure = self._failure(err, rejected=True)
        if failure.reason in ("read_only", "auth"):
            raise failure
        if rc is None or landed is None:
            raise GitFailed("unconfirmed", _UNCONFIRMED)
        raise failure

    def _landed(self, commit: str):
        """True if origin has the commit, False if not, None if origin couldn't be checked."""
        try:
            rc, _, _ = self._git("fetch", "--quiet", "origin", self.branch, check=False)
        except subprocess.TimeoutExpired:
            return None
        if rc != 0:
            return None
        rc, _, _ = self._git("merge-base", "--is-ancestor", commit, f"origin/{self.branch}", check=False)
        return rc == 0

    def _stamp(self, commit: str) -> None:
        """Let a sync job re-index now. Best effort: the push already saved the change."""
        with suppress(OSError):
            (self.root / ".git" / STAMP_NAME).write_text(commit + "\n")

    def _discard(self) -> bool:
        try:
            self._reset_to_origin(fetch=False)
            return True
        except Exception:
            return False

    def _head(self) -> str:
        return self._git("rev-parse", "HEAD")[1]

    @staticmethod
    def _failure(err: str, rejected: bool = False) -> GitFailed:
        """What went wrong when git couldn't fetch (or, with `rejected`, push), from its error output."""
        lines = [line.strip() for line in err.splitlines() if line.strip()]
        text = "\n".join(line for line in lines if "failed to push some refs" not in line).lower()
        if any(e in text for e in _AUTH_ERRORS):
            if "read only" in text or "read-only" in text:
                return GitFailed("read_only", "The vault's git remote refused the key because it is read-only, so "
                                              "nothing was saved. write_ssh_key must point to a key with write access.")
            return GitFailed("auth", "The vault's git remote refused the key, so nothing was saved.")
        if any(e in text for e in _NETWORK_ERRORS):
            return GitFailed("unreachable", _UNREACHABLE)
        telling = [line for line in lines if line.startswith(("remote:", "fatal:", "! [remote rejected]", "ERROR:"))]
        detail = " ".join(telling or lines)[:300]
        if rejected:
            return GitFailed("rejected", f"The vault's git remote rejected the change, so nothing was saved ({detail}).")
        return GitFailed("git", f"The vault's clone couldn't be updated, so nothing was saved ({detail}).")

    # ---- git ------------------------------------------------------------------

    def _env(self, author=None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")         # error messages are matched in English
        if self.ssh_key:
            key = shlex.quote(os.path.expanduser(self.ssh_key))
            env["GIT_SSH_COMMAND"] = (f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 "
                                      "-o ControlMaster=no -o ControlPath=none")
        if author:
            name, email = author
            env.update(GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email,
                       GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email)
        return env

    def _git(self, *args, author=None, check=True, pathspecs=("--literal-pathspecs",)):
        """(returncode, stdout, stderr). On timeout the whole process group is killed (ssh included).
        Hooks and commit signing from the user's own git settings never apply to the bot's commits.
        Output is decoded as is, so a lone \\r in a note stays a \\r."""
        proc = subprocess.Popen(["git", *pathspecs, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                 "-C", str(self.root), *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self._env(author), start_new_session=True)
        try:
            out, err = (b.decode("utf-8", "replace") for b in proc.communicate(timeout=self.timeout_s))
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired):      # a detached helper may still hold the pipes
                proc.communicate(timeout=2)
            raise
        if check and proc.returncode != 0:
            raise GitFailed("git", f"git {args[0]} failed, so nothing was saved: {err.strip()[:200]}")
        return proc.returncode, out.strip(), err


def _listing(folder: Path) -> set:
    """The exact names in a folder; empty if it doesn't exist."""
    try:
        return set(os.listdir(folder))
    except OSError:
        return set()
