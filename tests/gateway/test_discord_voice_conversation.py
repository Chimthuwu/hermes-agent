"""Natural voice-channel conversation: who is heard, where utterances end, interruption."""
import asyncio
import struct
import sys
import time
import types
from array import array
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


from gateway.config import PlatformConfig
from plugins.platforms.discord.adapter import DiscordAdapter
from plugins.platforms.discord.voice import conversation as c
from plugins.platforms.discord.voice.receiver import VoiceReceiver

SPEECH = array("h", [4000, -4000] * 960).tobytes()   # one 20 ms stereo packet
NOISE = array("h", [150, -150] * 960).tobytes()


def receiver(barge_in=True):
    vc = SimpleNamespace(_connection=SimpleNamespace(), user=SimpleNamespace(id=1),
                         channel=SimpleNamespace(members=[], voice_states={}))
    r = VoiceReceiver(vc)
    r._running, r.barge_in = True, barge_in
    return r


def adapter(monkeypatch, discord_config=None):
    monkeypatch.setattr(c, "_discord_config", lambda: discord_config or {})
    a = DiscordAdapter(PlatformConfig())
    a._voice_text_channels = {5: 50}
    a._voice_input_callback = AsyncMock()
    return a


def said(a):
    return [call.kwargs["transcript"] for call in a._voice_input_callback.await_args_list]


def test_pause_between_words_is_restored_and_speakers_stay_separate():
    r = receiver()
    r._append_pcm(1, SPEECH, 0)
    r._append_pcm(2, SPEECH, 5_000)
    r._append_pcm(1, SPEECH, 960 + 24_000)          # half a second of silence
    r._append_pcm(2, SPEECH, 5_960)                 # contiguous
    assert len(r._buffers[1]) == 2 * len(SPEECH) + 24_000 * 4
    assert r._buffers[1][len(SPEECH):len(SPEECH) + 400] == bytes(400)
    assert len(r._buffers[2]) == 2 * len(SPEECH)


def test_restored_pause_is_capped_and_survives_clock_wrap():
    r = receiver()
    r._append_pcm(1, SPEECH, 0xFFFFFF00)
    r._append_pcm(1, SPEECH, (0xFFFFFF00 + 960 + 48_000 * 30) & 0xFFFFFFFF)
    assert len(r._buffers[1]) == 2 * len(SPEECH) + 48_000 * 4


def packets(r, ssrc, pcm, count, user):
    fired = []
    for i in range(count):
        r._append_pcm(ssrc, pcm, i * 960)
        r._last_packet_time[ssrc] = 0.0
        fired.append(r._track_barge_in(ssrc, pcm, user))
    return [u for u in fired if u]


def test_noise_under_playback_never_interrupts_and_is_discarded():
    r = receiver()
    r.map_ssrc(1, 42)
    r.pause()
    assert packets(r, 1, NOISE, 200, 42) == []
    assert len(r._buffers[1]) <= 48_000 * 4          # only the pre-roll is kept
    assert r.check_silence() == []
    r.resume()
    assert not r._buffers.get(1)


def test_sustained_speech_interrupts_once_and_keeps_its_start():
    r = receiver()
    r.map_ssrc(1, 42)
    r.pause()
    assert packets(r, 1, SPEECH, 12, 42) == []       # 240 ms: not yet
    r._buffers[1].clear()
    r._voiced_ms.clear()
    assert packets(r, 1, SPEECH, 40, 42) == [42]
    kept = len(r._buffers[1])
    assert kept == 40 * len(SPEECH)
    r.resume()
    assert len(r._buffers[1]) == kept
    assert r.check_silence() == [(42, bytes(SPEECH) * 40)]


def test_without_barge_in_playback_still_mutes_capture():
    r = receiver(barge_in=False)
    r.pause()
    r._on_packet(b"\x80\x78" + bytes(30))
    assert not r._buffers


