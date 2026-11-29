"""The /sesh interactive Discord panel (Components V2 rebuild).

Lives as a standalone file on purpose: Hermes updates never touch it. The only
integration point is a try/except hook in DiscordAdapter._register_slash_commands
(see Z:/HERMES/.hermes/nitesesh/REAPPLY.md). Restore both after `hermes update`.

Panel behaviour (user spec 2026-11-24, rev 4 — model+fallbacks merged into one modal):
  /sesh -> ONE Components-V2 message:
    - projects = multi-select dropdowns on the message (25 per select)
    - nightly schedule = select on the message (manual / nightly 2-4 AM), wired
      straight to the `nitesesh` cron job — this replaces the old /nitesesh
      command AND the conversational /nitesesh skill entirely.
    - Model button opens ONE modal (ModelModal) covering default model + 4
      fallback slots together ("configure it all in one place") — Discord caps
      a modal at 5 components, so fitting a default-model field alongside
      fallback slots meant dropping from 5 fallback slots to 4. Fallbacks ignore
      Hermes' own built-in fallback chain entirely; these are the only ones the
      runner uses. Both pick from FALLBACK_MODEL_CHOICES (free + low-budget
      paid models merged — sesh's usual "free-to-free fallback only" rule is
      deliberately NOT enforced here, by request).
    Other buttons: Start run, Refresh, Reveal names, Prep tasks.
  Prep sweeps every project's todo.md and counts open tasks (the discovery
  script undercounts, showing 0 for projects that have open work).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import discord
except ImportError:  # pragma: no cover - adapter only loads this with discord present
    discord = None

logger = logging.getLogger(__name__)

SETTINGS_PATH = "Z:/HERMES/.hermes/nitesesh/settings.json"
DISCOVER_SCRIPT = "Z:/HERMES/.hermes/scripts/discover-todo-projects.py"
RUNNER_SCRIPT = "Z:/HERMES/.hermes/scripts/nitesesh-run.py"
RUNS_DIR = "Z:/HERMES/.hermes/nitesesh/runs"
TASKCOUNTS_PATH = "Z:/HERMES/.hermes/nitesesh/taskcounts.json"
SELECT_SPAN = 25  # Discord hard cap on options per select
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------------------
# settings + git helpers
# ---------------------------------------------------------------------------

def _load_settings() -> dict[str, Any]:
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:  # pragma: no cover
        logger.warning("nitesesh_ui: cannot read settings: %s", exc)
        return {}


def _save_settings(settings: dict[str, Any]) -> None:
    with open(SETTINGS_PATH, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)


def _load_taskcounts() -> dict[str, int]:
    try:
        with open(TASKCOUNTS_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_taskcounts(counts: dict[str, int]) -> None:
    with open(TASKCOUNTS_PATH, "w", encoding="utf-8") as fh:
        json.dump(counts, fh, indent=2)


def _git_out(path: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", path, *args], check=False, capture_output=True,
                           text=True, timeout=15)
        return r.stdout.strip()
    except Exception:
        return ""


def _age_label(days_ago: int | None) -> str:
    if days_ago is None:
        return "no commits"
    if days_ago <= 0:
        return "just now"
    if days_ago == 1:
        return "1d ago"
    return f"{days_ago}d ago"


# ---------------------------------------------------------------------------
# model choices — real free lists (OpenCode free fetched from the Zen API
# 2026-11-24: price 0 across the board)
# ---------------------------------------------------------------------------

# Rebuilt 2026-11-25 from the live catalogs (OpenCode Go /zen/go/v1/models, Nvidia NIM /v1/models, Nous Portal's free
# filter). The user's OpenCode plan is OpenCode GO (OPENCODE_GO_API_KEY), so OpenCode entries use the `opencode-go`
# provider - a different catalog from `opencode-zen`. Every Go entry below answered HTTP 200 on this account; the two
# that did not (deepseek-v4.1-flash, longcat-2.5) are hosted outside the EU/US and need the console's privacy region
# switched to "Global", so they are left out. No OPENROUTER_API_KEY is set, so the OpenRouter entries (asked for by
# name) fail until one is added. Go requests need an x-opencode-session header (added in the opencode provider plugin).
MODEL_CHOICES: list[tuple[str, str, str]] = [
    # (label, spec, provider group)
    # --- OpenCode Go free ---
    ("Hy4 Flash Free", "hermes:opencode-go:hy4-flash-free", "OpenCode Go"),
    ("Beam Free", "hermes:opencode-go:beam-free", "OpenCode Go"),
    ("Iceman Contributor Free", "hermes:opencode-go:iceman-contributor-free", "OpenCode Go"),
    ("HungerG Free", "hermes:opencode-go:hungerg-free", "OpenCode Go"),
    # --- Nvidia NIM (direct, NVIDIA_API_KEY) ---
    ("Nemotron 3 Ultra 550B", "hermes:nvidia:nvidia/nemotron-3-ultra-550b-a55b", "Nvidia NIM"),
    ("Nemotron 3.5 Lightning 30B", "hermes:nvidia:nvidia/nemotron-3.5-lightning-30b-a3b", "Nvidia NIM"),
    ("Nemotron 3.5 Super VL 120B", "hermes:nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b", "Nvidia NIM"),
    ("Nemotron 3 Nano Omni 30B", "hermes:nvidia:nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "Nvidia NIM"),
    ("Mistral Large 4 (1T)", "hermes:nvidia:mistralai/mistral-large-4-1t-a52b", "Nvidia NIM"),
    ("Gemma 4 31B", "hermes:nvidia:google/gemma-4-31b-it", "Nvidia NIM"),
    # --- Nous Portal free (its own FREE filter lists exactly these 4) ---
    ("Solar Mini 4 (Nous, free)", "hermes:nous:upstage/solar-mini4:free", "Nous"),
    ("Hy4 Flash (Nous, free)", "hermes:nous:tencent/hy4-flash:free", "Nous"),
    ("Longcat 2.5 (Nous, free)", "hermes:nous:meituan/longcat-2.5:free", "Nous"),
    ("Step 3.7 Flash (Nous, free)", "hermes:nous:stepfun/step-3.7-flash:free", "Nous"),
]

# Low-budget (real money, small amounts). Per 1M tokens, prompt/completion, from each provider's own catalog.
LOW_BUDGET_CHOICES: list[tuple[str, str, str]] = [
    ("MiMo V2.6 Flash ($0.14/$0.28, Go)", "hermes:opencode-go:mimo-v2.6-flash", "OpenCode Go"),
    ("Claude Haiku 5.5 ($0.10/$0.50, Go)", "hermes:opencode-go:claude-haiku-5-5", "OpenCode Go"),
    ("GPT-6 Luna ($0.10/$0.50, Go)", "hermes:opencode-go:gpt-6-luna", "OpenCode Go"),
    ("GLM 5.3 Flash ($0.15/$0.50, Go)", "hermes:opencode-go:glm-5.3-flash", "OpenCode Go"),
    ("Qwen3.8 Flash ($0.15/$0.47, Go)", "hermes:opencode-go:qwen3.8-flash", "OpenCode Go"),
    ("DeepSeek V4.1 Flash 1017 ($0.03/$0.12, Nous)", "hermes:nous:deepseek/deepseek-v4.1-flash-1017", "Nous"),
    ("Hy4 Flash ($0.04/$0.14, Nous)", "hermes:nous:tencent/hy4-flash", "Nous"),
    ("DeepSeek Flash ($0.14/$0.42, OpenRouter)", "hermes:openrouter:deepseek/deepseek-v4.1-flash", "OpenRouter"),
    ("GLM 5.3 Flash ($0.12/$0.38, OpenRouter)", "hermes:openrouter:z-ai/glm-5.3-flash", "OpenRouter"),
    ("GLM 5.3 ($0.07/$1.40, OpenRouter)", "hermes:openrouter:z-ai/glm-5.3", "OpenRouter"),
]

# Every slot (default model + 4 fallbacks) draws from this one list. Discord caps a select at 25 options and the
# fallback slots add a "none" entry, so this is capped at 24.
FALLBACK_MODEL_CHOICES = (MODEL_CHOICES + LOW_BUDGET_CHOICES)[:24]


# ---------------------------------------------------------------------------
# project enumeration
# ---------------------------------------------------------------------------

def _find_repo_dirs(cfg: dict[str, Any]) -> dict[str, Path]:
    roots = cfg.get("roots") or ["Z:/github"]
    extra = cfg.get("extra_projects") or []
    saved_names = [n for n in (cfg.get("projects") or []) if not str(n).startswith("##")]
    skip_names = {"node_modules", "__pycache__", "dist", "build", "release",
                  ".git", ".venv", "venv", "build-target", "target", "assets"}

    found: dict[str, Path] = {}
    for r in roots:
        root = Path(r)
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for dirpath, dirnames, _ in os.walk(root):
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [d for d in dirnames
                           if d not in skip_names and not d.startswith(".")]
            if depth > 4:
                dirnames[:] = []
                continue
            here = Path(dirpath)
            if (here / ".git").exists():
                found[str(here).lower()] = here
                dirnames[:] = [d for d in dirnames if d not in ("plugins", "crates", "src", "lib")]

    for path in extra:
        pp = Path(path)
        if pp.is_dir():
            found[str(pp).lower()] = pp
    for name in saved_names:
        leaf = name.split("·")[-1].strip() if "·" in name else name
        for r in roots:
            root = Path(r)
            if not root.is_dir():
                continue
            for dirpath, dirnames, _ in os.walk(root):
                dirnames[:] = [d for d in dirnames
                               if d not in skip_names and not d.startswith(".")]
                if Path(dirpath).name.lower() == leaf.lower():
                    found[str(dirpath).lower()] = Path(dirpath)
                if len(Path(dirpath).parts) - len(root.parts) > 3:
                    dirnames[:] = []
    return found


def _prep_tasks(projects: list[dict[str, Any]] | None = None) -> dict[str, int]:
    """Sweep every project's todo.md and count unchecked tasks.

    The discovery script undercounts (many repos report 0 despite open work),
    so this reads the todo files directly. Results land in taskcounts.json and
    are used by the panel from then on.
    """
    if projects is None:
        projects = _scan_projects()
    counts: dict[str, int] = dict(_load_taskcounts())
    for proj in projects:
        base = Path(proj["path"])
        cands = [base / "todo.md", base / "TODO.md", base / "Todo.md"]
        for sub in ("docs", ".hermes", "plans"):
            cands += [base / sub / "todo.md", base / sub / "TODO.md"]
        todo = next((c for c in cands if c.is_file()), None)
        n = 0
        if todo is not None:
            try:
                for line in todo.read_text(encoding="utf-8", errors="replace").splitlines():
                    stripped = line.strip().lower()
                    if stripped.startswith(("- [ ]", "* [ ]", "+ [ ]")):
                        n += 1
            except Exception:
                pass
        counts[str(base).lower()] = n
    _save_taskcounts(counts)
    return counts


def _scan_projects() -> list[dict[str, Any]]:
    cfg = _load_settings()
    found = _find_repo_dirs(cfg)
    prep_counts = _load_taskcounts()

    open_map: dict[str, int] = {}
    try:
        out = subprocess.run([sys.executable, DISCOVER_SCRIPT],
                             capture_output=True, text=True, timeout=180, check=True)
        for item in json.loads(out.stdout).get("projects", []):
            open_map[str(Path(item["path"])).lower()] = int(item.get("open_tasks", 0))
    except Exception as exc:
        logger.warning("nitesesh_ui: discovery lookup failed: %s", exc)

    def merge_counts(path: str) -> int:
        # prep sweep wins when it found more than discovery did
        return max(open_map.get(path, 0), prep_counts.get(path, 0))

    out: list[dict[str, Any]] = []
    for _key, proj in sorted(found.items()):
        is_git = (proj / ".git").exists()
        dirty, days = False, None
        if is_git:
            dirty = bool(_git_out(str(proj), "status", "--porcelain", "--untracked-files=no"))
            ts = _git_out(str(proj), "log", "-1", "--format=%ct")
            if ts.isdigit():
                days = int(time.time() - int(ts)) // 86400
        out.append({"name": proj.name, "path": str(proj), "open_tasks": merge_counts(str(proj).lower()),
                    "is_git": is_git, "dirty": dirty, "last_commit_days": days})

    def sort_key(item):
        if not item["is_git"]:
            return (2, 0)
        if item["last_commit_days"] is None:
            return (1, 0)
        return (0, item["last_commit_days"])
    out.sort(key=sort_key)

    # Same-named folders stay separate ("name [parent]") — the runner uses the same rule, so a
    # picked name always resolves to the folder that was picked, never to a silent stand-in.
    out = _core().disambiguate(out)
    out.sort(key=sort_key)
    return out


SCRIPTS_DIR = "Z:/HERMES/.hermes/scripts"


def _core():
    """nitesesh_core (locks, status files, name rules) — the same module the orchestrator uses."""
    import importlib
    if SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, SCRIPTS_DIR)
    return importlib.import_module("nitesesh_core")


NITESESH_CRON_NAME = "nitesesh"


def _apply_nightly_schedule(schedule: str) -> str | None:
    """Create/update/pause the `nitesesh` cron job to match the chosen schedule. Returns None on success,
    or the reason it failed — the caller shows that to the user instead of pretending the schedule took."""
    try:
        from cron import jobs as cron_jobs
    except Exception as exc:
        logger.warning("nitesesh_ui: cannot import cron.jobs: %s", exc)
        return f"cron is unavailable ({exc})"
    try:
        existing = next(
            (j for j in cron_jobs.list_jobs(include_disabled=True) if j.get("name") == NITESESH_CRON_NAME),
            None)
        if schedule == "manual":
            if existing is not None and not existing.get("paused"):
                cron_jobs.pause_job(existing["id"], reason="schedule set to manual via /sesh panel")
            return None
        if existing is not None:
            cron_jobs.update_job(existing["id"], {"schedule": schedule, "paused": False})
        else:
            cron_jobs.create_job(
                prompt=None, schedule=schedule, name=NITESESH_CRON_NAME,
                script=RUNNER_SCRIPT, no_agent=True, deliver="local")
        return None
    except Exception as exc:
        logger.warning("nitesesh_ui: failed to apply nightly schedule %r: %s", schedule, exc)
        return str(exc)[:300]


# ---------------------------------------------------------------------------
# live run visibility — per-project threads + one status message that the
# orchestrator's own status files drive (nitesesh/status/<project>.json). The
# outcome is what the orchestrator recorded, not a guess from the run log's prose.
# ---------------------------------------------------------------------------

POLL_S = 10
_STATE_TEXT = {
    "ok": ("✅", "finished"),
    "error": ("❌", "ended with an error"),
    "failed_to_start": ("❌", "failed to start"),
    "timed_out": ("⏱", "timed out"),
    "not_started": ("⏭", "not started"),
    "skipped": ("⏭", "skipped"),
    "stopped": ("⏹", "stopped"),
}


def _describe_state(state: str | None, detail: str | None) -> tuple[str, str]:
    emoji, base = _STATE_TEXT.get(state or "", ("❓", state or "unknown"))
    if state in ("ok", "error"):
        return emoji, base
    return emoji, (detail or base)


# Step-count emoji tiers (user spec 2026-11-29): visual feedback for how far a
# worker has gotten. Generic set = tools; the rain-themed set is reserved for a
# future variant. Below 5 steps keeps the plain 🌙.
_STEP_TIERS = [(500, "✨"), (100, "🚀"), (50, "🛠️"), (25, "⚒️"), (5, "🔨")]


def _steps_emoji(steps: Any) -> str:
    try:
        n = int(steps or 0)
    except (TypeError, ValueError):
        n = 0
    for threshold, emoji in _STEP_TIERS:
        if n >= threshold:
            return emoji
    return "🌙"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _find_run_log(project: str, after_ts: float) -> Path | None:
    """Newest `nitesesh/runs/*-<slug>.md` for *project* written after *after_ts* — the worker's own report."""
    slug = _slug(project)
    runs_dir = Path(RUNS_DIR)
    if not runs_dir.is_dir():
        return None
    candidates = [p for p in runs_dir.glob(f"*-{slug}.md")
                  if not p.name.startswith("nightly-") and p.stat().st_mtime >= after_ts]
    return max(candidates, key=lambda p: p.stat().st_mtime, default=None)


