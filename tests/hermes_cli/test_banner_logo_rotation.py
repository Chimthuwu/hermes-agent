"""A skin with alternate logos shows them in turn, one per splash."""
from hermes_cli import banner
from hermes_cli.skin_engine import _build_skin_config


def test_alternates_take_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(banner, "get_hermes_home", lambda: tmp_path)
    skin = _build_skin_config({"name": "t", "banner_logo": "one", "banner_logo_alternates": ["two"]})
    assert [banner._next_logo(skin) for _ in range(3)] == ["one", "two", "one"]


def test_single_logo_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(banner, "get_hermes_home", lambda: tmp_path)
    skin = _build_skin_config({"name": "t", "banner_logo": "one"})
    assert banner._next_logo(skin) == "one"
    assert not (tmp_path / "cache").exists()


def test_logo_wider_than_the_terminal_is_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr(banner, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setenv("COLUMNS", "20")
    skin = _build_skin_config({"name": "t", "banner_logo": "x" * 40, "banner_logo_alternates": ["y" * 40]})
    assert banner._next_logo(skin) == " "
