"""The break-reminder cron embed's buttons: a PERSISTENT view.

The embed is sent out-of-process by the cron script ``scripts/break_reminder.py``
(the job's deliver lane stays ``local``, so the script owns the Discord POST). Its
buttons carry STATIC custom_ids, and discord.py routes clicks on those to views
registered via ``Client.add_view`` — registration happens at every client
construction (``install_break_reminder_view``), so the buttons survive gateway
restarts and work on messages the live client never sent.

Buttons:
- ``break_done``      -> confirm the break, drop the buttons
- ``break_snooze20``  -> one-shot cron job re-running the script in 20 minutes
- ``break_snooze60``  -> same, in 60 minutes
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from typing import Any

logger = logging.getLogger(__name__)

_SNOOZE_MINUTES = {"break_snooze20": 20, "break_snooze60": 60}


def _allowed_user_ids() -> set:
    raw = os.getenv("DISCORD_ALLOWED_USERS", "")
    return {uid.strip() for uid in raw.split(",") if uid.strip()}


def build_break_reminder_view(discord: Any, adapter: Any):
    """Return the ``BreakReminderView`` class bound to *discord* (lazy-install safe)."""

    class BreakReminderView(discord.ui.View):
        """Persistent buttons for the break-reminder embed (timeout=None)."""

        def __init__(self, view_adapter: Any):
            super().__init__(timeout=None)  # persistent: survives restarts via custom_id
            self.adapter = view_adapter

        def _authed(self, interaction) -> bool:
            from plugins.platforms.discord.adapter_component_auth import _component_check_auth
            return _component_check_auth(interaction, _allowed_user_ids(), set())

        @staticmethod
        def _confirmed_embed(minutes: int = 480):
            note = (f"Next nudge in about {minutes} minutes~" if minutes != 480
                    else "Next nudge in about 8 hours~")
            return discord.Embed(
                title="\u2705 Break taken~",
                description=f"Nice, enjoy the stretch desu~ {note}",
                color=0xA8E6A3)

        @discord.ui.button(label="Break taken", style=discord.ButtonStyle.success,
                           emoji="\u2705", custom_id="break_done")
        async def break_done(self, interaction, button):  # noqa: ANN001 (discord.py signature)
            if not self._authed(interaction):
                await interaction.response.send_message(
                    "That's not your reminder~", ephemeral=True)
                return
            await interaction.response.edit_message(
                embed=self._confirmed_embed(), view=None)
            logger.info("break-reminder: break taken (message resolved)")

        @discord.ui.button(label="Remind me in 20 min", style=discord.ButtonStyle.secondary,
                           emoji="\u23f0", custom_id="break_snooze20")
        async def snooze20(self, interaction, button):  # noqa: ANN001 (discord.py signature)
            await self._snooze(interaction, 20)

        @discord.ui.button(label="1 hour", style=discord.ButtonStyle.secondary,
                           emoji="\U0001f319", custom_id="break_snooze60")
        async def snooze60(self, interaction, button):  # noqa: ANN001 (discord.py signature)
            await self._snooze(interaction, 60)

        async def _snooze(self, interaction, minutes: int) -> None:
            if not self._authed(interaction):
                await interaction.response.send_message(
                    "That's not your reminder~", ephemeral=True)
                return
            ok, detail = await self._schedule_snooze(minutes)
            if ok:
                await interaction.response.send_message(
                    f"Snoozed~ I'll nudge you again in {minutes} minutes \u23f0",
                    ephemeral=True)
            else:
                await interaction.response.send_message(
                    f"Couldn't schedule the snooze: {detail}", ephemeral=True)

        async def _schedule_snooze(self, minutes: int) -> tuple[bool, str]:
            cli = shutil.which("hermes")
            if not cli:
                return False, "hermes CLI not found on PATH"
            cmd = [cli, "cron", "create", f"in {minutes}m",
                   "--name", f"break-snooze-{minutes}m",
                   "--script", "break_reminder.py", "--no-agent",
                   "--deliver", "local", "--repeat", "1"]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                out, err = await asyncio.wait_for(proc.communicate(), timeout=90)
            except (OSError, asyncio.TimeoutError) as e:
                logger.warning("break-reminder snooze failed to spawn: %s", e)
                return False, str(e)
            if proc.returncode != 0:
                detail = ((err or b"") + (out or b"")).decode("utf-8", "replace")[-200:]
                logger.warning("break-reminder snooze job create failed: %s", detail)
                return False, detail.strip() or f"exit {proc.returncode}"
            logger.info("break-reminder snooze scheduled: %s minutes", minutes)
            return True, ""

    return BreakReminderView


def install_break_reminder_view(client: Any, adapter: Any) -> None:
    """Register the persistent view on a (freshly constructed) client; never raises."""
    try:
        import discord  # the client exists, so discord.py is installed
        view_cls = build_break_reminder_view(discord, adapter)
        client.add_view(view_cls(adapter))
        logger.info("Registered persistent BreakReminderView for break-reminder cron embeds")
    except Exception:
        logger.warning("Could not register BreakReminderView", exc_info=True)
