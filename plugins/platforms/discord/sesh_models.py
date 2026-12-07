"""The /sesh model browser: every authorized provider and every model, for the default and fallback slots.

Not upstream (like nitesesh_ui.py): keep it with that file, see Z:/HERMES/.hermes/nitesesh/REAPPLY.md.

Discord allows 25 options per select. The browser is its own Components V2 message: pick a slot, pick a
provider, and up to MODEL_ROWS dropdowns show its models, each labelled with the range it holds. Longer lists
get a "Jump to" dropdown listing every range. Keep the message small: with 14 model dropdowns (40 KB) Discord
was slow to redraw it and sometimes answered with a server error.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

try:
    import discord
except ImportError:  # pragma: no cover - adapter only loads this with discord present
    discord = None

logger = logging.getLogger(__name__)

PAGE = 25  # Discord hard cap on options per select
MODEL_ROWS = 4
SPAN = PAGE * MODEL_ROWS  # models on screen at once
FALLBACK_SLOTS = 4
REVIEWER = FALLBACK_SLOTS + 1  # the slot after the fallbacks: who checks ticked tasks (empty = automatic)
CACHE_TTL_S = 15 * 60
# config.yaml providers that are a filtered or static view of a built-in one. Workers run with
# --ignore-user-config, so they must be launched under the built-in name.
ALIASES = {"openrouter-all": "openrouter", "nvidia-free": "nvidia"}
# What each provider serves right now. When one of these answers it REPLACES Hermes' curated and cached names,
# which still carried retired and not-included models.
LIVE_LISTS = {
    "opencode-go": "https://opencode.ai/zen/go/v1/models",
    "openrouter": "https://openrouter.ai/api/v1/models",
    "nvidia": "https://integrate.api.nvidia.com/v1/models",
}
# Owner pays by subscription, not per token, for these two: ChatGPT is openai-codex, Claude is the Claude Code lane.
HIDDEN = {"openai-api", "anthropic"}
CLAUDE_LANE = ("claude", "Claude Code (subscription)", ["sonnet", "opus", "haiku"])

_cache: dict[str, Any] = {"at": 0.0, "catalog": []}


def _public_ids(url: str) -> list[str]:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "sesh-model-picker"})
        with urllib.request.urlopen(request, timeout=15) as resp:
            return [str(m["id"]) for m in json.load(resp)["data"]]
    except Exception as exc:
        logger.warning("sesh_models: live list %s failed: %s", url, exc)
        return []


def _credentials():
    """A multi-profile gateway refuses to read API keys unless a profile is named, and button clicks (and the
    worker thread this runs in) carry none. /sesh workers run on this gateway's own profile, so use that one."""
    from agent.secret_scope import current_secret_scope, is_multiplex_active
    if not is_multiplex_active() or current_secret_scope() is not None:
        return contextlib.nullcontext()
    from gateway.run import _profile_runtime_scope
    from hermes_constants import get_hermes_home
    return _profile_runtime_scope(Path(get_hermes_home()))


def load_catalog(refresh: bool = False) -> list[tuple[str, str, list[str]]]:
    """-> [(provider slug, display name, model ids)] for every provider with credentials. Blocking."""
    if not refresh and _cache["catalog"] and time.time() - _cache["at"] < CACHE_TTL_S:
        return _cache["catalog"]
    with _credentials():
        return _build_catalog()


def _build_catalog() -> list[tuple[str, str, list[str]]]:
    from hermes_cli.inventory import build_models_payload, load_picker_context
    from hermes_cli.models import provider_model_ids

    # model_catalog.excluded_providers tidies the /model picker; /sesh was asked to show everything.
    ctx = dataclasses.replace(load_picker_context(), excluded_providers=[])
    payload = build_models_payload(ctx, max_models=None, for_picker=True, probe_custom_providers=False)
    names: dict[str, str] = {}
    models: dict[str, set[str]] = {}
    for row in payload["providers"]:
        raw = str(row.get("slug") or "")
        slug = ALIASES.get(raw, raw)
        # Other config-only endpoints (e.g. local ollama) cannot start under --ignore-user-config.
        if row.get("is_user_defined") and raw not in ALIASES:
            continue
        models.setdefault(slug, set()).update(str(m) for m in row.get("models") or [])
        if raw == slug:
            names[slug] = str(row.get("name") or slug)
    for slug, found in models.items():
        try:  # the picker rows are curated; this is the provider's own fuller list
            found.update(str(m) for m in provider_model_ids(slug) or [])
        except Exception as exc:
            logger.warning("sesh_models: full list for %s failed: %s", slug, exc)
        live = _public_ids(LIVE_LISTS[slug]) if slug in LIVE_LISTS else []
        if live:
            found.clear()
            found.update(live)
    catalog = [(slug, names.get(slug, slug), sorted(found, key=str.lower))
               for slug, found in models.items() if found and slug not in HIDDEN]
    catalog.append(CLAUDE_LANE)
    _cache.update(at=time.time(), catalog=catalog)
    return catalog


def make_spec(provider: str, model: str) -> str:
    return f"claude:{model}" if provider == "claude" else f"hermes:{provider}:{model}"