def _panel_text(projects: list[str], final: dict[str, tuple[str, str]], running: dict[str, str],
                title: str = "/sesh") -> str:
    lines = []
    for p in projects:
        if p in final:
            emoji, text = final[p]
            lines.append(f"{emoji} {p} — {text}")
        elif p in running:
            m = re.search(r"(\d+) steps", running[p])
            lines.append(f"{_steps_emoji(m.group(1)) if m else '🌙'} {p} — {running[p]}")
        else:
            lines.append(f"⏳ {p} — queued")
    header = f"🌙 {title} finished" if len(final) == len(projects) else f"🌙 {title} running"
    return f"## {header}\n" + "\n".join(lines) + f"\n-# {len(final)}/{len(projects)} finished"


def _kill_process_tree(proc: subprocess.Popen) -> bool:
    """taskkill the orchestrator and every worker under it. True when the run is no longer going."""
    try:
        r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           check=False, capture_output=True, creationflags=CREATE_NO_WINDOW)
    except Exception as exc:
        logger.warning("nitesesh_ui: failed to run taskkill for pid %s: %s", proc.pid, exc)
        return proc.poll() is not None
    return r.returncode == 0 or proc.poll() is not None


def _stop_view(proc: subprocess.Popen) -> "discord.ui.View":  # noqa: UP037 — discord unresolved for type checkers
    view = discord.ui.View(timeout=None)
    btn = discord.ui.Button(label="Stop all", style=discord.ButtonStyle.danger, custom_id="sesh-stop-all")

    async def _stop_cb(interaction: discord.Interaction) -> None:
        ok = await asyncio.get_event_loop().run_in_executor(None, _kill_process_tree, proc)
        if ok:
            msg = ("⏹ Stopped. Anything a worker had already committed and pushed is kept; "
                   "work it hadn't committed yet is lost.")
        else:
            msg = "❌ Could not stop the run — it may still be going. Check the running processes."
        await interaction.response.send_message(msg, ephemeral=True)

    btn.callback = _stop_cb
    view.add_item(btn)
    return view


