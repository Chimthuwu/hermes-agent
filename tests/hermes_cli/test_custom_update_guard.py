"""`hermes update` must refuse a checkout that carries custom commands."""
from types import SimpleNamespace

import pytest

from hermes_cli import update_cmd


def _checkout(monkeypatch, root):
    monkeypatch.setattr(update_cmd, "_m", lambda: SimpleNamespace(PROJECT_ROOT=root))
    monkeypatch.setattr(update_cmd, "_record_stop", lambda *a, **k: None)
    monkeypatch.setattr(update_cmd, "_CUSTOM_MANIFEST", "customizations.json")


def test_refuses_when_manifest_present(tmp_path, monkeypatch, capsys):
    (tmp_path / "customizations.json").write_text("{}")
    _checkout(monkeypatch, tmp_path)
    with pytest.raises(SystemExit):
        update_cmd._refuse_customized_checkout()
    assert "Update-HermesSafe.ps1" in capsys.readouterr().out


def test_stock_checkout_updates_normally(tmp_path, monkeypatch):
    _checkout(monkeypatch, tmp_path)
    assert update_cmd._refuse_customized_checkout() is None


def test_update_command_stops_before_touching_anything(tmp_path, monkeypatch):
    """The guard runs before backup, gateway pause and any git write."""
    (tmp_path / "customizations.json").write_text("{}")
    _checkout(monkeypatch, tmp_path)
    reached = []
    monkeypatch.setattr(update_cmd, "git_operation_in_progress", lambda root: None)
    monkeypatch.setattr(update_cmd, "_resolve_update_options", lambda *a: reached.append(1))
    monkeypatch.setattr(update_cmd._check, "clear_git_debris", lambda root: None)
    with pytest.raises(SystemExit):
        update_cmd._cmd_update_impl(SimpleNamespace(), False)
    assert not reached
