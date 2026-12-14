"""deploy/install.sh, run against a made-up server: real git, bash and files, stand-ins for root, systemctl and qmd."""
import fcntl
import getpass
import os
import pty
import re
import shutil
import socket
import subprocess
import termios
from pathlib import Path

import pytest

from helpers import git

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
UNITS = ("qmd-daemon.service", *(f"hermes-notekeeper-sync.{kind}" for kind in ("service", "timer", "path")))

pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="the install script needs bash")


class Server:
    """Folders and programs the script finds. `run(*args)` returns (exit code, output)."""

    def __init__(self, tmp_path, vault, home):
        self.vault, self.home, self.root = vault.resolve(), home.resolve(), tmp_path / "root"
        self.bin, self.calls = tmp_path / "bin", tmp_path / "calls.log"
        self.bin.mkdir()
        self.calls.touch()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.program("uname", "echo Linux")
        self.user = getpass.getuser()
        self.vars = {"HOME": "/root", "SUDO_USER": self.user}
        self.program("id", f'case "$*" in -u) echo 0 ;; -un) echo root ;; *) exec {shutil.which("id")} "$@" ;; esac')
        self.program("runuser", f'[ "$1 $2 $3" = "-u {self.user} --" ] || exit 1; shift 3; exec "$@"')
        self.program("getent", f'echo "{self.user}:x:1000:1000::{self.home}:/bin/sh"')
        self.systemctl()
        self.qmd()
        self.program("node", "exit 0")
        for name in ("flock", "timeout"):
            if not shutil.which(name):
                self.program(name, "exit 0")

    def program(self, name, body):
        file = self.bin / name
        file.write_text(f"#!/bin/sh\n{body}\n")
        file.chmod(0o755)

    def systemctl(self, active=False, broken="none"):
        self.program("systemctl", f'echo "systemctl $*" >> "{self.calls}"\n'
                                  f'case "$1" in is-active) exit {0 if active else 3} ;; {broken}) exit 1 ;; esac')

    def qmd(self, version="qmd 2.9.0 (abc)", collection="vault", path=None):
        self.program("qmd", f"""case "$*" in
  --version) echo "{version}" ;;
  "collection show {collection}") echo "Collection: {collection}"; echo "  Path:     {path or self.vault}" ;;
  *) echo "Collection not found"; exit 1 ;;
esac""")

    def command(self, *args):
        return ["--vault", str(self.vault), "--port", str(self.port), *args]

    def env(self):
        return {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "DESTDIR": str(self.root), **self.vars}

    def run(self, *args, script=None, **kw):
        source = ["bash", "-s", "--"] if script else ["bash", str(DEPLOY / "install.sh")]
        done = subprocess.run([*source, *self.command(*args)], input=script, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, timeout=60, env=self.env(), start_new_session=True, **kw)
        return done.returncode, done.stdout

    def unit(self, name):
        return (self.root / "etc/systemd/system" / name).read_text()

    @property
    def installed(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())


@pytest.fixture
def server(tmp_path, remote, hermetic):
    return Server(tmp_path, remote[0], hermetic)


ALL_FILES = sorted([*(f"etc/systemd/system/{u}" for u in UNITS), "usr/local/bin/hermes-notekeeper-sync.sh"])


def test_a_first_install(server):
    code, out = server.run("--yes")
    assert code == 0, out
    assert server.installed == ALL_FILES
    assert f"User={server.user}\n" in server.unit("hermes-notekeeper-sync.service") and f"HOME={server.home}\n" in server.unit("qmd-daemon.service")
    for name in UNITS:
        assert not re.search(r"@[A-Z_]+@|/home/hermes", server.unit(name)), name
    sync = server.unit("hermes-notekeeper-sync.service")
    assert f"Environment=VAULT_DIR={server.vault}\nEnvironment=VAULT_BRANCH=main\nEnvironment=QMD_BIN={server.bin.resolve()}/qmd\n" in sync
    assert f"ReadWritePaths={server.vault} {server.home}/.cache/qmd {server.home}/.config/qmd\n" in sync
    assert f"Environment=PATH={server.bin.resolve()}:" in sync and "GIT_SSH_COMMAND" not in sync and "deploy key" not in sync
    assert f"--host 127.0.0.1 --port {server.port}\n" in server.unit("qmd-daemon.service")
    assert f"PathChanged={server.vault}/.git/vault-written\n" in server.unit("hermes-notekeeper-sync.path")
    assert (server.root / "usr/local/bin/hermes-notekeeper-sync.sh").stat().st_mode & 0o777 == 0o755
    assert (server.home / ".cache/qmd").is_dir() and (server.home / ".config/qmd").is_dir()
    for hook in ("pre-commit", "pre-push"):
        assert os.access(server.vault / ".git/hooks" / hook, os.X_OK)
    calls = [c for c in server.calls.read_text().splitlines() if c.startswith("systemctl")]
    assert calls[-4:] == ["systemctl daemon-reload",
                          "systemctl enable --quiet qmd-daemon.service hermes-notekeeper-sync.timer hermes-notekeeper-sync.path",
                          "systemctl restart qmd-daemon.service hermes-notekeeper-sync.timer hermes-notekeeper-sync.path",
                          "systemctl start --no-block hermes-notekeeper-sync.service"]
    assert f"vault_path: {server.vault}\n" in out and f"daemon_url: http://127.0.0.1:{server.port}\n" in out