def short_name(spec: str) -> str:
    """'hermes:openrouter:x/y:free' -> 'openrouter · x/y:free' (model ids may contain ':')."""
    if spec.startswith("hermes:"):
        parts = spec.split(":", 2)
        if len(parts) == 3:
            return f"{parts[1]} · {parts[2]}"
    return spec.replace(":", " · ", 1) if spec else "unset"


def set_slot(settings: dict[str, Any], slot: int, spec: str) -> None:
    """slot 0 is the default model, 1..FALLBACK_SLOTS are fallbacks, REVIEWER the reviewer; an empty spec clears
    a fallback or puts the reviewer back on automatic."""
    if slot == REVIEWER:
        settings["review_model"] = spec
        return
    if slot == 0:
        if spec:
            settings["worker_default"] = spec
        return
    chain = list(settings.get("worker_fallbacks") or [])
    if slot <= len(chain):
        chain[slot - 1] = spec
    else:
        chain.append(spec)
    settings["worker_fallbacks"] = list(dict.fromkeys(s for s in chain if s))


def slot_value(settings: dict[str, Any], slot: int) -> str:
    if slot == 0:
        return str(settings.get("worker_default") or "")
    if slot == REVIEWER:
        return str(settings.get("review_model") or "")
    chain = settings.get("worker_fallbacks") or []
    return str(chain[slot - 1]) if slot <= len(chain) else ""


def slot_label(slot: int) -> str:
    return "Default" if slot == 0 else "Reviewer" if slot == REVIEWER else f"Fallback {slot}"


def slot_text(settings: dict[str, Any], slot: int) -> str:
    spec = slot_value(settings, slot)
    return "automatic (a fallback)" if slot == REVIEWER and not spec else short_name(spec)


def search(catalog: list[tuple[str, str, list[str]]], query: str) -> list[tuple[str, str]]:
    words = query.lower().split()
    return [(slug, m) for slug, name, found in catalog for m in found
            if all(w in f"{slug} {name} {m}".lower() for w in words)]


