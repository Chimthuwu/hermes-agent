"""Local patch (owner's choice): on Discord a model fallback is a short tag on the reply's footer line, not its
own warning message. Only when the runtime footer is on; otherwise the warning is sent as before. Not upstream:
it is called from run_turn.py and run_turn_progress.py, and a `hermes update` can remove those calls.
"""
from __future__ import annotations

import re

_SWITCH = re.compile(r"^⚠️ Model fallback: (?P<old>\S+) via (?P<old_provider>\S+) unavailable \((?P<why>.*?)\); "
                     r"using (?P<new>\S+) via (?P<new_provider>[^\s;]+?)\.(?:\s|$)")
_EARLY = re.compile(r"^⚠️ Provider fallback: (?P<old>\S+) unavailable; using (?P<new>\S+) for this response\.")

_held: dict[tuple, list[str]] = {}


def _short(model: str) -> str:
    return model.rsplit("/", 1)[-1]


def compact(message: str) -> str:
    """'' when *message* is not a fallback notice."""
    text = str(message or "")
    found = _SWITCH.match(text)
    if found:
        old = found["old_provider"]
        if _short(found["old"]) != _short(found["new"]):   # the footer already names the model now in use
            old += "/" + _short(found["old"])
        return f"fallback from {old}: {found['why']}"
    found = _EARLY.match(text)
    return f"fallback from {found['old']}" if found else ""


def _key(source) -> tuple:
    return (str(getattr(source, "platform", "")), getattr(source, "chat_id", None), getattr(source, "thread_id", None))


def hold_for_footer(source, user_config, message: str) -> bool:
    """Keep a fallback notice for this chat's footer. False: the caller should send it as usual."""
    from gateway.run import _platform_config_key
    from gateway.runtime_footer import resolve_footer_config
    tag = compact(message)
    if not tag or getattr(source.platform, "value", "") != "discord" or not resolve_footer_config(user_config, _platform_config_key(source.platform)).get("enabled"):
        return False
    tags = _held.setdefault(_key(source), [])
    if tag not in tags:
        tags.append(tag)
    return True


def add_to_footer(source, footer: str) -> str:
    tags = _held.pop(_key(source), None)
    if not tags:
        return footer
    note = "[" + "; ".join(tags) + "]"
    return f"{footer} · {note}" if footer else note
