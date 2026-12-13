import sys
import types

import hermes_notekeeper
from hermes_notekeeper import write_tools


def test_commits_are_named_after_the_bot_hermes_is_serving(monkeypatch, tmp_path):
    atlas = tmp_path / "profiles" / "atlas"
    atlas.mkdir(parents=True)
    (atlas / "profile.yaml").write_text("ui_meta:\n  hermes-bots:\n    title: Atlas\n")
    scout = tmp_path / "default"
    scout.mkdir()
    (scout / "profile.yaml").write_text("ui_meta:\n  hermes-bots:\n    title: Scout\n")
    hermes = types.ModuleType("hermes_constants")
    hermes.get_hermes_home = lambda: atlas
    monkeypatch.setitem(sys.modules, "hermes_constants", hermes)
    monkeypatch.setenv("HERMES_HOME", str(scout))

    assert hermes_notekeeper.bot_home() == atlas
    assert write_tools.bot_identity(hermes_notekeeper.bot_home(), "atlas")[0] == "Atlas"


def test_outside_hermes_the_home_comes_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_constants", None)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "default"))

    assert hermes_notekeeper.bot_home() == tmp_path / "default"