def test_options_reach_the_units(server, tmp_path):
    key = server.home / "read_key"
    key.write_text("not a real key")
    git(tmp_path / "seed", "push", "--quiet", "origin", "HEAD:notes")
    git(server.vault, "fetch", "--quiet")
    server.qmd(collection="work")
    code, out = server.run("--yes", "--key", str(key), "--branch", "notes", "--collection", "work", "--gpu")
    assert code == 0, out
    sync = server.unit("hermes-notekeeper-sync.service")
    assert f'Environment="GIT_SSH_COMMAND=ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes"\n' in sync
    assert "VAULT_BRANCH=notes\n" in sync and "FORCE_CPU" not in sync + server.unit("qmd-daemon.service")
    assert "collection: work\n" in out


def test_the_steps_in_the_guide_give_the_same_files_as_the_script(server, tmp_path):
    (server.home / ".ssh").mkdir(exist_ok=True)
    key = server.home / ".ssh/vault_read"
    key.write_text("not a real key")
    code, out = server.run("--yes", "--key", str(key))
    assert code == 0, out
    guide = (ROOT / "docs/INSTALL.md").read_text()
    steps, = (block for block in re.findall(r"```bash\n(.*?)```", guide, re.S) if "@VAULT@" in block)
    for written, here in (('"/etc/', f'"{tmp_path}/byhand/etc/'),
                          (" /usr/local/bin/hermes-notekeeper-sync.sh", f" {tmp_path}/byhand/usr/local/bin/hermes-notekeeper-sync.sh"),
                          ("~/.hermes/plugins/hermes-notekeeper/deploy", str(DEPLOY)),
                          ("$HOME/vault|", f"{server.vault}|"), ("|8181|", f"|{server.port}|")):
        steps = steps.replace(written, here)
    (tmp_path / "byhand/etc/systemd/system").mkdir(parents=True)
    (tmp_path / "byhand/usr/local/bin").mkdir(parents=True)
    server.program("sudo", 'exec "$@"')
    (server.bin / "id").unlink()
    subprocess.run(["bash", "-euc", steps], check=True, env={**server.env(), "HOME": str(server.home)})
    for file in ALL_FILES:
        assert (tmp_path / "byhand" / file).read_text() == (server.root / file).read_text(), file


def test_running_again_changes_nothing(server):
    server.run("--yes")
    server.systemctl(active=True)
    code, out = server.run("--yes")
    assert code == 0 and server.installed == ALL_FILES and "  add  " not in out and "replace" not in out


def test_a_changed_file_is_replaced_and_the_old_one_kept(server):
    server.run("--yes")
    unit = server.root / "etc/systemd/system/hermes-notekeeper-sync.timer"
    unit.write_text("my own timer\n")
    code, out = server.run("--yes")
    kept, = unit.parent.glob("hermes-notekeeper-sync.timer.*.bak")
    assert code == 0 and "replace" in out and kept.read_text() == "my own timer\n" and "OnUnitActiveSec" in unit.read_text()


def old_sync_job(server, vault):
    """The sync job as it was called before 0.5.0, with the owner's own override and log address."""
    units, scripts = server.root / "etc/systemd/system", server.root / "usr/local/bin"
    (units / "vault-sync.service.d").mkdir(parents=True)
    scripts.mkdir(parents=True)
    (units / "vault-sync.service").write_text(f"ExecStart=/usr/local/bin/vault-sync.sh\nEnvironment=VAULT_DIR={vault}\n")
    (units / "vault-sync.service.d/override.conf").write_text("mine\n")
    for file in (units / "vault-sync.timer", units / "vault-sync.path", scripts / "vault-sync.sh"):
        file.write_text("old\n")
    (server.root / "etc/vault-sync.env").write_text("address\n")