def build_browser(catalog: list[tuple[str, str, list[str]]], load: Callable[[], dict],
                  save: Callable[[dict], None], on_change: Callable[[], Any], owner_id: int | None = None):
    """The browser view. *on_change* is awaited after each save so the main panel redraws. Everyone in the channel
    can see it, so only *owner_id* (whoever opened it) can change anything."""

    class SearchModal(discord.ui.Modal):
        def __init__(self, browser) -> None:
            super().__init__(title="Search all models")
            self.browser = browser
            self.box = discord.ui.TextInput(label="Words (leave empty to clear)", required=False,
                                            default=browser.query, max_length=100)
            self.add_item(self.box)

        async def on_submit(self, interaction) -> None:
            self.browser.query = self.box.value.strip()
            self.browser.page = 0
            await self.browser.redraw(interaction)

    class Browser(discord.ui.LayoutView):
        def __init__(self) -> None:
            super().__init__(timeout=None)
            self.token = uuid.uuid4().hex[:8]   # keeps this message's component ids the same across redraws
            self.slot, self.page, self.query = 0, 0, ""
            current = slot_value(load(), 0).split(":", 2)
            slugs = [c[0] for c in catalog]
            self.provider = current[1] if len(current) == 3 and current[1] in slugs else slugs[0]
            self.build()

        async def interaction_check(self, interaction) -> bool:
            if owner_id is None or interaction.user.id == owner_id:
                return True
            await interaction.response.send_message("Only the person who opened this picker can use it.", ephemeral=True)
            return False

        def offered(self) -> list[tuple[str, str, list[str]]]:
            # The reviewer is launched through Hermes, so the Claude Code lane cannot fill that slot.
            return [c for c in catalog if not (self.slot == REVIEWER and c[0] == "claude")]

        def entries(self) -> list[tuple[str, str]]:
            if self.query:
                return search(self.offered(), self.query)
            return [(slug, m) for slug, _, found in self.offered() if slug == self.provider for m in found]

        def pages(self) -> int:
            return max(1, -(-len(self.entries()) // SPAN))

        def text(self) -> str:
            settings = load()
            lines = ["## 🤖 /sesh models"]
            for slot in range(REVIEWER + 1):
                mark = "▶" if slot == self.slot else "•"
                lines.append(f"{mark} **{slot_label(slot)}:** `{slot_text(settings, slot)}`")
            total = len(self.entries())
            where = f"search “{self.query}”" if self.query else self.provider
            part = f" · showing {self.page * SPAN + 1}–{min(total, (self.page + 1) * SPAN)}" if total > SPAN else ""
            lines.append(f"-# {where}: {total} models{part} · "
                         f"{sum(len(c[2]) for c in catalog)} across {len(catalog)} providers")
            lines.append("-# Nous models only run for projects in nous_allowed_projects.")
            return "\n".join(lines)[:3500]

        def _row(self, *items) -> None:
            row = discord.ui.ActionRow()
            for item in items:
                row.add_item(item)
            self.add_item(row)

        # Ids stay the same from one redraw to the next: if Discord fails to apply a redraw, clicks on what is
        # still on screen must keep reaching this view.
        def _select(self, key, handler, **kwargs):
            select = discord.ui.Select(custom_id=f"sesh-{self.token}-{key}", **kwargs)
            select.callback = handler
            return select

        def _button(self, key, label, handler, off=False):
            button = discord.ui.Button(custom_id=f"sesh-{self.token}-{key}", label=label, disabled=off,
                                       style=discord.ButtonStyle.secondary)
            button.callback = handler
            return button

        def build(self) -> None:
            self.clear_items()
            settings = load()
            if self.provider not in [c[0] for c in self.offered()]:
                self.provider = self.offered()[0][0]
            entries, pages = self.entries(), self.pages()
            self.page = max(0, min(self.page, pages - 1))
            self.shown = entries[self.page * SPAN:(self.page + 1) * SPAN]
            self.add_item(discord.ui.TextDisplay(self.text()))
            self._row(self._select("slot", self.pick_slot, options=[
                discord.SelectOption(label=slot_label(s), value=str(s),
                                     description=slot_text(settings, s)[:100], default=s == self.slot)
                for s in range(REVIEWER + 1)]))
            self._row(self._select("provider", self.pick_provider, placeholder="Provider", options=[
                discord.SelectOption(label=name[:100], value=slug, description=f"{len(found)} models",
                                     default=not self.query and slug == self.provider)
                for slug, name, found in self.offered()[:PAGE]]))
            if pages > 1:   # every range in one list (a window around here only if a search is enormous)
                first = max(0, min(self.page - PAGE // 2, pages - PAGE))
                ranges = []
                for n in range(first, min(pages, first + PAGE)):
                    part = entries[n * SPAN:(n + 1) * SPAN]
                    ranges.append(discord.SelectOption(
                        label=f"{n * SPAN + 1}–{n * SPAN + len(part)}", value=str(n), default=n == self.page,
                        description=f"{part[0][1][:46]} … {part[-1][1][:46]}"))
                self._row(self._select("jump", self.jump, placeholder="Jump to", options=ranges))
            current = slot_value(settings, self.slot)
            for row, start in enumerate(range(0, len(self.shown), PAGE)):
                chunk = self.shown[start:start + PAGE]
                self._row(self._select(
                    f"models{row}", self.pick_model, placeholder=f"{chunk[0][1][:70]}  …  {chunk[-1][1][:70]}",
                    # The value names the model itself, so an out-of-date screen can never pick a different one.
                    options=[discord.SelectOption(label=m[-100:], value=f"{slug}|{m}"[:100],
                                                  description=slug if self.query else None,
                                                  default=make_spec(slug, m) == current)
                             for slug, m in chunk]))
            self._row(self._button("search", "🔍 Search", self.open_search),
                      self._button("clear", "Clear slot", self.clear_slot,
                                   off=self.slot == 0 or not slot_value(settings, self.slot)))

        async def jump(self, interaction) -> None:
            self.page = int(interaction.data["values"][0])
            await self.redraw(interaction)

        async def redraw(self, interaction) -> None:
            # Answer Discord first: sending this large message can take longer than the 3 seconds a click allows,
            # and a missed click leaves the dropdowns on screen out of step with the view, so every later one fails.
            await interaction.response.defer()
            self.build()
            for attempt in (1, 2):
                try:
                    await interaction.edit_original_response(view=self)
                    return
                except Exception as exc:
                    logger.warning("sesh_models: picker not redrawn (try %d): %s", attempt, exc)
                    await asyncio.sleep(1)
            await interaction.followup.send("⚠ Discord did not redraw the picker. Your last choice is kept; "
                                            "use the dropdowns again.", ephemeral=True)

        async def store(self, interaction, spec: str) -> None:
            settings = load()
            set_slot(settings, self.slot, spec)
            save(settings)
            await self.redraw(interaction)
            try:
                await on_change()
            except Exception as exc:
                logger.warning("sesh_models: main panel not redrawn: %s", exc)

        async def pick_slot(self, interaction) -> None:
            self.slot = int(interaction.data["values"][0])
            await self.redraw(interaction)

        async def pick_provider(self, interaction) -> None:
            self.provider, self.page, self.query = interaction.data["values"][0], 0, ""
            await self.redraw(interaction)

        async def pick_model(self, interaction) -> None:
            slug, model = interaction.data["values"][0].split("|", 1)
            await self.store(interaction, make_spec(slug, model))

        async def open_search(self, interaction) -> None:
            await interaction.response.send_modal(SearchModal(self))

        async def clear_slot(self, interaction) -> None:
            await self.store(interaction, "")

    return Browser()


async def open_browser(interaction, load, save, on_change) -> None:
    await interaction.response.defer(thinking=True)   # public: the owner wants it visible in the channel
    try:
        catalog = await asyncio.get_event_loop().run_in_executor(None, load_catalog)
    except Exception as exc:
        logger.exception("sesh_models: catalog failed")
        await interaction.followup.send(f"❌ Couldn't load the model list: {exc}")
        return
    view = build_browser(catalog, load, save, on_change, owner_id=interaction.user.id)
    await interaction.followup.send(view=view)   # Components V2: the text lives in the view