def test_encrypted_packets_during_playback_fire_the_interruption():
    r = receiver()
    r._creds, r._bot_ssrc = (bytes(32), None, 0, False), 7
    r.map_ssrc(1234, 42)
    r.on_speech_onset = fired = MagicMock()
    r._decoders[1234] = SimpleNamespace(decode=lambda _payload: SPEECH)
    aead = lambda _key: SimpleNamespace(decrypt=lambda data, header, nonce: data)
    nacl = types.ModuleType("nacl")
    nacl.secret = types.SimpleNamespace(Aead=aead)
    r.pause()
    with patch.dict(sys.modules, {"nacl": nacl, "nacl.secret": nacl.secret}):
        for seq in range(20):
            r._on_packet(struct.pack(">BBHII", 0x80, 0x78, seq, seq * 960, 1234) + b"payload!" + b"nonc")
    fired.assert_called_once_with(42)


def test_listen_list_is_authoritative_and_bots_are_never_heard(monkeypatch):
    a = adapter(monkeypatch, {"voice_listen_users": ["111"]})
    a._is_allowed_user = lambda *args, **kw: True
    assert a._voice_may_listen(5, 111)
    assert not a._voice_may_listen(5, 222)
    bot = SimpleNamespace(bot=True)
    a._client = SimpleNamespace(get_guild=lambda _g: SimpleNamespace(get_member=lambda _u: bot))
    assert not a._voice_may_listen(5, 111)


@pytest.mark.asyncio
async def test_half_sentence_is_held_then_merged(monkeypatch):
    a = adapter(monkeypatch)
    await a._accept_voice_transcript(5, 42, "Open the Orbitone project and", 50)
    assert said(a) == []
    await a._accept_voice_transcript(5, 42, "tell me what changed.", 50)
    assert said(a) == ["Open the Orbitone project and tell me what changed."]


@pytest.mark.asyncio
async def test_held_sentence_is_sent_after_quiet_but_not_while_talking(monkeypatch):
    a = adapter(monkeypatch)
    await a._accept_voice_transcript(5, 42, "Show me the", 50)
    text, binding, _deadline = a._voice_held()[(5, 42)]
    a._voice_held()[(5, 42)] = (text, binding, time.monotonic() - 0.1)
    await a._flush_held_transcripts(5, SimpleNamespace(is_speaking=lambda _u: True))
    assert said(a) == []
    await a._flush_held_transcripts(5, SimpleNamespace(is_speaking=lambda _u: False))
    assert said(a) == ["Show me the"]


@pytest.mark.asyncio
async def test_stop_and_echo_never_reach_the_agent(monkeypatch):
    a = adapter(monkeypatch)
    a.stop_voice_playback = MagicMock()
    await a._accept_voice_transcript(5, 42, "Shut up.", 50)
    a.stop_voice_playback.assert_called_once_with(5)
    a._note_spoken(5, "The build finished and all the tests passed.")
    await a._accept_voice_transcript(5, 42, "all the tests passed", 50)
    assert said(a) == []


def test_speech_chunks_start_short_skip_code_and_stop_at_the_limit():
    chunks = c.speech_chunks("Done, the build passed. " + "```py\nprint(1)\n```" + " Next sentence here." * 60, 300)
    assert chunks[0] == "Done, the build passed. Next sentence here."
    assert chunks[-1] == "The rest is in the chat."
    assert "print" not in " ".join(chunks)
    assert sum(map(len, chunks[:-1])) <= 340


@pytest.mark.asyncio
async def test_spoken_reply_plays_in_order_and_stop_cancels_the_rest(monkeypatch, tmp_path):
    a = adapter(monkeypatch)
    a.is_in_voice_channel = lambda _g: True
    a.prepare_tts_text = lambda text: text
    synthesised, played = [], []

    async def synth(text, source):
        path = tmp_path / f"{len(synthesised)}.ogg"
        path.write_bytes(b"x")
        synthesised.append(text)
        return [str(path)], str(path)

    async def play(guild_id, path):
        played.append(path)
        if len(played) == 2:
            a.stop_voice_playback(guild_id)

    a._synthesize_auto_tts, a.play_in_voice_channel = synth, play
    event = SimpleNamespace(source=SimpleNamespace(chat_id=50))
    reply = "This is the first full sentence. " + "And this is a much longer following sentence. " * 8
    assert await a.speak_reply_in_call(event, reply)
    await a._voice_speech_tasks[5]
    assert synthesised[0] == "This is the first full sentence."
    assert len(played) == 2
    assert not list(tmp_path.glob("*.ogg"))


