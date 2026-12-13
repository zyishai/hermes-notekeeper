"""Loads the plugin folder as the package `hermes_notekeeper`, the way Hermes imports it, and the shared fixtures."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("hermes_notekeeper", ROOT / "__init__.py",
                                               submodule_search_locations=[str(ROOT)])
_package = importlib.util.module_from_spec(_spec)
sys.modules["hermes_notekeeper"] = _package
_spec.loader.exec_module(_package)

from helpers import SEED, QmdStub, git  # noqa: E402
from otlp_server import OtlpServer  # noqa: E402


@pytest.fixture(autouse=True)
def hermetic(monkeypatch, tmp_path_factory):
    """Tests never see the developer's git settings, home folder, Hermes home or OpenTelemetry settings."""
    home = tmp_path_factory.mktemp("home")
    for name in [k for k in os.environ if k.startswith(("GIT_", "OTEL_"))] + ["HERMES_HOME", "XDG_CONFIG_HOME"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setitem(sys.modules, "hermes_constants", None)      # bot_home() falls back to $HERMES_HOME
    monkeypatch.setenv("HERMES_HOME", str(home / "hermes"))
    monkeypatch.setitem(sys.modules, "agent.secret_scope", SimpleNamespace(get_secret=os.environ.get))
    return home


@pytest.fixture
def remote(tmp_path):
    """A bare git remote with a few notes and the bot's clone of it: (clone, read(path) -> text on the remote or None)."""
    origin, seed, clone = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "clone"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "--quiet", str(origin), str(seed))
    for rel, text in SEED.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_bytes(text.encode())
    git(seed, "add", "-A")
    git(seed, "commit", "--quiet", "-m", "seed")
    git(seed, "push", "--quiet", "origin", "HEAD:main")
    git(tmp_path, "clone", "--quiet", str(origin), str(clone))

    def read(rel):
        try:
            return git(tmp_path, "--git-dir", str(origin), "show", f"main:{rel}") + "\n"
        except subprocess.CalledProcessError:
            return None

    return clone, read


@pytest.fixture
def qmd(tmp_path_factory):
    stub = QmdStub(tmp_path_factory.mktemp("qmd"))
    yield stub
    stub.close()


@pytest.fixture
def otlp_server():
    server = OtlpServer()
    yield server
    server.close()


@pytest.fixture
def vault_dir(tmp_path):
    """A plain vault folder (no git) for the read path."""
    root = tmp_path / "vault"
    root.mkdir()
    return root
