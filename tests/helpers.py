"""Stand-ins for Hermes and qmd, shared by the tests."""
import json
import os
import re
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PATIENT = {"recall_budget_s": 30.0, "bm25_budget_s": 30.0, "anchor_budget_s": 30.0, "tool_budget_s": 30.0,
           "tool_bm25_budget_s": 30.0}                       # so a busy machine doesn't fail tests that aren't about time
TOKEN = "ghp_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, encoding="utf-8").stdout.strip()


SEED = {
    "AGENTS.md": "# Rules\n\n1. Never delete notes.\n",
    "A/Idea.md": "idea A\n",
    "B/Idea.md": "idea B\n",
    "C/Links.md": "see [[Idea]]\n",
    "X/Solo.md": "solo\n",
    "Refs.md": ("[[Solo]] and [[X/Solo|alias]] and ![[Solo#Part]]\n"
                "`[[Solo]]` stays\n```\n[[Solo]]\n```\n"),
    "Long.md": "line of text\n" * 50,
    "Fm.md": "---\na: 1\n---\nbody X|Y\n",
}


def origin_head(clone) -> str:
    return git(clone, "ls-remote", "origin", "refs/heads/main").split()[0]


def clone_is_clean(clone) -> bool:
    """True when the working tree and index equal origin/main and nothing untracked or ignored is left."""
    git(clone, "fetch", "--quiet", "origin")
    return (git(clone, "status", "--porcelain", "--ignored") == ""
            and git(clone, "rev-parse", "HEAD") == git(clone, "rev-parse", "origin/main"))


class Ctx:
    """Fake Hermes PluginContext: settings, redactor, and recorders for everything register() registers."""
    profile_name = "scout"

    def __init__(self, settings=None, redact=True, fork=None):
        self.settings, self.redact, self.fork = dict(settings or {}), redact, fork
        self.tools, self.hooks, self.sections = {}, {}, {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def redact_text(self, text, force=False):
        return re.sub(r"ghp_[A-Za-z0-9]{36}", "[REDACTED]", text) if self.redact else text

    def fork_origin(self):
        return self.fork

    def register_tool(self, name, toolset, schema, handler, **kw):
        assert name not in self.tools, f"tool {name} registered twice"
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler, **kw}

    def register_hook(self, hook_name, callback, **kw):
        self.hooks.setdefault(hook_name, []).append(callback)

    def register_system_prompt_section(self, id, content, **kw):
        self.sections[id] = {"content": content, **kw}


class _QmdHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        stub = self.server.stub
        stub.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
        try:
            status, payload = stub.answer(body)
        except Exception as exc:                                  # a stub error must be visible, not a hang
            status, payload = 500, {"stub_error": repr(exc)}
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class QmdStub:
    """A stand-in for `qmd mcp --http` and for the `qmd` binary.

    daemon:  set .results (hybrid) and .lex_results (a lone `lex` search, i.e. the anchor query),
             or .status = 500 / .raw = b"not json" to break it. Requests are in .requests.
    binary:  .bin is a script that prints the JSON in <dir>/bm25.json (written by set_bm25) and appends
             its argv to <dir>/bm25.calls (read with .bm25_calls()).
    """

    def __init__(self, tmp: Path):
        self.requests, self.results, self.lex_results, self.status, self.raw = [], [], None, 200, None
        self._dir = tmp
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _QmdHandler)
        self._server.stub = self
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.bin = str(tmp / "qmd")
        Path(self.bin).write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{tmp}/bm25.calls"\n'
            f'if [ -f "{tmp}/bm25.exit" ]; then echo "qmd: boom" >&2; exit "$(cat "{tmp}/bm25.exit")"; fi\n'
            f'n=$(wc -l < "{tmp}/bm25.calls" | tr -d " ")\n'
            f'if [ -f "{tmp}/bm25.$n.json" ]; then cat "{tmp}/bm25.$n.json"; else cat "{tmp}/bm25.json"; fi\n')
        os.chmod(self.bin, os.stat(self.bin).st_mode | stat.S_IXUSR)
        self.set_bm25([])

    def answer(self, body):
        if self.raw is not None:
            return self.status, self.raw
        searches = body.get("searches") or []
        lone_lex = len(searches) == 1 and searches[0].get("type") == "lex"
        if lone_lex and self.lex_results is not None:
            if isinstance(self.lex_results, Exception):
                return 500, {"error": str(self.lex_results)}
            return self.status, {"results": self.lex_results}
        return self.status, {"results": self.results}

    def set_bm25(self, items, call: int = 0):
        """JSON the binary prints; `call` > 0 sets the answer for that call number only."""
        name = f"bm25.{call}.json" if call else "bm25.json"
        (self._dir / name).write_text(items if isinstance(items, str) else json.dumps(items))

    def bm25_exit(self, code: int):
        (self._dir / "bm25.exit").write_text(str(code))

    def bm25_calls(self) -> list:
        calls = self._dir / "bm25.calls"
        return calls.read_text().splitlines() if calls.exists() else []

    def stop_daemon(self):
        self._server.shutdown()
        self._server.server_close()

    def close(self):
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass


def hit(path, line=1, score=1.0, docid="#d1", title="", snippet="", collection="vault", encoded=True):
    """One result item in the shape the code expects from the qmd daemon (REST) or `qmd search --json`."""
    from urllib.parse import quote
    rel = "/".join(quote(p) for p in path.split("/")) if encoded else path
    return {"docid": docid, "file": f"qmd://{collection}/{rel}", "title": title or Path(path).stem,
            "score": score, "line": line, "snippet": snippet}


def write(root: Path, rel: str, text) -> Path:
    file = root / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(text if isinstance(text, bytes) else text.encode())
    return file
