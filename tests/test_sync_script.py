"""deploy/hermes-notekeeper-sync.sh and the write tools share one lock on the clone."""
import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_notekeeper import gitops

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "hermes-notekeeper-sync.sh"

pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="the sync script needs bash")

QMD = """#!{python}
import fcntl, os, subprocess, sys
log = open(os.environ["QMD_LOG"], "a")
command = sys.argv[1]
if command == "update":
    hook, done = os.environ.get("QMD_HOOK"), os.environ["QMD_LOG"] + ".hooked"
    if hook and not os.path.exists(done):
        open(done, "w").close()
        subprocess.run(["sh", hook], check=True)
    with open(os.path.join(os.environ["VAULT_DIR"], ".git", "{lock}"), "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = "lock free"
        except BlockingIOError:
            state = "lock held"
    log.write("update " + state + "\\n")
else:
    log.write(command + "\\n")
if command == os.environ.get("QMD_FAIL"):
    sys.exit(1)
if command == "embed":
    print(os.environ.get("QMD_EMBED_OUT", "done"))
"""

FLOCK = """#!{python}
import fcntl, sys, time
args, wait, unlock = sys.argv[1:], None, False
while args and args[0].startswith("-"):
    flag = args.pop(0)
    if flag == "-n":
        wait = 0.0
    elif flag == "-w":
        wait = float(args.pop(0))
    elif flag == "-u":
        unlock = True
fd = int(args[0])
if unlock:
    fcntl.flock(fd, fcntl.LOCK_UN)
    sys.exit(0)
deadline = None if wait is None else time.monotonic() + wait
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if deadline is not None and time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(0.05)
"""

TIMEOUT = """#!{python}
import subprocess, sys
try:
    sys.exit(subprocess.run(sys.argv[2:], timeout=float(sys.argv[1])).returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
"""


def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def sync(remote, tmp_path):
    """Runs the sync script against the clone with a stand-in qmd. Returns (run, clone, qmd log)."""
    clone, _ = remote
    bin_dir, log = tmp_path / "bin", tmp_path / "qmd.log"
    bin_dir.mkdir()
    stand_ins = {"qmd": QMD, **{name: text for name, text in (("flock", FLOCK), ("timeout", TIMEOUT))
                                if not shutil.which(name)}}
    for name, text in stand_ins.items():
        tool = bin_dir / name
        tool.write_text(text.format(python=sys.executable, lock=gitops.LOCK_NAME))
        tool.chmod(0o755)
    log.touch()

    def run(**env):
        proc = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, timeout=60, env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "VAULT_DIR": str(clone),
            "QMD_BIN": str(bin_dir / "qmd"), "QMD_LOG": str(log), "GIT_LOCK_WAIT": "1", **env})
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    return run, clone, log


