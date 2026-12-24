"""Settings and decisions for natural voice-channel conversation: who is transcribed, when an
utterance is finished, when speech interrupts playback, and how a reply is split for speaking."""
from __future__ import annotations

import logging
import re
from array import array

logger = logging.getLogger(__name__)

DEFAULTS = {
    "barge_in": True,         # talking over the bot stops its audio
    "barge_in_ms": 250,       # sustained speech needed before it does
    "barge_in_rms": 700,      # loudness (16-bit PCM) that counts as speech
    "end_silence": 1.0,       # seconds of quiet that end an utterance
    "continue_window": 1.5,   # extra wait when the words stop mid-sentence
    "tool_progress": False,   # tool progress messages during spoken turns
    "spoken_limit": 700,      # characters read aloud; the full reply is still sent as text
}
PAUSE_CHOICES = ((0.7, "Short"), (1.0, "Normal"), (1.5, "Long"))

_DANGLING = frozenset(
    "and or but so because then if the a an to of with my your our like um uh er hmm also plus".split())
_STOP_PHRASES = frozenset({"stop", "shut up", "stop talking", "be quiet", "quiet", "hush", "shush"})


def _discord_config() -> dict:
    try:
        from hermes_cli.config import read_raw_config
        section = (read_raw_config() or {}).get("discord")
        return section if isinstance(section, dict) else {}
    except Exception as e:
        logger.debug("Could not read discord config: %s", e)
        return {}


def load_settings() -> dict:
    """``discord.voice_conversation`` over the defaults; values of the wrong type are ignored."""
    settings = dict(DEFAULTS)
    raw = _discord_config().get("voice_conversation")
    for key, value in (raw if isinstance(raw, dict) else {}).items():
        if key not in DEFAULTS:
            continue
        kind = type(DEFAULTS[key])
        if kind is bool:
            if isinstance(value, bool):
                settings[key] = value
        else:
            try:
                settings[key] = kind(value)
            except (TypeError, ValueError):
                pass
    return settings


def save_setting(key: str, value) -> None:
    from hermes_cli.config import read_raw_config, save_config
    cfg = read_raw_config() or {}
    section = cfg.get("discord")
    if not isinstance(section, dict):
        section = cfg["discord"] = {}
    block = section.get("voice_conversation")
    if not isinstance(block, dict):
        block = section["voice_conversation"] = {}
    block[key] = value
    save_config(cfg)


def listen_user_ids() -> set[str]:
    """``discord.voice_listen_users``: when set, ONLY these users are transcribed in voice."""
    raw = _discord_config().get("voice_listen_users")
    if isinstance(raw, str):
        raw = raw.replace(";", ",").split(",")
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {str(uid).strip() for uid in raw if str(uid).strip().isdigit()}


def pause_label(seconds: float) -> str:
    return next((label for value, label in PAUSE_CHOICES if abs(value - seconds) < 0.05), f"{seconds:g}s")


def next_pause(seconds: float) -> float:
    return next((value for value, _ in PAUSE_CHOICES if value > seconds + 0.05), PAUSE_CHOICES[0][0])


def pcm_rms(pcm: bytes) -> float:
    """Loudness of 16-bit PCM, sampled sparsely: this runs on every 20 ms packet."""
    samples = array("h", pcm[: len(pcm) // 2 * 2])[::16]
    return (sum(s * s for s in samples) / len(samples)) ** 0.5 if samples else 0.0


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def looks_incomplete(text: str) -> bool:
    """True when the words stop mid-thought ("... and", "open the", a trailing comma)."""
    stripped = text.strip()
    if stripped.endswith((",", "-", "...", "\u2026")):
        return True
    words = _words(stripped)
    return bool(words) and words[-1] in _DANGLING


def is_stop_phrase(text: str) -> bool:
    return " ".join(_words(text)) in _STOP_PHRASES


def is_echo(transcript: str, spoken: str) -> bool:
    """True when a transcript is the bot's own words coming back through a speaker."""
    heard = _words(transcript)
    if len(heard) < 4 or not spoken:
        return False
    return f" {' '.join(heard)} " in f" {' '.join(_words(spoken))} "


def speech_chunks(text: str, limit: int) -> list[str]:
    """Split a reply so the first sentence can play while the rest is synthesised. Code blocks
    are never read out, and past *limit* characters the listener is pointed at the chat."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if s.strip()]
    chunks: list[str] = []
    used = 0
    for sentence in sentences:
        sentence = sentence.strip()
        if chunks and used + len(sentence) > limit:
            chunks.append("The rest is in the chat.")
            break
        used += len(sentence)
        # The first chunk stays one sentence so audio starts early; later ones are grouped.
        if len(chunks) > 1 and len(chunks[-1]) + len(sentence) < 220:
            chunks[-1] += " " + sentence
        elif len(chunks) == 1 and len(chunks[0]) < 25:
            chunks[0] += " " + sentence
        else:
            chunks.append(sentence)
    return chunks