def test_a_sync_job_with_the_old_name_is_replaced(server):
    old_sync_job(server, server.vault)
    code, out = server.run("--yes")
    assert code == 0 and out.count("  retire   ") == 4, out
    left = [f for f in server.installed if "vault-sync" in f]
    assert len(left) == 4 and all(f.endswith(".bak") for f in left)
    assert server.unit("hermes-notekeeper-sync.service.d/override.conf") == "mine\n"
    assert (server.root / "etc/hermes-notekeeper-sync.env").read_text() == "address\n"
    calls = server.calls.read_text().splitlines()
    stopped = [calls.index(f"systemctl disable --quiet --now vault-sync.{kind}") for kind in ("service", "timer", "path")]
    assert max(stopped) < calls.index("systemctl daemon-reload")
    assert "retire" not in server.run("--yes")[1]


def test_a_dry_run_leaves_the_old_sync_job_alone(server):
    old_sync_job(server, server.vault)
    before = server.installed
    code, out = server.run("--dry-run")
    assert code == 0 and "  retire   " in out and server.installed == before


def test_a_vault_sync_job_for_another_folder_stays(server, tmp_path):
    old_sync_job(server, tmp_path / "other")
    code, out = server.run("--yes")
    assert code == 0 and "retire" not in out and server.unit("vault-sync.timer") == "old\n"
    assert "vault-sync.service" not in server.calls.read_text().replace("hermes-notekeeper-sync", "")


def test_your_own_hooks_stay(server):
    hook = server.vault / ".git/hooks/pre-commit"
    hook.write_text("mine")
    code, out = server.run("--yes")
    assert code == 0 and hook.read_text() == "mine" and "is yours and stays" in out
    assert (server.vault / ".git/hooks/pre-push").exists()


def test_a_hook_from_an_older_version_is_replaced(server):
    new, hook = (DEPLOY / "hooks/pre-commit").read_text(), server.vault / ".git/hooks/pre-commit"
    hook.write_text(new.replace("notes_create", "vault_create_note"))
    code, out = server.run("--yes")
    assert code == 0 and "older version of this hook" in out and hook.read_text() == new


def test_a_shared_hooks_folder_is_not_touched(server, tmp_path):
    git(server.vault, "config", "core.hooksPath", str(tmp_path / "shared"))
    code, out = server.run("--yes")
    assert code == 0 and "hooks are skipped" in out and not (tmp_path / "shared").exists()
    assert not (server.vault / ".git/hooks/pre-commit").exists()


def test_a_dry_run_shows_the_units_and_installs_nothing(server):
    code, out = server.run("--dry-run")
    assert code == 0 and f"VAULT_DIR={server.vault}\n" in out and "Nothing was installed" in out
    assert not server.root.exists()
    assert not (server.vault / ".git/hooks/pre-commit").exists()


def test_a_dry_run_needs_no_root(server):
    for name in ("id", "runuser", "getent"):
        (server.bin / name).unlink()
    server.vars = {"HOME": str(server.home)}
    code, out = server.run("--dry-run")
    assert code == 0 and f"User={server.user}\n" in out and f"HOME={server.home}\n" in out, out


def test_root_without_a_bot_user_is_asked_for_one(server):
    del server.vars["SUDO_USER"]
    code, out = server.run("--yes")
    assert code == 1 and "with --user NAME" in out
    assert server.run("--yes", "--user", server.user)[0] == 0


def test_it_works_when_piped_into_bash(server):
    """Nothing of the script is on disk then, so the other files are downloaded from the same version's tag."""
    urls = server.root.parent / "urls.log"
    server.program("curl", f'for a; do case $a in https://*) url=$a ;; esac; last=$a; done\n'
                           f'echo "$url" >> "{urls}"; cp "{DEPLOY}/${{url##*/deploy/}}" "$last"')
    code, out = server.run("--yes", script=(DEPLOY / "install.sh").read_text(), cwd=DEPLOY)
    version = re.search(r"^version: (\S+)", (ROOT / "plugin.yaml").read_text(), re.M)[1]
    assert code == 0 and server.installed == ALL_FILES, out
    assert len(urls.read_text().split()) == 7
    assert all(f"/hermes-notekeeper/v{version}/deploy/" in url for url in urls.read_text().split())


def test_a_failed_download_installs_nothing(server):
    server.program("curl", "exit 22")
    code, out = server.run("--yes", script=(DEPLOY / "install.sh").read_text())
    assert code == 1 and "can't download" in out and not server.root.exists()


def test_a_cut_off_script_does_nothing(server):
    text = (DEPLOY / "install.sh").read_text()
    server.run("--yes", script=text[:text.rindex("main \"$@\"")])
    assert not server.root.exists() and server.calls.read_text() == ""


# ---- what stops it -----------------------------------------------------------------------------------------

def _edit(s):
    (s.vault / "Mine.md").write_text("not pushed")


