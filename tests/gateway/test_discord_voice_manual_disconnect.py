"""A manual disconnect ends the call, so the linked text channel needs a mention again."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.discord.adapter import DiscordAdapter


def _adapter():
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="t"))
    adapter._voice_clients[1] = MagicMock(is_connected=MagicMock(return_value=False))
    adapter._voice_text_channels[1] = 123
    adapter._on_voice_disconnect = MagicMock()
    return adapter


def _guild(voice_channel):
    return SimpleNamespace(id=1, me=SimpleNamespace(voice=SimpleNamespace(channel=voice_channel)))


@pytest.mark.asyncio
async def test_manual_disconnect_unlinks_text_channel():
    adapter = _adapter()
    await adapter._cleanup_dropped_voice(_guild(None), grace=0)
    assert adapter._voice_text_channels == {}
    assert adapter._voice_clients == {}
    adapter._on_voice_disconnect.assert_called_once_with("123")


@pytest.mark.asyncio
async def test_reconnect_within_grace_keeps_call():
    adapter = _adapter()
    await adapter._cleanup_dropped_voice(_guild(object()), grace=0)
    assert adapter._voice_text_channels == {1: 123}
    adapter._on_voice_disconnect.assert_not_called()
