import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from cli import HermesCLI, _build_compact_banner, _rich_text_from_ansi
from hermes_cli.skin_engine import get_active_skin, set_active_skin


def _make_cli_stub():
    cli = HermesCLI.__new__(HermesCLI)
    cli._sudo_state = None
    cli._secret_state = None
    cli._approval_state = None
    cli._clarify_state = None
    cli._clarify_freetext = False
    cli._command_running = False
    cli._agent_running = False
    cli._voice_recording = False
    cli._voice_processing = False
    cli._voice_mode = False
    cli._command_spinner_frame = lambda: "⟳"
    cli._tui_style_base = {
        "prompt": "#fff",
        "input-area": "#fff",
        "input-rule": "#aaa",
        "prompt-working": "#888 italic",
    }
    cli._app = SimpleNamespace(style=None)
    cli._invalidate = MagicMock()
    return cli


class TestCliSkinPromptIntegration:


    def test_secret_prompt_fragments_preserve_secret_state(self):
        cli = _make_cli_stub()
        cli._secret_state = {"response_queue": object()}

        set_active_skin("ares")
        frags = cli._get_tui_prompt_fragments()
        assert frags[0][0] == "class:sudo-prompt"
        assert get_active_skin().get_branding("prompt_symbol").strip() in frags[0][1]


    def test_narrow_terminals_compact_voice_recording_prompt_fragments(self):
        cli = _make_cli_stub()
        cli._voice_recording = True
        cli._voice_recorder = SimpleNamespace(current_rms=3000)

        with patch.object(HermesCLI, "_get_tui_terminal_width", return_value=50):
            frags = cli._get_tui_prompt_fragments()

        assert frags[0][0] == "class:voice-recording"
        assert frags[0][1].startswith("●")
        assert "❯" not in frags[0][1]



    def test_build_tui_style_dict_uses_skin_overrides(self):
        cli = _make_cli_stub()

        set_active_skin("ares")
        skin = get_active_skin()
        style_dict = cli._build_tui_style_dict()

        assert style_dict["prompt"] == skin.get_color("prompt")
        assert style_dict["input-rule"] == skin.get_color("input_rule")
        assert style_dict["prompt-working"] == f"{skin.get_color('banner_dim')} italic"
        assert style_dict["status-bar"] == (
            f"bg:{skin.get_color('status_bar_bg')} {skin.get_color('status_bar_text')}"
        )
        assert style_dict["approval-title"] == f"{skin.get_color('ui_warn')} bold"

    def test_apply_tui_skin_style_updates_running_app(self):
        cli = _make_cli_stub()

        set_active_skin("ares")
        assert cli._apply_tui_skin_style() is True
        assert cli._app.style is not None

    def test_handle_skin_command_refreshes_live_tui(self, capsys):
        cli = _make_cli_stub()

        with patch("cli.save_config_value", return_value=True):
            cli._handle_skin_command("/skin ares")

        assert get_active_skin().name == "ares"
        assert cli._app.style is not None

    def test_theme_plugin_command_refreshes_live_tui(self):
        cli = _make_cli_stub()
        from hermes_cli import skin_engine

        # Simulate a plugin command (e.g. /theme) persisting a new skin to config
        # without touching the in-process skin cache.
        with patch("hermes_cli.skin_engine.init_skin_from_config", side_effect=lambda cfg: skin_engine.set_active_skin("ares")) as init,              patch("hermes_cli.config.load_config", return_value={"display": {"skin": "ares"}}),              patch("cli._ACCENT") as accent:
            cli._refresh_live_skin()

        init.assert_called_once()
        accent.reset.assert_called_once()
        assert get_active_skin().name == "ares"
        assert cli._app.style is not None
        cli._invalidate.assert_called()

    def test_run_plugin_slash_command_refreshes_after_theme(self):
        cli = _make_cli_stub()
        cli._clarify_callback = lambda *a, **k: None
        cli.session_id = "test"

        with patch("hermes_cli.gateway_plugin_commands.run", return_value="Theme: Nord (skin nord)."),              patch.object(cli, "_refresh_live_skin") as refresh:
            result = cli._run_plugin_slash_command("/theme", "nord")

        assert result == "Theme: Nord (skin nord)."
        refresh.assert_called_once()

    def test_run_plugin_slash_command_does_not_refresh_on_gone(self):
        cli = _make_cli_stub()
        from hermes_cli import gateway_plugin_commands

        with patch("hermes_cli.gateway_plugin_commands.run", return_value=gateway_plugin_commands.GONE), \
             patch.object(cli, "_refresh_live_skin") as refresh:
            result = cli._run_plugin_slash_command("/theme", "missing")

        assert result is gateway_plugin_commands.GONE
        refresh.assert_not_called()

    def test_run_plugin_slash_command_refreshes_after_local_theme_handler(self):
        cli = _make_cli_stub()
        cli._clarify_callback = lambda *a, **k: None
        cli.session_id = "test"

        with patch("hermes_cli.gateway_plugin_commands.run", return_value=""), \
             patch("hermes_cli.plugins.get_plugin_command_handler", return_value=lambda *a, **k: "Theme: Nord (skin nord)."), \
             patch("hermes_cli.plugin_command_dispatch.invoke_plugin_command", return_value="Theme: Nord (skin nord)."), \
             patch("hermes_cli.plugins.resolve_plugin_command_result", side_effect=lambda x: x), \
             patch.object(cli, "_refresh_live_skin") as refresh:
            cli._run_plugin_slash_command("/theme", "nord")

        refresh.assert_called_once()

    def test_run_plugin_slash_command_no_refresh_on_local_handler_exception(self):
        cli = _make_cli_stub()
        cli._clarify_callback = lambda *a, **k: None
        cli.session_id = "test"

        def boom(*a, **k):
            raise RuntimeError("boom")

        with patch("hermes_cli.gateway_plugin_commands.run", return_value=""), \
             patch("hermes_cli.plugins.get_plugin_command_handler", return_value=boom), \
             patch("hermes_cli.plugin_command_dispatch.invoke_plugin_command", side_effect=boom), \
             patch.object(cli, "_refresh_live_skin") as refresh:
            cli._run_plugin_slash_command("/theme", "nord")

        refresh.assert_not_called()

    def test_refresh_live_skin_shows_splash_only_when_skin_changes(self):
        cli = _make_cli_stub()
        set_active_skin("default")
        with patch("hermes_cli.config.load_config", return_value={"display": {"skin": "ares"}}), \
             patch.object(cli, "_print_live_banner") as splash:
            cli._refresh_live_skin()
            cli._refresh_live_skin()
        splash.assert_called_once()

    def test_refresh_live_skin_is_best_effort(self):
        cli = _make_cli_stub()
        # Should not raise even if config load fails
        with patch("hermes_cli.config.load_config", side_effect=RuntimeError("broken")):
            cli._refresh_live_skin()  # no exception



class TestCompactBannerSkinIntegration:


    def test_poseidon_compact_banner_uses_skin_colors(self):
        set_active_skin("poseidon")
        skin = get_active_skin()

        with patch("cli.shutil.get_terminal_size", return_value=os.terminal_size((90, 24))), \
             patch.dict(_build_compact_banner.__globals__, {"format_banner_version_label": lambda: "Hermes Agent v0.1.0 (test)"}):
            banner = _build_compact_banner()

        assert skin.get_branding("agent_name") in banner
        assert skin.get_color("banner_border") in banner
        assert skin.get_color("banner_title") in banner
        assert skin.get_color("banner_dim") in banner



class TestAnsiRichTextHelper:
    def test_preserves_literal_brackets(self):
        text = _rich_text_from_ansi("[notatag] literal")
        assert text.plain == "[notatag] literal"

    def test_strips_ansi_but_keeps_plain_text(self):
        text = _rich_text_from_ansi("\x1b[31mred\x1b[0m")
        assert text.plain == "red"
