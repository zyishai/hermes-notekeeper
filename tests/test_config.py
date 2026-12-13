"""Reading the plugin's settings."""
import json
import re
from dataclasses import fields
from pathlib import Path

import pytest

from hermes_notekeeper.config import Config, load_config

DOCS = Path(__file__).resolve().parents[1] / "docs" / "CONFIGURATION.md"


def load(**settings):
    """(the loaded settings, the warnings)."""
    warnings = []
    return load_config(lambda key, default=None: settings.get(key, default), warnings.append), warnings


def test_defaults_are_neutral():
    cfg, warnings = load()
    assert cfg == Config() and warnings == [] and cfg.unusable == ()
    assert (cfg.recall_k, cfg.max_inject_chars, cfg.max_unanchored, cfg.recall_budget_s) == (6, 7500, 4, 4.0)   # docs/EVAL.md
    assert cfg.vault_path == "~/vault" and cfg.exclude_auto_inject == [] and cfg.write_enabled is False


@pytest.mark.parametrize("name, value, expected", [
    ("recall_k", "6", 6), ("recall_k", 6.0, 6), ("recall_budget_s", "2.5", 2.5), ("rerank", "on", True),
    ("max_unanchored", 0, 0), ("write_max_destructive_per_day", "0", 0), ("collection", " notes ", "notes"),
    ("write_protected", "AGENTS.md, Private/ ,", ["AGENTS.md", "Private/"]),
    ("write_protected", '["A, B.md", "C.md"]', ["A, B.md", "C.md"]),
    ("write_protected", ["A, B.md"], ["A, B.md"]), ("write_protected", [], []),
])
def test_values_are_read(name, value, expected):
    cfg, warnings = load(**{name: value})
    assert getattr(cfg, name) == expected and type(getattr(cfg, name)) is type(expected) and warnings == []


@pytest.mark.parametrize("name, value", [
    ("recall_k", 0), ("recall_k", -1), ("recall_k", 2.5), ("recall_k", "many"), ("recall_k", True),
    ("recall_budget_s", 0), ("recall_budget_s", float("nan")), ("recall_budget_s", "inf"),
    ("max_inject_chars", 100), ("max_chunk_chars", 10), ("max_unanchored", -1),
    ("vault_path", "notes"), ("vault_path", ""), ("vault_path", ["~/vault"]),
    ("daemon_url", "127.0.0.1:8181"), ("daemon_url", "file:///etc/passwd"),
    ("write_protected", 7), ("write_protected", "[not json"), ("write_enabled", "maybe"),
    ("write_author_email", ""), ("write_author_email", "nobody"), ("write_author_email", "A <a@b.c>"),
    ("write_author_email", "a@b.c\nd"),
])
def test_unusable_values_keep_the_default_and_are_reported(name, value):
    cfg, warnings = load(**{name: value})
    assert getattr(cfg, name) == getattr(Config(), name)
    assert cfg.unusable == (name,) and len(warnings) == 1 and f"the setting {name} can't be used" in warnings[0]


def test_the_docs_list_every_setting_with_its_default():
    documented = dict(re.findall(r"^\| `(\w+)` \| `(.*?)` \|", DOCS.read_text(encoding="utf-8"), re.MULTILINE))
    defaults = {f.name: getattr(Config(), f.name) for f in fields(Config)}
    assert set(documented) == set(defaults)
    for name, text in documented.items():
        value = text if isinstance(defaults[name], str) and text != '""' else json.loads(text)
        assert value == defaults[name], name