async def _post_run_summary(thread, emoji: str, text: str, run_log: Path | None, final_text: str = "") -> None:
    body = final_text if run_log is None else ""   # prep workers write no run log; show what they replied instead
    if run_log is not None:
        try:
            body = await asyncio.get_event_loop().run_in_executor(
                None, lambda: run_log.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            body = f"(could not read {run_log.name}: {exc})"
    message = f"{emoji} **{text}**"
    if body:
        clipped = body if len(body) <= 1800 else body[:1800] + "\n…(truncated)"
        message += f"\n```md\n{clipped}\n```"
    try:
        await thread.send(message[:2000])
    except Exception as exc:
        logger.warning("nitesesh_ui: failed to post run summary to thread: %s", exc)


_LOG_BLOCK_LIMIT = 1800      # chars of log per Discord message (2000 cap minus the code fence)
_LOG_LINE_LIMIT = 330        # one tool result can be huge; keep each line readable
_LOG_READ_BYTES = 14000      # per poll, so a backlog is paged out instead of flooding the thread


def _live_head(st: dict[str, Any], icon: str = "🌙", word: str = "running") -> str:
    if word == "running":
        icon = _steps_emoji(st.get("steps"))
    secs = int(st.get("elapsed_s") or 0)
    return (f"{icon} **{word}** — {st.get('label', '')} · {st.get('steps', 0)} steps · "
            f"{secs // 60}m{secs % 60:02d}s · round {st.get('rounds', 1)} · ≈ ${float(st.get('cost') or 0):.2f}")[:1900]


def _read_live_log(core, p: str, off: int) -> tuple[list[str], int]:
    """New whole lines from the orchestrator's append-only transcript for project p, and the new offset."""
    path = core.STATUS_DIR / f"{core.slug(p)}.live.log"
    try:
        with open(path, "rb") as fh:
            fh.seek(off)
            data = fh.read(_LOG_READ_BYTES)
    except OSError:
        return [], off
    cut = data.rfind(b"\n")
    if cut < 0:
        return [], off
    data = data[:cut + 1]
    lines = []
    for ln in data.decode("utf-8", "replace").split("\n")[:-1]:
        ln = ln.replace("```", "'''").rstrip()
        lines.append(ln if len(ln) <= _LOG_LINE_LIMIT else ln[:_LOG_LINE_LIMIT] + " …")
    return lines, off + len(data)


async def _send_block(thread, s: dict[str, Any]) -> None:
    text = f"```\n{s['cur_text']}\n```"
    if s["cur"] is None:
        s["cur"] = await thread.send(text)
    elif s["sent"] != s["cur_text"]:
        await s["cur"].edit(content=text)
    s["sent"] = s["cur_text"]


async def _update_live(thread, live: dict[str, Any], p: str, st: dict[str, Any], final_state: tuple[str, str] | None = None) -> None:
    """Make the thread read like the worker's terminal: a status header edited in place, then the worker's tool calls,
    results and replies streamed underneath as it goes (each message filled up to ~1800 chars, then a new one)."""
    if thread is None:
        return
    core = _core()
    s = live.setdefault(p, {"off": 0, "head": None, "head_text": "", "cur": None, "cur_text": "", "sent": ""})
    loop = asyncio.get_event_loop()
    try:
        head = _live_head(st) if final_state is None else _live_head(st, final_state[0], final_state[1])
        if s["head"] is None:
            s["head"] = await thread.send(head)
            s["head_text"] = head
        elif s["head_text"] != head:
            await s["head"].edit(content=head)
            s["head_text"] = head
        lines, s["off"] = await loop.run_in_executor(None, _read_live_log, core, p, s["off"])
        for ln in lines:
            if s["cur_text"] and len(s["cur_text"]) + 1 + len(ln) > _LOG_BLOCK_LIMIT:
                await _send_block(thread, s)
                s["cur"], s["cur_text"], s["sent"] = None, "", ""
            s["cur_text"] += ("\n" if s["cur_text"] else "") + ln
        if s["cur_text"]:
            await _send_block(thread, s)
    except Exception as exc:
        logger.warning("nitesesh_ui: failed to update live thread log for %s: %s", p, exc)


async def _monitor_sesh_run(proc: subprocess.Popen, projects: list[str], threads: dict[str, Any],
                            status_msg, started_at: float, title: str = "/sesh") -> None:
    """Background task: follows the orchestrator's status files, posts each project's outcome into its own thread
    the moment it lands, and keeps the status message in step, until every project has an outcome."""
    loop = asyncio.get_event_loop()
    core = _core()
    final: dict[str, tuple[str, str]] = {}
    running: dict[str, str] = {}
    live: dict[str, Any] = {}
    last_text = None
    try:
        while True:
            proc_done = proc.poll() is not None
            for p in projects:
                if p in final:
                    continue
                st = await loop.run_in_executor(None, core.read_status, p)
                if not st or float(st.get("started_at") or 0) < started_at - 5:
                    continue
                if st.get("state") == "running":
                    secs = int(st.get("elapsed_s") or 0)
                    running[p] = f"{st.get('label') or 'running'} · {st.get('steps', 0)} steps · {secs // 60}m"
                    await _update_live(threads.get(p), live, p, st)
                    continue
                emoji, text = _describe_state(st.get("state"), st.get("detail"))
                final[p] = (emoji, text)
                running.pop(p, None)
                for _ in range(6):   # drain the rest of the worker's transcript before the summary, in order
                    before = live.get(p, {}).get("off", -1)
                    await _update_live(threads.get(p), live, p, st, final_state=(emoji, text.split(" — ")[0] if " — " in text else text))
                    if live.get(p, {}).get("off", -1) == before:
                        break
                log = await loop.run_in_executor(None, _find_run_log, p, started_at)
                if threads.get(p) is not None:
                    await _post_run_summary(threads[p], emoji, text, log, st.get("final") or "")
            if proc_done:
                for p in projects:
                    if p not in final:
                        final[p] = ("❓", "orchestrator exited without reporting — check nitesesh/runs/")
            done = len(final) == len(projects)
            text = _panel_text(projects, final, running, title)
            if text != last_text:
                last_text = text
                try:
                    await status_msg.edit(content=text, view=None if done else _stop_view(proc))
                except Exception as exc:
                    logger.warning("nitesesh_ui: failed to edit run status message: %s", exc)
            if done:
                return
            await asyncio.sleep(POLL_S)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("nitesesh_ui: run monitor crashed")


def _mask(name: str, reveal: bool) -> str:
    if reveal or not name:
        return name
    clean = name.replace("·", " ").strip()
    parts = [p for p in clean.split() if p]
    if len(parts) > 1:
        return "_".join(p[:4].upper() for p in parts)
    raw = parts[0] if parts else name
    if len(raw) < 8:
        return raw
    return f"{raw[:4]}…{raw[-3:]}"


# ---------------------------------------------------------------------------
# panel state
# ---------------------------------------------------------------------------

class SeshPanel:
    def __init__(self) -> None:
        self.selected: set[str] = set()
        self.reveal = False
        self.starting = False
        self.projects: list[dict[str, Any]] = []

    def refresh_projects(self) -> None:
        self.projects = _scan_projects()
        self.selected &= {p["name"] for p in self.projects}

    def name_of(self, num: int) -> str | None:
        if 1 <= num <= len(self.projects):
            return self.projects[num - 1]["name"]
        return None

    def project_select_count(self) -> int:
        return max(1, math.ceil(len(self.projects) / SELECT_SPAN))

    def header_text(self) -> str:
        s = _load_settings()
        model = (s.get("worker_default") or "default").split(":")[-1]
        fbs = ", ".join((s.get("worker_fallbacks") or [])[:4]) or "none"
        sched = s.get("schedule", "manual")
        sched_label = "manual (off)" if sched == "manual" else f"nightly `{sched}`"
        return (f"## 🌙 /sesh — pick up work\n"
                f"**Selected:** {len(self.selected)} · **Push:** "
                f"{'on ✅' if s.get('push', True) else 'OFF ⚠️'} · "
                f"**Max tasks each:** {s.get('max_tasks_per_project', 999)} · "
                f"**Model:** {model} · **Fallbacks (max 4):** {fbs} · "
                f"**Schedule:** {sched_label}\n"
                f"-# Pick projects with the dropdowns below · runs always commit+push · "
                f"Prep re-counts todo.md tasks · {len(self.projects)} projects")

    # Discord's Components V2 caps TOTAL displayable text across every component on the
    # message at 4000 chars; header_text() alone runs a few hundred, so this list — the one
    # component that can grow unbounded with the project count — gets the rest of the budget,
    # truncated at a line boundary (never mid-line) rather than the old blind [:3800] slice,
    # which was already over budget before the nightly-schedule select made it worse (#sesh-4000).
    _LIST_TEXT_BUDGET = 2200

    def project_list_text(self) -> str:
        rows = []  # (line, is_selected), in original (sorted) order
        for i, proj in enumerate(self.projects, start=1):
            name = _mask(proj["name"], self.reveal)
            selected = proj["name"] in self.selected
            bits = [f"`{i:>2}` {'✅' if selected else '☐'} **{name}** — "
                    f"{proj.get('open_tasks', 0)} open",
                    _age_label(proj.get("last_commit_days"))]
            if proj.get("dirty"):
                bits.append("⚠️ uncommitted")
            if not proj.get("is_git"):
                bits.append("no git")
            rows.append((" · ".join(bits), selected))
        if not rows:
            return "(no projects found)"
        # Ticked projects must stay visible however long the list gets — a selection that
        # scrolled past the text budget looked, from the panel, exactly like it hadn't taken.
        # Selected rows get first claim on the budget (in original order), unselected rows
        # fill whatever's left; if ticks alone overrun the budget (selecting most of a huge
        # list) they're still truncated, since exceeding the budget crashes the whole command.
        order = sorted(range(len(rows)), key=lambda idx: not rows[idx][1])
        kept_idx: list[int] = []
        total = 0
        for idx in order:
            line = rows[idx][0]
            if total + len(line) + 1 > self._LIST_TEXT_BUDGET:
                continue
            kept_idx.append(idx)
            total += len(line) + 1
        kept_idx.sort()
        text = "\n".join(rows[idx][0] for idx in kept_idx)
        hidden = len(rows) - len(kept_idx)
        if hidden:
            hidden_selected = sum(1 for idx in range(len(rows)) if idx not in kept_idx and rows[idx][1])
            note = f"\n-# … and {hidden} more"
            if hidden_selected:
                note += f" ({hidden_selected} of them ticked — too many selections to list, they're still counted)"
            text += note + " (use Reveal/Refresh or pick by name)"
        return text

    def chosen_arg(self) -> str:
        return ";".join(sorted(self.selected))


# ---------------------------------------------------------------------------
# Components V2 panel (selects on the message, buttons only for actions)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Model / fallback pickers — Modals, not on-message selects (user spec
# 2026-11-24, rev 4). Two reasons: on-message selects for a 16-entry model
# list ate heavily into Discord's 4000-char Components V2 text budget (the
# same budget project_list_text() needs — see #sesh-4000), and a modal is a
# clearer "settings" affordance than a dropdown sitting permanently on the
# panel. discord.py 2.7's discord.ui.Label wraps a Select so it can live
# inside a Modal (confirmed present in this install). This list is sesh's
# own curated set — intentionally independent of whatever model config.yaml's
# model.default / model.fallbacks hold for normal Hermes chat, since sesh
# workers need free/cheap models for unattended overnight runs regardless of
# what the user is chatting with day to day.
# ---------------------------------------------------------------------------

def _model_option(label: str, spec: str, group: str, current: str) -> discord.SelectOption:
    return discord.SelectOption(label=label[:100], value=spec, description=group[:100],
                                default=(spec == current))


def _model_select_label(text: str, current: str, *, allow_none: bool = False,
                        choices: list[tuple[str, str, str]] | None = None) -> discord.ui.Label:
    options = []
    if allow_none:
        options.append(discord.SelectOption(label="— none —", value="__none__",
                                            default=(not current)))
    options += [_model_option(label, spec, group, current) for label, spec, group in (choices or MODEL_CHOICES)]
    sel = discord.ui.Select(min_values=1, max_values=1, options=options)
    return discord.ui.Label(text=text, component=sel)


class ModelModal(discord.ui.Modal):
    """Model + fallbacks, one place (user call 2026-11-24: "configure it all in one place").
    Discord hard-caps a modal at 5 top-level components, so this is Default model + 4 fallback
    slots (was a separate FallbacksModal with 5 slots) — merging cost one fallback slot; there was
    no way to keep 5 independent fallback selects AND a default-model select in a single modal.
    All 5 fields share FALLBACK_MODEL_CHOICES (free + low-budget merged — "scrap that rule" re: the
    earlier free-only-fallback restriction, same session)."""

    def __init__(self, panel: SeshPanel) -> None:
        super().__init__(title="🤖 model + fallbacks (/sesh)")
        self.panel = panel
        settings = _load_settings()
        self.model_label = _model_select_label("Default model", settings.get("worker_default", ""),
                                               choices=FALLBACK_MODEL_CHOICES)
        self.add_item(self.model_label)
        current_fb = list(settings.get("worker_fallbacks") or [])[:4]
        self.fallback_slots: list[discord.ui.Label] = []
        for i in range(4):
            cur = current_fb[i] if i < len(current_fb) else ""
            slot = _model_select_label(f"Fallback {i + 1}", cur, allow_none=True,
                                       choices=FALLBACK_MODEL_CHOICES)
            self.fallback_slots.append(slot)
            self.add_item(slot)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        s = _load_settings()
        s["worker_default"] = self.model_label.component.values[0]
        picked = [slot.component.values[0] for slot in self.fallback_slots]
        s["worker_fallbacks"] = [v for v in picked if v != "__none__"][:4]
        _save_settings(s)
        await interaction.response.edit_message(view=_build_panel_view(self.panel))


def _proj_option(idx: int, proj: dict[str, Any], panel: SeshPanel) -> discord.SelectOption:
    name = _mask(proj["name"], panel.reveal)
    desc = f"{proj.get('open_tasks', 0)} open · {_age_label(proj.get('last_commit_days'))}"
    if proj.get("dirty"):
        desc += " · ⚠️ uncommitted"
    return discord.SelectOption(label=name[:100], value=proj["name"],
                                description=desc[:100], default=proj["name"] in panel.selected)


def _build_panel_view(panel: SeshPanel) -> discord.ui.LayoutView:
    assert discord is not None
    settings = _load_settings()

    class SeshLayout(discord.ui.LayoutView):
        def __init__(self) -> None:
            super().__init__(timeout=None)
            self.add_item(discord.ui.TextDisplay(panel.header_text()))
            self.add_item(discord.ui.TextDisplay(panel.project_list_text()))
            self.add_item(discord.ui.Separator())

            # project multi-selects (25 options each)
            for pi in range(panel.project_select_count()):
                chunk = panel.projects[pi * SELECT_SPAN:(pi + 1) * SELECT_SPAN]
                lo, hi = pi * SELECT_SPAN + 1, pi * SELECT_SPAN + len(chunk)
                sel = discord.ui.Select(placeholder=f"Projects {lo}–{hi} (tick to run)",
                                        min_values=0, max_values=len(chunk),
                                        options=[_proj_option(lo + j, p, panel) for j, p in enumerate(chunk)],
                                        custom_id=f"sesh-proj-{pi}")
                sel.callback = self._make_proj_cb(sel)
                proj_row = discord.ui.ActionRow()
                proj_row.add_item(sel)
                self.add_item(proj_row)

            self.add_item(discord.ui.Separator())

            # nightly schedule — toggle + time-slot select (replaces the separate /nitesesh skill)
            sched_sel = discord.ui.Select(
                placeholder=f"Nightly schedule — currently {settings.get('schedule', 'manual')}",
                min_values=1, max_values=1,
                options=[
                    discord.SelectOption(label="Manual only (off)", value="manual",
                                         default=(settings.get("schedule", "manual") == "manual")),
                    discord.SelectOption(label="Nightly at 2 AM", value="0 2 * * *",
                                         default=(settings.get("schedule") == "0 2 * * *")),
                    discord.SelectOption(label="Nightly at 3 AM", value="0 3 * * *",
                                         default=(settings.get("schedule") == "0 3 * * *")),
                    discord.SelectOption(label="Nightly at 4 AM", value="0 4 * * *",
                                         default=(settings.get("schedule") == "0 4 * * *")),
                ],
                custom_id="sesh-schedule")
            sched_sel.callback = self._schedule_cb
            sched_row = discord.ui.ActionRow()
            sched_row.add_item(sched_sel)
            self.add_item(sched_row)

            row = discord.ui.ActionRow()
            start_btn = discord.ui.Button(label="Start run", style=discord.ButtonStyle.success,
                                          custom_id="sesh-start")
            start_btn.callback = self._start_cb
            row.add_item(start_btn)
            refresh_btn = discord.ui.Button(label="Refresh", style=discord.ButtonStyle.secondary,
                                            custom_id="sesh-refresh")
            refresh_btn.callback = self._refresh_cb
            row.add_item(refresh_btn)
            reveal_btn = discord.ui.Button(label="Reveal names", style=discord.ButtonStyle.secondary,
                                           custom_id="sesh-reveal")
            reveal_btn.callback = self._reveal_cb
            row.add_item(reveal_btn)
            prep_btn = discord.ui.Button(label="Prep tasks", style=discord.ButtonStyle.primary,
                                         custom_id="sesh-prep")
            prep_btn.callback = self._prep_cb
            row.add_item(prep_btn)
            self.add_item(row)

            model_row = discord.ui.ActionRow()
            fb_count = len(settings.get("worker_fallbacks") or [])
            model_btn = discord.ui.Button(
                label=f"Model: {(settings.get('worker_default') or 'unset').split(':')[-1][:30]} "
                      f"· Fallbacks ({fb_count}/4)",
                style=discord.ButtonStyle.secondary, custom_id="sesh-model-modal")
            model_btn.callback = self._model_modal_cb
            model_row.add_item(model_btn)
            self.add_item(model_row)

        # ---- callbacks -------------------------------------------------
        def _make_proj_cb(self, sel):
            async def cb(interaction: discord.Interaction) -> None:
                names: set[str] = set()
                # Every Select lives inside its own ActionRow now (Components V2 requires it —
                # a bare Select as a direct LayoutView child crashed with a 400), so this must
                # look one level deeper than self.children; it used to check children directly
                # and silently found nothing, clearing the selection to empty on every tick.
                for child in self.children:
                    items = child.children if isinstance(child, discord.ui.ActionRow) else (child,)
                    for item in items:
                        if isinstance(item, discord.ui.Select) and (item.custom_id or "").startswith("sesh-proj"):
                            names.update(item.values)
                panel.selected = names
                await self._redraw(interaction)
            return cb

        async def _model_modal_cb(self, interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(ModelModal(panel))

        async def _schedule_cb(self, interaction: discord.Interaction) -> None:
            value = interaction.data["values"][0]  # type: ignore[index]
            s = _load_settings()
            previous = s.get("schedule", "manual")
            s["schedule"] = value
            _save_settings(s)
            error = await asyncio.get_event_loop().run_in_executor(None, _apply_nightly_schedule, value)
            if error:
                # The cron job did not change, so the saved setting must not claim it did.
                s = _load_settings()
                s["schedule"] = previous
                _save_settings(s)
                await interaction.response.send_message(
                    f"❌ Couldn't set the nightly schedule — it's still **{previous}**. Reason: {error}",
                    ephemeral=True)
                return
            await self._redraw(interaction)

        async def _redraw(self, interaction: discord.Interaction) -> None:
            fresh = _build_panel_view(panel)
            await interaction.response.edit_message(view=fresh)

        async def _refresh_cb(self, interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            await asyncio.get_event_loop().run_in_executor(None, panel.refresh_projects)
            await interaction.edit_original_response(view=_build_panel_view(panel))

        async def _reveal_cb(self, interaction: discord.Interaction) -> None:
            panel.reveal = not panel.reveal
            await self._redraw(interaction)

        async def _prep_cb(self, interaction: discord.Interaction) -> None:
            if panel.selected:
                # Projects ticked: a real prep run — save their uncommitted work, then fill each todo with READY tasks.
                await self._begin(interaction, "prep")
                return
            await interaction.response.defer()
            def sweep():
                projs = panel.projects or _scan_projects()
                _prep_tasks(projs)
                # Same step 0 a real run does: save tracked changes as a commit and push. A project someone edited
                # in the last few minutes is left alone (a snapshot would sweep their half-finished files in).
                core, cfg = _core(), _load_settings()
                window = float(cfg.get("skip_recent_edit_min") or 0)
                saved, held, bad = [], [], []
                for proj in projs:
                    if not proj.get("dirty"):
                        continue
                    try:
                        if window and core.recent_edit(proj["path"], window):
                            held.append(proj["name"])
                            continue
                        pf = core.preflight(proj["path"], cfg)
                    except Exception as exc:
                        bad.append(f"{proj['name']} ({exc})")
                        continue
                    (bad if pf.get("state") == "needs-attention" else saved).append(
                        proj["name"] if pf.get("state") != "needs-attention" else f"{proj['name']} ({pf.get('note', '')[:60]})")
                panel.refresh_projects()
                return saved, held, bad
            saved, held, bad = await asyncio.get_event_loop().run_in_executor(None, sweep)
            done = _build_panel_view(panel)
            lines = ["-# ✅ Prep sweep done — todo.md open-task counts updated for all projects."]
            if saved:
                lines.append(f"-# 💾 Committed + pushed: {', '.join(saved)}")
            if held:
                lines.append(f"-# ⏸ Left alone (edited in the last few minutes): {', '.join(held)}")
            if bad:
                lines.append(f"-# ⚠️ Needs attention: {'; '.join(bad)}")
            done.add_item(discord.ui.TextDisplay("\n".join(lines)[:1500]))
            await interaction.edit_original_response(view=done)

        async def _start_cb(self, interaction: discord.Interaction) -> None:
            await self._begin(interaction, "work")

        async def _begin(self, interaction: discord.Interaction, mode: str) -> None:
            if not panel.selected:
                await interaction.response.send_message(
                    "Tick at least one project in the project dropdowns first.", ephemeral=True)
                return
            if panel.starting:
                await interaction.response.send_message(
                    "A start is already in progress — give it a moment.", ephemeral=True)
                return
            settings = _load_settings()
            if not settings.get("push", True):
                await interaction.response.send_message(
                    "⚠ Push is off in settings.json — turn it on before starting "
                    "(runs must commit + push).", ephemeral=True)
                return
            core = _core()
            holder = core.lock_holder(core.RUN_LOCK)
            if holder is not None:
                await interaction.response.send_message(
                    f"⏳ A sesh run is already going ({holder.get('owner', 'a run')}, "
                    f"{holder.get('age_min', 0)} min in). Wait for it to finish, or press Stop on its message.",
                    ephemeral=True)
                return
            channel = interaction.channel
            if channel is None or not hasattr(channel, "create_thread"):
                await interaction.response.send_message(
                    "❌ Can't create per-project threads here (not a text channel).", ephemeral=True)
                return
            panel.starting = True
            try:
                await self._launch_run(interaction, channel, settings, mode)
            finally:
                panel.starting = False

        async def _launch_run(self, interaction, channel, settings, mode: str = "work") -> None:
            projects = sorted(panel.selected)
            arg = panel.chosen_arg()
            stamp = time.strftime("%Y%m%d-%H%M%S")
            log_path = f"{RUNS_DIR}/ui-{stamp}.log"
            icon, title = ("🛠", "/sesh prep") if mode == "prep" else ("🌙", "/sesh")
            cmd = [sys.executable, RUNNER_SCRIPT, "--projects", arg, "--mode", mode,
                   "--timeout-min", str(min(settings.get("run_time_cap_min", 360), 720))]
            await interaction.response.defer()
            threads: dict[str, Any] = {}
            for p in projects:
                try:
                    thread = await channel.create_thread(
                        name=f"{icon} {_mask(p, panel.reveal)}"[:100],
                        auto_archive_duration=1440, type=discord.ChannelType.public_thread)
                    await thread.send(f"{icon} queued — the run summary for this project lands here when it finishes.")
                    threads[p] = thread
                except Exception as exc:
                    logger.warning("nitesesh_ui: failed to create thread for %s: %s", p, exc)
            started_at = time.time()
            try:
                os.makedirs(RUNS_DIR, exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as logf:  # noqa: ASYNC230
                    proc = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT,  # noqa: ASYNC220
                                            stdin=subprocess.DEVNULL)
            except Exception as exc:
                await channel.send(f"❌ Failed to start runner: {exc}")
                return
            # A new message, NOT an edit of the picker: the picker is a Components V2 message
            # (LayoutView), and Discord permanently refuses `content=` on a V2 message even on a
            # later edit (confirmed live: every status update 400'd with "'content' field cannot
            # be used when using MessageFlags.IS_COMPONENTS_V2" — the picker never changed, so the
            # run looked like it wasn't happening at all). A fresh plain message has no such limit
            # and can be edited with `content=` freely from here on; this also matches the old
            # system's own layout (a separate "/sesh running" message below the picker).
            status_msg = await channel.send(
                content=_panel_text(projects, {}, {}, title) + f"\n-# log: `{log_path}`",
                view=_stop_view(proc))
            asyncio.get_event_loop().create_task(
                _monitor_sesh_run(proc, projects, threads, status_msg, started_at, title))

    return SeshLayout()


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------

def register(adapter: Any, tree: Any) -> None:
    """Register /sesh on the Discord command tree. Must never raise.

    /nitesesh was folded into this panel (2026-11-24): the nightly schedule is now a select
    on the /sesh message itself (see `_schedule_cb` / `_apply_nightly_schedule`), so there is
    no separate command or conversational skill for it any more.
    """
    if discord is None:
        raise RuntimeError("discord.py not available")

    async def _sesh_handler(interaction: discord.Interaction) -> None:
        panel = SeshPanel()
        await interaction.response.defer(ephemeral=False, thinking=True)
        await asyncio.get_event_loop().run_in_executor(None, panel.refresh_projects)
        await interaction.edit_original_response(view=_build_panel_view(panel))

    _sesh_handler.__name__ = "sesh_panel"
    try:
        if tree.get_command("sesh") is not None:
            tree.remove_command("sesh")
    except Exception:
        pass
    tree.command(name="sesh",
                 description="Pick projects, set the nightly schedule, and start sesh workers")(
        _sesh_handler)

    # /nitesesh is retired; drop any stale registration left over from a previous version.
    try:
        if tree.get_command("nitesesh") is not None:
            tree.remove_command("nitesesh")
    except Exception:
        pass

    if tree.get_command("sesh") is None:
        logger.error(
            "nitesesh_ui: /sesh failed to register on the command tree — "
            "the Discord command will be missing until the gateway restarts cleanly.")
    else:
        logger.info("nitesesh UI registered: /sesh panel (Components V2, nightly schedule included)")