def _commit(s):
    _edit(s)
    git(s.vault, "add", "-A")
    git(s.vault, "commit", "--quiet", "-m", "only here")


def _listen(s):
    s.listener = socket.create_server(("127.0.0.1", s.port))


REFUSALS = {
    "not linux": (lambda s: s.program("uname", "echo Darwin"), [], "for Linux servers"),
    "edited clone": (_edit, [], "Mine.md"),
    "local commit": (_commit, [], "only here"),
    "no such vault": (None, ["--vault", "/nowhere"], "no folder /nowhere"),
    "not a clone": (lambda s: shutil.rmtree(s.vault / ".git"), [], "not a git clone"),
    "repository out of reach": (lambda s: git(s.vault, "remote", "set-url", "origin", "/nowhere.git"), [], "can't fetch"),
    "no such branch": (None, ["--branch", "nope"], "can't fetch the branch nope"),
    "missing key": (None, ["--key", "/nowhere/key"], "can't read the --key file"),
    "old qmd": (lambda s: s.qmd(version="qmd 2.8.4"), [], "2.9 or newer"),
    "missing qmd": (None, ["--qmd", "/nowhere/qmd"], "no program at the --qmd path"),
    "qmd that can't start": (lambda s: s.program("qmd", "echo no node; exit 127"), [], "no node"),
    "vault not in qmd": (lambda s: s.qmd(collection="other"), [], "qmd collection add"),
    "other folder in qmd": (lambda s: s.qmd(path=s.home), [], "is for another folder"),
    "port in use": (_listen, [], "already uses port"),
    "bad port": (None, ["--port", "80a"], "--port must be a number"),
    "not root": (lambda s: (s.bin / "id").unlink(), [], "only root can install"),
    "another user, not root": (lambda s: (s.bin / "id").unlink(), ["--user", "root", "--dry-run"], "only root can check"),
    "unknown user": (None, ["--user", "no-such-user"], "no user called"),
    "unknown option": (None, ["--wat"], "unknown option --wat"),
    "option without a value": (None, ["--key"], "--key needs a value"),
}


@pytest.mark.parametrize("prepare, args, message", REFUSALS.values(), ids=REFUSALS)
def test_it_stops_before_installing_anything(server, prepare, args, message):
    if prepare:
        prepare(server)
    code, out = server.run("--yes", *args)
    assert code == 1 and "nothing was installed" in out and message in out, out
    assert not server.root.exists()


def test_a_vault_path_that_systemd_would_misread_is_refused(server, tmp_path):
    odd = tmp_path / "my vault"
    server.vault.rename(odd)
    server.vault = odd
    code, out = server.run("--yes")
    assert code == 1 and "the vault path may only contain" in out and not server.root.exists()


def test_a_service_that_does_not_start_is_reported(server):
    server.systemctl(broken="restart")
    code, out = server.run("--yes")
    assert code == 1 and "a service didn't start" in out and "journalctl" in out and "Done." not in out


# ---- the question before installing --------------------------------------------------------------------------

def test_it_does_not_install_unasked_without_a_terminal(server):
    code, out = server.run()
    assert code == 1 and "Add --yes" in out and not server.root.exists()


@pytest.mark.parametrize("answer, installed", [("y", True), ("n", False), ("", False)])
def test_it_asks_on_the_terminal_even_when_piped(server, answer, installed):
    ours, theirs = pty.openpty()
    mode = termios.tcgetattr(theirs)
    mode[3] &= ~termios.ECHO                    # macOS can't close a terminal while echoed text is unread
    termios.tcsetattr(theirs, termios.TCSANOW, mode)

    def take_terminal():
        fcntl.ioctl(theirs, termios.TIOCSCTTY, 0)

    os.write(ours, f"{answer}\n".encode())
    done = subprocess.run(["bash", str(DEPLOY / "install.sh"), *server.command()], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=60, env=server.env(), start_new_session=True, preexec_fn=take_terminal)
    os.close(ours)
    os.close(theirs)
    assert (done.returncode == 0) is installed and server.root.exists() is installed


def test_help():
    done = subprocess.run(["bash", str(DEPLOY / "install.sh"), "--help"], capture_output=True, text=True)
    assert done.returncode == 0 and "--vault DIR" in done.stdout


def test_the_script_and_docs_name_the_current_version():
    version = re.search(r"^version: (\S+)", (ROOT / "plugin.yaml").read_text(), re.M)[1]
    assert f'VERSION="{version}"' in (DEPLOY / "install.sh").read_text()
    assert set(re.findall(r"hermes-notekeeper/v([\d.]+)/", (ROOT / "README.md").read_text())) == {version}