def _push_from_elsewhere(tmp_path, rel="Later.md") -> str:
    seed = tmp_path / "seed"
    (seed / rel).write_text("pushed by someone else\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "--quiet", "-m", "later")
    _git(seed, "push", "--quiet", "origin", "main")
    return _git(seed, "rev-parse", "HEAD")


def test_sync_resets_the_clone_and_indexes_each_commit_once(sync, tmp_path):
    run, clone, log = sync
    (clone / "A" / "Idea.md").write_text("edited on the server\n")
    (clone / "Stray.md").write_text("never committed\n")
    head = _push_from_elsewhere(tmp_path)

    code, line = run()

    assert (code, line["status"], line["dirty_reset"], line["indexed"]) == (0, "ok", 1, "yes")
    assert line["after"] == head == _git(clone, "rev-parse", "HEAD")
    assert (clone / "A" / "Idea.md").read_text() == "idea A\n" and not (clone / "Stray.md").exists()
    assert (clone / "Later.md").exists()
    assert log.read_text().splitlines() == ["update lock free", "embed"]

    code, line = run()

    assert (code, line["status"], line["indexed"]) == (0, "no_change", "no")
    assert log.read_text().splitlines() == ["update lock free", "embed"]


def test_a_write_that_lands_while_indexing_is_indexed_in_the_same_run(sync, tmp_path):
    run, clone, log = sync
    _push_from_elsewhere(tmp_path)
    seed, stamp, hook = tmp_path / "seed", clone / ".git" / gitops.STAMP_NAME, tmp_path / "write.sh"
    hook.write_text(f"""set -e
cd '{seed}'
echo 'saved by the bot' > Bot.md
git add -A
git -c user.name=Test -c user.email=test@example.com commit --quiet -m bot
git push --quiet origin main
git rev-parse HEAD > '{stamp}'
""")

    code, line = run(QMD_HOOK=str(hook))

    assert (code, line["status"]) == (0, "ok")
    assert line["after"] == _git(seed, "rev-parse", "HEAD") == (clone / ".git" / "vault-sync.indexed").read_text().strip()
    assert (clone / "Bot.md").exists()
    assert log.read_text().splitlines() == ["update lock free", "embed"] * 2


def test_sync_skips_the_run_while_another_sync_runs(sync, tmp_path):
    run, clone, log = sync
    _push_from_elsewhere(tmp_path)
    before = _git(clone, "rev-parse", "HEAD")

    with open(clone / ".git" / "vault-sync.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        code, line = run()

    assert (code, line["status"]) == (0, "skipped_locked")
    assert _git(clone, "rev-parse", "HEAD") == before and log.read_text() == ""


def test_sync_skips_the_run_while_a_write_holds_the_lock(sync, tmp_path):
    run, clone, log = sync
    (clone / "Stray.md").write_text("a write in progress\n")
    _push_from_elsewhere(tmp_path)
    before = _git(clone, "rev-parse", "HEAD")

    with open(clone / ".git" / gitops.LOCK_NAME, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        code, line = run()

    assert (code, line["status"]) == (0, "skipped_busy")
    assert _git(clone, "rev-parse", "HEAD") == before and (clone / "Stray.md").exists()
    assert log.read_text() == ""


@pytest.mark.parametrize("env, status", [
    ({"QMD_FAIL": "update"}, "failed"),
    ({"QMD_FAIL": "embed"}, "failed"),
    ({"QMD_EMBED_OUT": "3 chunks still failed after retries"}, "embed_incomplete"),
])
def test_failed_indexing_is_repeated_on_the_next_run(sync, tmp_path, env, status):
    run, clone, log = sync
    _push_from_elsewhere(tmp_path)

    code, line = run(**env)

    assert code != 0 and (line["status"], line["indexed"]) == (status, "no")
    assert not (clone / ".git" / "vault-sync.indexed").exists()

    code, line = run()

    assert (code, line["status"], line["indexed"]) == (0, "ok", "yes")
    assert log.read_text().splitlines()[-2:] == ["update lock free", "embed"]


def test_sync_reports_an_unreachable_remote(sync):
    run, clone, log = sync
    _git(clone, "remote", "set-url", "origin", str(clone / "missing.git"))

    code, line = run()

    assert code != 0 and line["status"] == "failed" and "fetch" in line["detail"]
    assert log.read_text() == ""


def test_the_result_is_sent_to_an_opentelemetry_endpoint(sync, otlp_server, tmp_path):
    run, _, _ = sync
    _push_from_elsewhere(tmp_path)

    _, line = run(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_server.url + "/base/",
                  OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic%20YTpi==,x-path=C:\\\\new%25")

    (request,), (record,) = otlp_server.requests, otlp_server.records
    assert request["path"] == "/base/v1/logs" and request["headers"]["Content-Type"] == "application/json"
    assert request["headers"]["Authorization"] == "Basic YTpi==" and request["headers"]["x-path"] == "C:\\\\new%"
    assert {**line, "duration_ms": 0} == {k: v for k, v in {**record, "duration_ms": 0}.items()
                                         if k not in ("service", "ns", "severity", "body")}
    assert (record["service"], record["body"], record["severity"]) == ("hermes-notekeeper-sync", "sync", 9) and record["ns"] > 10**18


def test_a_failed_post_does_not_fail_the_sync(sync, otlp_server):
    run, _, _ = sync
    otlp_server.status = 500
    code, line = run(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_server.url)
    assert (code, line["status"]) == (0, "ok") and len(otlp_server.requests) == 1