@pytest.mark.asyncio
async def test_chat_without_a_call_keeps_ordinary_speech(monkeypatch):
    a = adapter(monkeypatch)
    assert not await a.speak_reply_in_call(SimpleNamespace(source=SimpleNamespace(chat_id=999)), "Hi.")


@pytest.mark.asyncio
async def test_spoken_follow_up_steers_the_running_task(monkeypatch):
    import gateway.run as run
    from gateway.platforms.base import MessageType
    from gateway.session import build_session_key
    from tests.gateway.test_busy_session_ack import _make_adapter, _make_event, _make_runner

    monkeypatch.setattr(run, "_load_gateway_config", dict)
    runner, _ = _make_runner()
    runner._busy_input_mode = "steer"
    event = _make_event(text="also check the panel")
    event.message_type, event.media_urls, event.media_types = MessageType.VOICE, [], []
    key = build_session_key(event.source)
    runner.adapters[event.source.platform] = _make_adapter()
    agent = MagicMock()
    agent.steer.return_value = True
    runner._running_agents[key] = agent
    await runner._handle_active_session_busy_message(event, key)
    agent.steer.assert_called_once()
    assert agent.steer.call_args.args[0].endswith("also check the panel")
    agent.interrupt.assert_not_called()


def test_panel_settings_cycle_and_apply(monkeypatch):
    config = {}
    a = adapter(monkeypatch, config)
    monkeypatch.setattr(c, "save_setting", lambda k, v: config.setdefault("voice_conversation", {}).__setitem__(k, v))
    assert "ignored" in a.change_voice_conversation("barge_in")
    assert a._voice_conversation_state()["barge_in"] is False
    assert "Long" in a.change_voice_conversation("pause")
    assert "Short" in a.change_voice_conversation("pause")


def test_a_sentence_already_under_way_survives_playback_starting():
    r = receiver()
    r.map_ssrc(1, 42)
    for i in range(100):                              # two seconds spoken before the reply plays
        r._append_pcm(1, SPEECH, i * 960)
    r._last_packet_time[1] = 0.0
    r.pause()
    r._append_pcm(1, NOISE, 100 * 960)
    r._track_barge_in(1, NOISE, 42)
    r.resume()
    assert len(r._buffers[1]) == 101 * len(SPEECH)


def test_a_short_burst_does_not_switch_talk_over_off_for_that_speaker():
    r = receiver()
    r.map_ssrc(1, 42)
    r.pause()
    assert packets(r, 1, SPEECH, 14, 42) == [42]      # interrupts, but too short to be a sentence
    r.check_silence()
    assert not r._buffers.get(1) and packets(r, 1, SPEECH, 14, 42) == [42]


@pytest.mark.asyncio
async def test_old_replies_and_stale_half_sentences_are_forgotten(monkeypatch):
    a = adapter(monkeypatch)
    a._note_spoken(5, "The build finished and all the tests passed.")
    a.ECHO_MEMORY_SECONDS = -1.0
    await a._accept_voice_transcript(5, 42, "all the tests passed", 50)
    assert said(a) == ["all the tests passed"]
    a._voice_held()[(5, 42)] = ("open the", 50, time.monotonic() - 60)
    await a._flush_held_transcripts(5, SimpleNamespace(is_speaking=lambda _u: False))
    assert said(a) == ["all the tests passed"] and not a._voice_held()


def test_leaving_cancels_queued_speech(monkeypatch):
    a = adapter(monkeypatch)
    before = a._voice_epochs().get(5, 0)
    a._note_spoken(5, "hello there")
    a._voice_held()[(5, 42)] = ("open the", 50, 0.0)
    a._forget_voice_conversation(5)
    assert a._voice_epochs()[5] == before + 1
    assert not a._voice_held() and not a._recently_spoken(5)


def test_panel_settings_persist_to_config_and_keep_other_keys():
    from hermes_cli.config import read_raw_config, save_config

    save_config({"discord": {"voice_listen_users": ["111"]}})
    c.save_setting("barge_in", False)
    c.save_setting("end_silence", 1.5)
    assert c.load_settings()["barge_in"] is False
    assert c.load_settings()["end_silence"] == 1.5
    assert read_raw_config()["discord"]["voice_listen_users"] == ["111"]
    assert c.listen_user_ids() == {"111"}
