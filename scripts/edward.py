#!/usr/bin/env python3
"""Edward — an all-in-one scheduler for the project owner agent.

The service is intentionally dependency-free (Python standard library only):
  * init      create edward/ execution / codex / knowledge from templates
  * serve     wake Edward on schedule, or when a human writes report-reply;
              also runs the dashboard auto-refresh loop and heartbeat
  * schedule  let Edward declare the next wake-up time (mandatory contract)
  * status    inspect scheduler + daemon + heartbeat + pending replies
  * collect   run fixed metric collectors and refresh dashboard
  * refresh   standalone timer that refreshes dashboard data (or --once for cron)
  * dashboard render dashboard from the latest metric snapshot
  * todo      manage cross-shift todos (overdue plans are guarded by the scheduler)
  * team      review, approve and sync the subagent team protocol
  * browser   Playwright/WebDriver IT-platform automation: QR login -> save cookies
              -> run fixed recipes with no AI in the loop
  * work-mode select on-duty mode: auto (default, scheduled wake is mandatory) or
              attended (never force-trigger; only wake while a human is present)
  * presence  record a human-presence heartbeat (UI also does this automatically)
  * evolution RSI self-improvement: self metrics, snapshots, verify, rollback, cycle done
  * run-now   trigger a shift immediately (auto-heals the daemon afterwards)
  * pause / resume / stop
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import html as html_lib
import json
import mimetypes
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None


FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    # Installed as <project>/.opencode/bin/edward
    PROJECT_ROOT = Path(
        os.environ.get("EDWARD_PROJECT_ROOT", str(Path(sys.executable).resolve().parents[2]))
    ).resolve()
    OPENCODE_DIR = PROJECT_ROOT / ".opencode"
    SCRIPT_DIR = OPENCODE_DIR / "scripts"
else:
    SCRIPT_DIR = Path(__file__).resolve().parent
    OPENCODE_DIR = SCRIPT_DIR.parent
    # Installed layout: <project>/.opencode/scripts. Source layout: <project>/scripts.
    source_root = (
        OPENCODE_DIR.parent if OPENCODE_DIR.name == ".opencode" else OPENCODE_DIR
    )
    PROJECT_ROOT = Path(os.environ.get("EDWARD_PROJECT_ROOT", str(source_root))).resolve()

DEFAULT_VERSION = "0.0.0"
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?")


def read_version_candidate(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    value = ""
    if path.suffix in {".yaml", ".yml"}:
        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if line.startswith("version:"):
                value = line.split(":", 1)[1].strip().strip("'\"")
                break
    elif text.strip():
        value = text.strip().splitlines()[0].strip()
    if value.startswith("v"):
        value = value[1:]
    return value if VERSION_PATTERN.fullmatch(value) else None


def resolve_version() -> str:
    candidates: list[Path] = []
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir) / "EDWARD_VERSION")
    if not FROZEN:
        candidates.append(PROJECT_ROOT / "release.yaml")
    candidates.append(OPENCODE_DIR / "VERSION")
    for candidate in candidates:
        value = read_version_candidate(candidate)
        if value:
            return value
    return DEFAULT_VERSION


VERSION = resolve_version()

EDWARD_ROOT = PROJECT_ROOT / "edward"
EXECUTION_DIR = EDWARD_ROOT / "execution"
REPORTS_DIR = EXECUTION_DIR / "reports"
REPLIES_DIR = EXECUTION_DIR / "report-reply"
TODOS_FILE = EXECUTION_DIR / "todos.json"
TEAM_FILE = EXECUTION_DIR / "team.yaml"
DASHBOARD_DIR = EXECUTION_DIR / "dashboard"
DASHBOARD_FILE = DASHBOARD_DIR / "dashboard.md"
METRICS_FILE = DASHBOARD_DIR / "metrics.json"
DASHBOARD_DATA_DIR = DASHBOARD_DIR / "data"
DASHBOARD_HISTORY_DIR = DASHBOARD_DATA_DIR / "history"
DASHBOARD_LATEST_FILE = DASHBOARD_DATA_DIR / "latest.json"
AUTOMATION_DIR = EXECUTION_DIR / "automation"
RESEARCH_DIR = EXECUTION_DIR / "research"
EXPERIMENTS_DIR = EXECUTION_DIR / "experiments"
EVOLUTION_DIR = EXECUTION_DIR / "evolution"
SELF_METRICS_FILE = EVOLUTION_DIR / "self-metrics.json"
CODEX_DIR = EDWARD_ROOT / "codex"
KNOWLEDGE_DIR = EDWARD_ROOT / "knowledge"

TEMPLATES_DIR = OPENCODE_DIR / "templates"
TOOLS_DIR = OPENCODE_DIR / "tools"
STATE_DIR = OPENCODE_DIR / "state"
SCHEDULER_FILE = STATE_DIR / "scheduler.json"
DAEMON_FILE = STATE_DIR / "daemon.json"
UI_CONFIG_FILE = OPENCODE_DIR / "ui.json"
LOG_DIR = STATE_DIR / "logs"
RUN_LOG_DIR = LOG_DIR / "runs"
LOCK_DIR = STATE_DIR / "locks"
STATE_LOCK_FILE = LOCK_DIR / "state.lock"
RUN_LOCK_FILE = LOCK_DIR / "run.lock"
DAEMON_LOCK_FILE = LOCK_DIR / "daemon.lock"
TODO_LOCK_FILE = LOCK_DIR / "todos.lock"
TEAM_LOCK_FILE = LOCK_DIR / "team.lock"
COLLECT_LOCK_FILE = LOCK_DIR / "collect.lock"
EVENT_LOG = LOG_DIR / "edward.log"
DOC_EDITS_FILE = STATE_DIR / "doc-edits.json"
TEAM_SYNC_FILE = STATE_DIR / "team-sync.json"
PLATFORM_STATE_DIR = STATE_DIR / "platforms"
PRESENCE_FILE = STATE_DIR / "presence.json"
EVOLUTION_BACKUP_DIR = STATE_DIR / "evolution-backups"

SELF_RESOURCE_PATHS = (
    "agents/edward.md",
    "templates",
    "skills",
    "scripts/edward.py",
)
DEFAULT_EVOLUTION_INTERVAL_SHIFTS = 5
EVENT_LOG_TAIL_BYTES = 2_000_000

WORK_MODES = ("auto", "attended")
WORK_MODE_LABELS = {
    "auto": "自动定时（默认必触发）",
    "attended": "有人在场才触发",
}
DEFAULT_WORK_MODE = "auto"
DEFAULT_PRESENCE_TTL_SECONDS = 300
PRESENCE_POLL_SECONDS = 20
DEFAULT_INTERVAL_MINUTES = 360
FAILURE_BACKOFF_MINUTES = 10
DEFAULT_COLLECT_INTERVAL_MINUTES = 30
COLLECT_TICK_SECONDS = 30
COLLECT_MIN_INTERVAL_SECONDS = 30
SCHEDULE_MISSING_MINUTES = 15
TODO_GUARD_BUFFER_MINUTES = 5
TODO_OVERDUE_WAKE_MINUTES = 5
TODO_OVERDUE_WAKE_MAX_MINUTES = 60
DAEMON_HEARTBEAT_SECONDS = 30
HEARTBEAT_STALE_SECONDS = 120
REPLY_DEBOUNCE_SECONDS = 5
LOOP_TICK_SECONDS = 1
UI_DEFAULT_HOST = "127.0.0.1"
UI_DEFAULT_PORT = 8765
UI_DEFAULT_BASE_PATH = "/"
UI_DEFAULT_DOCUMENT_ROOT = "edward/execution/dashboard"
UI_COOKIE_NAME = "edward_ui_token"
DOC_EDIT_LIMIT = 200
DOC_CONTENT_MAX_BYTES = 512 * 1024

TODO_STATUSES = ("pending", "in_progress", "done", "cancelled")
TODO_PRIORITIES = ("high", "medium", "low")
TODO_STATUS_LABELS = {
    "pending": "待办",
    "in_progress": "进行中",
    "done": "已完成",
    "cancelled": "已取消",
}
TODO_STATUS_BADGES = {
    "pending": "blue",
    "in_progress": "amber",
    "done": "green",
    "cancelled": "",
}
TODO_PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
TODO_PRIORITY_BADGES = {"high": "rose", "medium": "amber", "low": ""}
TODO_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
TODO_OPEN_STATUSES = {"pending", "in_progress"}

TEAM_STATUSES = ("draft", "approved")
TEAM_STRATEGIES = ("sequential", "parallel", "mixed")
TEAM_ROLE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
TEAM_AGENT_PREFIX = "edward-"
TEAM_AGENT_MARKER = "<!-- edward-team-generated: true -->"
TEAM_APPROVER_DENY = {"edward", "self", "agent", "assistant", "ai", "system"}
TEAM_DEFAULT_PERMISSIONS = {
    "edit": "allow",
    "bash": "allow",
    "webfetch": "allow",
    "websearch": "allow",
    "task": "deny",
}
TEAM_STATE_LABELS = {
    "missing": "未初始化",
    "invalid": "协议非法",
    "draft": "待评审",
    "changed": "待重新评审",
    "approved": "已批准",
}

EXECUTION_DOCS = {
    "notebook": ("Notebook · 长期记忆", EXECUTION_DIR / "notebook.md"),
    "goal": ("目标 Goal", EXECUTION_DIR / "goal.md"),
    "plan": ("计划 Plan", EXECUTION_DIR / "plan.md"),
    "initiatives": ("举措论证 Initiatives", EXECUTION_DIR / "initiatives.md"),
    "research": ("调研台账 Research", RESEARCH_DIR / "README.md"),
    "experiments": ("实验台账 Experiments", EXPERIMENTS_DIR / "README.md"),
    "evolution": ("自我迭代 Evolution", EVOLUTION_DIR / "README.md"),
    "evolution_proposals": ("迭代提案 Evolution Proposals", EVOLUTION_DIR / "proposals.md"),
    "evolution_changelog": ("迭代变更日志 Evolution Changelog", EVOLUTION_DIR / "changelog.md"),
    "current_state": ("当前状态", EXECUTION_DIR / "current_state.md"),
}

EDITABLE_DOC_ROOTS = {
    "codex": ("法典域", CODEX_DIR),
    "knowledge": ("知识域", KNOWLEDGE_DIR),
}

ARTIFACT_MAP = {
    "execution/notebook.md": EXECUTION_DIR / "notebook.md",
    "execution/goal.md": EXECUTION_DIR / "goal.md",
    "execution/plan.md": EXECUTION_DIR / "plan.md",
    "execution/current_state.md": EXECUTION_DIR / "current_state.md",
    "execution/todos.json": TODOS_FILE,
    "execution/team.yaml": TEAM_FILE,
    "execution/dashboard/dashboard.md": DASHBOARD_FILE,
    "execution/dashboard/metrics.json": METRICS_FILE,
    "execution/dashboard/collectors/web_metric.py": DASHBOARD_DIR / "collectors" / "web_metric.py",
    "execution/dashboard/collectors/command_metric.py": DASHBOARD_DIR / "collectors" / "command_metric.py",
    "execution/dashboard/collectors/README.md": DASHBOARD_DIR / "collectors" / "README.md",
    "execution/automation/README.md": AUTOMATION_DIR / "README.md",
    "execution/automation/example_recipe.json": AUTOMATION_DIR / "example_recipe.json",
    "execution/research/README.md": RESEARCH_DIR / "README.md",
    "execution/experiments/README.md": EXPERIMENTS_DIR / "README.md",
    "execution/initiatives.md": EXECUTION_DIR / "initiatives.md",
    "execution/evolution/README.md": EVOLUTION_DIR / "README.md",
    "execution/evolution/proposals.md": EVOLUTION_DIR / "proposals.md",
    "execution/evolution/changelog.md": EVOLUTION_DIR / "changelog.md",
    "codex/index.md": CODEX_DIR / "index.md",
    "codex/constraints.md": CODEX_DIR / "constraints.md",
    "knowledge/index.md": KNOWLEDGE_DIR / "index.md",
    "knowledge/architecture.md": KNOWLEDGE_DIR / "architecture.md",
    "knowledge/lessons.md": KNOWLEDGE_DIR / "lessons.md",
    "knowledge/domain/README.md": KNOWLEDGE_DIR / "domain" / "README.md",
    "knowledge/references/README.md": KNOWLEDGE_DIR / "references" / "README.md",
    "knowledge/explorations/README.md": KNOWLEDGE_DIR / "explorations" / "README.md",
}

# These are reference templates only; they are not copied into edward/.
TEMPLATE_FILES = set(ARTIFACT_MAP) | {
    "execution/report.md",
    "execution/report-reply.md",
    "execution/final-report.md",
}

class LockBusy(RuntimeError):
    pass


@dataclass
class RunResult:
    run_id: str
    reason: str
    started_at: str
    finished_at: str
    exit_code: int
    success: bool
    log_path: str
    dry_run: bool = False


# ---------------------------------------------------------------------------
# Time / JSON helpers
# ---------------------------------------------------------------------------


def now() -> datetime:
    return datetime.now().astimezone()


def iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=now().tzinfo)
    return parsed


def parse_duration(text: str) -> timedelta:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*", text.lower())
    if not match:
        raise argparse.ArgumentTypeError(f"无法识别的时间间隔: {text!r}")
    value = float(match.group(1))
    unit = match.group(2) or "m"
    seconds = {
        "s": 1,
        "m": 60,
        "h": 3600,
        "d": 86400,
        "w": 604800,
    }[unit]
    return timedelta(seconds=value * seconds)


def human_delta(target: datetime | None) -> str:
    if target is None:
        return "未设置"
    seconds = int((target - now()).total_seconds())
    if seconds <= 0:
        return "已到期"
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if minutes and not days:
        parts.append(f"{minutes}分钟")
    return " ".join(parts) or "不到1分钟"


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:
        print(f"[edward] 读取 {path} 失败: {exc}", file=sys.stderr)
        return default


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_text_atomic(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, path)


def log_event(event: str, **fields: Any) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": iso(now()), "event": event, **fields}
    try:
        with EVENT_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def file_lock(path: Path, blocking: bool = True) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    if fcntl is not None:
        flags = fcntl.LOCK_EX
        if not blocking:
            flags |= fcntl.LOCK_NB
        try:
            fcntl.flock(handle.fileno(), flags)
        except BlockingIOError as exc:
            handle.close()
            raise LockBusy(str(path)) from exc
    try:
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def state_lock(blocking: bool = True) -> contextlib.AbstractContextManager[None]:
    return file_lock(STATE_LOCK_FILE, blocking=blocking)


def run_lock(blocking: bool = False) -> contextlib.AbstractContextManager[None]:
    return file_lock(RUN_LOCK_FILE, blocking=blocking)


# ---------------------------------------------------------------------------
# Document edit records
# ---------------------------------------------------------------------------


def default_doc_edits() -> dict[str, Any]:
    return {"version": 1, "entries": []}


def load_doc_edits() -> dict[str, Any]:
    data = load_json(DOC_EDITS_FILE, None)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return default_doc_edits()
    data["entries"] = [item for item in data["entries"] if isinstance(item, dict)]
    data.setdefault("version", 1)
    return data


def save_doc_edits(data: dict[str, Any]) -> None:
    entries = [item for item in data.get("entries", []) if isinstance(item, dict)]
    data["entries"] = entries[-DOC_EDIT_LIMIT:]
    data["version"] = 1
    write_json_atomic(DOC_EDITS_FILE, data)


def append_doc_edit(
    data: dict[str, Any], rel_path: str, before_bytes: int, after_bytes: int
) -> dict[str, Any]:
    entry = {
        "id": f"{now().strftime('%Y-%m-%dT%H-%M-%S')}-{secrets.token_hex(3)}",
        "ts": iso(now()),
        "path": rel_path,
        "before_bytes": int(before_bytes),
        "after_bytes": int(after_bytes),
        "consumed_at": None,
        "consumed_run_id": None,
    }
    data.setdefault("entries", []).append(entry)
    return entry


def record_doc_edit(rel_path: str, before_bytes: int, after_bytes: int) -> dict[str, Any]:
    with state_lock():
        data = load_doc_edits()
        entry = append_doc_edit(data, rel_path, before_bytes, after_bytes)
        save_doc_edits(data)
    log_event("doc_edit", path=rel_path, before_bytes=before_bytes, after_bytes=after_bytes)
    return entry


def pending_doc_edits() -> list[dict[str, Any]]:
    return [entry for entry in load_doc_edits().get("entries", []) if not entry.get("consumed_at")]


def consume_doc_edits(ids: list[str], run_id: str) -> int:
    wanted = {str(value) for value in ids if value}
    if not wanted:
        return 0
    consumed_at = iso(now())
    with state_lock():
        data = load_doc_edits()
        count = 0
        for entry in data.get("entries", []):
            if str(entry.get("id")) in wanted and not entry.get("consumed_at"):
                entry["consumed_at"] = consumed_at
                entry["consumed_run_id"] = run_id
                count += 1
        if count:
            save_doc_edits(data)
    return count


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


def default_scheduler() -> dict[str, Any]:
    return {
        "version": 1,
        "next_wake_at": iso(now()),
        "default_interval_minutes": DEFAULT_INTERVAL_MINUTES,
        "wake_on_reply": True,
        "paused": False,
        "work_mode": DEFAULT_WORK_MODE,
        "presence_ttl_seconds": DEFAULT_PRESENCE_TTL_SECONDS,
        "auto_collect": True,
        "collect_interval_minutes": DEFAULT_COLLECT_INTERVAL_MINUTES,
        "last_collect_at": None,
        "last_collect_health": None,
        "collect_revision": 0,
        "schedule_source": "default",
        "schedule_revision": 0,
        "schedule_missing_streak": 0,
        "evolution_interval_shifts": DEFAULT_EVOLUTION_INTERVAL_SHIFTS,
        "shifts_since_evolution": 0,
        "evolution_cycle": 0,
        "last_evolution_at": None,
        "last_evolution_note": None,
        "initialized_at": iso(now()),
        "updated_at": iso(now()),
        "last_run_id": None,
        "last_run_started_at": None,
        "last_run_finished_at": None,
        "last_run_exit": None,
        "last_wake_reason": None,
        "retry_at": None,
        "seen_replies": {},
    }


def load_scheduler() -> dict[str, Any]:
    data = load_json(SCHEDULER_FILE, None)
    base = default_scheduler()
    if not isinstance(data, dict):
        data = base
    for key, value in base.items():
        data.setdefault(key, value)
    if not isinstance(data.get("seen_replies"), dict):
        data["seen_replies"] = {}
    return data


def save_scheduler(data: dict[str, Any]) -> None:
    data["updated_at"] = iso(now())
    write_json_atomic(SCHEDULER_FILE, data)


def update_scheduler(mutator) -> dict[str, Any]:
    with state_lock():
        data = load_scheduler()
        mutator(data)
        save_scheduler(data)
        return data


def is_due(data: dict[str, Any]) -> bool:
    retry_at = parse_datetime(data.get("retry_at"))
    if retry_at and now() < retry_at:
        return False
    next_wake = parse_datetime(data.get("next_wake_at"))
    return next_wake is None or now() >= next_wake


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def daemon_snapshot() -> dict[str, Any]:
    """Inspect the background service without trusting a stale pid file."""

    daemon = load_json(DAEMON_FILE, {})
    if not isinstance(daemon, dict):
        daemon = {}
    pid = daemon.get("pid")
    running = pid_alive(pid)
    heartbeat = parse_datetime(daemon.get("heartbeat_at"))
    age = None
    if heartbeat is not None:
        age = int((now() - heartbeat).total_seconds())
    stale = bool(running and age is not None and age > HEARTBEAT_STALE_SECONDS)
    return {
        "pid": pid,
        "running": running,
        "stale": stale,
        "started_at": daemon.get("started_at"),
        "heartbeat_at": daemon.get("heartbeat_at"),
        "heartbeat_age_seconds": age,
        "version": daemon.get("version"),
        "project_root": daemon.get("project_root"),
    }


def daemon_alive_for_prompt() -> str:
    snap = daemon_snapshot()
    if snap["running"] and not snap["stale"]:
        return f"守护进程健康：pid={snap['pid']}，心跳 {snap['heartbeat_at'] or '未知'}"
    if snap["running"] and snap["stale"]:
        return (
            f"守护进程疑似卡死：pid={snap['pid']}，心跳已 {snap['heartbeat_age_seconds']}s 未更新。"
        )
    return "守护进程未运行。"


def normalize_work_mode(value: Any) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in WORK_MODES else DEFAULT_WORK_MODE


def presence_ttl_seconds(scheduler_data: dict[str, Any] | None = None) -> int:
    data = scheduler_data if scheduler_data is not None else load_scheduler()
    try:
        ttl = int(data.get("presence_ttl_seconds") or DEFAULT_PRESENCE_TTL_SECONDS)
    except (TypeError, ValueError):
        ttl = DEFAULT_PRESENCE_TTL_SECONDS
    return max(10, ttl)


def touch_presence(source: str = "ui") -> dict[str, Any]:
    payload = {
        "last_seen_at": iso(now()),
        "source": str(source or "ui"),
        "updated_at": iso(now()),
    }
    try:
        write_json_atomic(PRESENCE_FILE, payload)
    except OSError as exc:
        log_event("presence_write_error", error=str(exc), source=source)
    return payload


def presence_snapshot(scheduler_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Report whether a human is currently present.

    Signals, in priority order:
      1. EDWARD_HUMAN_PRESENT=1 (explicit override, e.g. an attached terminal)
      2. A fresh presence heartbeat file written by the UI or `edward presence`
    """

    data = scheduler_data if scheduler_data is not None else load_scheduler()
    ttl = presence_ttl_seconds(data)
    presence = load_json(PRESENCE_FILE, {})
    if not isinstance(presence, dict):
        presence = {}
    last_seen = parse_datetime(presence.get("last_seen_at"))
    age: int | None = None
    if last_seen is not None:
        age = int((now() - last_seen).total_seconds())
    env_raw = os.environ.get("EDWARD_HUMAN_PRESENT", "").strip().lower()
    env_present = env_raw in {"1", "true", "yes", "on"}
    active = bool(age is not None and age <= ttl)
    return {
        "present": bool(env_present or active),
        "active": active,
        "env_override": env_present,
        "last_seen_at": presence.get("last_seen_at"),
        "source": presence.get("source"),
        "age_seconds": age,
        "ttl_seconds": ttl,
    }


def human_present(scheduler_data: dict[str, Any] | None = None) -> bool:
    return bool(presence_snapshot(scheduler_data).get("present"))


# ---------------------------------------------------------------------------
# RSI self-improvement: self metrics, snapshots, verify, rollback
# ---------------------------------------------------------------------------


def tail_lines(path: Path, limit_bytes: int = EVENT_LOG_TAIL_BYTES) -> list[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit_bytes))
            data = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = data.splitlines()
    if size > limit_bytes and lines:
        lines = lines[1:]
    return lines


def _is_markdown_separator(cells: list[str]) -> bool:
    return bool(cells) and all(
        re.fullmatch(r":?-{2,}:?", cell or "") for cell in cells
    )


def count_table_rows(path: Path) -> int:
    """Count non-empty markdown table data rows (ignores headers/separators)."""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    rows = 0
    for index, raw in enumerate(lines):
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if _is_markdown_separator(cells):
            continue
        next_line = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if next_line.startswith("|"):
            next_cells = [cell.strip() for cell in next_line.strip("|").split("|")]
            if _is_markdown_separator(next_cells):
                continue
        non_empty = sum(1 for cell in cells if cell)
        if non_empty >= 2:
            rows += 1
    return rows


def ledger_meta(path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "path": str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else str(path),
        "exists": path.exists(),
        "table_rows": 0,
        "bytes": 0,
        "updated_at": None,
    }
    if not path.exists():
        return meta
    try:
        stat = path.stat()
        meta["bytes"] = stat.st_size
        meta["updated_at"] = iso(datetime.fromtimestamp(stat.st_mtime).astimezone())
    except OSError:
        pass
    meta["table_rows"] = count_table_rows(path)
    return meta


def evolution_state(scheduler_data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = scheduler_data if scheduler_data is not None else load_scheduler()
    try:
        interval = int(data.get("evolution_interval_shifts") or DEFAULT_EVOLUTION_INTERVAL_SHIFTS)
    except (TypeError, ValueError):
        interval = DEFAULT_EVOLUTION_INTERVAL_SHIFTS
    interval = max(1, interval)
    try:
        since = int(data.get("shifts_since_evolution", 0) or 0)
    except (TypeError, ValueError):
        since = 0
    return {
        "interval_shifts": interval,
        "shifts_since": since,
        "due": since >= interval,
        "cycle": int(data.get("evolution_cycle", 0) or 0),
        "last_evolution_at": data.get("last_evolution_at"),
        "last_evolution_note": data.get("last_evolution_note"),
        "self_metrics_file": str(SELF_METRICS_FILE),
    }


def compute_self_metrics(save: bool = False) -> dict[str, Any]:
    scheduler = load_scheduler()
    starts: dict[str, datetime] = {}
    runs: list[dict[str, Any]] = []
    for line in tail_lines(EVENT_LOG):
        try:
            event = json.loads(line)
        except Exception:  # noqa: BLE001 - tolerate partial/legacy lines
            continue
        name = event.get("event")
        if name == "run_start":
            run_id = str(event.get("run_id") or "")
            ts = parse_datetime(event.get("ts"))
            if run_id and ts is not None:
                starts[run_id] = ts
        elif name == "run_end":
            run_id = str(event.get("run_id") or "")
            ts = parse_datetime(event.get("ts"))
            started = starts.get(run_id)
            duration = None
            if ts is not None and started is not None:
                seconds = int((ts - started).total_seconds())
                if seconds >= 0:
                    duration = seconds
            runs.append(
                {
                    "run_id": run_id,
                    "reason": event.get("reason"),
                    "exit_code": event.get("exit_code"),
                    "finished_at": event.get("ts"),
                    "finished_dt": ts,
                    "duration_seconds": duration,
                }
            )

    recent = runs[-20:]
    successes = sum(1 for run in recent if run.get("exit_code") == 0)
    failures = len(recent) - successes
    success_rate = round(successes / len(recent), 3) if recent else None
    trailing_failures = 0
    for run in reversed(runs):
        if run.get("exit_code") == 0:
            break
        trailing_failures += 1
    durations = [run["duration_seconds"] for run in recent if run.get("duration_seconds") is not None]
    avg_duration = round(sum(durations) / len(durations), 1) if durations else None
    cutoff = now() - timedelta(days=7)
    shifts_7d = sum(
        1 for run in runs if run.get("finished_dt") is not None and run["finished_dt"] >= cutoff
    )
    reasons: dict[str, int] = {}
    for run in recent:
        key = str(run.get("reason") or "unknown")
        reasons[key] = reasons.get(key, 0) + 1

    log_bytes_recent = 0
    for run in recent:
        run_id = str(run.get("run_id") or "")
        if not run_id:
            continue
        try:
            log_bytes_recent += (RUN_LOG_DIR / f"{run_id}.log").stat().st_size
        except OSError:
            pass

    try:
        todo_stats = todo_summary(load_todos())
    except Exception:  # noqa: BLE001
        todo_stats = {}

    seen = scheduler.get("seen_replies", {}) if isinstance(scheduler.get("seen_replies"), dict) else {}
    try:
        current_replies = scan_replies()
    except Exception:  # noqa: BLE001
        current_replies = {}
    pending_replies = sum(
        1 for name, info in current_replies.items() if seen.get(name) != info["fingerprint"]
    )

    latest = load_json(DASHBOARD_LATEST_FILE, {})
    latest = latest if isinstance(latest, dict) else {}
    latest_metrics = latest.get("metrics", {}) if isinstance(latest.get("metrics"), dict) else {}
    kpi_total = 0
    kpi_met = 0
    kpi_missing = 0
    for record in latest_metrics.values():
        if not isinstance(record, dict):
            continue
        kpi_total += 1
        value = record.get("value")
        target = record.get("target")
        if value is None or target is None:
            kpi_missing += 1
            continue
        try:
            numeric_value = float(value)
            numeric_target = float(target)
        except (TypeError, ValueError):
            kpi_missing += 1
            continue
        direction = str(record.get("direction") or "up").lower()
        met = numeric_value >= numeric_target if direction == "up" else numeric_value <= numeric_target
        if met:
            kpi_met += 1

    daemon = daemon_snapshot()
    evolution = evolution_state(scheduler)
    metrics = {
        "shifts_total_logged": len(runs),
        "shifts_recent": len(recent),
        "shift_success_rate_recent": success_rate,
        "shift_successes_recent": successes,
        "shift_failures_recent": failures,
        "trailing_failures": trailing_failures,
        "avg_run_seconds_recent": avg_duration,
        "shifts_last_7d": shifts_7d,
        "wake_reasons_recent": reasons,
        "last_run_id": scheduler.get("last_run_id"),
        "last_run_exit": scheduler.get("last_run_exit"),
        "last_run_finished_at": scheduler.get("last_run_finished_at"),
        "schedule_missing_streak": int(scheduler.get("schedule_missing_streak", 0) or 0),
        "daemon_running": bool(daemon.get("running")),
        "daemon_stale": bool(daemon.get("stale")),
        "daemon_heartbeat_age_seconds": daemon.get("heartbeat_age_seconds"),
        "work_mode": normalize_work_mode(scheduler.get("work_mode")),
        "todos_open": int(todo_stats.get("open", 0) or 0),
        "todos_overdue": int(todo_stats.get("overdue", 0) or 0),
        "todos_completed": int(todo_stats.get("completed", 0) or 0),
        "pending_replies": pending_replies,
        "report_count": len(list(REPORTS_DIR.glob("*.md"))),
        "dashboard_metrics_total": kpi_total,
        "dashboard_metrics_met": kpi_met,
        "dashboard_metrics_missing_target": kpi_missing,
        "dashboard_health": latest.get("health", {}),
        "dashboard_updated_at": latest.get("updated_at"),
        "run_log_bytes_recent": log_bytes_recent,
        "shifts_since_evolution": evolution["shifts_since"],
        "evolution_interval_shifts": evolution["interval_shifts"],
        "evolution_due": evolution["due"],
        "evolution_cycle": evolution["cycle"],
        "last_evolution_at": evolution["last_evolution_at"],
        "ledgers": {
            "initiatives": ledger_meta(EXECUTION_DIR / "initiatives.md"),
            "research": ledger_meta(RESEARCH_DIR / "README.md"),
            "experiments": ledger_meta(EXPERIMENTS_DIR / "README.md"),
            "evolution_proposals": ledger_meta(EVOLUTION_DIR / "proposals.md"),
            "evolution_changelog": ledger_meta(EVOLUTION_DIR / "changelog.md"),
        },
    }
    payload = {
        "generated_at": iso(now()),
        "version": VERSION,
        "metrics": metrics,
        "notes": [
            "token/cost 与虚报完成率、调研引用准确率、实验胜率等质量指标需在 evolution 提案中人工抽样评估并写明口径。",
            "run_log_bytes_recent 仅作成本代理指标，不等同于真实 token 用量。",
        ],
    }
    if save:
        try:
            write_json_atomic(SELF_METRICS_FILE, payload)
        except OSError as exc:
            log_event("self_metrics_write_error", error=str(exc))
    return payload


def self_metrics_summary(payload: dict[str, Any] | None = None) -> str:
    data = payload if payload is not None else compute_self_metrics(save=False)
    metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
    rate = metrics.get("shift_success_rate_recent")
    rate_text = "n/a" if rate is None else f"{rate:.0%}"
    avg_duration = metrics.get("avg_run_seconds_recent")
    avg_text = "n/a" if avg_duration is None else f"{avg_duration}s"
    return (
        f"近{metrics.get('shifts_recent', 0)}班成功率={rate_text} "
        f"失败={metrics.get('shift_failures_recent', 0)} 连败={metrics.get('trailing_failures', 0)} "
        f"平均耗时={avg_text} "
        f"KPI达标={metrics.get('dashboard_metrics_met', 0)}/{metrics.get('dashboard_metrics_total', 0)} "
        f"逾期待办={metrics.get('todos_overdue', 0)} 漏设={metrics.get('schedule_missing_streak', 0)} "
        f"距自我迭代={max(0, int(metrics.get('evolution_interval_shifts', 1)) - int(metrics.get('shifts_since_evolution', 0)))}班"
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def evolution_snapshot(label: str | None = None) -> dict[str, Any]:
    EVOLUTION_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(label or "").strip())[:48].strip("-")
    base = now().strftime("%Y%m%dT%H%M%S")
    snapshot_id = base + (f"-{safe_label}" if safe_label else "")
    dest = EVOLUTION_BACKUP_DIR / snapshot_id
    suffix = 2
    while dest.exists():
        dest = EVOLUTION_BACKUP_DIR / f"{snapshot_id}-{suffix}"
        suffix += 1
    snapshot_id = dest.name
    files_root = dest / "files"
    entries: list[dict[str, Any]] = []
    ignore = shutil.ignore_patterns(".DS_Store", "__pycache__", "*.pyc", "*.pyo")
    for relative in SELF_RESOURCE_PATHS:
        source = OPENCODE_DIR / relative
        if not source.exists():
            continue
        target = files_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=ignore)
            entries.append({"path": relative, "type": "dir"})
        else:
            shutil.copy2(source, target)
            entries.append(
                {
                    "path": relative,
                    "type": "file",
                    "sha256": _sha256_file(source),
                }
            )
    manifest = {
        "id": snapshot_id,
        "created_at": iso(now()),
        "version": VERSION,
        "project_root": str(PROJECT_ROOT),
        "opencode_dir": str(OPENCODE_DIR),
        "files": entries,
    }
    write_json_atomic(dest / "manifest.json", manifest)
    write_json_atomic(
        EVOLUTION_BACKUP_DIR / "latest.json",
        {"id": snapshot_id, "created_at": manifest["created_at"]},
    )
    log_event("evolution_snapshot", snapshot_id=snapshot_id, files=[entry["path"] for entry in entries])
    return manifest


def evolution_latest_snapshot_id() -> str | None:
    latest = load_json(EVOLUTION_BACKUP_DIR / "latest.json", {})
    if isinstance(latest, dict) and latest.get("id"):
        candidate = EVOLUTION_BACKUP_DIR / str(latest["id"])
        if candidate.is_dir():
            return str(latest["id"])
    candidates = sorted(
        (path for path in EVOLUTION_BACKUP_DIR.glob("*") if path.is_dir()),
        key=lambda path: path.name,
    )
    return candidates[-1].name if candidates else None


def evolution_verify() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    agent_file = OPENCODE_DIR / "agents" / "edward.md"
    agent_text = ""
    try:
        agent_text = agent_file.read_text(encoding="utf-8")
    except OSError:
        pass
    check("agent_file", agent_file.is_file(), str(agent_file))
    check("agent_research_section", "## 自主调研与迭代机制" in agent_text)
    check("agent_rsi_section", "## 自我迭代（RSI）机制" in agent_text)

    for relative in (
        "templates/execution/initiatives.md",
        "templates/execution/research/README.md",
        "templates/execution/experiments/README.md",
        "templates/execution/evolution/README.md",
        "templates/execution/evolution/proposals.md",
        "templates/execution/evolution/changelog.md",
    ):
        path = OPENCODE_DIR / relative
        check(f"template:{relative}", path.is_file(), str(path))

    script = OPENCODE_DIR / "scripts" / "edward.py"
    if script.is_file():
        try:
            compile(script.read_text(encoding="utf-8"), str(script), "exec")
            check("script_syntax", True, "syntax ok")
        except SyntaxError as exc:
            check("script_syntax", False, str(exc))
    else:
        check("script_syntax", False, f"missing: {script}")

    return {
        "ok": all(item["ok"] for item in checks),
        "generated_at": iso(now()),
        "checks": checks,
    }


def evolution_rollback(snapshot_id: str | None = None) -> dict[str, Any]:
    target_id = snapshot_id or evolution_latest_snapshot_id()
    if not target_id:
        raise ValueError("没有可用的自我迭代快照；请先运行 edward evolution snapshot")
    snapshot_dir = EVOLUTION_BACKUP_DIR / target_id
    manifest = load_json(snapshot_dir / "manifest.json", {})
    if not isinstance(manifest, dict) or not manifest.get("files"):
        raise ValueError(f"快照无效或缺少 manifest: {target_id}")
    restored: list[str] = []
    for entry in manifest.get("files", []):
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        relative = Path(str(entry["path"]))
        if relative.is_absolute() or ".." in relative.parts:
            continue
        backup = snapshot_dir / "files" / relative
        if not backup.exists():
            continue
        target = OPENCODE_DIR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(backup, target)
        else:
            shutil.copy2(backup, target)
        restored.append(str(relative))
    verify = evolution_verify()
    log_event(
        "evolution_rollback",
        snapshot_id=target_id,
        restored=restored,
        verify_ok=bool(verify.get("ok")),
    )
    return {
        "ok": bool(verify.get("ok")),
        "snapshot_id": target_id,
        "restored": restored,
        "verify": verify,
    }


def evolution_done(note: str | None = None) -> dict[str, Any]:
    timestamp = iso(now())

    def mutate(data: dict[str, Any]) -> None:
        data["shifts_since_evolution"] = 0
        data["evolution_cycle"] = int(data.get("evolution_cycle", 0) or 0) + 1
        data["last_evolution_at"] = timestamp
        if note:
            data["last_evolution_note"] = str(note)[:500]

    update_scheduler(mutate)
    log_event("evolution_done", note=note)
    return load_scheduler()


def earliest_open_todo_due() -> datetime | None:
    data = load_todos()
    earliest: datetime | None = None
    for todo in data.get("todos", []):
        if not isinstance(todo, dict) or not todo_is_open(todo):
            continue
        due = todo_due_datetime(todo)
        if due is not None and (earliest is None or due < earliest):
            earliest = due
    return earliest


def maybe_collect_due(scheduler_data: dict[str, Any] | None = None) -> bool:
    data = scheduler_data or load_scheduler()
    if not data.get("auto_collect", True):
        return False
    try:
        interval = int(data.get("collect_interval_minutes") or DEFAULT_COLLECT_INTERVAL_MINUTES)
    except (TypeError, ValueError):
        interval = DEFAULT_COLLECT_INTERVAL_MINUTES
    interval = max(COLLECT_MIN_INTERVAL_SECONDS, interval * 60)
    last = parse_datetime(data.get("last_collect_at"))
    if last is None:
        return True
    return (now() - last).total_seconds() >= interval


def run_auto_collect(force: bool = False) -> dict[str, Any] | None:
    """Refresh dashboard metrics on a timer so humans never trigger it manually."""

    scheduler_data = load_scheduler()
    if not force and not maybe_collect_due(scheduler_data):
        return None
    try:
        with file_lock(COLLECT_LOCK_FILE, blocking=False):
            latest = collect_metrics(quiet=True)
            health = latest.get("health", {}) if isinstance(latest, dict) else {}
            update_scheduler(
                lambda data: (
                    data.__setitem__("last_collect_at", iso(now())),
                    data.__setitem__("last_collect_health", health),
                    data.__setitem__("collect_revision", int(data.get("collect_revision", 0)) + 1),
                )
            )
            log_event("auto_collect", **{key: health.get(key, 0) for key in ("ok", "failed", "skipped")})
            return latest
    except LockBusy:
        log_event("auto_collect_skipped", reason="busy")
        return None
    except Exception as exc:  # noqa: BLE001 - refresh errors must not kill the scheduler
        health = {"ok": 0, "failed": 0, "skipped": 0, "error": str(exc)}
        update_scheduler(
            lambda data: (
                data.__setitem__("last_collect_at", iso(now())),
                data.__setitem__("last_collect_health", health),
            )
        )
        log_event("auto_collect_error", error=str(exc))
        print(f"[edward] 自动刷新失败: {exc}", file=sys.stderr)
        return None



# ---------------------------------------------------------------------------
# Todos
# ---------------------------------------------------------------------------


def default_todos() -> dict[str, Any]:
    return {"version": 1, "next_sequence": 1, "updated_at": None, "todos": []}


def _clean_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_todo(item: dict[str, Any], index: int) -> dict[str, Any]:
    todo_id = _clean_text(item.get("id")) or f"T-{index:04d}"
    status = _clean_text(item.get("status"))
    if status not in TODO_STATUSES:
        status = "pending"
    priority = _clean_text(item.get("priority"))
    if priority not in TODO_PRIORITIES:
        priority = "medium"
    tags = item.get("tags")
    if not isinstance(tags, list):
        tags = []
    return {
        "id": todo_id,
        "title": _clean_text(item.get("title")),
        "description": _clean_text(item.get("description")),
        "status": status,
        "priority": priority,
        "source": _clean_text(item.get("source")) or "self",
        "due_at": item.get("due_at") or None,
        "created_at": item.get("created_at") or None,
        "updated_at": item.get("updated_at") or None,
        "started_at": item.get("started_at") or None,
        "completed_at": item.get("completed_at") or None,
        "cancelled_at": item.get("cancelled_at") or None,
        "tags": [str(tag).strip() for tag in tags if str(tag).strip()],
        "notes": _clean_text(item.get("notes")),
    }


def load_todos() -> dict[str, Any]:
    data = load_json(TODOS_FILE, None)
    if not isinstance(data, dict):
        return default_todos()
    raw_items = data.get("todos")
    if not isinstance(raw_items, list):
        raw_items = []
    todos = [normalize_todo(item, index) for index, item in enumerate(raw_items) if isinstance(item, dict)]

    sequence = data.get("next_sequence")
    try:
        next_sequence = max(1, int(sequence))
    except (TypeError, ValueError):
        next_sequence = 1
    for todo in todos:
        match = re.fullmatch(r"T-(\d+)", todo["id"], re.IGNORECASE)
        if match:
            next_sequence = max(next_sequence, int(match.group(1)) + 1)
    return {
        "version": 1,
        "next_sequence": next_sequence,
        "updated_at": data.get("updated_at"),
        "todos": todos,
    }


def save_todos(data: dict[str, Any]) -> None:
    data["version"] = 1
    write_json_atomic(TODOS_FILE, data)


def mutate_todos(mutator) -> tuple[dict[str, Any], Any]:
    with file_lock(TODO_LOCK_FILE):
        data = load_todos()
        result = mutator(data)
        data["updated_at"] = iso(now())
        save_todos(data)
    return data, result


def find_todo(data: dict[str, Any], raw_id: str) -> dict[str, Any]:
    wanted = _clean_text(raw_id)
    if wanted.isdigit():
        wanted = f"T-{int(wanted):04d}"
    for todo in data.get("todos", []):
        if str(todo.get("id", "")).lower() == wanted.lower():
            return todo
    raise KeyError(raw_id)


def parse_todo_due(value: str | None) -> str | None:
    text = _clean_text(value)
    if not text or text.lower() in {"none", "clear", "-"}:
        return None
    lowered = text.lower()
    if lowered == "now":
        return iso(now())
    candidate = text[3:].strip() if lowered.startswith("in ") else text
    try:
        parsed = parse_datetime(candidate)
    except ValueError:
        try:
            parsed = now() + parse_duration(candidate)
        except argparse.ArgumentTypeError as exc:
            raise ValueError(f"无法识别的时间: {value!r}") from exc
    if parsed is None:
        return None
    return iso(parsed)


def parse_todo_time(value: str | None) -> str | None:
    text = _clean_text(value)
    if not text:
        return None
    lowered = text.lower()
    if lowered == "now":
        return iso(now())
    candidate = text[3:].strip() if lowered.startswith("in ") else text
    try:
        parsed = parse_datetime(candidate)
    except ValueError:
        try:
            parsed = now() + parse_duration(candidate)
        except argparse.ArgumentTypeError as exc:
            raise ValueError(f"无法识别的时间: {value!r}") from exc
    return iso(parsed) if parsed else None


def create_todo(
    data: dict[str, Any],
    title: str,
    description: str = "",
    due_at: str | None = None,
    priority: str = "medium",
    source: str = "self",
    tags: list[str] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    title = _clean_text(title)
    if not title:
        raise ValueError("待办标题不能为空")
    sequence = max(1, int(data.get("next_sequence", 1)))
    existing = {str(todo.get("id", "")).lower() for todo in data.get("todos", [])}
    while True:
        todo_id = f"T-{sequence:04d}"
        sequence += 1
        if todo_id.lower() not in existing:
            break
    data["next_sequence"] = sequence
    timestamp = iso(now())
    todo = {
        "id": todo_id,
        "title": title,
        "description": _clean_text(description),
        "status": "pending",
        "priority": priority if priority in TODO_PRIORITIES else "medium",
        "source": _clean_text(source) or "self",
        "due_at": due_at,
        "created_at": timestamp,
        "updated_at": timestamp,
        "started_at": None,
        "completed_at": None,
        "cancelled_at": None,
        "tags": [str(tag).strip() for tag in (tags or []) if str(tag).strip()],
        "notes": _clean_text(notes),
    }
    data.setdefault("todos", []).append(todo)
    return todo


def update_todo_status(todo: dict[str, Any], status: str, at: str | None = None) -> None:
    if status not in TODO_STATUSES:
        raise ValueError(f"未知状态: {status}")
    timestamp = at or iso(now())
    todo["status"] = status
    todo["updated_at"] = timestamp
    if status == "in_progress":
        todo["started_at"] = todo.get("started_at") or timestamp
        todo["completed_at"] = None
        todo["cancelled_at"] = None
    elif status == "done":
        todo["started_at"] = todo.get("started_at") or timestamp
        todo["completed_at"] = timestamp
        todo["cancelled_at"] = None
    elif status == "cancelled":
        todo["completed_at"] = None
        todo["cancelled_at"] = timestamp
    else:
        todo["completed_at"] = None
        todo["cancelled_at"] = None


def todo_is_open(todo: dict[str, Any]) -> bool:
    return todo.get("status") in TODO_OPEN_STATUSES


def todo_due_datetime(todo: dict[str, Any]) -> datetime | None:
    try:
        return parse_datetime(todo.get("due_at"))
    except ValueError:
        return None


def todo_due_state(todo: dict[str, Any]) -> str:
    status = todo.get("status")
    if status == "done":
        return "done"
    if status == "cancelled":
        return "cancelled"
    due = todo_due_datetime(todo)
    if due is None:
        return "none"
    current = now()
    if due <= current:
        return "overdue"
    if due.date() == current.date():
        return "today"
    if due <= current + timedelta(days=7):
        return "soon"
    return "upcoming"


def human_span(seconds: int) -> str:
    seconds = abs(int(seconds))
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if minutes and not days:
        parts.append(f"{minutes}分钟")
    return " ".join(parts) or "不到1分钟"


def todo_due_text(todo: dict[str, Any]) -> str:
    if todo.get("status") == "done":
        return "已完成"
    if todo.get("status") == "cancelled":
        return "已取消"
    due = todo_due_datetime(todo)
    if due is None:
        return "无截止"
    seconds = int((due - now()).total_seconds())
    if seconds < 0:
        return f"逾期 {human_span(seconds)}"
    if seconds == 0:
        return "刚刚到期"
    return f"{human_span(seconds)}后"


def todo_sort_key(todo: dict[str, Any]) -> tuple[Any, ...]:
    due = todo_due_datetime(todo)
    due_value = due.timestamp() if due else float("inf")
    return (
        0 if todo_is_open(todo) else 1,
        due_value,
        TODO_PRIORITY_RANK.get(str(todo.get("priority")), 1),
        str(todo.get("created_at") or ""),
        str(todo.get("id") or ""),
    )


def completed_sort_key(todo: dict[str, Any]) -> str:
    return str(todo.get("completed_at") or todo.get("cancelled_at") or todo.get("updated_at") or "")


def todo_summary(data: dict[str, Any]) -> dict[str, Any]:
    items = data.get("todos", [])
    open_items = [todo for todo in items if todo_is_open(todo)]
    overdue = [todo for todo in open_items if todo_due_state(todo) == "overdue"]
    today = [todo for todo in open_items if todo_due_state(todo) == "today"]
    soon = [todo for todo in open_items if todo_due_state(todo) == "soon"]
    completed = [todo for todo in items if todo.get("status") == "done"]
    cancelled = [todo for todo in items if todo.get("status") == "cancelled"]
    due_values = [todo_due_datetime(todo) for todo in open_items]
    next_due = min((value for value in due_values if value is not None), default=None)
    return {
        "total": len(items),
        "open": len(open_items),
        "overdue": len(overdue),
        "today": len(today),
        "soon": len(soon),
        "completed": len(completed),
        "cancelled": len(cancelled),
        "next_due_at": iso(next_due) if next_due else None,
        "next_due_text": human_delta(next_due),
        "updated_at": data.get("updated_at"),
    }


def todo_prompt_summary(limit: int = 15) -> str:
    data = load_todos()
    items = data.get("todos", [])
    if not items:
        return (
            "【待办清单】当前为空。若本班次产生需要跨班次跟踪的事项，"
            "用 `.opencode/bin/edward todo add --title ... --due ...` 登记。\n"
        )
    summary = todo_summary(data)
    open_items = sorted((todo for todo in items if todo_is_open(todo)), key=todo_sort_key)
    lines = [
        f"【待办清单】未完成 {summary['open']} 项（逾期 {summary['overdue']}，"
        f"今日到期 {summary['today']}，7 天内 {summary['soon']}）；"
        f"已完成 {summary['completed']}，已取消 {summary['cancelled']}。"
    ]
    for todo in open_items[:limit]:
        due = todo.get("due_at")
        due_label = f"截止 {due}（{todo_due_text(todo)}）" if due else "无截止"
        lines.append(
            f"- {todo['id']} [{TODO_STATUS_LABELS.get(todo['status'], todo['status'])}/"
            f"{TODO_PRIORITY_LABELS.get(todo['priority'], todo['priority'])}] "
            f"{todo['title']} · {due_label} · 来源 {todo['source']}"
        )
    if len(open_items) > limit:
        lines.append(f"- ... 其余 {len(open_items) - limit} 项请运行 `.opencode/bin/edward todo list` 查看。")
    lines.append(
        "待办按 due_at 与优先级推进；登记/状态变更统一用 "
        "`.opencode/bin/edward todo add|update|start|done|delete`，"
        "完成时自动记录 completed_at。若最早截止时间早于下次默认唤醒，"
        "收工前用 `edward schedule --at` 把下一次上班安排在截止前。"
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Team protocol (YAML subset, stdlib only)
# ---------------------------------------------------------------------------


class SimpleYamlError(ValueError):
    pass


def _yaml_strip_comment(raw: str) -> str:
    quote: str | None = None
    output: list[str] = []
    escaped = False
    for index, char in enumerate(raw):
        if quote:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
            output.append(char)
            continue
        if char == "#" and (index == 0 or raw[index - 1].isspace()):
            break
        output.append(char)
    return "".join(output).rstrip()


def _yaml_split_key(content: str) -> tuple[str | None, str | None]:
    quote: str | None = None
    escaped = False
    for index, char in enumerate(content):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == ":" and (index + 1 == len(content) or content[index + 1].isspace()):
            return content[:index].strip(), content[index + 1 :].strip()
    return None, None


def _yaml_split_inline(content: str) -> list[str]:
    values: list[str] = []
    quote: str | None = None
    escaped = False
    current: list[str] = []
    for char in content:
        if quote:
            current.append(char)
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
            current.append(char)
            continue
        if char == ",":
            values.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    values.append("".join(current).strip())
    return [value for value in values if value]


def _yaml_scalar(text: str) -> Any:
    value = text.strip()
    if value in {"", "~", "null", "Null", "NULL"}:
        return None
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if value == "[]":
        return []
    if value == "{}":
        return {}
    if value.startswith("[") and value.endswith("]"):
        return [_yaml_scalar(item) for item in _yaml_split_inline(value[1:-1])]
    if value.startswith("{") and value.endswith("}"):
        mapping: dict[str, Any] = {}
        for item in _yaml_split_inline(value[1:-1]):
            key, rest = _yaml_split_key(item)
            if key is None:
                raise SimpleYamlError(f"无法解析内联映射项: {item}")
            mapping[key] = _yaml_scalar(rest or "")
        return mapping
    if value.startswith('"') and value.endswith('"'):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise SimpleYamlError(f"无法解析双引号字符串: {value}") from exc
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


class SimpleYamlParser:
    """Parse the small YAML subset used by team.yaml (maps, lists, quoted
    scalars, inline maps/lists and block literals). Anchors, multi-document
    streams and other advanced YAML features are not supported."""

    def __init__(self, text: str) -> None:
        self.lines = text.replace("\r\n", "\n").split("\n")
        self.index = 0

    def _error(self, message: str) -> None:
        raise SimpleYamlError(f"第 {self.index + 1} 行: {message}")

    def _indent(self, line: str) -> int:
        leading = line[: len(line) - len(line.lstrip(" "))]
        if "\t" in leading:
            self._error("缩进不能使用 Tab")
        return len(leading)

    def _skip(self) -> None:
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            if not raw.strip() or raw.lstrip().startswith("#"):
                self.index += 1
                continue
            self._indent(raw)
            break

    def parse(self) -> Any:
        self._skip()
        if self.index >= len(self.lines):
            return {}
        value = self._parse_block(self._indent(self.lines[self.index]))
        self._skip()
        if self.index < len(self.lines):
            self._error("存在无法归属的内容")
        return value

    def _parse_block(self, indent: int) -> Any:
        self._skip()
        if self.index >= len(self.lines):
            return None
        raw = self.lines[self.index]
        current = self._indent(raw)
        if current < indent:
            return None
        if raw.strip().startswith("-"):
            return self._parse_sequence(current)
        return self._parse_mapping(current)

    def _parse_mapping(self, indent: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while True:
            self._skip()
            if self.index >= len(self.lines):
                break
            raw = self.lines[self.index]
            current = self._indent(raw)
            if current < indent:
                break
            if current > indent:
                self._error("映射字段缩进不一致")
            content = _yaml_strip_comment(raw).strip()
            if not content:
                self.index += 1
                continue
            if content.startswith("-"):
                break
            key, rest = _yaml_split_key(content)
            if key is None:
                self._error("映射字段缺少冒号")
            if key in result:
                self._error(f"重复的映射字段: {key}")
            self.index += 1
            if rest in {"|", "|-", "|+", ">", ">-", ">+"}:
                result[key] = self._parse_block_scalar(
                    indent, folded=rest.startswith(">"), strip=rest.endswith("-")
                )
            elif rest:
                result[key] = _yaml_scalar(rest)
            else:
                self._skip()
                if self.index < len(self.lines) and self._indent(self.lines[self.index]) > indent:
                    result[key] = self._parse_block(self._indent(self.lines[self.index]))
                else:
                    result[key] = None
        return result

    def _parse_sequence(self, indent: int) -> list[Any]:
        result: list[Any] = []
        item_indent = indent + 2
        while True:
            self._skip()
            if self.index >= len(self.lines):
                break
            raw = self.lines[self.index]
            current = self._indent(raw)
            if current < indent:
                break
            if current > indent:
                self._error("列表项缩进不一致")
            content = _yaml_strip_comment(raw).strip()
            if not content:
                self.index += 1
                continue
            if not content.startswith("-"):
                break
            after = content[1:]
            if after and not after.startswith(" "):
                self._error("列表项 '-' 后需要空格")
            item_text = after.strip()
            self.index += 1
            if not item_text:
                self._skip()
                if self.index < len(self.lines) and self._indent(self.lines[self.index]) > indent:
                    result.append(self._parse_block(self._indent(self.lines[self.index])))
                else:
                    result.append(None)
                continue

            if item_text in {"|", "|-", "|+", ">", ">-", ">+"}:
                result.append(
                    self._parse_block_scalar(
                        indent, folded=item_text.startswith(">"), strip=item_text.endswith("-")
                    )
                )
                continue

            key, rest = _yaml_split_key(item_text)
            if key is None:
                result.append(_yaml_scalar(item_text))
                self._skip()
                if self.index < len(self.lines) and self._indent(self.lines[self.index]) > indent:
                    self._error("列表标量后不能追加更深缩进的内容")
                continue

            item: dict[str, Any] = {}
            if rest in {"|", "|-", "|+", ">", ">-", ">+"}:
                item[key] = self._parse_block_scalar(
                    item_indent, folded=rest.startswith(">"), strip=rest.endswith("-")
                )
            elif rest:
                item[key] = _yaml_scalar(rest)
            else:
                self._skip()
                if self.index < len(self.lines) and self._indent(self.lines[self.index]) > item_indent:
                    item[key] = self._parse_block(self._indent(self.lines[self.index]))
                else:
                    item[key] = None
            self._skip()
            if self.index < len(self.lines) and self._indent(self.lines[self.index]) == item_indent:
                item.update(self._parse_mapping(item_indent))
            result.append(item)
        return result

    def _parse_block_scalar(self, parent_indent: int, folded: bool, strip: bool) -> str:
        collected: list[str] = []
        base_indent: int | None = None
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            if not raw.strip():
                collected.append("")
                self.index += 1
                continue
            current = self._indent(raw)
            if current <= parent_indent:
                break
            if base_indent is None:
                base_indent = current
            if current < base_indent:
                break
            collected.append(raw[base_indent:])
            self.index += 1
        while collected and not collected[-1].strip():
            collected.pop()
        if folded:
            text = " ".join(part.strip() for part in collected if part.strip())
        else:
            text = "\n".join(collected)
        return text.rstrip("\n") if strip else text


def parse_simple_yaml(text: str) -> Any:
    return SimpleYamlParser(text).parse()


def _yaml_dump_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, dict)) and not value:
        return "[]" if isinstance(value, list) else "{}"
    return json.dumps(str(value), ensure_ascii=False)


def _yaml_emit(value: Any, indent: int = 0) -> list[str]:
    pad = " " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, str) and "\n" in item:
                lines.append(f"{pad}{key}: |")
                for line in item.rstrip("\n").split("\n"):
                    lines.append((" " * (indent + 2) + line) if line else "")
            elif isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{key}:")
                lines.extend(_yaml_emit(item, indent + 2))
            else:
                lines.append(f"{pad}{key}: {_yaml_dump_scalar(item)}")
        return lines
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and "\n" in item:
                lines.append(f"{pad}- |")
                for line in item.rstrip("\n").split("\n"):
                    lines.append((" " * (indent + 2) + line) if line else "")
            elif isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}-")
                lines.extend(_yaml_emit(item, indent + 2))
            else:
                lines.append(f"{pad}- {_yaml_dump_scalar(item)}")
        return lines
    return [f"{pad}{_yaml_dump_scalar(value)}"]


def dump_simple_yaml(value: Any) -> str:
    return "\n".join(_yaml_emit(value)) + "\n"


def default_team() -> dict[str, Any]:
    return {
        "version": 1,
        "status": "draft",
        "name": "",
        "objective": "",
        "approval": {
            "approved_by": None,
            "approved_at": None,
            "reference": None,
            "content_hash": None,
        },
        "orchestration": {"strategy": "sequential", "rules": []},
        "roles": [],
        "workflow": [],
    }


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [_clean_text(item) for item in value if _clean_text(item)]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def normalize_team(raw: Any) -> dict[str, Any]:
    team = default_team()
    if not isinstance(raw, dict):
        return team
    try:
        team["version"] = int(raw.get("version", 1))
    except (TypeError, ValueError):
        team["version"] = 1
    status = _clean_text(raw.get("status"))
    team["status"] = status if status in TEAM_STATUSES else "draft"
    team["name"] = _clean_text(raw.get("name"))
    team["objective"] = _clean_text(raw.get("objective"))

    approval = raw.get("approval")
    if isinstance(approval, dict):
        team["approval"] = {
            "approved_by": _clean_text(approval.get("approved_by")) or None,
            "approved_at": _clean_text(approval.get("approved_at")) or None,
            "reference": _clean_text(approval.get("reference")) or None,
            "content_hash": _clean_text(approval.get("content_hash")) or None,
        }

    orchestration = raw.get("orchestration")
    if isinstance(orchestration, dict):
        strategy = _clean_text(orchestration.get("strategy")) or "sequential"
        team["orchestration"] = {
            "strategy": strategy if strategy in TEAM_STRATEGIES else "sequential",
            "rules": _string_list(orchestration.get("rules")),
        }

    roles = raw.get("roles")
    if isinstance(roles, list):
        normalized_roles: list[dict[str, Any]] = []
        for item in roles:
            if not isinstance(item, dict):
                continue
            permissions = dict(TEAM_DEFAULT_PERMISSIONS)
            raw_permissions = item.get("permissions")
            if isinstance(raw_permissions, dict):
                for key, value in raw_permissions.items():
                    action = _clean_text(value)
                    if action in {"allow", "ask", "deny"}:
                        permissions[str(key)] = action
            raw_can_delegate = item.get("can_delegate", False)
            if isinstance(raw_can_delegate, bool):
                can_delegate = raw_can_delegate
            else:
                can_delegate = str(raw_can_delegate).lower() in {"true", "yes", "1"}
            permissions["task"] = "allow" if can_delegate else "deny"
            try:
                temperature = float(item.get("temperature", 0.2))
            except (TypeError, ValueError):
                temperature = 0.2
            normalized_roles.append(
                {
                    "id": _clean_text(item.get("id")),
                    "title": _clean_text(item.get("title")),
                    "description": _clean_text(item.get("description")),
                    "responsibilities": _string_list(item.get("responsibilities")),
                    "deliverables": _string_list(item.get("deliverables")),
                    "prompt": _clean_text(item.get("prompt")),
                    "can_delegate": can_delegate,
                    "model": _clean_text(item.get("model")),
                    "temperature": temperature,
                    "permissions": permissions,
                }
            )
        team["roles"] = normalized_roles

    workflow = raw.get("workflow")
    if isinstance(workflow, list):
        normalized_workflow: list[dict[str, Any]] = []
        for item in workflow:
            if not isinstance(item, dict):
                continue
            normalized_workflow.append(
                {
                    "phase": _clean_text(item.get("phase")),
                    "description": _clean_text(item.get("description")),
                    "roles": _string_list(item.get("roles")),
                }
            )
        team["workflow"] = normalized_workflow
    return team


def load_team() -> dict[str, Any]:
    if not TEAM_FILE.exists():
        team = default_team()
        team["_exists"] = False
        return team
    parse_error = None
    try:
        raw = parse_simple_yaml(TEAM_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SimpleYamlError) as exc:
        raw = None
        parse_error = str(exc)
    team = normalize_team(raw)
    team["_exists"] = True
    if parse_error:
        team["_parse_error"] = parse_error
    return team


def save_team(team: dict[str, Any]) -> None:
    clean = {key: value for key, value in team.items() if not key.startswith("_")}
    write_text_atomic(TEAM_FILE, dump_simple_yaml(clean))


def team_design_hash(team: dict[str, Any]) -> str:
    design = {
        "name": team.get("name", ""),
        "objective": team.get("objective", ""),
        "orchestration": team.get("orchestration", {}),
        "roles": team.get("roles", []),
        "workflow": team.get("workflow", []),
    }
    payload = json.dumps(design, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def team_agent_name(role: dict[str, Any]) -> str:
    return f"{TEAM_AGENT_PREFIX}{role.get('id', '')}"


def team_validation_errors(team: dict[str, Any], check_approval_hash: bool = True) -> list[str]:
    errors: list[str] = []
    if team.get("_parse_error"):
        errors.append(f"team.yaml 解析失败：{team['_parse_error']}")
    if not team.get("_exists", True):
        errors.append("team.yaml 不存在，请先运行 `.opencode/bin/edward team init`")
        return errors
    if not team.get("name"):
        errors.append("缺少团队名称 name")
    if not team.get("objective"):
        errors.append("缺少团队目标 objective")
    orchestration_rules = (team.get("orchestration") or {}).get("rules") or []
    if not orchestration_rules:
        errors.append("至少需要一条编排规则 orchestration.rules")
    roles = team.get("roles") or []
    if not roles:
        errors.append("至少需要定义一个角色 roles")
    seen: set[str] = set()
    for role in roles:
        role_id = str(role.get("id") or "")
        if not TEAM_ROLE_ID_PATTERN.fullmatch(role_id):
            errors.append(
                f"角色 id 非法（需小写字母开头、总长 2-41、仅含小写字母/数字/连字符）: {role_id!r}"
            )
        if role_id == "edward":
            errors.append("角色 id 不能是 edward（主 agent 名称）")
        if role_id in seen:
            errors.append(f"角色 id 重复: {role_id}")
        seen.add(role_id)
        if not role.get("title"):
            errors.append(f"角色 {role_id or '?'} 缺少 title")
        if not role.get("description"):
            errors.append(f"角色 {role_id or '?'} 缺少 description")
        if not role.get("responsibilities"):
            errors.append(f"角色 {role_id or '?'} 缺少 responsibilities")
        if not role.get("deliverables"):
            errors.append(f"角色 {role_id or '?'} 缺少 deliverables")
        model = str(role.get("model") or "")
        if model and "/" not in model:
            errors.append(f"角色 {role_id or '?'} 的 model 需要 provider/model 格式")
    workflow = team.get("workflow") or []
    if not workflow:
        errors.append("至少需要一个工作流阶段 workflow")
    for phase in workflow:
        phase_name = str(phase.get("phase") or "")
        if not phase_name:
            errors.append("workflow 中存在缺少 phase 的条目")
        phase_roles = phase.get("roles") or []
        if not phase_roles:
            errors.append(f"工作流阶段 {phase_name or '?'} 没有指定 roles")
        for role_id in phase_roles:
            if role_id not in seen:
                errors.append(f"工作流阶段 {phase_name or '?'} 引用了未定义角色: {role_id}")
    if team.get("status") == "approved":
        approval = team.get("approval") or {}
        if not approval.get("approved_by"):
            errors.append("已批准团队缺少 approval.approved_by")
        if not approval.get("approved_at"):
            errors.append("已批准团队缺少 approval.approved_at")
        if check_approval_hash and approval.get("content_hash") != team_design_hash(team):
            errors.append("团队设计在批准后已变更，需要人类重新评审并通过 `edward team approve`")
    return errors


def team_effective_status(team: dict[str, Any]) -> str:
    if not team.get("_exists", True):
        return "missing"
    if team.get("_parse_error"):
        return "invalid"
    if team.get("status") == "approved":
        approval = team.get("approval") or {}
        if approval.get("content_hash") != team_design_hash(team):
            return "changed"
        if team_validation_errors(team, check_approval_hash=False):
            return "invalid"
        return "approved"
    return "draft"


def team_sync_state(team: dict[str, Any]) -> dict[str, Any]:
    metadata = load_json(TEAM_SYNC_FILE, {})
    if not isinstance(metadata, dict):
        metadata = {}
    agents_dir = OPENCODE_DIR / "agents"
    generated = metadata.get("agents") if isinstance(metadata.get("agents"), list) else []
    files_ok = True
    for entry in generated:
        if not isinstance(entry, dict):
            files_ok = False
            continue
        agent = str(entry.get("agent") or "")
        path = Path(str(entry.get("path") or ""))
        if not agent.startswith(TEAM_AGENT_PREFIX) or path.name != f"{agent}.md" or not path.is_file():
            files_ok = False
            break
        expected = str(entry.get("content_hash") or "")
        try:
            actual = hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        except (OSError, UnicodeDecodeError):
            files_ok = False
            break
        if not expected or actual != expected:
            files_ok = False
            break
    synced = bool(
        team_effective_status(team) == "approved"
        and metadata.get("content_hash") == team_design_hash(team)
        and generated
        and files_ok
    )
    return {
        "synced": synced,
        "synced_at": metadata.get("synced_at"),
        "content_hash": metadata.get("content_hash"),
        "agents": generated if isinstance(generated, list) else [],
        "agents_dir": str(agents_dir),
    }


def team_roles_payload(team: dict[str, Any]) -> list[dict[str, Any]]:
    sync = team_sync_state(team)
    generated = {
        str(entry.get("id")): entry
        for entry in sync.get("agents", [])
        if isinstance(entry, dict) and entry.get("id")
    }
    result: list[dict[str, Any]] = []
    for role in team.get("roles", []):
        role_id = str(role.get("id") or "")
        agent = team_agent_name(role)
        entry = generated.get(role_id) or {}
        result.append(
            {
                **role,
                "agent": agent,
                "agent_file": entry.get("path"),
                "agent_file_exists": bool(entry.get("path") and Path(str(entry["path"])).is_file()),
            }
        )
    return result


def team_summary(team: dict[str, Any]) -> dict[str, Any]:
    sync = team_sync_state(team)
    effective_status = team_effective_status(team)
    errors = team_validation_errors(team)
    if effective_status == "approved" and not sync.get("synced"):
        errors.append("生成 subagent 缺失、被修改或尚未同步，请重新运行 `edward team sync`")
    return {
        "exists": bool(team.get("_exists", True)),
        "name": team.get("name") or "",
        "objective": team.get("objective") or "",
        "status": team.get("status") or "draft",
        "effective_status": effective_status,
        "strategy": (team.get("orchestration") or {}).get("strategy") or "sequential",
        "role_count": len(team.get("roles") or []),
        "phase_count": len(team.get("workflow") or []),
        "approved_by": (team.get("approval") or {}).get("approved_by"),
        "approved_at": (team.get("approval") or {}).get("approved_at"),
        "approval_reference": (team.get("approval") or {}).get("reference"),
        "synced": bool(sync.get("synced")),
        "synced_at": sync.get("synced_at"),
        "errors": errors,
        "parse_error": team.get("_parse_error"),
    }


def team_payload() -> dict[str, Any]:
    team = load_team()
    return {
        "generated_at": iso(now()),
        "summary": team_summary(team),
        "protocol": {key: value for key, value in team.items() if not key.startswith("_")},
        "roles": team_roles_payload(team),
        "sync": team_sync_state(team),
    }


def team_prompt_summary() -> str:
    team = load_team()
    summary = team_summary(team)
    status = summary["effective_status"]
    if status == "missing":
        return (
            "【团队协议】team.yaml 不存在。项目初始化必须先设计团队编制，"
            "运行 `.opencode/bin/edward team init` 生成草案，完成角色/分工/工作流后再交人类评审。\n"
        )
    if status in {"invalid", "changed", "draft"}:
        labels = {
            "invalid": "解析失败或结构非法",
            "changed": "批准后设计已变更，需重新评审",
            "draft": "草案，尚未获得人类批准",
        }
        detail = "；".join(summary["errors"][:6]) if summary["errors"] else "尚未完成评审"
        return (
            f"【团队协议】当前状态：{labels.get(status, status)}。"
            "启动闸门未通过：禁止开展实质工作、禁止修改项目代码，也不要用通用 subagent 绕过。"
            f"先完善 `edward/execution/team.yaml` 并交人类评审。问题：{detail}\n"
        )
    if not summary["synced"]:
        return (
            "【团队协议】已获人类批准，但尚未同步到 opencode 或同步已过期。"
            "先运行 `.opencode/bin/edward team sync`，然后立即 "
            "`.opencode/bin/edward schedule --in 1m` 并收工；下一班次重新加载团队后才能开工。"
            "禁止在当前班次绕过团队直接执行。\n"
        )

    lines = [
        f"【团队协议】已批准并同步。团队：{summary['name']} · 策略 {summary['strategy']} · "
        f"角色 {summary['role_count']} · 同步于 {summary['synced_at']}。",
    ]
    for role in team.get("roles", []):
        responsibilities = "；".join(role.get("responsibilities") or [])
        lines.append(
            f"- {role.get('id')} | {role.get('title')} | subagent={team_agent_name(role)} | "
            f"责任：{responsibilities}"
        )
    for phase in team.get("workflow", []):
        lines.append(
            f"- 工作流 {phase.get('phase')}: {', '.join(phase.get('roles') or [])} — "
            f"{phase.get('description') or ''}"
        )
    rules = (team.get("orchestration") or {}).get("rules") or []
    if rules:
        lines.append("- 编排规则：" + "；".join(rules))
    lines.append(
        "调用纪律：一旦进入 WORK，每个工作项必须通过 task 工具调用协议中的 subagent"
        "（`subagent_type=edward-<role-id>`），派发时写清目标、输入、完成标准、验证方式；"
        "Edward 负责编排与验收，禁止绕过团队自己包办。只有初始化设计/评审阶段可以暂不派发。"
    )
    return "\n".join(lines) + "\n"


def render_team_agent(role: dict[str, Any], team: dict[str, Any]) -> str:
    description = f"Edward 团队角色 · {role.get('title')} — {role.get('description')}"
    description = " ".join(str(description).split())
    permission_keys = ["edit", "bash", "webfetch", "websearch", "task"]
    permissions = role.get("permissions") or TEAM_DEFAULT_PERMISSIONS
    permission_lines = []
    for key in permission_keys:
        action = permissions.get(key)
        if action:
            permission_lines.append(f'  {key}: "{action}"')
    frontmatter = [
        "---",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "mode: subagent",
        f"temperature: {float(role.get('temperature', 0.2))}",
    ]
    model = role.get("model")
    if model:
        frontmatter.append(f"model: {json.dumps(str(model), ensure_ascii=False)}")
    frontmatter.append("permission:")
    frontmatter.extend(permission_lines)
    frontmatter.append("---")

    responsibilities = role.get("responsibilities") or []
    deliverables = role.get("deliverables") or []
    body = [
        "",
        TEAM_AGENT_MARKER,
        f"你是 Edward 团队中的「{role.get('title')}」（role id: `{role.get('id')}`）。",
        "",
        f"团队：{team.get('name') or '(未命名)'}",
        f"团队目标：{team.get('objective') or '(未填写)'}",
        "",
        "## 角色说明",
        "",
        str(role.get("description") or ""),
        "",
        "## 你的责任",
        "",
    ]
    body.extend(f"- {item}" for item in responsibilities)
    if deliverables:
        body.extend(["", "## 交付物", ""])
        body.extend(f"- {item}" for item in deliverables)
    body.extend(
        [
            "",
            "## 协作纪律",
            "",
            "- 只处理角色职责范围内的任务；越界、依赖缺失或验收标准不清时，明确回报给 Edward。",
            "- 先读相关文件与团队协议 `edward/execution/team.yaml`，再动手。",
            "- 不修改 `edward/codex/`、`edward/execution/report-reply/` 和人类维护的 references。",
            "- 完成后必须回报：结论、改动文件、验证命令与结果、风险与待确认事项。",
            "- 本文件由 `edward team sync` 自动生成，禁止手改；团队协议变更后由 Edward 重新同步。",
        ]
    )
    if role.get("can_delegate"):
        body.append("- 协议允许你在必要时继续用 task 委派，但必须说明理由并汇总下级结果。")
    else:
        body.append("- 不要继续调用 task 委派；需要更多人手时回报 Edward 统一编排。")
    if role.get("prompt"):
        body.extend(["", "## 角色操作指引", "", str(role["prompt"])])
    return "\n".join(frontmatter + body).rstrip() + "\n"


def sync_team_agents(team: dict[str, Any]) -> dict[str, Any]:
    errors = team_validation_errors(team)
    if errors:
        raise ValueError("团队协议未通过校验：" + "；".join(errors))
    if team.get("status") != "approved":
        raise ValueError("团队协议尚未获得人类批准，不能同步 subagent")
    agents_dir = OPENCODE_DIR / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    generated: list[dict[str, Any]] = []
    keep_paths: set[Path] = set()
    for role in team.get("roles", []):
        agent = team_agent_name(role)
        path = agents_dir / f"{agent}.md"
        content = render_team_agent(role, team)
        write_text_atomic(path, content)
        keep_paths.add(path.resolve())
        generated.append(
            {
                "id": role.get("id"),
                "title": role.get("title"),
                "agent": agent,
                "path": str(path),
                "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
        )

    allowed_root = agents_dir.resolve()
    candidates = list(agents_dir.glob(f"{TEAM_AGENT_PREFIX}*.md"))
    previous = load_json(TEAM_SYNC_FILE, {})
    old_agents = previous.get("agents") if isinstance(previous, dict) else []
    if isinstance(old_agents, list):
        for entry in old_agents:
            if isinstance(entry, dict) and entry.get("path"):
                candidates.append(Path(str(entry["path"])))
    for path in candidates:
        try:
            resolved = path.resolve()
            resolved.relative_to(allowed_root)
        except (OSError, ValueError):
            continue
        if resolved in keep_paths or resolved.name == "edward.md":
            continue
        if not resolved.name.startswith(TEAM_AGENT_PREFIX) or not resolved.name.endswith(".md"):
            continue
        if resolved.is_file():
            resolved.unlink()

    metadata = {
        "version": 1,
        "synced_at": iso(now()),
        "content_hash": team_design_hash(team),
        "team_name": team.get("name"),
        "agents": generated,
    }
    write_json_atomic(TEAM_SYNC_FILE, metadata)
    log_event("team_sync", team=team.get("name"), agents=[entry["agent"] for entry in generated])
    return metadata


# ---------------------------------------------------------------------------
# Workspace init
# ---------------------------------------------------------------------------


def ensure_dirs() -> None:
    for path in (
        EXECUTION_DIR,
        REPORTS_DIR,
        REPLIES_DIR,
        DASHBOARD_DIR,
        DASHBOARD_DIR / "collectors",
        DASHBOARD_DATA_DIR,
        DASHBOARD_HISTORY_DIR,
        AUTOMATION_DIR,
        RESEARCH_DIR,
        EXPERIMENTS_DIR,
        EVOLUTION_DIR,
        EVOLUTION_BACKUP_DIR,
        CODEX_DIR,
        KNOWLEDGE_DIR / "domain",
        KNOWLEDGE_DIR / "references",
        KNOWLEDGE_DIR / "explorations",
        STATE_DIR,
        LOG_DIR,
        RUN_LOG_DIR,
        LOCK_DIR,
        PLATFORM_STATE_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def init_workspace(quiet: bool = False) -> dict[str, Any]:
    ensure_dirs()

    missing_templates = [key for key in TEMPLATE_FILES if not (TEMPLATES_DIR / key).exists()]
    if missing_templates:
        raise FileNotFoundError("缺少模板: " + ", ".join(missing_templates))

    created: list[str] = []
    skipped: list[str] = []

    for key, destination in ARTIFACT_MAP.items():
        source = TEMPLATES_DIR / key
        if destination.exists():
            skipped.append(str(destination.relative_to(PROJECT_ROOT)))
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        created.append(str(destination.relative_to(PROJECT_ROOT)))

    (REPORTS_DIR / ".gitkeep").touch()
    (REPLIES_DIR / ".gitkeep").touch()

    state_gitignore = STATE_DIR / ".gitignore"
    if not state_gitignore.exists():
        state_gitignore.write_text("*\n!.gitignore\n", encoding="utf-8")

    if not UI_CONFIG_FILE.exists():
        write_json_atomic(UI_CONFIG_FILE, default_ui_config())
        created.append(str(UI_CONFIG_FILE.relative_to(PROJECT_ROOT)))
    else:
        skipped.append(str(UI_CONFIG_FILE.relative_to(PROJECT_ROOT)))

    with state_lock():
        if not SCHEDULER_FILE.exists():
            data = default_scheduler()
            data["next_wake_at"] = iso(now())
            data["schedule_source"] = "default"
            save_scheduler(data)
            created.append(str(SCHEDULER_FILE.relative_to(PROJECT_ROOT)))
        else:
            skipped.append(str(SCHEDULER_FILE.relative_to(PROJECT_ROOT)))

    agent_file = OPENCODE_DIR / "agents" / "edward.md"
    if not agent_file.exists():
        raise FileNotFoundError(f"缺少 agent 定义: {agent_file}")

    result = {"created": created, "skipped": skipped, "root": str(PROJECT_ROOT)}
    if not quiet:
        if created:
            print("已创建:")
            for item in created:
                print(f"  + {item}")
        if skipped:
            print("已存在，跳过:")
            for item in skipped:
                print(f"  = {item}")
        print(f"\nEdward 工作区已就绪: {EDWARD_ROOT}")
        edward_bin = OPENCODE_DIR / "bin" / "edward"
        print(f"下一步: {edward_bin} serve")
        print(f"或后台运行: {edward_bin} serve --daemon")
    log_event("init", created=len(created), skipped=len(skipped))
    return result


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------


def scan_replies() -> dict[str, dict[str, Any]]:
    REPLIES_DIR.mkdir(parents=True, exist_ok=True)
    result: dict[str, dict[str, Any]] = {}
    for path in sorted(REPLIES_DIR.glob("*.md")):
        if path.name.startswith("."):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        result[path.name] = {
            "name": path.name,
            "path": str(path),
            "fingerprint": f"{stat.st_mtime_ns}:{stat.st_size}",
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
        }
    return result


class ReplyWatcher:
    """Debounce report-reply edits so a half-written file never wakes Edward."""

    def __init__(self) -> None:
        self.candidates: dict[str, dict[str, Any]] = {}

    def poll(self, seen: dict[str, str]) -> list[dict[str, Any]]:
        current = scan_replies()
        now_monotonic = time.monotonic()
        ready: list[dict[str, Any]] = []

        for name in list(self.candidates):
            if name not in current or seen.get(name) == current[name]["fingerprint"]:
                self.candidates.pop(name, None)

        for name, info in current.items():
            if seen.get(name) == info["fingerprint"]:
                self.candidates.pop(name, None)
                continue
            candidate = self.candidates.get(name)
            if candidate is None or candidate["fingerprint"] != info["fingerprint"]:
                self.candidates[name] = {
                    "fingerprint": info["fingerprint"],
                    "since": now_monotonic,
                    "info": info,
                }
            elif now_monotonic - candidate["since"] >= REPLY_DEBOUNCE_SECONDS:
                ready.append(info)

        return ready


def mark_replies_seen(infos: list[dict[str, Any]]) -> None:
    if not infos:
        return

    def mutate(data: dict[str, Any]) -> None:
        seen = data.setdefault("seen_replies", {})
        for info in infos:
            seen[info["name"]] = info["fingerprint"]
        existing = set(scan_replies())
        data["seen_replies"] = {name: value for name, value in seen.items() if name in existing}

    update_scheduler(mutate)


# ---------------------------------------------------------------------------
# Dashboard / metrics
# ---------------------------------------------------------------------------


def load_metrics_config() -> dict[str, Any]:
    data = load_json(METRICS_FILE, {})
    if not isinstance(data, dict):
        return {"version": 1, "metrics": []}
    if not isinstance(data.get("metrics"), list):
        data["metrics"] = []
    return data


def parse_collector_output(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise ValueError("采集脚本没有输出")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("采集脚本输出不是 JSON 对象")
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"采集脚本输出 JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("采集脚本必须输出一个 JSON 对象")
    return payload


def normalize_number(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError("value 必须是数字")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("%", "")
        return float(cleaned)
    raise ValueError(f"无法解析 value: {value!r}")


def run_collector(metric: dict[str, Any]) -> dict[str, Any]:
    metric_id = str(metric.get("id") or "").strip()
    if not metric_id:
        raise ValueError("指标缺少 id")
    command = str(metric.get("collector") or "").strip()
    if not command:
        raise ValueError("指标缺少 collector 命令")

    timeout = int(metric.get("timeout_seconds") or 60)
    argv = shlex.split(command)
    if not argv:
        raise ValueError("collector 命令为空")

    env = os.environ.copy()
    metric_env = metric.get("env")
    if isinstance(metric_env, dict):
        env.update({str(key): str(value) for key, value in metric_env.items()})

    completed = subprocess.run(
        argv,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    if completed.returncode != 0:
        stderr = (completed.stderr or completed.stdout or "").strip()
        tail = "\n".join(stderr.splitlines()[-4:])
        raise RuntimeError(f"collector exit={completed.returncode}: {tail}")

    payload = parse_collector_output(completed.stdout)
    value = normalize_number(payload.get("value"))
    reported_id = str(payload.get("id") or metric_id)
    if reported_id != metric_id:
        raise ValueError(f"collector 返回 id={reported_id!r}，与配置 id={metric_id!r} 不一致")

    return {
        "id": metric_id,
        "value": value,
        "unit": payload.get("unit", metric.get("unit")),
        "source": payload.get("source", metric.get("source")),
        "observed_at": payload.get("observed_at") or iso(now()),
        "meta": payload.get("meta") or {},
        "status": "ok",
        "error": None,
        "stale": False,
        "collected_at": iso(now()),
    }


def metric_status(record: dict[str, Any]) -> str:
    if record.get("status") == "error":
        return "异常"
    value = record.get("value")
    target = record.get("target")
    if value is None:
        return "无数据"
    if target is None:
        return "—"
    try:
        value_number = float(value)
        target_number = float(target)
    except (TypeError, ValueError):
        return "—"
    direction = str(record.get("direction") or "up").lower()
    achieved = value_number >= target_number if direction == "up" else value_number <= target_number
    return "达标" if achieved else "进行中"


def format_number(value: Any) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.2f}"


def render_dashboard(latest: dict[str, Any] | None = None) -> Path:
    if latest is None:
        latest = load_json(DASHBOARD_LATEST_FILE, {})
    if not isinstance(latest, dict):
        latest = {}
    config = load_metrics_config()
    configured = [item for item in config.get("metrics", []) if isinstance(item, dict) and item.get("id")]
    config_by_id = {str(item["id"]): item for item in configured}
    metrics = latest.get("metrics", {})
    if not isinstance(metrics, dict):
        metrics = {}
    health = latest.get("health", {})
    if not isinstance(health, dict):
        health = {}
    updated_at = latest.get("updated_at")

    lines = [
        "# Dashboard",
        "",
        "> 由固定采集脚本生成。查数字：`cat edward/execution/dashboard/data/latest.json`；",
        "> 刷新：`.opencode/bin/edward collect`。",
        "",
        f"- 更新时间：{updated_at or '尚未采集'}",
        f"- 采集状态：ok={health.get('ok', 0)} / failed={health.get('failed', 0)} / skipped={health.get('skipped', 0)}",
        "",
        "## 指标",
        "",
    ]

    ordered_ids: list[str] = []
    for item in configured:
        metric_id = str(item["id"])
        if metric_id not in ordered_ids:
            ordered_ids.append(metric_id)
    for metric_id in metrics:
        if metric_id not in ordered_ids:
            ordered_ids.append(metric_id)

    if not ordered_ids:
        lines.extend(
            [
                "尚未配置指标。",
                "",
                "1. 编辑 `edward/execution/dashboard/metrics.json`。",
                "2. 在 `edward/execution/dashboard/collectors/` 写固定采集脚本。",
                "3. 运行 `.opencode/bin/edward collect`。",
            ]
        )
    else:
        lines.append("| 指标 | 当前值 | 目标 | 状态 | 来源 | 观测时间 |")
        lines.append("|---|---:|---:|---|---|---|")
        for metric_id in ordered_ids:
            record = metrics.get(metric_id, {})
            config_item = config_by_id.get(metric_id, {})
            name = record.get("name") or config_item.get("name") or metric_id
            unit = record.get("unit") or config_item.get("unit") or ""
            target = record.get("target", config_item.get("target"))
            value_text = format_number(record.get("value"))
            if record.get("value") is not None and unit:
                value_text = f"{value_text} {unit}"
            target_text = format_number(target)
            if target is not None and unit:
                target_text = f"{target_text} {unit}"
            source = str(record.get("source") or config_item.get("source") or "").replace("|", "\\|")
            if not record:
                status = "未启用" if not config_item.get("enabled", True) else "无数据"
            else:
                status = metric_status(record)
            lines.append(
                f"| {name} | {value_text} | {target_text} | {status} | {source or '—'} | {record.get('observed_at') or '—'} |"
            )

        errors = [(metric_id, metrics[metric_id]) for metric_id in ordered_ids if metrics.get(metric_id, {}).get("status") == "error"]
        if errors:
            lines.extend(["", "## 采集异常", "", "| 指标 | 错误 |", "|---|---|"])
            for metric_id, record in errors:
                lines.append(f"| {metric_id} | {str(record.get('error') or '').replace('|', '\\|')} |")

    lines.extend(
        [
            "",
            "## 查询入口",
            "",
            "- 机器可读最新值：`edward/execution/dashboard/data/latest.json`",
            "- 历史快照：`edward/execution/dashboard/data/history/`",
            "- 指标定义：`edward/execution/dashboard/metrics.json`",
            "- 固定采集脚本：`edward/execution/dashboard/collectors/`",
        ]
    )

    DASHBOARD_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return DASHBOARD_FILE


def collect_metrics(only: str | None = None, quiet: bool = False, render: bool = True) -> dict[str, Any]:
    config = load_metrics_config()
    metrics_config = [item for item in config.get("metrics", []) if isinstance(item, dict) and item.get("id")]
    previous = load_json(DASHBOARD_LATEST_FILE, {})
    previous_metrics = previous.get("metrics", {}) if isinstance(previous, dict) else {}

    latest: dict[str, Any] = {
        "updated_at": iso(now()),
        "metrics": {},
        "health": {"ok": 0, "failed": 0, "skipped": 0},
    }

    selected = [item for item in metrics_config if str(item.get("id")) == only] if only else metrics_config
    selected_ids = {str(item["id"]) for item in selected}

    for item in metrics_config:
        metric_id = str(item["id"])
        if only and metric_id not in selected_ids:
            if metric_id in previous_metrics:
                latest["metrics"][metric_id] = previous_metrics[metric_id]
            continue
        if not item.get("enabled", True):
            latest["health"]["skipped"] += 1
            if metric_id in previous_metrics:
                latest["metrics"][metric_id] = previous_metrics[metric_id]
            continue

        try:
            record = run_collector(item)
            record["name"] = item.get("name") or metric_id
            record["target"] = item.get("target")
            record["direction"] = item.get("direction", "up")
            if record.get("unit") is None:
                record["unit"] = item.get("unit")
            latest["health"]["ok"] += 1
        except Exception as exc:  # noqa: BLE001 - one bad collector must not stop the rest
            old = previous_metrics.get(metric_id, {})
            record = {
                "id": metric_id,
                "name": item.get("name") or metric_id,
                "value": old.get("value"),
                "unit": item.get("unit"),
                "target": item.get("target"),
                "direction": item.get("direction", "up"),
                "source": item.get("source"),
                "observed_at": old.get("observed_at"),
                "status": "error",
                "error": str(exc),
                "stale": bool(old),
                "collected_at": iso(now()),
            }
            latest["health"]["failed"] += 1
        latest["metrics"][metric_id] = record

    DASHBOARD_DATA_DIR.mkdir(parents=True, exist_ok=True)
    DASHBOARD_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    write_json_atomic(DASHBOARD_LATEST_FILE, latest)
    history_name = now().strftime("%Y-%m-%dT%H-%M-%S") + ".json"
    write_json_atomic(DASHBOARD_HISTORY_DIR / history_name, latest)
    if render:
        render_dashboard(latest)

    log_event(
        "collect",
        ok=latest["health"]["ok"],
        failed=latest["health"]["failed"],
        skipped=latest["health"]["skipped"],
    )

    if not quiet:
        print(f"看板已刷新: {DASHBOARD_FILE}")
        print(f"指标: ok={latest['health']['ok']} failed={latest['health']['failed']} skipped={latest['health']['skipped']}")
        if latest["health"]["failed"]:
            for metric_id, record in latest["metrics"].items():
                if record.get("status") == "error":
                    print(f"  - {metric_id}: {record.get('error')}", file=sys.stderr)

    return latest


# ---------------------------------------------------------------------------
# Agent runner
# ---------------------------------------------------------------------------


def next_run_id() -> str:
    base = now().strftime("%Y-%m-%dT%H-%M-%S")
    candidate = base
    index = 2
    while (REPORTS_DIR / f"{candidate}.md").exists() or (RUN_LOG_DIR / f"{candidate}.log").exists():
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def build_prompt(
    reason: str,
    reply_paths: list[str],
    scheduler_data: dict[str, Any],
    doc_edits: list[dict[str, Any]] | None = None,
) -> str:
    if reason == "reply" and reply_paths:
        reply_text = "\n".join(f"- {path}" for path in reply_paths)
        intro = (
            "上班。本次是人类 report-reply 唤醒。\n"
            "请先读取以下回复文件，再按 .opencode/agents/edward.md 的流程推进：\n"
            f"{reply_text}\n"
        )
    elif reason == "retry":
        intro = "上班。上一次运行失败，本次是重试。请先检查 .opencode/state/logs/ 的失败原因，再继续。\n"
    elif reason == "manual":
        intro = "上班。本次是人工手动触发。\n"
    else:
        intro = "上班。本次是定时唤醒。\n"

    intro += (
        "\n请读取 edward/codex/index.md、goal.md、plan.md、"
        "edward/execution/team.yaml、current_state.md、edward/execution/todos.json、"
        "notebook.md、相关 knowledge、edward/execution/initiatives.md、"
        "edward/execution/research/README.md、"
        "edward/execution/experiments/README.md、edward/execution/evolution/README.md、"
        "edward/execution/evolution/proposals.md、edward/execution/evolution/changelog.md"
        " 和最近一份 report，判断当前阶段并推进本班次工作。\n"
        "\n"
        + team_prompt_summary()
        + "\n"
        + todo_prompt_summary()
        + "\n收工前必须完成：\n"
        "1. 更新 edward/execution/current_state.md（自然语言，不要写调度解析格式）。\n"
        "2. 更新 edward/execution/todos.json：完成项 done、进行项 in_progress、新增需求登记，"
        "状态变更统一通过 CLI 写入，避免手改 JSON 造成损坏。\n"
        "3. 写 edward/execution/reports/<EDWARD_RUN_ID>.md，包含进度、完成情况、调研与实验摘要、阻塞项、待决策项。\n"
        "4. 核对团队协议：若本次批准或修改了 team.yaml，运行 `edward team approve` / `edward team sync`，"
        "并安排下一班次重新加载团队；未通过启动闸门时不得开展实质工作。\n"
        "5. 用 python3 .opencode/scripts/edward.py schedule --in <时长> 或 --at <时间> 声明下次唤醒；"
        "这是硬性班次契约，必须显式声明，不得依赖调度器默认值。"
        "若待办最早截止早于默认唤醒，优先按待办截止时间安排。\n"
        "6. 如果目标达成，使用独立 final-report 模板写 reports/final-<EDWARD_RUN_ID>.md，并等待人类在 report-reply 验收。\n"
        "7. 自我迭代（RSI）：按下方自检要求维护 edward/execution/evolution/proposals.md 与 changelog.md；"
        "本班次若为自我迭代复盘班次，收工前运行 `edward evolution done` 登记完成并按需更新 `edward evolution metrics`。\n"
    )

    daemon_line = daemon_alive_for_prompt()
    if not daemon_snapshot()["running"]:
        daemon_line += (
            " 本班次收工前必须启动守护进程：`edward serve --daemon`，"
            "否则下一班无人唤醒、数据不会自动刷新。"
        )
    elif daemon_snapshot().get("stale"):
        daemon_line += " 建议重启守护进程：`edward stop && edward serve --daemon`。"

    try:
        todo_stats = todo_summary(load_todos())
    except Exception:  # noqa: BLE001 - prompt must still build
        todo_stats = {}

    guard_lines = ["\n【上工自检 · 强制】"]
    guard_lines.append(f"- 守护进程：{daemon_line}")
    guard_lines.append(
        "- 数据自动刷新：守护进程按 collect_interval_minutes 自动采集，"
        "上工先看 dashboard/data/latest.json 是否新鲜，失败项必须在本班次修。"
    )
    guard_lines.append(
        "- 举措论证（强制）：确认人类想做什么与目标后，禁止拍脑袋/编造举措或方案；"
        "必须先做自有知识+内部数据+外部调研（竞品/学术/官方文档/趋势），给出至少 3 个备选方案+不做基线，"
        "按 KPI 影响/证据等级/成本/风险/回滚/依赖冷静评估，写入 edward/execution/initiatives.md 并交人类评审；"
        "没有证据与验证计划不得进入实施，目标/约束/关键事实变化要重新论证。"
    )
    guard_lines.append(
        "- 自主调研与迭代（强制）：先查自有知识（knowledge / notebook / research / experiments），"
        "信息不足或需要最新外部信息时主动 websearch/webfetch（竞品分析、学术研究、官方文档、行业趋势），"
        "把发现转成绑定 KPI 的假设与实验并记录来源/日期/置信度；未达标不得宣称完成，"
        "同一路线连续失败 2 次必须换手段/备选路线，持续迭代直到目标达成或升级人类决策。"
    )
    evolution = evolution_state(scheduler_data)
    try:
        self_metrics_line = self_metrics_summary(compute_self_metrics(save=False))
    except Exception:  # noqa: BLE001 - metrics must not break prompt building
        self_metrics_line = None
    if self_metrics_line:
        guard_lines.append(f"- 自身KPI快照：{self_metrics_line}")
    guard_lines.append(
        "- 自我迭代 RSI（强制）：定期复盘自身表现并安全改进自己：`edward evolution metrics` 看自身KPI → "
        "在 edward/execution/evolution/proposals.md 写清证据/基线/目标/单变量改动/风险回滚 → "
        "受保护自身资源（agents/edward.md、templates、skills、scripts/edward.py）改动必须先获人类批准并 "
        "`edward evolution snapshot` → 实施 → `edward evolution verify` 必须通过 → canary 观察 2-3 班 → "
        "有效则写 changelog 推广，无效则 `edward evolution rollback` 并记录教训；禁止无指标/凭感觉改自己。"
    )
    if evolution["due"]:
        guard_lines.append(
            f"- 本班次自我迭代复盘到期（已 {evolution['shifts_since']}/{evolution['interval_shifts']} 班）："
            "必须读 evolution/README.md、proposals.md、changelog.md 与 self-metrics.json，"
            "找出一个影响目标达成的自身瓶颈，至少产出/更新一条提案并执行安全流程（未获人类批准的受保护改动先走审批）；"
            "收工前运行 `edward evolution done`。"
        )
    missing_ledgers = [
        name
        for name, path in (
            ("edward/execution/initiatives.md", EXECUTION_DIR / "initiatives.md"),
            ("edward/execution/research/README.md", RESEARCH_DIR / "README.md"),
            ("edward/execution/experiments/README.md", EXPERIMENTS_DIR / "README.md"),
            ("edward/execution/evolution/README.md", EVOLUTION_DIR / "README.md"),
            ("edward/execution/evolution/proposals.md", EVOLUTION_DIR / "proposals.md"),
            ("edward/execution/evolution/changelog.md", EVOLUTION_DIR / "changelog.md"),
        )
        if not path.exists()
    ]
    if missing_ledgers:
        guard_lines.append(
            "- 台账补齐：缺少 "
            + "、".join(missing_ledgers)
            + "，本班次先复制 .opencode/templates/execution/ 下对应模板初始化，再继续调研与实验。"
        )
    overdue = int(todo_stats.get("overdue", 0) or 0)
    if overdue:
        guard_lines.append(
            f"- 逾期计划：当前有 {overdue} 项已逾期，属于 P0，必须本班次优先处理或重排并更新 due_at，禁止继续放任逾期。"
        )
    else:
        guard_lines.append("- 逾期计划：0 项。继续保持，不允许新增逾期。")
    streak = int(scheduler_data.get("schedule_missing_streak", 0) or 0)
    if streak:
        guard_lines.append(
            f"- 班次契约：上一班次未指定下次上班时间（连续 {streak} 次违规）。"
            "本次务必在收工前调用 `edward schedule`，否则会被短间隔强制唤醒。"
        )
    guard_lines.append(
        "- 计划主动执行：收工前确认下一次唤醒不晚于最早未完成待办的 due_at；"
        "逾期项要么完成、要么改期并说明原因。"
    )
    intro += "\n".join(guard_lines) + "\n"

    if reason == "interval" and scheduler_data.get("schedule_source") == "default":
        intro += (
            "\n【提示】未设置上班时间间隔。调度器本次使用了默认 6h 兜底。"
            "请在收工前务必调用 edward.py schedule 设置下一次唤醒。\n"
        )

    if doc_edits:
        lines = ["\n【人类编辑提醒】以下文档在上一班次后被人类在 UI 中修改，请先复核再推进本班次工作："]
        for entry in doc_edits:
            lines.append(f"- {entry.get('ts') or '—'} · {entry.get('path') or '—'}")
        lines.append(
            "复核后再判断是否需要更新 plan / current_state，并在本班次 report 中说明处理结果。\n"
        )
        intro += "\n".join(lines)

    return intro


def run_agent(
    reason: str,
    reply_paths: list[str] | None = None,
    dry_run: bool = False,
) -> RunResult:
    reply_paths = reply_paths or []
    run_id = next_run_id()
    started = now()
    log_path = RUN_LOG_DIR / f"{run_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # 上工第一件事：检测守护进程是否还活着（它负责下一次唤醒和自动刷新）。
    daemon_state = daemon_snapshot()
    log_event(
        "run_daemon_check",
        run_id=run_id,
        running=bool(daemon_state.get("running")),
        stale=bool(daemon_state.get("stale")),
        pid=daemon_state.get("pid"),
    )
    if not daemon_state.get("running"):
        print(
            "[edward] 警告：守护进程未运行，本班次收工后不会再被自动唤醒。"
            "本班次内请运行 `edward serve --daemon`。",
            file=sys.stderr,
        )

    if not dry_run and os.environ.get("EDWARD_SKIP_COLLECT", "0") != "1":
        try:
            with file_lock(COLLECT_LOCK_FILE, blocking=False):
                collect_metrics(quiet=True)
        except LockBusy:
            log_event("collect_before_run_skipped", reason="busy")
        except Exception as exc:  # noqa: BLE001 - stale dashboard must not block the shift
            log_event("collect_before_run_error", error=str(exc))
            print(f"[edward] 看板采集失败，继续上班: {exc}", file=sys.stderr)

    scheduler_data = load_scheduler()
    doc_edits = pending_doc_edits()
    prompt = build_prompt(reason, reply_paths, scheduler_data, doc_edits=doc_edits)

    opencode_bin = os.environ.get("EDWARD_OPENCODE_BIN", "opencode")
    command = [opencode_bin, "run", "--agent", "edward"]
    if os.environ.get("EDWARD_OPENCODE_AUTO", "1") != "0":
        command.append("--auto")
    command.append(prompt)

    env = os.environ.copy()
    env.update(
        {
            "EDWARD_RUN_ID": run_id,
            "EDWARD_WAKE_REASON": reason,
            "EDWARD_REPLY_FILES": "\n".join(reply_paths),
            "EDWARD_PROJECT_ROOT": str(PROJECT_ROOT),
            "EDWARD_SCHEDULER": str(SCHEDULER_FILE),
            "EDWARD_EXECUTION_DIR": str(EXECUTION_DIR),
            "EDWARD_AUTOMATION_DIR": str(AUTOMATION_DIR),
            "EDWARD_RESEARCH_DIR": str(RESEARCH_DIR),
            "EDWARD_EXPERIMENTS_DIR": str(EXPERIMENTS_DIR),
            "EDWARD_EVOLUTION_DIR": str(EVOLUTION_DIR),
            "EDWARD_SELF_METRICS_FILE": str(SELF_METRICS_FILE),
            "EDWARD_TOOLS_DIR": str(TOOLS_DIR),
            "EDWARD_TEAM_FILE": str(TEAM_FILE),
            "EDWARD_TEAM_STATUS": team_effective_status(load_team()),
            "EDWARD_DAEMON_ALIVE": "1" if daemon_state.get("running") else "0",
            "EDWARD_DAEMON_PID": str(daemon_state.get("pid") or ""),
        }
    )

    header = (
        f"run_id: {run_id}\n"
        f"reason: {reason}\n"
        f"started_at: {iso(started)}\n"
        f"project_root: {PROJECT_ROOT}\n"
        f"cwd: {PROJECT_ROOT}\n"
        f"command: {' '.join(command[:-1])} <prompt>\n"
        f"reply_files: {reply_paths}\n"
        f"dry_run: {dry_run}\n"
        "\n--- prompt ---\n"
        f"{prompt}\n"
        "--- output ---\n"
    )

    if dry_run:
        log_path.write_text(header + "[dry-run] opencode 未执行\n", encoding="utf-8")
        print(f"[edward] dry-run {run_id} ({reason})")
        print(f"[edward] log: {log_path}")
        return RunResult(
            run_id=run_id,
            reason=reason,
            started_at=iso(started),
            finished_at=iso(now()),
            exit_code=0,
            success=True,
            log_path=str(log_path),
            dry_run=True,
        )

    if shutil.which(opencode_bin) is None:
        log_path.write_text(header + f"错误: 找不到 opencode 可执行文件 {opencode_bin!r}\n", encoding="utf-8")
        print(f"[edward] 找不到 opencode: {opencode_bin}", file=sys.stderr)
        return RunResult(
            run_id=run_id,
            reason=reason,
            started_at=iso(started),
            finished_at=iso(now()),
            exit_code=127,
            success=False,
            log_path=str(log_path),
        )

    timeout_value = os.environ.get("EDWARD_RUN_TIMEOUT", "0").strip()
    timeout = int(timeout_value) if timeout_value.isdigit() and int(timeout_value) > 0 else None
    print(f"[edward] run {run_id} ({reason}) ...")
    log_event("run_start", run_id=run_id, reason=reason, reply_files=reply_paths)

    try:
        with run_lock(blocking=False):
            completed = subprocess.run(
                command,
                cwd=str(PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
    except LockBusy:
        message = "另一个 Edward 班次正在运行，跳过本次触发。\n"
        log_path.write_text(header + message, encoding="utf-8")
        print(f"[edward] {message.strip()}", file=sys.stderr)
        return RunResult(
            run_id=run_id,
            reason=reason,
            started_at=iso(started),
            finished_at=iso(now()),
            exit_code=-1,
            success=False,
            log_path=str(log_path),
        )
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or "") + "\n" + (exc.stderr or "")
        log_path.write_text(header + output + f"\n超时: {timeout}s\n", encoding="utf-8")
        print(f"[edward] run {run_id} 超时", file=sys.stderr)
        return RunResult(
            run_id=run_id,
            reason=reason,
            started_at=iso(started),
            finished_at=iso(now()),
            exit_code=124,
            success=False,
            log_path=str(log_path),
        )
    except Exception as exc:  # noqa: BLE001 - the service must keep running
        log_path.write_text(header + f"运行异常: {exc}\n", encoding="utf-8")
        print(f"[edward] run {run_id} 异常: {exc}", file=sys.stderr)
        return RunResult(
            run_id=run_id,
            reason=reason,
            started_at=iso(started),
            finished_at=iso(now()),
            exit_code=1,
            success=False,
            log_path=str(log_path),
        )

    if doc_edits:
        try:
            consume_doc_edits([str(entry.get("id") or "") for entry in doc_edits], run_id)
        except Exception as exc:  # noqa: BLE001 - a notice failure must not break the shift
            log_event("doc_edits_consume_error", run_id=run_id, error=str(exc))

    output = header + (completed.stdout or "")
    if completed.stderr:
        output += "\n--- stderr ---\n" + completed.stderr
    output += f"\n--- exit: {completed.returncode} ---\n"
    log_path.write_text(output, encoding="utf-8")
    log_event("run_end", run_id=run_id, reason=reason, exit_code=completed.returncode)

    success = completed.returncode == 0
    print(f"[edward] run {run_id} exit={completed.returncode}")
    print(f"[edward] log: {log_path}")
    if not success:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-8:]
        if tail:
            print("[edward] 失败摘要:", file=sys.stderr)
            for line in tail:
                print(f"  {line}", file=sys.stderr)

    return RunResult(
        run_id=run_id,
        reason=reason,
        started_at=iso(started),
        finished_at=iso(now()),
        exit_code=completed.returncode,
        success=success,
        log_path=str(log_path),
    )


def apply_run_result(result: RunResult, revision_before: int) -> None:
    """Persist run outcome, enforce the shift contract, and guard against overdue plans."""

    def mutate(data: dict[str, Any]) -> None:
        data["last_run_id"] = result.run_id
        data["last_run_started_at"] = result.started_at
        data["last_run_finished_at"] = result.finished_at
        data["last_run_exit"] = result.exit_code
        data["last_wake_reason"] = result.reason

        last_evolution = parse_datetime(data.get("last_evolution_at"))
        run_started = parse_datetime(result.started_at)
        if last_evolution is not None and run_started is not None and last_evolution >= run_started:
            data["shifts_since_evolution"] = 0
        else:
            data["shifts_since_evolution"] = int(data.get("shifts_since_evolution", 0) or 0) + 1

        revision_after = int(data.get("schedule_revision", 0))
        scheduled = revision_after != revision_before
        retry_at: datetime | None = None
        guard_note = None

        if scheduled:
            data["schedule_missing_streak"] = 0
            candidate = parse_datetime(data.get("next_wake_at"))
            if candidate is None:
                candidate = now() + timedelta(
                    minutes=int(data.get("default_interval_minutes", DEFAULT_INTERVAL_MINUTES))
                )
            if not result.success:
                retry_at = now() + timedelta(minutes=FAILURE_BACKOFF_MINUTES)
                if candidate is None or retry_at < candidate:
                    candidate = retry_at
        else:
            streak = int(data.get("schedule_missing_streak", 0)) + 1
            data["schedule_missing_streak"] = streak
            candidate = now() + timedelta(minutes=SCHEDULE_MISSING_MINUTES)
            data["schedule_source"] = "missing-enforced"
            data["schedule_revision"] = revision_before + 1
            if not result.success:
                retry_at = now() + timedelta(minutes=FAILURE_BACKOFF_MINUTES)
                if retry_at < candidate:
                    candidate = retry_at
            log_event(
                "schedule_missing",
                run_id=result.run_id,
                reason=result.reason,
                streak=streak,
            )

        # 计划不允许逾期：下一次唤醒必须不晚于最早未完成待办的截止时间。
        if os.environ.get("EDWARD_TODO_GUARD", "1") != "0":
            earliest = earliest_open_todo_due()
            if earliest is not None:
                if earliest <= now():
                    failed = int(data.get("todo_guard_streak", 0))
                    wait_minutes = min(
                        TODO_OVERDUE_WAKE_MAX_MINUTES,
                        TODO_OVERDUE_WAKE_MINUTES * (2 ** min(failed, 4)),
                    )
                    data["todo_guard_streak"] = failed + 1
                    guarded = now() + timedelta(minutes=wait_minutes)
                else:
                    data["todo_guard_streak"] = 0
                    guarded = earliest - timedelta(minutes=TODO_GUARD_BUFFER_MINUTES)
                    floored = now() + timedelta(minutes=1)
                    if guarded < floored:
                        guarded = floored
                if candidate is None or guarded < candidate:
                    candidate = guarded
                    guard_note = "todo-due"
            else:
                data["todo_guard_streak"] = 0

        data["next_wake_at"] = iso(candidate)
        data["schedule_guard"] = guard_note
        data["retry_at"] = iso(retry_at) if retry_at else None

    update_scheduler(mutate)


# ---------------------------------------------------------------------------
# Todo commands
# ---------------------------------------------------------------------------


def print_todo_line(todo: dict[str, Any]) -> None:
    status = TODO_STATUS_LABELS.get(str(todo.get("status")), str(todo.get("status") or "—"))
    priority = TODO_PRIORITY_LABELS.get(str(todo.get("priority")), str(todo.get("priority") or "—"))
    due = todo.get("due_at") or "无截止"
    due_text = todo_due_text(todo) if todo.get("due_at") and todo_is_open(todo) else ""
    suffix = f"（{due_text}）" if due_text else ""
    print(
        f"{todo.get('id')}  [{status}/{priority}]  {todo.get('title')}\n"
        f"    due={due}{suffix} source={todo.get('source') or '—'} "
        f"created={todo.get('created_at') or '—'} updated={todo.get('updated_at') or '—'}"
        + (f" completed={todo.get('completed_at')}" if todo.get("completed_at") else "")
    )
    description = str(todo.get("description") or "").strip()
    if description:
        print(f"    desc: {description}")
    notes = str(todo.get("notes") or "").strip()
    if notes:
        print(f"    notes: {notes}")
    tags = todo.get("tags") or []
    if tags:
        print(f"    tags: {', '.join(str(tag) for tag in tags)}")


def todo_cli_payload(data: dict[str, Any], items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    selected = items if items is not None else data.get("todos", [])
    return {"summary": todo_summary(data), "todos": selected}


def cmd_todo_list(args: argparse.Namespace) -> int:
    data = load_todos()
    items = data.get("todos", [])
    if args.status:
        selected = sorted((todo for todo in items if todo.get("status") == args.status), key=todo_sort_key)
    elif args.all:
        selected = sorted(items, key=todo_sort_key)
    else:
        selected = sorted((todo for todo in items if todo_is_open(todo)), key=todo_sort_key)

    if args.json:
        print(json.dumps(todo_cli_payload(data, selected), ensure_ascii=False, indent=2))
        return 0

    summary = todo_summary(data)
    print(
        f"待办：未完成 {summary['open']}（逾期 {summary['overdue']}，今日 {summary['today']}，"
        f"7 天内 {summary['soon']}），已完成 {summary['completed']}，已取消 {summary['cancelled']}。"
    )
    if summary.get("next_due_at"):
        print(f"最近截止：{summary['next_due_at']}（{summary['next_due_text']}）")
    if not selected:
        print("没有匹配的待办。")
        return 0
    print("")
    for todo in selected:
        print_todo_line(todo)
        print("")
    return 0


def cmd_todo_add(args: argparse.Namespace) -> int:
    try:
        due_at = parse_todo_due(args.due)
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2
    try:
        data, todo = mutate_todos(
            lambda current: create_todo(
                current,
                title=args.title,
                description=args.description or "",
                due_at=due_at,
                priority=args.priority,
                source=args.source,
                tags=args.tag or [],
                notes=args.notes or "",
            )
        )
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"summary": todo_summary(data), "todo": todo}, ensure_ascii=False, indent=2))
    else:
        print("已创建待办：")
        print_todo_line(todo)
    log_event("todo_add", todo_id=todo["id"], title=todo["title"], due_at=todo.get("due_at"))
    return 0


def cmd_todo_update(args: argparse.Namespace) -> int:
    try:
        due_value = parse_todo_due(args.due) if args.due is not None else None
        completed_at = parse_todo_time(args.completed_at) if args.completed_at else None
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2

    changed_fields = [
        args.title,
        args.description,
        args.notes,
        args.due,
        args.priority,
        args.status,
        args.source,
        args.add_tag,
        args.remove_tag,
        args.completed_at,
    ]
    if not any(value not in (None, []) for value in changed_fields):
        print("[edward] 没有指定要更新的字段，使用 --help 查看可用参数。", file=sys.stderr)
        return 2

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        todo = find_todo(current, args.todo_id)
        timestamp = iso(now())
        if args.title is not None:
            title = _clean_text(args.title)
            if not title:
                raise ValueError("待办标题不能为空")
            todo["title"] = title
        if args.description is not None:
            todo["description"] = _clean_text(args.description)
        if args.notes is not None:
            todo["notes"] = _clean_text(args.notes)
        if args.due is not None:
            todo["due_at"] = due_value
        if args.priority is not None:
            todo["priority"] = args.priority
        if args.source is not None:
            todo["source"] = args.source
        if args.add_tag:
            existing = {str(tag).lower() for tag in todo.get("tags", [])}
            for tag in args.add_tag:
                cleaned = _clean_text(tag)
                if cleaned and cleaned.lower() not in existing:
                    todo.setdefault("tags", []).append(cleaned)
                    existing.add(cleaned.lower())
        if args.remove_tag:
            removing = {_clean_text(tag).lower() for tag in args.remove_tag if _clean_text(tag)}
            todo["tags"] = [tag for tag in todo.get("tags", []) if str(tag).lower() not in removing]
        if args.status is not None:
            update_todo_status(todo, args.status, at=completed_at)
        elif completed_at is not None:
            todo["completed_at"] = completed_at
        todo["updated_at"] = timestamp
        return todo

    try:
        data, todo = mutate_todos(mutate)
    except KeyError:
        print(f"[edward] 找不到待办: {args.todo_id}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"summary": todo_summary(data), "todo": todo}, ensure_ascii=False, indent=2))
    else:
        print("已更新待办：")
        print_todo_line(todo)
    log_event("todo_update", todo_id=todo["id"], status=todo.get("status"))
    return 0


def cmd_todo_status_change(args: argparse.Namespace) -> int:
    target_status = getattr(args, "target_status")
    try:
        at = parse_todo_time(getattr(args, "at", None))
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2

    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        todo = find_todo(current, args.todo_id)
        update_todo_status(todo, target_status, at=at)
        return todo

    try:
        data, todo = mutate_todos(mutate)
    except KeyError:
        print(f"[edward] 找不到待办: {args.todo_id}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"[edward] {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"summary": todo_summary(data), "todo": todo}, ensure_ascii=False, indent=2))
    else:
        print(f"待办状态已更新为 {TODO_STATUS_LABELS.get(target_status, target_status)}：")
        print_todo_line(todo)
    log_event("todo_status", todo_id=todo["id"], status=target_status)
    return 0


def cmd_todo_done(args: argparse.Namespace) -> int:
    args.target_status = "done"
    return cmd_todo_status_change(args)


def cmd_todo_start(args: argparse.Namespace) -> int:
    args.target_status = "in_progress"
    return cmd_todo_status_change(args)


def cmd_todo_delete(args: argparse.Namespace) -> int:
    def mutate(current: dict[str, Any]) -> dict[str, Any]:
        todo = find_todo(current, args.todo_id)
        current["todos"] = [item for item in current.get("todos", []) if item is not todo]
        return todo

    try:
        data, todo = mutate_todos(mutate)
    except KeyError:
        print(f"[edward] 找不到待办: {args.todo_id}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"summary": todo_summary(data), "deleted": todo}, ensure_ascii=False, indent=2))
    else:
        print(f"已删除待办 {todo['id']}: {todo['title']}")
    log_event("todo_delete", todo_id=todo["id"])
    return 0


def cmd_todo_show(args: argparse.Namespace) -> int:
    data = load_todos()
    try:
        todo = find_todo(data, args.todo_id)
    except KeyError:
        print(f"[edward] 找不到待办: {args.todo_id}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(todo, ensure_ascii=False, indent=2))
    else:
        print_todo_line(todo)
    return 0


# ---------------------------------------------------------------------------
# Team commands
# ---------------------------------------------------------------------------


def print_team_summary(team: dict[str, Any]) -> None:
    summary = team_summary(team)
    label = TEAM_STATE_LABELS.get(summary["effective_status"], summary["effective_status"])
    print(f"团队: {summary['name'] or '(未命名)'}  状态: {label}")
    print(
        f"  角色: {summary['role_count']}  工序: {summary['phase_count']}  "
        f"策略: {summary['strategy']}  同步: {'是' if summary['synced'] else '否'}"
    )
    if summary["approved_by"]:
        print(f"  批准: {summary['approved_by']} @ {summary['approved_at'] or '—'}")
    if summary["approval_reference"]:
        print(f"  评审依据: {summary['approval_reference']}")
    if summary["synced_at"]:
        print(f"  同步时间: {summary['synced_at']}")
    if summary["objective"]:
        print(f"  目标: {summary['objective']}")
    if summary["errors"]:
        print("  问题:")
        for error in summary["errors"]:
            print(f"    - {error}")
    roles = team.get("roles") or []
    if roles:
        print("  排兵布阵:")
        for role in roles:
            print(f"    - {role.get('id')} · {role.get('title')} · subagent={team_agent_name(role)}")
    workflow = team.get("workflow") or []
    if workflow:
        print("  工作流:")
        for phase in workflow:
            print(
                f"    - {phase.get('phase')}: {', '.join(phase.get('roles') or [])}"
                f" — {phase.get('description') or ''}"
            )
    rules = (team.get("orchestration") or {}).get("rules") or []
    if rules:
        print("  编排规则:")
        for rule in rules:
            print(f"    - {rule}")


def cmd_team_init(args: argparse.Namespace) -> int:
    if TEAM_FILE.exists():
        print(f"团队协议已存在，跳过: {TEAM_FILE}")
        return 0
    source = TEMPLATES_DIR / "execution" / "team.yaml"
    if not source.exists():
        print(f"[edward] 缺少团队协议模板: {source}", file=sys.stderr)
        return 1
    TEAM_FILE.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, TEAM_FILE)
    print(f"已创建团队协议草案: {TEAM_FILE}")
    print("请与 goal / plan / KPI / 工作方案一起交人类评审，批准后运行 team approve / team sync。")
    log_event("team_init", path=str(TEAM_FILE))
    return 0


def cmd_team_show(args: argparse.Namespace) -> int:
    team = load_team()
    if args.json:
        print(json.dumps(team_payload(), ensure_ascii=False, indent=2))
    else:
        print_team_summary(team)
    return 0


def cmd_team_validate(args: argparse.Namespace) -> int:
    team = load_team()
    errors = team_validation_errors(team)
    payload = {"valid": not errors, "errors": errors, "summary": team_summary(team)}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif errors:
        print("团队协议未通过校验：", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
    else:
        print("团队协议校验通过。")
    return 0 if not errors else 1


def cmd_team_approve(args: argparse.Namespace) -> int:
    approved_by = _clean_text(args.by)
    reference = _clean_text(args.ref)
    if not approved_by:
        print("[edward] --by 不能为空；必须记录人类批准人。", file=sys.stderr)
        return 2
    if approved_by.lower() in TEAM_APPROVER_DENY:
        print("[edward] 批准人不能是 Edward/agent 自身，必须由人类领导批准。", file=sys.stderr)
        return 2
    if not reference:
        print("[edward] --ref 不能为空；请填写评审依据（report-reply、会议结论或人工确认记录）。", file=sys.stderr)
        return 2

    with file_lock(TEAM_LOCK_FILE):
        team = load_team()
        errors = team_validation_errors(team, check_approval_hash=False)
        if errors:
            print("[edward] 团队协议未通过校验，不能批准：", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return 1
        team["status"] = "approved"
        team["approval"] = {
            "approved_by": approved_by,
            "approved_at": iso(now()),
            "reference": reference,
            "content_hash": team_design_hash(team),
        }
        post_errors = team_validation_errors(team)
        if post_errors:
            print("[edward] 批准后复验失败，未写入：", file=sys.stderr)
            for error in post_errors:
                print(f"  - {error}", file=sys.stderr)
            return 1
        save_team(team)
    print(f"团队协议已批准：{team.get('name')}")
    print(f"批准人: {approved_by}")
    print(f"评审依据: {reference}")
    print("下一步: 运行 `.opencode/bin/edward team sync` 生成 subagent；")
    print("如果在本班次同步，请随后 schedule --in 1m 并收工，让下一班次重新加载团队。")
    log_event("team_approve", team=team.get("name"), approved_by=approved_by, reference=reference)
    return 0


def cmd_team_sync(args: argparse.Namespace) -> int:
    with file_lock(TEAM_LOCK_FILE):
        team = load_team()
        try:
            metadata = sync_team_agents(team)
        except ValueError as exc:
            print(f"[edward] {exc}", file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps({**metadata, "summary": team_summary(load_team())}, ensure_ascii=False, indent=2))
    else:
        print(f"团队 subagent 已同步: {len(metadata['agents'])} 个")
        for entry in metadata["agents"]:
            print(f"  - {entry['agent']}: {entry['path']}")
        print("注意: 当前班次已加载的 agent 配置不会热更新。")
        print("如在本班次同步，请运行 `.opencode/bin/edward schedule --in 1m` 并收工，下一班次再开工。")
    return 0


def cmd_team_status(args: argparse.Namespace) -> int:
    team = load_team()
    summary = team_summary(team)
    if args.json:
        print(json.dumps({"summary": summary, "sync": team_sync_state(team)}, ensure_ascii=False, indent=2))
    else:
        print_team_summary(team)
        print(f"  生效状态: {TEAM_STATE_LABELS.get(summary['effective_status'], summary['effective_status'])}")
        print(f"  同步路径: {OPENCODE_DIR / 'agents'}")
    return 0


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _python_module_ok(python: str, module: str) -> bool:
    try:
        completed = subprocess.run(
            [python, "-c", f"import {module}"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return completed.returncode == 0
    except Exception:  # noqa: BLE001 - a missing interpreter counts as not installed
        return False


def _playwright_browser_ready() -> bool:
    """Heuristic: look for an installed chromium build in the Playwright cache."""

    roots = [
        Path.home() / "Library" / "Caches" / "ms-playwright",
        Path.home() / ".cache" / "ms-playwright",
        Path.home() / "AppData" / "Local" / "ms-playwright",
    ]
    custom = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if custom:
        roots.insert(0, Path(custom).expanduser())
    for root in roots:
        try:
            if not root.is_dir():
                continue
            for child in root.iterdir():
                if child.is_dir() and child.name.lower().startswith("chromium"):
                    return True
        except OSError:
            continue
    return False


def browser_deps_status() -> dict[str, Any]:
    python = _python_bin()
    playwright = _python_module_ok(python, "playwright")
    selenium = _python_module_ok(python, "selenium")
    return {
        "python": python,
        "playwright": playwright,
        "selenium": selenium,
        "browser_ready": playwright and _playwright_browser_ready(),
    }


def _print_browser_deps_hint(status: dict[str, Any]) -> None:
    python = status.get("python") or "python3"
    print("[edward] 浏览器自动化依赖未就绪（不影响调度器运行）。需要时手动安装：")
    if not status.get("playwright"):
        print(f"  {python} -m pip install playwright")
    if not status.get("browser_ready"):
        print(f"  {python} -m playwright install chromium")
    print("  安装后执行：edward browser login --platform <id> --url <登录页>")


def _pip_install(python: str, package: str) -> bool:
    print(f"[edward] 正在安装 {package} ...")
    try:
        completed = subprocess.run(
            [python, "-m", "pip", "install", package],
            cwd=str(PROJECT_ROOT),
            timeout=900,
        )
        return completed.returncode == 0
    except Exception as exc:  # noqa: BLE001
        print(f"[edward] 安装 {package} 失败: {exc}", file=sys.stderr)
        return False


def setup_browser_deps(mode: str = "prompt") -> dict[str, Any]:
    """Detect browser automation deps and optionally install them at init time.

    mode: prompt (ask on TTY), auto (install without asking), skip (只提示).
    """

    status = browser_deps_status()
    if status["browser_ready"]:
        print("[edward] 浏览器自动化依赖已就绪（playwright + chromium）。")
        return {**status, "action": "none", "success": True}
    if mode == "skip":
        _print_browser_deps_hint(status)
        return {**status, "action": "skipped", "success": False}
    if mode == "prompt":
        if not sys.stdin.isatty():
            _print_browser_deps_hint(status)
            return {**status, "action": "skipped-noninteractive", "success": False}
        print("[edward] 未检测到浏览器自动化依赖（Playwright + chromium）。")
        print("         它用于扫码登录 IT 平台、复用 cookie、运行免 AI 的自动化脚本。")
        try:
            answer = input("是否现在自动安装？[Y/n] ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in {"", "y", "yes", "是"}:
            _print_browser_deps_hint(status)
            return {**status, "action": "declined", "success": False}

    ok = True
    if not status["playwright"]:
        ok = _pip_install(status["python"], "playwright") and ok
        status = browser_deps_status()
    if status.get("playwright") and not status.get("browser_ready"):
        print("[edward] 正在下载 chromium 内核 ...")
        try:
            completed = subprocess.run(
                [status["python"], "-m", "playwright", "install", "chromium"],
                cwd=str(PROJECT_ROOT),
                timeout=1800,
            )
            ok = ok and completed.returncode == 0
        except Exception as exc:  # noqa: BLE001
            print(f"[edward] 下载 chromium 失败: {exc}", file=sys.stderr)
            ok = False
    status = browser_deps_status()
    if status["browser_ready"]:
        print("[edward] 浏览器自动化依赖安装完成。")
    else:
        _print_browser_deps_hint(status)
    return {**status, "action": "installed" if ok else "failed", "success": bool(status["browser_ready"])}


def cmd_init(args: argparse.Namespace) -> int:
    try:
        init_workspace()
    except Exception as exc:  # noqa: BLE001
        print(f"[edward] init 失败: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "no_browser_deps", False):
        mode = "skip"
    elif getattr(args, "install_browser_deps", False) or getattr(args, "yes", False):
        mode = "auto"
    else:
        mode = "prompt"
    try:
        setup_browser_deps(mode)
    except Exception as exc:  # noqa: BLE001 - dependency setup must not fail init
        print(f"[edward] 浏览器依赖检查失败（不影响调度器）: {exc}", file=sys.stderr)
    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    target: datetime
    if args.in_value:
        try:
            target = now() + parse_duration(args.in_value)
        except argparse.ArgumentTypeError as exc:
            print(f"[edward] {exc}", file=sys.stderr)
            return 2
    elif args.at_value:
        try:
            target = parse_datetime(args.at_value)  # type: ignore[assignment]
        except ValueError as exc:
            print(f"[edward] 时间格式错误: {exc}", file=sys.stderr)
            return 2
        if target is None:
            print("[edward] --at 不能为空", file=sys.stderr)
            return 2
    else:
        print("[edward] 需要 --in 或 --at", file=sys.stderr)
        return 2

    def mutate(data: dict[str, Any]) -> None:
        data["next_wake_at"] = iso(target)
        data["schedule_source"] = "agent"
        data["schedule_revision"] = int(data.get("schedule_revision", 0)) + 1
        data["retry_at"] = None

    update_scheduler(mutate)
    delta = human_delta(target)
    suffix = "" if delta == "已到期" else "后"
    print(f"下次唤醒: {iso(target)}（{delta}{suffix}）")
    print("调度来源: agent")
    log_event("schedule_set", next_wake_at=iso(target), source="agent")
    return 0


def work_mode_payload(scheduler: dict[str, Any] | None = None) -> dict[str, Any]:
    data = scheduler if scheduler is not None else load_scheduler()
    mode = normalize_work_mode(data.get("work_mode"))
    return {
        "work_mode": mode,
        "label": WORK_MODE_LABELS.get(mode, mode),
        "presence_ttl_seconds": presence_ttl_seconds(data),
        "presence": presence_snapshot(data),
    }


def cmd_work_mode(args: argparse.Namespace) -> int:
    updates: dict[str, Any] = {}
    if getattr(args, "mode", None):
        updates["work_mode"] = normalize_work_mode(args.mode)
    if getattr(args, "presence_ttl", None):
        raw_ttl = str(args.presence_ttl).strip().lower()
        try:
            if re.fullmatch(r"\d+(?:\.\d+)?", raw_ttl):
                ttl = int(float(raw_ttl))
            else:
                ttl = int(parse_duration(raw_ttl).total_seconds())
        except argparse.ArgumentTypeError as exc:
            print(f"[edward] {exc}", file=sys.stderr)
            return 2
        updates["presence_ttl_seconds"] = max(10, ttl)

    if updates:
        def mutate(data: dict[str, Any]) -> None:
            for key, value in updates.items():
                data[key] = value

        update_scheduler(mutate)
        log_event("work_mode_set", **updates)

    payload = work_mode_payload()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"上班模式: {payload['work_mode']}（{payload['label']}）")
    print(f"在场判定窗口: {payload['presence_ttl_seconds']}s")
    presence = payload["presence"]
    status_text = "在场" if presence.get("present") else "不在场"
    print(
        f"当前在场: {status_text}"
        f" last_seen={presence.get('last_seen_at') or '—'}"
        f" source={presence.get('source') or '—'}"
        + (" env_override=1" if presence.get("env_override") else "")
    )
    if payload["work_mode"] == "attended" and not presence.get("present"):
        print("提示: 定时到点会被挂起，等 UI 打开/有回复/运行 `edward presence` 后才触发。")
    return 0


def cmd_presence(args: argparse.Namespace) -> int:
    payload = touch_presence(getattr(args, "source", None) or "cli")
    snapshot = presence_snapshot()
    if args.json:
        print(json.dumps({"presence": snapshot, **payload}, ensure_ascii=False, indent=2))
        return 0
    print(
        f"已记录在场心跳: {payload['last_seen_at']} source={payload['source']} "
        f"(ttl={snapshot.get('ttl_seconds')}s)"
    )
    return 0


def cmd_evolution(args: argparse.Namespace) -> int:
    sub = getattr(args, "evolution_command", None)
    if sub == "metrics":
        no_save = bool(getattr(args, "no_save", False))
        payload = compute_self_metrics(save=not no_save)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        metrics = payload.get("metrics", {})
        print(f"自我 KPI 快照: {payload['generated_at']} (v{payload['version']})")
        print(f"  {self_metrics_summary(payload)}")
        ledgers = metrics.get("ledgers", {})
        print(
            "  台账条目: "
            f"initiatives={ledgers.get('initiatives', {}).get('table_rows', 0)} "
            f"research={ledgers.get('research', {}).get('table_rows', 0)} "
            f"experiments={ledgers.get('experiments', {}).get('table_rows', 0)} "
            f"proposals={ledgers.get('evolution_proposals', {}).get('table_rows', 0)} "
            f"changelog={ledgers.get('evolution_changelog', {}).get('table_rows', 0)}"
        )
        heartbeat_age = metrics.get("daemon_heartbeat_age_seconds")
        heartbeat_text = "n/a" if heartbeat_age is None else f"{heartbeat_age}s"
        print(
            f"  稳定性: daemon={'running' if metrics.get('daemon_running') else 'stopped'} "
            f"stale={metrics.get('daemon_stale')} "
            f"heartbeat_age={heartbeat_text} "
            f"pending_replies={metrics.get('pending_replies', 0)}"
        )
        print(
            f"  自我迭代: cycle={metrics.get('evolution_cycle', 0)} "
            f"since={metrics.get('shifts_since_evolution', 0)}/{metrics.get('evolution_interval_shifts', 1)} "
            f"due={'yes' if metrics.get('evolution_due') else 'no'} "
            f"last={metrics.get('last_evolution_at') or '—'}"
        )
        print(f"  已保存: {SELF_METRICS_FILE}" if not no_save else "  未保存（--no-save）")
        return 0

    if sub == "snapshot":
        manifest = evolution_snapshot(getattr(args, "label", None))
        print(f"已创建自我迭代快照: {manifest['id']}")
        print(f"路径: {EVOLUTION_BACKUP_DIR / manifest['id']}")
        print("已备份: " + ", ".join(str(item.get("path")) for item in manifest.get("files", [])))
        return 0

    if sub == "verify":
        result = evolution_verify()
        if getattr(args, "json", False):
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"自我迭代自检: {'PASS' if result['ok'] else 'FAIL'}")
            for item in result.get("checks", []):
                mark = "✓" if item.get("ok") else "✗"
                detail = f"  {item.get('detail')}" if item.get("detail") else ""
                print(f"  {mark} {item.get('name')}{detail}")
        return 0 if result.get("ok") else 1

    if sub == "rollback":
        try:
            result = evolution_rollback(getattr(args, "snapshot_id", None))
        except Exception as exc:  # noqa: BLE001
            print(f"[edward] 回滚失败: {exc}", file=sys.stderr)
            return 1
        if getattr(args, "json", False):
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"已回滚到快照: {result['snapshot_id']}")
            print("已恢复: " + (", ".join(result.get("restored", [])) or "（无）"))
            print(f"回滚后自检: {'PASS' if result.get('ok') else 'FAIL'}")
        return 0 if result.get("ok") else 1

    if sub == "done":
        data = evolution_done(getattr(args, "note", None))
        print(
            "已登记本轮自我迭代完成: "
            f"cycle={data.get('evolution_cycle')} "
            f"last_evolution_at={data.get('last_evolution_at')} "
            f"shifts_since_evolution={data.get('shifts_since_evolution')}"
        )
        return 0

    print("[edward] 未知 evolution 子命令", file=sys.stderr)
    return 2


def cmd_pause(args: argparse.Namespace) -> int:
    update_scheduler(lambda data: data.__setitem__("paused", True))
    print("Edward 调度已暂停。")
    log_event("pause")
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    update_scheduler(lambda data: data.__setitem__("paused", False))
    print("Edward 调度已恢复。")
    log_event("resume")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    daemon = load_json(DAEMON_FILE, {})
    pid = daemon.get("pid")
    if not pid_alive(pid):
        print("Edward 服务未运行。")
        return 0
    print(f"正在停止 Edward 服务 (pid {pid}) ...")
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError as exc:
        print(f"[edward] 停止失败: {exc}", file=sys.stderr)
        return 1
    for _ in range(20):
        time.sleep(0.5)
        if not pid_alive(int(pid)):
            print("已停止。")
            return 0
    print("已发送停止信号，但进程仍在运行。", file=sys.stderr)
    return 1


def cmd_status(args: argparse.Namespace) -> int:
    scheduler = load_scheduler()
    daemon = load_json(DAEMON_FILE, {})
    daemon_state = daemon_snapshot()
    pid = daemon_state.get("pid")
    running = bool(daemon_state.get("running"))
    current_replies = scan_replies()
    seen = scheduler.get("seen_replies", {})
    pending = [
        name
        for name, info in current_replies.items()
        if seen.get(name) != info["fingerprint"]
    ]
    next_wake = parse_datetime(scheduler.get("next_wake_at"))
    retry_at = parse_datetime(scheduler.get("retry_at"))
    dashboard_latest = load_json(DASHBOARD_LATEST_FILE, {})
    dashboard_metrics = dashboard_latest.get("metrics", {}) if isinstance(dashboard_latest, dict) else {}
    dashboard_health = dashboard_latest.get("health", {}) if isinstance(dashboard_latest, dict) else {}
    dashboard_updated = dashboard_latest.get("updated_at") if isinstance(dashboard_latest, dict) else None
    try:
        ui_config = load_ui_config(None)
        ui_payload = {
            "enabled": bool(ui_config.get("enabled", True)),
            "url": ui_config_url(ui_config),
            "token_required": bool(ui_config.get("token")),
            "host": ui_config.get("host"),
        }
    except Exception as exc:  # noqa: BLE001
        ui_payload = {"enabled": False, "error": str(exc)}
    todo_data = load_todos()
    todo_stats = todo_summary(todo_data)
    team_stats = team_summary(load_team())

    work_mode = normalize_work_mode(scheduler.get("work_mode"))
    presence_state = presence_snapshot(scheduler)
    evolution = evolution_state(scheduler)
    payload = {
        "evolution": evolution,
        "project_root": str(PROJECT_ROOT),
        "edward_root": str(EDWARD_ROOT),
        "initialized": (EXECUTION_DIR / "goal.md").exists(),
        "scheduler": scheduler,
        "daemon": {**daemon, **daemon_state, "pid": pid, "running": running},
        "work_mode": work_mode,
        "presence": presence_state,
        "auto_collect": {
            "enabled": bool(scheduler.get("auto_collect", True)),
            "interval_minutes": scheduler.get(
                "collect_interval_minutes", DEFAULT_COLLECT_INTERVAL_MINUTES
            ),
            "last_collect_at": scheduler.get("last_collect_at"),
            "last_collect_health": scheduler.get("last_collect_health"),
        },
        "pending_replies": pending,
        "report_count": len(list(REPORTS_DIR.glob("*.md"))),
        "reply_count": len(current_replies),
        "todos": todo_stats,
        "team": team_stats,
        "dashboard": {
            "path": str(DASHBOARD_FILE),
            "updated_at": dashboard_updated,
            "metric_count": len(dashboard_metrics),
            "health": dashboard_health,
        },
        "ui": ui_payload,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print("Edward status")
    print(f"  version:   {VERSION}")
    print(f"  project:   {PROJECT_ROOT}")
    print(f"  workspace: {EDWARD_ROOT}")
    print(f"  initialized: {'yes' if payload['initialized'] else 'no'}")
    print(f"  daemon:    {'running (pid ' + str(pid) + ')' if running else 'stopped'}")
    if running:
        if daemon_state.get("stale"):
            print(
                "             ⚠ 心跳过期: "
                f"{daemon_state.get('heartbeat_age_seconds')}s 未更新，疑似卡死"
            )
        else:
            print(
                "             heartbeat: "
                f"{daemon_state.get('heartbeat_at') or '未知'} "
                f"({daemon_state.get('heartbeat_age_seconds')}s ago)"
            )
    print(f"  paused:    {'yes' if scheduler.get('paused') else 'no'}")
    print(
        f"  work mode: {work_mode}（{WORK_MODE_LABELS.get(work_mode, work_mode)}）"
        f" presence={'yes' if presence_state.get('present') else 'no'}"
        f" source={presence_state.get('source') or '—'}"
        f" ttl={presence_state.get('ttl_seconds')}s"
    )
    print(
        f"  self-improve: every {evolution['interval_shifts']} shifts"
        f" since={evolution['shifts_since']}"
        f" due={'yes' if evolution['due'] else 'no'}"
        f" cycle={evolution['cycle']}"
        f" last={evolution.get('last_evolution_at') or '—'}"
    )
    print(
        "  next wake: "
        f"{iso(next_wake) if next_wake else '未设置'}"
        f"（{human_delta(next_wake)}）"
        f" source={scheduler.get('schedule_source', 'unknown')}"
        f" guard={scheduler.get('schedule_guard') or '—'}"
    )
    print(f"  wake on reply: {'yes' if scheduler.get('wake_on_reply', True) else 'no'}")
    print(f"  default interval: {scheduler.get('default_interval_minutes', DEFAULT_INTERVAL_MINUTES)}m")
    print(
        "  auto refresh: "
        f"{'on' if scheduler.get('auto_collect', True) else 'off'} "
        f"every {scheduler.get('collect_interval_minutes', DEFAULT_COLLECT_INTERVAL_MINUTES)}m "
        f"last={scheduler.get('last_collect_at') or 'never'}"
    )
    streak = int(scheduler.get("schedule_missing_streak", 0) or 0)
    if streak:
        print(f"  shift contract: ⚠ 连续 {streak} 次未指定下次上班时间")
    if retry_at and now() < retry_at:
        print(f"  retry in:  {human_delta(retry_at)}")
    print(f"  last run:  {scheduler.get('last_run_id') or '无'}")
    print(f"  reports:   {payload['report_count']}  replies: {payload['reply_count']}")
    print(
        "  todos:     "
        f"open={todo_stats['open']} overdue={todo_stats['overdue']} "
        f"today={todo_stats['today']} done={todo_stats['completed']} "
        f"next={todo_stats.get('next_due_at') or '未设置'}"
    )
    print(
        "  team:      "
        f"status={TEAM_STATE_LABELS.get(team_stats['effective_status'], team_stats['effective_status'])} "
        f"roles={team_stats['role_count']} synced={'yes' if team_stats['synced'] else 'no'}"
    )
    print(
        "  dashboard: "
        f"{len(dashboard_metrics)} metrics, "
        f"failed={dashboard_health.get('failed', 0)}, "
        f"skipped={dashboard_health.get('skipped', 0)}, "
        f"updated={dashboard_updated or 'never'}"
    )
    if ui_payload.get("error"):
        print(f"  ui:        disabled ({ui_payload['error']})")
    elif ui_payload.get("enabled"):
        print(f"  ui:        {ui_payload['url']} {'(token required)' if ui_payload.get('token_required') else ''}".rstrip())
    else:
        print("  ui:        disabled")
    if pending:
        print(f"  pending report-reply: {len(pending)}")
        for name in pending:
            print(f"    - {name}")
    else:
        print("  pending report-reply: 0")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    config = load_metrics_config()
    metrics = [item for item in config.get("metrics", []) if isinstance(item, dict) and item.get("id")]
    if not metrics:
        print("尚未配置指标。请在 edward/execution/dashboard/metrics.json 中添加指标和 collector。")
        render_dashboard()
        return 0
    if args.metric and not any(str(item.get("id")) == args.metric for item in metrics):
        print(f"[edward] 找不到指标: {args.metric}", file=sys.stderr)
        return 2
    with file_lock(COLLECT_LOCK_FILE, blocking=True):
        latest = collect_metrics(only=args.metric, quiet=args.quiet or args.json)
    if args.json:
        print(json.dumps(latest, ensure_ascii=False, indent=2))
    return 0 if latest["health"]["failed"] == 0 else 1


def cmd_dashboard(args: argparse.Namespace) -> int:
    path = render_dashboard()
    latest = load_json(DASHBOARD_LATEST_FILE, {})
    if args.json:
        print(json.dumps(latest, ensure_ascii=False, indent=2))
    else:
        print(f"看板: {path}")
        metrics = latest.get("metrics", {}) if isinstance(latest, dict) else {}
        print(f"指标数: {len(metrics)}")
        if not metrics:
            print("尚未采集到数字。编辑 metrics.json 后运行: python3 .opencode/scripts/edward.py collect")
    return 0


def cmd_run_now(args: argparse.Namespace) -> int:
    touch_presence("run-now")
    if not (EXECUTION_DIR / "goal.md").exists():
        try:
            init_workspace(quiet=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[edward] 初始化失败: {exc}", file=sys.stderr)
            return 1

    scheduler = load_scheduler()
    seen = scheduler.get("seen_replies", {})
    unseen = [
        info
        for name, info in scan_replies().items()
        if seen.get(name) != info["fingerprint"]
    ]
    revision_before = int(scheduler.get("schedule_revision", 0))
    result = run_agent(
        "manual",
        reply_paths=[info["path"] for info in unseen],
        dry_run=args.dry_run,
    )
    if not args.dry_run:
        if result.success:
            mark_replies_seen(unseen)
        apply_run_result(result, revision_before)
        heal_daemon_if_needed()
    return 0 if result.success else 1


def heal_daemon_if_needed() -> dict[str, Any]:
    """Make sure the timer daemon is alive after a manually triggered shift."""

    snap = daemon_snapshot()
    if snap.get("running"):
        return snap
    if os.environ.get("EDWARD_DAEMON_RUN") == "1":
        return snap
    if os.environ.get("EDWARD_AUTOHEAL_DAEMON", "1") == "0":
        return snap
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        output = (LOG_DIR / "daemon.out").open("ab", buffering=0)
        if FROZEN:
            cmd = [sys.executable, "serve", "--daemon"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "serve", "--daemon"]
        child_env = {key: value for key, value in os.environ.items() if not key.startswith("_PYI_")}
        subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            stdout=output,
            stderr=output,
            start_new_session=True,
            env=child_env,
        )
        output.close()
        time.sleep(1.5)
        snap = daemon_snapshot()
        log_event("daemon_autoheal", running=bool(snap.get("running")), pid=snap.get("pid"))
        print(f"[edward] 已尝试重启守护进程: {'running pid=' + str(snap.get('pid')) if snap.get('running') else 'failed'}")
    except Exception as exc:  # noqa: BLE001 - healing is best effort
        log_event("daemon_autoheal_error", error=str(exc))
        print(f"[edward] 重启守护进程失败: {exc}", file=sys.stderr)
    return snap


def cmd_ensure_daemon(args: argparse.Namespace) -> int:
    snap = heal_daemon_if_needed()
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
    elif snap.get("running"):
        print(f"守护进程运行中: pid={snap.get('pid')}")
    else:
        print("守护进程未运行。")
        return 1
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    """Run the periodic dashboard refresh loop, standalone or once for cron."""

    if args.once:
        latest = run_auto_collect(force=True)
        if latest is None:
            if args.json:
                print(json.dumps({"ok": False, "error": "refresh failed"}, ensure_ascii=False))
            return 1
        health = latest.get("health", {})
        if args.json:
            print(json.dumps(latest, ensure_ascii=False, indent=2))
        elif not args.quiet:
            print(
                f"已刷新: ok={health.get('ok', 0)} failed={health.get('failed', 0)} "
                f"skipped={health.get('skipped', 0)}"
            )
        return 0 if health.get("failed", 0) == 0 else 1

    interval_seconds = None
    if args.interval:
        try:
            interval_seconds = parse_duration(args.interval).total_seconds()
        except argparse.ArgumentTypeError as exc:
            print(f"[edward] {exc}", file=sys.stderr)
            return 2
    stopping = threading.Event()

    def handle_signal(signum, frame):  # noqa: ANN001
        stopping.set()
        print(f"\n[edward] 收到信号 {signum}，刷新进程退出 ...")

    previous = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.signal(sig, handle_signal)
        except (ValueError, OSError):
            pass

    print("Edward 定时刷新进程已启动。Ctrl+C 退出。")
    next_at = now()
    try:
        while not stopping.is_set():
            if now() >= next_at:
                latest = run_auto_collect(force=True)
                if latest is not None and not args.quiet:
                    health = latest.get("health", {})
                    print(
                        f"[{iso(now())}] 刷新完成 ok={health.get('ok', 0)} "
                        f"failed={health.get('failed', 0)}"
                    )
                if interval_seconds is not None:
                    wait_seconds = interval_seconds
                else:
                    data = load_scheduler()
                    wait_seconds = int(
                        data.get("collect_interval_minutes", DEFAULT_COLLECT_INTERVAL_MINUTES)
                    ) * 60
                next_at = now() + timedelta(seconds=max(COLLECT_MIN_INTERVAL_SECONDS, wait_seconds))
            remaining = (next_at - now()).total_seconds()
            stopping.wait(min(COLLECT_TICK_SECONDS, max(1.0, remaining)))
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        print("Edward 定时刷新进程已停止。")
    return 0


def _tool_path(name: str) -> Path | None:
    candidates = [
        TOOLS_DIR / name,
        PROJECT_ROOT / "tools" / name,
        TEMPLATES_DIR / "tools" / name,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _python_bin() -> str:
    if FROZEN:
        return os.environ.get("EDWARD_PYTHON") or shutil.which("python3") or "python3"
    return sys.executable or "python3"


def cmd_browser(args: argparse.Namespace) -> int:
    tool = _tool_path("it_platform.py")
    if tool is None:
        print(
            "[edward] 找不到 tools/it_platform.py。请确认已安装 .opencode/tools/。",
            file=sys.stderr,
        )
        return 1

    command = [_python_bin(), str(tool), args.browser_command]
    sub = args.browser_command
    if sub == "install":
        command += ["--browser", args.browser]
    elif sub == "login":
        command += ["--platform", args.platform, "--url", args.url, "--engine", args.engine]
        if args.success_url_regex:
            command += ["--success-url-regex", args.success_url_regex]
        if args.success_selector:
            command += ["--success-selector", args.success_selector]
        command += ["--timeout", str(args.timeout)]
        if args.enter_to_finish:
            command.append("--enter-to-finish")
    elif sub == "do":
        command += ["--platform", args.platform, "--script", args.script]
        if args.headless is True:
            command.append("--headless")
        elif args.headless is False:
            command.append("--headed")
        if args.value_var:
            command += ["--value-var", args.value_var]
        if getattr(args, "metric_id", None):
            command += ["--metric-id", args.metric_id]
        if args.json:
            command.append("--json")
    elif sub == "cookies":
        command += ["--platform", args.platform]
        if args.show_values:
            command.append("--show-values")
        if args.json:
            command.append("--json")
    elif sub == "list":
        if args.json:
            command.append("--json")

    env = os.environ.copy()
    env["EDWARD_PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["EDWARD_PLATFORM_DIR"] = str(PLATFORM_STATE_DIR)
    env["EDWARD_AUTOMATION_DIR"] = str(AUTOMATION_DIR)
    try:
        completed = subprocess.run(command, cwd=str(PROJECT_ROOT), env=env)
    except FileNotFoundError:
        print(f"[edward] 找不到 Python 解释器: {command[0]}", file=sys.stderr)
        return 1
    return int(completed.returncode)


def cmd_serve(args: argparse.Namespace) -> int:
    if not (EXECUTION_DIR / "goal.md").exists():
        try:
            init_workspace(quiet=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[edward] 初始化失败: {exc}", file=sys.stderr)
            return 1

    if args.daemon:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        output = (LOG_DIR / "daemon.out").open("ab", buffering=0)
        if hasattr(os, "fork"):
            sys.stdout.flush()
            sys.stderr.flush()
            pid = os.fork()
            if pid > 0:
                output.close()
                print(f"Edward 服务已在后台启动，pid={pid}")
                print(f"日志: {LOG_DIR / 'daemon.out'}")
                return 0
            os.setsid()
            devnull = open(os.devnull, "rb")
            os.dup2(devnull.fileno(), 0)
            os.dup2(output.fileno(), 1)
            os.dup2(output.fileno(), 2)
        else:
            spawn_command = [sys.executable, "serve"] if FROZEN else [sys.executable, str(Path(__file__).resolve()), "serve"]
            child_env = {key: value for key, value in os.environ.items() if not key.startswith("_PYI_")}
            process = subprocess.Popen(
                spawn_command,
                cwd=str(PROJECT_ROOT),
                stdout=output,
                stderr=output,
                start_new_session=True,
                env=child_env,
            )
            print(f"Edward 服务已在后台启动，pid={process.pid}")
            print(f"日志: {LOG_DIR / 'daemon.out'}")
            return 0

    try:
        daemon_lock = file_lock(DAEMON_LOCK_FILE, blocking=False)
        daemon_lock.__enter__()
    except LockBusy:
        print("Edward 服务已经在运行。", file=sys.stderr)
        return 1

    os.environ["EDWARD_DAEMON_RUN"] = "1"
    stopping = {"value": False}
    stop_event = threading.Event()

    def handle_signal(signum, frame):  # noqa: ANN001
        stopping["value"] = True
        stop_event.set()
        print(f"\n[edward] 收到信号 {signum}，准备退出 ...")

    previous_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous_handlers[sig] = signal.signal(sig, handle_signal)

    daemon_info = {
        "pid": os.getpid(),
        "started_at": iso(now()),
        "version": VERSION,
        "project_root": str(PROJECT_ROOT),
        "heartbeat_at": iso(now()),
    }
    try:
        write_json_atomic(DAEMON_FILE, daemon_info)
    except Exception:
        daemon_lock.__exit__(None, None, None)
        raise
    log_event("serve_start", pid=os.getpid(), project_root=str(PROJECT_ROOT))
    print(f"Edward 服务已启动 (pid {os.getpid()})")
    print(f"调度状态: {SCHEDULER_FILE}")

    start_ui = bool(getattr(args, "ui", False)) or (
        not bool(getattr(args, "no_ui", False))
        and not bool(getattr(args, "once", False))
        and not bool(getattr(args, "dry_run", False))
    )
    if start_ui:
        try:
            ensure_ui_config()
            ui_config = load_ui_config(args)
            if getattr(args, "ui", False) or ui_config.get("enabled", True):
                _, _, ui_value = ui_start_background(ui_config)
                print(f"Edward UI: {ui_value}")
                if ui_config["token"]:
                    print("UI token: 已启用")
                log_event("ui_start", url=ui_value)
        except Exception as exc:  # noqa: BLE001 - UI failure must not stop the scheduler
            log_event("ui_error", error=str(exc))
            print(f"[edward] UI 启动失败，调度继续: {exc}", file=sys.stderr)

    auto_collect_enabled = not bool(getattr(args, "no_auto_collect", False)) and (
        os.environ.get("EDWARD_AUTO_COLLECT", "1") != "0"
    )
    if auto_collect_enabled and not args.once and not args.dry_run:
        def auto_collect_loop() -> None:
            while not stop_event.is_set():
                try:
                    run_auto_collect()
                except Exception as exc:  # noqa: BLE001 - keep refreshing next tick
                    log_event("auto_collect_loop_error", error=str(exc))
                stop_event.wait(COLLECT_TICK_SECONDS)

        threading.Thread(target=auto_collect_loop, name="edward-auto-collect", daemon=True).start()
        print(
            "自动刷新: 已启用（每 "
            f"{DEFAULT_COLLECT_INTERVAL_MINUTES}m 兜底，按 scheduler.collect_interval_minutes 生效）"
        )

    watcher = ReplyWatcher()
    exit_code = 0
    last_heartbeat = now()
    last_presence_log: float | None = None
    try:
        while not stopping["value"]:
            if (now() - last_heartbeat).total_seconds() >= DAEMON_HEARTBEAT_SECONDS:
                daemon_info["heartbeat_at"] = iso(now())
                try:
                    write_json_atomic(DAEMON_FILE, daemon_info)
                except Exception as exc:  # noqa: BLE001 - heartbeat is best effort
                    log_event("heartbeat_error", error=str(exc))
                last_heartbeat = now()

            scheduler = load_scheduler()

            if scheduler.get("paused"):
                if args.once:
                    break
                time.sleep(LOOP_TICK_SECONDS)
                continue

            retry_at = parse_datetime(scheduler.get("retry_at"))
            if retry_at and now() < retry_at:
                if args.once:
                    break
                time.sleep(LOOP_TICK_SECONDS)
                continue

            reply_ready: list[dict[str, Any]] = []
            if scheduler.get("wake_on_reply", True):
                reply_ready = watcher.poll(scheduler.get("seen_replies", {}))

            wake_replies = [info for info in reply_ready if reply_wants_wake(Path(info["path"]))]
            silent_replies = [info for info in reply_ready if info not in wake_replies]
            if reply_ready:
                touch_presence("report-reply")
            if silent_replies:
                mark_replies_seen(silent_replies)
                log_event("reply_silent", files=[info["name"] for info in silent_replies])

            if wake_replies:
                reason = "reply"
                reply_paths = [info["path"] for info in wake_replies]
            elif is_due(scheduler):
                work_mode = normalize_work_mode(scheduler.get("work_mode"))
                if work_mode == "attended" and not human_present(scheduler):
                    monotonic_now = time.monotonic()
                    if last_presence_log is None or monotonic_now - last_presence_log >= 60:
                        log_event(
                            "wake_suppressed",
                            reason="interval",
                            mode=work_mode,
                            presence=presence_snapshot(scheduler),
                        )
                        last_presence_log = monotonic_now
                    if args.once:
                        break
                    time.sleep(LOOP_TICK_SECONDS)
                    continue
                reason = "interval"
                reply_paths = []
            else:
                if args.once:
                    break
                time.sleep(LOOP_TICK_SECONDS)
                continue

            revision_before = int(scheduler.get("schedule_revision", 0))
            result = run_agent(reason, reply_paths=reply_paths, dry_run=args.dry_run)

            if args.dry_run:
                if args.once:
                    break
                time.sleep(LOOP_TICK_SECONDS)
                continue

            if result.success:
                mark_replies_seen(wake_replies)
            apply_run_result(result, revision_before)

            if args.once:
                break

            # If a reply arrived while the shift was running, poll again soon.
            time.sleep(LOOP_TICK_SECONDS)
    except KeyboardInterrupt:
        stopping["value"] = True
    except Exception as exc:  # noqa: BLE001 - keep the scheduler observable
        log_event("serve_error", error=str(exc))
        print(f"[edward] 服务异常: {exc}", file=sys.stderr)
        exit_code = 1
    finally:
        stop_event.set()
        daemon_info["stopped_at"] = iso(now())
        daemon_info["pid"] = None
        daemon_info["heartbeat_at"] = None
        write_json_atomic(DAEMON_FILE, daemon_info)
        log_event("serve_stop", pid=os.getpid())
        print("Edward 服务已停止。")
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        daemon_lock.__exit__(None, None, None)

    return exit_code


# ---------------------------------------------------------------------------
# Local UI
# ---------------------------------------------------------------------------

UI_CSS = r"""
:root{
  --bg:#f4f6fb; --card:#ffffff; --ink:#0f172a; --muted:#64748b; --line:#e2e8f0;
  --blue:#2563eb; --blue-2:#1d4ed8; --blue-soft:#eff6ff;
  --green:#059669; --green-soft:#ecfdf5; --amber:#d97706; --amber-soft:#fffbeb;
  --rose:#e11d48; --rose-soft:#fff1f4; --radius:16px;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans SC","Microsoft YaHei",sans-serif;
  background:var(--bg); color:var(--ink); font-size:14px; line-height:1.65;
  -webkit-font-smoothing:antialiased;
}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
.top{background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);color:#fff}
.top-inner{max-width:1240px;margin:0 auto;padding:20px 24px 16px;display:flex;justify-content:space-between;gap:24px;flex-wrap:wrap;align-items:flex-start}
.brand{display:flex;gap:12px;align-items:center}
.logo{width:40px;height:40px;border-radius:12px;background:linear-gradient(135deg,#60a5fa,#2563eb);display:grid;place-items:center;font-weight:800;font-size:18px;box-shadow:0 8px 20px -12px #60a5fa}
.brand h1{margin:0;font-size:18px;letter-spacing:-.01em}
.brand p{margin:0;color:#94a3b8;font-size:11px;letter-spacing:.08em;text-transform:uppercase}
.status-row{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.pill{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);padding:5px 10px;border-radius:999px;font-size:11.5px;color:#cbd5e1;white-space:nowrap}
.pill b{color:#fff;font-weight:650}
.pill .dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:#22c55e;margin-right:6px;box-shadow:0 0 0 3px rgba(34,197,94,.16)}
.pill.paused .dot{background:#f59e0b;box-shadow:0 0 0 3px rgba(245,158,11,.16)}
.nav{background:#0f172a;border-top:1px solid rgba(255,255,255,.08)}
.nav-inner{max-width:1240px;margin:0 auto;padding:0 24px;display:flex;gap:2px;overflow:auto}
.nav a{color:#94a3b8;padding:11px 14px;border-bottom:2px solid transparent;font-size:12.5px;font-weight:600;white-space:nowrap}
.nav a:hover{color:#fff;text-decoration:none}
.nav a.active{color:#fff;border-bottom-color:#60a5fa}
.container{max-width:1240px;margin:0 auto;padding:24px 24px 44px}
.page-head{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:0 0 16px}
.page-head h2{margin:0;font-size:22px;letter-spacing:-.02em}
.page-head .sub{color:var(--muted);font-size:12px;margin-top:3px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:18px;box-shadow:0 18px 40px -36px rgba(15,23,42,.35);margin-bottom:16px}
.card h3{margin:0 0 10px;font-size:15px}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:16px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 15px}
.stat .label{font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);font-weight:700}
.stat .value{margin-top:6px;font-size:18px;font-weight:750;letter-spacing:-.01em}
.stat .hint{margin-top:3px;font-size:11px;color:var(--muted)}
.table-wrap{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:9px 11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);font-weight:750;background:#f8fafc}
tr:last-child td{border-bottom:0}
.badge{display:inline-flex;align-items:center;gap:4px;font-size:10.5px;font-weight:700;padding:2px 7px;border-radius:999px;background:#f1f5f9;color:#475569;border:1px solid #e2e8f0}
.badge.green{background:var(--green-soft);color:var(--green);border-color:#a7f3d0}
.badge.amber{background:var(--amber-soft);color:var(--amber);border-color:#fde68a}
.badge.rose{background:var(--rose-soft);color:var(--rose);border-color:#fecdd3}
.badge.blue{background:var(--blue-soft);color:var(--blue-2);border-color:#bfdbfe}
.muted{color:var(--muted)}
.small{font-size:11.5px}
.empty{padding:28px;text-align:center;color:var(--muted);background:#f8fafc;border:1px dashed #cbd5e1;border-radius:12px}
.btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:#fff;color:var(--ink);padding:8px 13px;border-radius:9px;font-size:12px;font-weight:650;cursor:pointer;font-family:inherit}
.btn:hover{background:#f8fafc;text-decoration:none}
.btn.primary{background:var(--blue);border-color:var(--blue);color:#fff}
.btn.primary:hover{background:var(--blue-2)}
.btn.ghost{background:#fff}
.btn.danger{color:var(--rose);border-color:#fecdd3}
.field{display:flex;flex-direction:column;gap:5px;margin-bottom:12px}
.field label{font-size:11.5px;font-weight:700;color:#334155}
input,textarea,select{width:100%;border:1px solid #cbd5e1;border-radius:9px;padding:9px 10px;font:inherit;font-size:12.5px;background:#fff;color:var(--ink);outline:none}
input:focus,textarea:focus,select:focus{border-color:#93c5fd;box-shadow:0 0 0 3px rgba(37,99,235,.1)}
textarea{min-height:108px;resize:vertical}
.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.reply-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:6px}
.banner{border-radius:12px;padding:10px 13px;font-size:12px;margin-bottom:14px;border:1px solid}
.banner.ok{background:var(--green-soft);border-color:#a7f3d0;color:#047857}
.banner.warn{background:var(--amber-soft);border-color:#fde68a;color:#92400e}
.markdown{font-size:13px;line-height:1.72;color:#334155;overflow-wrap:anywhere}
.markdown h1,.markdown h2,.markdown h3,.markdown h4{margin:18px 0 7px;color:var(--ink);letter-spacing:-.01em;line-height:1.35}
.markdown h1{font-size:20px}.markdown h2{font-size:17px}.markdown h3{font-size:14.5px}.markdown h4{font-size:13px}
.markdown p{margin:7px 0}
.markdown ul,.markdown ol{margin:7px 0;padding-left:22px}
.markdown li{margin:3px 0}
.markdown code{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:.9em;background:#f1f5f9;border:1px solid #e2e8f0;border-radius:4px;padding:1px 4px;color:#9f1239}
.markdown pre{background:#0f172a;color:#e2e8f0;border-radius:12px;padding:13px 14px;overflow:auto;font-size:11.5px;line-height:1.6}
.markdown pre code{background:none;border:0;padding:0;color:inherit}
.markdown table{font-size:12px;margin:10px 0}
.markdown th,.markdown td{border:1px solid #e2e8f0;padding:7px 9px}
.markdown th{background:#f8fafc}
.markdown blockquote{margin:10px 0;padding:8px 13px;border-left:3px solid #bfdbfe;background:var(--blue-soft);color:#475569;border-radius:0 8px 8px 0}
.markdown hr{border:0;border-top:1px solid var(--line);margin:16px 0}
.markdown a{font-weight:600}
.iframe-wrap{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:8px;box-shadow:0 18px 40px -36px rgba(15,23,42,.35)}
.dash-frame{width:100%;height:calc(100vh - 250px);min-height:520px;border:0;border-radius:12px;background:#fff}
.split{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(320px,.85fr);gap:16px;align-items:start}
.sticky{position:sticky;top:16px}
.kv{display:grid;grid-template-columns:120px 1fr;gap:6px 12px;font-size:12.5px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;font-weight:600;word-break:break-all}
.list{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.list li{display:flex;gap:8px;align-items:flex-start;font-size:12.5px;color:#475569}
.list li::before{content:"";width:6px;height:6px;border-radius:50%;background:#93c5fd;margin-top:7px;flex:0 0 auto}
.todo-title{font-weight:650;color:var(--ink)}
.todo-desc{margin-top:3px;color:#475569;white-space:pre-wrap;overflow-wrap:anywhere}
.todo-notes{margin-top:3px;color:var(--muted);font-size:11.5px;white-space:pre-wrap}
.todo-tags{margin-top:6px;display:flex;gap:4px;flex-wrap:wrap}
.login{max-width:440px;margin:60px auto}
.doc-layout{display:grid;grid-template-columns:270px minmax(0,1fr);gap:16px;align-items:start}
.doc-nav{display:grid;gap:3px}
.doc-nav a{display:block;padding:7px 9px;border-radius:8px;color:#475569;font-size:12.5px;word-break:break-all}
.doc-nav a:hover{background:#f8fafc;text-decoration:none}
.doc-nav a.active{background:var(--blue-soft);color:var(--blue-2);font-weight:700}
.doc-group-label{margin:14px 0 6px;color:var(--muted);font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;font-weight:750}
.doc-group-label:first-child{margin-top:0}
.doc-editor{min-height:420px;font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;font-size:12px;line-height:1.55;white-space:pre}
.footer{max-width:1240px;margin:0 auto;padding:0 24px 30px;color:#94a3b8;font-size:10.5px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
@media(max-width:900px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .split{grid-template-columns:1fr}
  .doc-layout{grid-template-columns:1fr}
  .sticky{position:static}
  .form-grid{grid-template-columns:1fr}
}
@media(max-width:560px){
  .grid{grid-template-columns:1fr}
  .top-inner,.container,.nav-inner,.footer{padding-left:16px;padding-right:16px}
  .page-head{align-items:flex-start;flex-direction:column}
  .dash-frame{height:calc(100vh - 300px);min-height:420px}
}
"""


def default_ui_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "host": UI_DEFAULT_HOST,
        "port": UI_DEFAULT_PORT,
        "base_path": UI_DEFAULT_BASE_PATH,
        "document_root": UI_DEFAULT_DOCUMENT_ROOT,
        "token_env": "EDWARD_UI_TOKEN",
    }


def ensure_ui_config() -> None:
    if not UI_CONFIG_FILE.exists():
        write_json_atomic(UI_CONFIG_FILE, default_ui_config())


def normalize_base_path(value: str | None) -> str:
    text = (value or "/").strip()
    if not text.startswith("/"):
        text = "/" + text
    if not text.endswith("/"):
        text += "/"
    return text


def ui_url(base_path: str, path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    if base_path == "/":
        return path
    return base_path.rstrip("/") + path


def is_loopback(host: str) -> bool:
    return host in {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def load_ui_config(args: argparse.Namespace | None = None) -> dict[str, Any]:
    data = default_ui_config()
    file_data = load_json(UI_CONFIG_FILE, {})
    if isinstance(file_data, dict):
        for key in ("enabled", "host", "port", "base_path", "document_root", "token", "token_env"):
            if key in file_data and file_data[key] is not None:
                data[key] = file_data[key]

    if args is not None:
        for key, attr in (
            ("host", "ui_host"),
            ("port", "ui_port"),
            ("base_path", "ui_base_path"),
            ("document_root", "ui_document_root"),
            ("token", "ui_token"),
        ):
            value = getattr(args, attr, None)
            if value not in (None, ""):
                data[key] = value

    token_env = str(data.get("token_env") or "EDWARD_UI_TOKEN")
    env_token = os.environ.get(token_env, "")
    if env_token:
        data["token"] = env_token

    data["enabled"] = bool(data.get("enabled", True))
    data["host"] = str(data.get("host") or UI_DEFAULT_HOST)
    try:
        data["port"] = int(data.get("port") or UI_DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("UI port 必须是整数")
    data["base_path"] = normalize_base_path(str(data.get("base_path") or "/"))
    document_root = Path(str(data.get("document_root") or UI_DEFAULT_DOCUMENT_ROOT)).expanduser()
    if not document_root.is_absolute():
        document_root = PROJECT_ROOT / document_root
    data["document_root"] = str(document_root.resolve())
    data["token"] = str(data.get("token") or "")
    data["token_env"] = token_env

    if not is_loopback(data["host"]) and not data["token"]:
        raise ValueError("非本机监听必须设置 UI token（EDWARD_UI_TOKEN 或 --ui-token）")
    return data


def ui_read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return default


def editable_doc_files() -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for domain, (label, root) in EDITABLE_DOC_ROOTS.items():
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.md")):
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            parts = relative.parts
            if any(part.startswith(".") or part == "__pycache__" for part in parts):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            files.append(
                {
                    "id": f"{domain}/{relative.as_posix()}",
                    "domain": domain,
                    "label": label,
                    "name": relative.as_posix(),
                    "path": path,
                }
            )
    return files


def resolve_editable_doc(rel_path: str) -> tuple[Path, str]:
    text = (rel_path or "").strip().replace("\\", "/")
    if not text or text.startswith("/"):
        raise ValueError("文件路径非法")
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("文件路径非法")
    domain, relative = parts[0], "/".join(parts[1:])
    root_entry = EDITABLE_DOC_ROOTS.get(domain)
    if root_entry is None or not relative:
        raise ValueError("文件不在允许编辑的目录内")
    root = root_entry[1]
    candidate = root / relative
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        raise ValueError("文件不在允许编辑的目录内")
    if candidate.is_symlink():
        raise ValueError("不允许编辑符号链接")
    if not resolved.is_file() or resolved.suffix.lower() != ".md":
        raise ValueError("只能编辑已存在的 Markdown 文件")
    return resolved, f"{domain}/{relative}"


def save_editable_doc(rel_path: str, content: str) -> dict[str, Any]:
    target, normalized = resolve_editable_doc(rel_path)
    encoded = content.encode("utf-8")
    if len(encoded) > DOC_CONTENT_MAX_BYTES:
        raise ValueError(f"内容超过上限 {DOC_CONTENT_MAX_BYTES // 1024} KiB")
    with state_lock():
        try:
            before_bytes = target.stat().st_size
        except OSError:
            before_bytes = 0
        write_text_atomic(target, content)
        data = load_doc_edits()
        entry = append_doc_edit(data, normalized, before_bytes, len(encoded))
        save_doc_edits(data)
    log_event("doc_edit", path=normalized, before_bytes=before_bytes, after_bytes=len(encoded))
    return entry


def ui_phase() -> str:
    text = ui_read_text(EXECUTION_DIR / "current_state.md")
    match = re.search(r"项目阶段[：:]\s*(.+)", text)
    if not match:
        return "—"
    value = re.split(r"[（(]", match.group(1).strip())[0].strip()
    return value.rstrip("。.") or "—"


def ui_wake_marker(text: str) -> bool | None:
    markers = re.findall(r"<!--\s*edward-wake:\s*(true|false)\s*-->", text, re.IGNORECASE)
    if not markers:
        return None
    return markers[-1].lower() == "true"


def ui_status_payload() -> dict[str, Any]:
    scheduler = load_scheduler()
    daemon = load_json(DAEMON_FILE, {})
    pid = daemon.get("pid") if isinstance(daemon, dict) else None
    seen = scheduler.get("seen_replies", {})
    current_replies = scan_replies()
    pending = [
        name
        for name, info in current_replies.items()
        if seen.get(name) != info["fingerprint"]
    ]
    latest = load_json(DASHBOARD_LATEST_FILE, {})
    latest = latest if isinstance(latest, dict) else {}
    return {
        "phase": ui_phase(),
        "next_wake_at": scheduler.get("next_wake_at"),
        "last_run_id": scheduler.get("last_run_id"),
        "last_run_started_at": scheduler.get("last_run_started_at"),
        "last_run_finished_at": scheduler.get("last_run_finished_at"),
        "last_run_exit": scheduler.get("last_run_exit"),
        "last_wake_reason": scheduler.get("last_wake_reason"),
        "paused": bool(scheduler.get("paused")),
        "work_mode": normalize_work_mode(scheduler.get("work_mode")),
        "presence": presence_snapshot(scheduler),
        "evolution": evolution_state(scheduler),
        "schedule_source": scheduler.get("schedule_source"),
        "default_interval_minutes": scheduler.get("default_interval_minutes", DEFAULT_INTERVAL_MINUTES),
        "wake_on_reply": bool(scheduler.get("wake_on_reply", True)),
        "retry_at": scheduler.get("retry_at"),
        "daemon": {"pid": pid, "running": pid_alive(pid)},
        "pending_replies": pending,
        "report_count": len(list(REPORTS_DIR.glob("*.md"))),
        "dashboard_updated_at": latest.get("updated_at"),
    }


def ui_reports_payload() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for path in REPORTS_DIR.glob("*.md"):
        try:
            stat = path.stat()
        except OSError:
            continue
        reply_path = REPLIES_DIR / path.name
        reply_text = ui_read_text(reply_path)
        wake = ui_wake_marker(reply_text)
        result.append(
            {
                "run_id": path.stem,
                "filename": path.name,
                "mtime": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
                "size": stat.st_size,
                "reply_exists": reply_path.exists(),
                "wake": wake,
                "path": str(path),
            }
        )
    result.sort(key=lambda item: item["mtime"], reverse=True)
    return result


def ui_timeline_payload() -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    if EVENT_LOG.exists():
        for line in ui_read_text(EVENT_LOG).splitlines()[-500:]:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(event)

    runs: dict[str, dict[str, Any]] = {}
    for event in events:
        run_id = event.get("run_id")
        if not run_id:
            continue
        run = runs.setdefault(str(run_id), {"run_id": str(run_id)})
        if event.get("event") == "run_start":
            run["started_at"] = event.get("ts")
            run["reason"] = event.get("reason")
        elif event.get("event") == "run_end":
            run["finished_at"] = event.get("ts")
            run["exit_code"] = event.get("exit_code")
            run["reason"] = run.get("reason") or event.get("reason")

    for run in runs.values():
        try:
            start = parse_datetime(run.get("started_at"))
            end = parse_datetime(run.get("finished_at"))
            if start and end:
                run["duration_seconds"] = int((end - start).total_seconds())
        except ValueError:
            pass

    ordered_runs = sorted(
        runs.values(),
        key=lambda item: item.get("started_at") or "",
        reverse=True,
    )
    return {
        "scheduler": load_scheduler(),
        "runs": ordered_runs[:30],
        "events": list(reversed(events[-60:])),
    }


def ui_md_inline(text: str) -> str:
    value = html_lib.escape(text)
    value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
    value = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", value)
    value = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", value)
    value = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2" target="_blank" rel="noreferrer">\1</a>',
        value,
    )
    return value


def ui_split_table_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip() for cell in line.split("|")]


def ui_is_table_sep(line: str) -> bool:
    cells = ui_split_table_row(line)
    if not cells:
        return False
    return all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in cells)


def ui_is_block_start(line: str) -> bool:
    return bool(
        re.match(r"^(#{1,6}\s+|```|>\s?|[-*+]\s+|\d+\.\s+)", line)
        or re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", line)
    )


def render_markdown(text: str) -> str:
    lines = (text or "").replace("\r\n", "\n").split("\n")
    output: list[str] = []
    index = 0
    total = len(lines)

    while index < total:
        line = lines[index]
        if not line.strip():
            index += 1
            continue

        if line.startswith("```"):
            language = line[3:].strip()
            index += 1
            code: list[str] = []
            while index < total and not lines[index].startswith("```"):
                code.append(lines[index])
                index += 1
            index += 1
            cls = f' class="language-{html_lib.escape(language)}"' if language else ""
            output.append(f"<pre><code{cls}>{html_lib.escape(chr(10).join(code))}</code></pre>")
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            level = len(heading.group(1))
            output.append(f"<h{level}>{ui_md_inline(heading.group(2).strip())}</h{level}>")
            index += 1
            continue

        if re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", line):
            output.append("<hr>")
            index += 1
            continue

        if "|" in line and index + 1 < total and ui_is_table_sep(lines[index + 1]):
            headers = ui_split_table_row(line)
            index += 2
            rows: list[list[str]] = []
            while index < total and lines[index].strip() and "|" in lines[index]:
                rows.append(ui_split_table_row(lines[index]))
                index += 1
            output.append('<div class="table-wrap"><table><thead><tr>')
            output.extend(f"<th>{ui_md_inline(cell)}</th>" for cell in headers)
            output.append("</tr></thead><tbody>")
            for row in rows:
                output.append("<tr>")
                output.extend(f"<td>{ui_md_inline(cell)}</td>" for cell in row)
                output.append("</tr>")
            output.append("</tbody></table></div>")
            continue

        if re.match(r"^\s*>\s?", line):
            quote: list[str] = []
            while index < total and re.match(r"^\s*>\s?", lines[index]):
                quote.append(re.sub(r"^\s*>\s?", "", lines[index]))
                index += 1
            output.append(f"<blockquote>{render_markdown(chr(10).join(quote))}</blockquote>")
            continue

        unordered = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if unordered:
            items: list[str] = []
            while index < total:
                match = re.match(r"^\s*[-*+]\s+(.*)$", lines[index])
                if not match:
                    break
                items.append(f"<li>{ui_md_inline(match.group(1))}</li>")
                index += 1
            output.append("<ul>" + "".join(items) + "</ul>")
            continue

        ordered = re.match(r"^\s*\d+\.\s+(.*)$", line)
        if ordered:
            items = []
            while index < total:
                match = re.match(r"^\s*\d+\.\s+(.*)$", lines[index])
                if not match:
                    break
                items.append(f"<li>{ui_md_inline(match.group(1))}</li>")
                index += 1
            output.append("<ol>" + "".join(items) + "</ol>")
            continue

        paragraph: list[str] = []
        while index < total:
            current = lines[index]
            if not current.strip() or ui_is_block_start(current):
                break
            if "|" in current and index + 1 < total and ui_is_table_sep(lines[index + 1]):
                break
            paragraph.append(current.strip())
            index += 1
        if paragraph:
            output.append(f"<p>{ui_md_inline(' '.join(paragraph))}</p>")

    return "\n".join(output)


def ui_metric_state(record: dict[str, Any]) -> tuple[str, str]:
    if record.get("status") == "error":
        return "异常", "rose"
    value = record.get("value")
    target = record.get("target")
    if value is None:
        return "无数据", "blue"
    if target is None:
        return "—", "blue"
    try:
        value_number = float(value)
        target_number = float(target)
    except (TypeError, ValueError):
        return "—", "blue"
    direction = str(record.get("direction") or "up").lower()
    achieved = value_number >= target_number if direction == "up" else value_number <= target_number
    return ("达标", "green") if achieved else ("进行中", "amber")


def ui_format_value(value: Any, unit: Any) -> str:
    text = format_number(value)
    unit_text = str(unit or "").strip()
    if value is None:
        return "—"
    if not unit_text:
        return text
    if unit_text == "%":
        return f"{text}%"
    return f"{text} {unit_text}"


def ui_format_duration(seconds: Any) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "—"
    if total < 0:
        return "—"
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"


def ui_todo_badge(todo: dict[str, Any], kind: str = "status") -> str:
    if kind == "priority":
        label = TODO_PRIORITY_LABELS.get(str(todo.get("priority")), str(todo.get("priority") or "—"))
        badge = TODO_PRIORITY_BADGES.get(str(todo.get("priority")), "")
        return f'<span class="badge {badge}">{html_lib.escape(label)}优先级</span>'
    label = TODO_STATUS_LABELS.get(str(todo.get("status")), str(todo.get("status") or "—"))
    badge = TODO_STATUS_BADGES.get(str(todo.get("status")), "")
    return f'<span class="badge {badge}">{html_lib.escape(label)}</span>'


def ui_todo_due_markup(todo: dict[str, Any]) -> str:
    state = todo_due_state(todo)
    due = todo.get("due_at")
    if not due:
        return '<span class="muted">无截止</span>'
    badge = ""
    if state == "overdue":
        badge = "rose"
    elif state in {"today", "soon"}:
        badge = "amber"
    elif state == "done":
        badge = "green"
    text = todo_due_text(todo) if state not in {"done", "cancelled"} else ""
    due_text = html_lib.escape(str(due))
    if text:
        return (
            f'<div><span class="badge {badge}">{html_lib.escape(text)}</span></div>'
            f'<div class="muted small">{due_text}</div>'
        )
    return f'<div class="muted small">{due_text}</div>'


def ui_todo_open_table(open_items: list[dict[str, Any]]) -> str:
    if not open_items:
        return '<div class="empty">当前没有未完成待办。</div>'
    rows = []
    for todo in open_items:
        description = str(todo.get("description") or "").strip()
        notes = str(todo.get("notes") or "").strip()
        detail = ""
        if description:
            detail += f'<div class="todo-desc">{html_lib.escape(description)}</div>'
        if notes:
            detail += f'<div class="todo-notes">备注：{html_lib.escape(notes)}</div>'
        tags = todo.get("tags") or []
        tag_html = "".join(
            f'<span class="badge">{html_lib.escape(str(tag))}</span> ' for tag in tags
        )
        tag_block = f'<div class="todo-tags">{tag_html}</div>' if tag_html else ""
        rows.append(
            "<tr>"
            f"<td>{ui_todo_badge(todo)}</td>"
            f"<td>{ui_todo_badge(todo, 'priority')}</td>"
            f"<td><div class='todo-title'>{html_lib.escape(str(todo.get('title') or '—'))}</div>"
            f"{detail}{tag_block}</td>"
            f"<td>{ui_todo_due_markup(todo)}</td>"
            f"<td><div>{html_lib.escape(str(todo.get('source') or '—'))}</div>"
            f"<div class='muted small'>{html_lib.escape(str(todo.get('created_at') or '—'))}</div></td>"
            f"<td><code>{html_lib.escape(str(todo.get('id') or '—'))}</code></td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        "<thead><tr><th>状态</th><th>优先级</th><th>待办</th><th>截止</th><th>来源 / 创建</th><th>ID</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def ui_todo_history_table(history: list[dict[str, Any]]) -> str:
    if not history:
        return '<div class="empty">还没有完成或取消的待办。</div>'
    rows = []
    for todo in history[:50]:
        finish = todo.get("completed_at") or todo.get("cancelled_at") or todo.get("updated_at")
        rows.append(
            "<tr>"
            f"<td>{ui_todo_badge(todo)}</td>"
            f"<td>{html_lib.escape(str(todo.get('title') or '—'))}</td>"
            f"<td>{html_lib.escape(str(finish or '—'))}</td>"
            f"<td>{html_lib.escape(str(todo.get('source') or '—'))}</td>"
            f"<td><code>{html_lib.escape(str(todo.get('id') or '—'))}</code></td>"
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table>'
        "<thead><tr><th>状态</th><th>待办</th><th>完成 / 取消时间</th><th>来源</th><th>ID</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def ui_todos_payload() -> dict[str, Any]:
    data = load_todos()
    items: list[dict[str, Any]] = []
    for todo in data.get("todos", []):
        enriched = dict(todo)
        enriched["due_state"] = todo_due_state(todo)
        enriched["due_text"] = todo_due_text(todo)
        enriched["status_label"] = TODO_STATUS_LABELS.get(todo["status"], todo["status"])
        enriched["priority_label"] = TODO_PRIORITY_LABELS.get(todo["priority"], todo["priority"])
        items.append(enriched)
    items.sort(key=todo_sort_key)
    return {
        "generated_at": iso(now()),
        "summary": todo_summary(data),
        "todos": items,
    }


def ui_todo_summary_card(config: dict[str, Any]) -> str:
    data = load_todos()
    summary = todo_summary(data)
    open_items = sorted((todo for todo in data.get("todos", []) if todo_is_open(todo)), key=todo_sort_key)
    rows = []
    for todo in open_items[:5]:
        rows.append(
            "<li>"
            f"{ui_todo_badge(todo)} {html_lib.escape(str(todo.get('title') or '—'))} "
            f"<span class='muted small'>· {html_lib.escape(todo_due_text(todo))}"
            f"{' · ' + html_lib.escape(str(todo.get('due_at'))) if todo.get('due_at') else ''}</span>"
            "</li>"
        )
    body = (
        f'<ul class="list">{"".join(rows)}</ul>'
        if rows
        else '<div class="empty">当前没有未完成待办。</div>'
    )
    return f"""
    <div class="card">
      <h3>待办清单
        <span class="muted small">未完成 {summary['open']} · 逾期 {summary['overdue']} · 今日 {summary['today']} · 已完成 {summary['completed']}</span>
      </h3>
      {body}
      <div style="margin-top:12px"><a class="btn" href="{ui_url(config['base_path'], '/todos')}">查看全部待办 →</a></div>
    </div>
    """


def ui_page_todos(config: dict[str, Any]) -> str:
    data = load_todos()
    summary = todo_summary(data)
    open_items = sorted((todo for todo in data.get("todos", []) if todo_is_open(todo)), key=todo_sort_key)
    history = sorted(
        (todo for todo in data.get("todos", []) if not todo_is_open(todo)),
        key=completed_sort_key,
        reverse=True,
    )
    next_due = summary.get("next_due_at") or "未设置"
    updated = summary.get("updated_at") or "—"
    content = f"""
    <div class="page-head">
      <div><h2>待办清单</h2><div class="sub">Edward 自行梳理与人类要求产生的 todo · 数据源 edward/execution/todos.json</div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/timeline')}">执行时间</a>
    </div>
    <div class="grid">
      <div class="stat"><div class="label">未完成</div><div class="value">{summary['open']}</div><div class="hint">总计 {summary['total']} 项</div></div>
      <div class="stat"><div class="label">逾期</div><div class="value">{summary['overdue']}</div><div class="hint">今日到期 {summary['today']} 项</div></div>
      <div class="stat"><div class="label">最近截止</div><div class="value" style="font-size:14px">{html_lib.escape(str(next_due))}</div><div class="hint">{html_lib.escape(str(summary.get('next_due_text') or '未设置'))}</div></div>
      <div class="stat"><div class="label">已完成</div><div class="value">{summary['completed']}</div><div class="hint">已取消 {summary['cancelled']} 项</div></div>
    </div>
    <div class="card">
      <h3>未完成 <span class="muted small">按截止时间与优先级排序 · 最后更新 {html_lib.escape(str(updated))}</span></h3>
      {ui_todo_open_table(open_items)}
    </div>
    <div class="card">
      <h3>完成记录 <span class="muted small">最近 50 项</span></h3>
      {ui_todo_history_table(history)}
    </div>
    """
    return ui_layout(config, "待办清单", "/todos", content)


def ui_team_badge(summary: dict[str, Any]) -> tuple[str, str]:
    status = summary.get("effective_status")
    if status == "approved":
        if summary.get("synced"):
            return "已批准 · 已同步", "green"
        return "已批准 · 待同步", "amber"
    if status == "draft":
        return "待评审", "blue"
    if status == "changed":
        return "待重新评审", "rose"
    if status == "invalid":
        return "协议非法", "rose"
    return "未初始化", "rose"


def ui_team_summary_card(config: dict[str, Any]) -> str:
    team = load_team()
    summary = team_summary(team)
    label, badge = ui_team_badge(summary)
    role_chips = "".join(
        f'<span class="badge blue">{html_lib.escape(str(role.get("title") or role.get("id")))}</span> '
        for role in team.get("roles", [])
    )
    body = (
        f'<div class="todo-tags">{role_chips}</div>'
        if role_chips
        else '<div class="empty">团队编制尚未设计。</div>'
    )
    return f"""
    <div class="card">
      <h3>团队编制
        <span class="badge {badge}">{html_lib.escape(label)}</span>
        <span class="muted small">角色 {summary['role_count']} · 工序 {summary['phase_count']} · 策略 {html_lib.escape(str(summary['strategy']))}</span>
      </h3>
      <div class="muted small" style="margin-bottom:8px">{html_lib.escape(summary['name'] or '未命名团队')} · {html_lib.escape(summary['objective'] or '目标待对齐')}</div>
      {body}
      <div style="margin-top:12px"><a class="btn" href="{ui_url(config['base_path'], '/team')}">查看排兵布阵 →</a></div>
    </div>
    """


def ui_page_team(config: dict[str, Any]) -> str:
    team = load_team()
    summary = team_summary(team)
    label, badge = ui_team_badge(summary)
    errors = summary.get("errors") or []
    error_html = (
        '<div class="banner warn"><b>启动闸门未通过：</b>'
        + "；".join(html_lib.escape(str(error)) for error in errors)
        + "。完成评审并同步前，Edward 不得开展实质工作。</div>"
        if errors
        else ""
    )
    if summary.get("effective_status") == "approved" and summary.get("synced"):
        gate = '<div class="banner ok">团队协议已批准并同步，Edward 每次上班必须按此编制派发 subagent。</div>'
    elif summary.get("effective_status") == "approved":
        gate = '<div class="banner warn">团队已批准但尚未同步到 opencode。运行 <code>edward team sync</code> 并重启班次后才会生效。</div>'
    else:
        gate = '<div class="banner warn">团队尚未获批：当前处于初始化/评审阶段，不能按此团队开工。</div>'

    role_rows = []
    for role in team.get("roles", []):
        responsibilities_html = "".join(
            f"<li>{html_lib.escape(str(item))}</li>" for item in role.get("responsibilities") or []
        )
        deliverables_html = "".join(
            f"<li>{html_lib.escape(str(item))}</li>" for item in role.get("deliverables") or []
        )
        responsibilities = responsibilities_html or '<li class="muted">未填写</li>'
        deliverables = deliverables_html or '<li class="muted">—</li>'
        permissions = role.get("permissions") or {}
        permission_text = " · ".join(
            f"{html_lib.escape(str(key))}={html_lib.escape(str(value))}"
            for key, value in permissions.items()
        )
        agent = team_agent_name(role)
        role_rows.append(
            "<tr>"
            f"<td><div class='todo-title'>{html_lib.escape(str(role.get('title') or '—'))}</div>"
            f"<code>{html_lib.escape(str(role.get('id') or '—'))}</code></td>"
            f"<td>{html_lib.escape(str(role.get('description') or '—'))}</td>"
            f"<td><ul class='list'>{responsibilities}</ul></td>"
            f"<td><ul class='list'>{deliverables}</ul></td>"
            f"<td><code>{html_lib.escape(agent)}</code><div class='muted small'>{html_lib.escape(permission_text)}</div></td>"
            "</tr>"
        )
    roles_table = (
        '<div class="table-wrap"><table>'
        "<thead><tr><th>角色</th><th>定位</th><th>责任</th><th>交付物</th><th>subagent / 权限</th></tr></thead>"
        f"<tbody>{''.join(role_rows)}</tbody></table></div>"
        if role_rows
        else '<div class="empty">尚未定义角色。</div>'
    )

    phase_rows = []
    for phase in team.get("workflow", []):
        phase_rows.append(
            "<tr>"
            f"<td><code>{html_lib.escape(str(phase.get('phase') or '—'))}</code></td>"
            f"<td>{html_lib.escape(' → '.join(phase.get('roles') or []))}</td>"
            f"<td>{html_lib.escape(str(phase.get('description') or '—'))}</td>"
            "</tr>"
        )
    workflow_table = (
        '<div class="table-wrap"><table>'
        "<thead><tr><th>工序</th><th>角色顺序</th><th>说明</th></tr></thead>"
        f"<tbody>{''.join(phase_rows)}</tbody></table></div>"
        if phase_rows
        else '<div class="empty">尚未编排工序。</div>'
    )

    rules = (team.get("orchestration") or {}).get("rules") or []
    rules_html = (
        '<ul class="list">'
        + "".join(f"<li>{html_lib.escape(str(rule))}</li>" for rule in rules)
        + "</ul>"
        if rules
        else '<div class="empty">尚未填写编排规则。</div>'
    )

    content = f"""
    <div class="page-head">
      <div><h2>团队编制</h2><div class="sub">排兵布阵记录于 edward/execution/team.yaml · 批准后同步为 opencode subagent</div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/todos')}">查看待办</a>
    </div>
    {gate}
    {error_html}
    <div class="grid">
      <div class="stat"><div class="label">团队状态</div><div class="value" style="font-size:15px">{html_lib.escape(label)}</div><div class="hint">{html_lib.escape(summary['name'] or '未命名团队')}</div></div>
      <div class="stat"><div class="label">角色</div><div class="value">{summary['role_count']}</div><div class="hint">工序 {summary['phase_count']} 个</div></div>
      <div class="stat"><div class="label">协同策略</div><div class="value" style="font-size:15px">{html_lib.escape(str(summary['strategy']))}</div><div class="hint">subagent 前缀 edward-</div></div>
      <div class="stat"><div class="label">同步状态</div><div class="value" style="font-size:15px">{'已同步' if summary['synced'] else '未同步'}</div><div class="hint">{html_lib.escape(str(summary.get('synced_at') or '—'))}</div></div>
    </div>
    <div class="card">
      <h3>批准信息</h3>
      <dl class="kv">
        <dt>团队目标</dt><dd>{html_lib.escape(summary['objective'] or '—')}</dd>
        <dt>批准人</dt><dd>{html_lib.escape(str(summary.get('approved_by') or '—'))}</dd>
        <dt>批准时间</dt><dd>{html_lib.escape(str(summary.get('approved_at') or '—'))}</dd>
        <dt>评审依据</dt><dd>{html_lib.escape(str(summary.get('approval_reference') or '—'))}</dd>
        <dt>协议文件</dt><dd><code>{html_lib.escape(str(TEAM_FILE))}</code></dd>
        <dt>生效方式</dt><dd>人类批准 → <code>edward team sync</code> → 下一班次加载 subagent（当前进程不热更新）</dd>
      </dl>
    </div>
    <div class="card">
      <h3>排兵布阵</h3>
      {roles_table}
    </div>
    <div class="card">
      <h3>工序编排</h3>
      {workflow_table}
    </div>
    <div class="card">
      <h3>编排规则</h3>
      {rules_html}
    </div>
    """
    return ui_layout(config, "团队编制", "/team", content)


def ui_layout(config: dict[str, Any], title: str, active: str, content: str, status: dict[str, Any] | None = None) -> str:
    status = status or ui_status_payload()
    base_path = config["base_path"]
    nav_items = [
        ("/", "看板"),
        ("/team", "团队"),
        ("/todos", "待办"),
        ("/timeline", "执行时间"),
        ("/plan", "计划"),
        ("/docs", "文档"),
        ("/knowledge", "知识库"),
        ("/reports", "汇报"),
    ]
    nav_html = "".join(
        f'<a class="{"active" if path == active else ""}" href="{ui_url(base_path, path)}">{label}</a>'
        for path, label in nav_items
    )
    next_wake = status.get("next_wake_at") or ""
    next_display = (
        f'<span data-countdown="{html_lib.escape(str(next_wake))}">{html_lib.escape(str(next_wake))}</span>'
        if next_wake
        else "未设置"
    )
    paused_class = " paused" if status.get("paused") else ""
    paused_text = "已暂停" if status.get("paused") else "运行中"
    last_run = html_lib.escape(str(status.get("last_run_id") or "无"))
    phase = html_lib.escape(str(status.get("phase") or "—"))
    daemon_running = status.get("daemon", {}).get("running")
    daemon_text = "服务在线" if daemon_running else "服务离线"
    work_mode = html_lib.escape(str(status.get("work_mode") or DEFAULT_WORK_MODE))
    presence_text = "在场" if status.get("presence", {}).get("present") else "无人"
    presence_url_js = json.dumps(ui_url(base_path, "/api/presence"))

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_lib.escape(title)} · Edward</title>
<style>{UI_CSS}</style>
</head>
<body>
<header class="top">
  <div class="top-inner">
    <div class="brand">
      <div class="logo">E</div>
      <div>
        <h1>Edward</h1>
        <p>Project Owner Workspace</p>
      </div>
    </div>
    <div class="status-row">
      <span class="pill">阶段 <b>{phase}</b></span>
      <span class="pill{paused_class}"><span class="dot"></span>{paused_text}</span>
      <span class="pill">模式 <b>{work_mode}</b> · {presence_text}</span>
      <span class="pill">下次唤醒 <b>{next_display}</b></span>
      <span class="pill">上次运行 <b>{last_run}</b></span>
      <span class="pill">{daemon_text}</span>
    </div>
  </div>
</header>
<nav class="nav"><div class="nav-inner">{nav_html}</div></nav>
<main class="container">{content}</main>
<footer class="footer">
  <span>Edward · {html_lib.escape(str(PROJECT_ROOT))}</span>
  <span>本机 UI · 回复写入 report-reply · <a href="{ui_url(base_path, '/timeline')}">执行时间</a></span>
</footer>
<script>
(function(){{
  function fmt(ms){{
    if(ms <= 0) return '已到期';
    var s=Math.floor(ms/1000), d=Math.floor(s/86400); s-=d*86400;
    var h=Math.floor(s/3600); s-=h*3600;
    var m=Math.floor(s/60); s-=m*60;
    if(d) return d+'天 '+h+'小时';
    if(h) return h+'小时 '+m+'分钟';
    if(m) return m+'分钟 '+s+'秒';
    return s+'秒';
  }}
  document.querySelectorAll('[data-countdown]').forEach(function(el){{
    var target=new Date(el.getAttribute('data-countdown')).getTime();
    if(isNaN(target)) return;
    function tick(){{ el.textContent=fmt(target-Date.now()); }}
    tick(); setInterval(tick,1000);
  }});
  var presenceUrl = {presence_url_js};
  function pulse(){{
    if (document.visibilityState === 'visible') {{
      fetch(presenceUrl, {{credentials: 'same-origin'}}).catch(function(){{}});
    }}
  }}
  pulse();
  setInterval(pulse, {PRESENCE_POLL_SECONDS * 1000});
  document.addEventListener('visibilitychange', pulse);
}})();
</script>
</body>
</html>"""


def ui_page_dashboard(config: dict[str, Any]) -> str:
    base_path = config["base_path"]
    team_card = ui_team_summary_card(config)
    todo_card = ui_todo_summary_card(config)
    custom_index = Path(config["document_root"]) / "index.html"
    if custom_index.exists():
        content = f"""
        <div class="page-head">
          <div><h2>看板</h2><div class="sub">自定义看板由 Edward 生成 · 数据来自 dashboard/data/latest.json</div></div>
          <a class="btn" href="{ui_url(base_path, '/custom/')}" target="_blank" rel="noreferrer">新窗口打开 ↗</a>
        </div>
        {team_card}
        {todo_card}
        <div class="iframe-wrap"><iframe class="dash-frame" src="{ui_url(base_path, '/custom/')}" loading="lazy"></iframe></div>
        """
        return ui_layout(config, "看板", "/", content)

    dashboard_text = ui_read_text(DASHBOARD_FILE)
    latest = load_json(DASHBOARD_LATEST_FILE, {})
    metrics = latest.get("metrics", {}) if isinstance(latest, dict) else {}
    latest_html = ""
    if isinstance(metrics, dict) and metrics:
        rows = []
        for metric_id, record in metrics.items():
            if not isinstance(record, dict):
                continue
            value = record.get("value")
            target = record.get("target")
            unit = record.get("unit") or ""
            value_text = ui_format_value(value, unit)
            target_text = ui_format_value(target, unit)
            status_text, badge = ui_metric_state(record)
            rows.append(
                f"<tr><td>{html_lib.escape(str(record.get('name') or metric_id))}</td>"
                f"<td>{html_lib.escape(value_text)}</td><td>{html_lib.escape(target_text)}</td>"
                f"<td><span class='badge {badge}'>{html_lib.escape(status_text)}</span></td>"
                f"<td class='muted'>{html_lib.escape(str(record.get('observed_at') or '—'))}</td></tr>"
            )
        latest_html = (
            '<div class="card"><h3>最新指标</h3><div class="table-wrap"><table>'
            "<thead><tr><th>指标</th><th>当前值</th><th>目标</th><th>状态</th><th>观测时间</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div></div>"
        )

    if dashboard_text:
        body = f'<div class="card"><div class="markdown">{render_markdown(dashboard_text)}</div></div>'
    else:
        body = (
            '<div class="empty">还没有看板。Edward 会在目标确定后生成 '
            '<code>dashboard/index.html</code>，或写入 <code>dashboard.md</code>。</div>'
        )
    content = f"""
    <div class="page-head">
      <div><h2>看板</h2><div class="sub">当前为默认看板 · 自定义页面放在 dashboard/index.html</div></div>
      <a class="btn" href="{ui_url(base_path, '/timeline')}">查看执行时间</a>
    </div>
    {team_card}
    {todo_card}
    {latest_html}
    {body}
    """
    return ui_layout(config, "看板", "/", content)


def ui_page_timeline(config: dict[str, Any]) -> str:
    status = ui_status_payload()
    timeline = ui_timeline_payload()
    scheduler = timeline["scheduler"]
    runs = timeline["runs"]
    events = timeline["events"]
    next_wake = status.get("next_wake_at") or "未设置"
    last_start = status.get("last_run_started_at") or "—"
    last_finish = status.get("last_run_finished_at") or "—"
    paused = "是" if status.get("paused") else "否"
    source = status.get("schedule_source") or "—"
    interval = status.get("default_interval_minutes", DEFAULT_INTERVAL_MINUTES)
    pending = len(status.get("pending_replies", []))

    run_rows = []
    for run in runs:
        exit_code = run.get("exit_code")
        badge = "green" if exit_code == 0 else ("rose" if exit_code is not None else "blue")
        run_rows.append(
            "<tr>"
            f"<td><code>{html_lib.escape(str(run.get('run_id')))}</code></td>"
            f"<td>{html_lib.escape(str(run.get('reason') or '—'))}</td>"
            f"<td>{html_lib.escape(str(run.get('started_at') or '—'))}</td>"
            f"<td>{html_lib.escape(ui_format_duration(run.get('duration_seconds')))}</td>"
            f"<td><span class='badge {badge}'>{html_lib.escape(str(exit_code if exit_code is not None else '运行中'))}</span></td>"
            "</tr>"
        )

    event_rows = []
    for event in events[:30]:
        detail = ", ".join(
            f"{key}={value}"
            for key, value in event.items()
            if key not in {"ts", "event"} and value not in (None, "", [])
        )
        event_rows.append(
            "<tr>"
            f"<td class='muted'>{html_lib.escape(str(event.get('ts') or '—'))}</td>"
            f"<td><code>{html_lib.escape(str(event.get('event') or '—'))}</code></td>"
            f"<td class='muted'>{html_lib.escape(detail or '—')}</td>"
            "</tr>"
        )

    content = f"""
    <div class="page-head">
      <div><h2>执行时间</h2><div class="sub">调度状态、下一次唤醒、最近班次与事件</div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/reports')}">查看汇报</a>
    </div>
    <div class="grid">
      <div class="stat"><div class="label">下次唤醒</div><div class="value" data-countdown="{html_lib.escape(str(next_wake if next_wake != '未设置' else ''))}">{html_lib.escape(str(next_wake))}</div><div class="hint">source={html_lib.escape(str(source))}</div></div>
      <div class="stat"><div class="label">默认间隔</div><div class="value">{html_lib.escape(str(interval))}m</div><div class="hint">暂停：{html_lib.escape(paused)}</div></div>
      <div class="stat"><div class="label">上次运行</div><div class="value">{html_lib.escape(str(status.get('last_run_id') or '—'))}</div><div class="hint">exit={html_lib.escape(str(status.get('last_run_exit')))}</div></div>
      <div class="stat"><div class="label">待处理回复</div><div class="value">{pending}</div><div class="hint">报告总数：{status.get('report_count', 0)}</div></div>
    </div>
    <div class="card">
      <h3>调度详情</h3>
      <dl class="kv">
        <dt>上次开始</dt><dd>{html_lib.escape(str(last_start))}</dd>
        <dt>上次结束</dt><dd>{html_lib.escape(str(last_finish))}</dd>
        <dt>唤醒原因</dt><dd>{html_lib.escape(str(status.get('last_wake_reason') or '—'))}</dd>
        <dt>看板更新</dt><dd>{html_lib.escape(str(status.get('dashboard_updated_at') or '—'))}</dd>
        <dt>服务</dt><dd>{'在线' if status['daemon']['running'] else '离线'} · pid={html_lib.escape(str(status['daemon']['pid'] or '—'))}</dd>
        <dt>调度源</dt><dd>{html_lib.escape(str(SCHEDULER_FILE))}</dd>
      </dl>
    </div>
    <div class="card">
      <h3>最近班次</h3>
      <div class="table-wrap"><table><thead><tr><th>run-id</th><th>原因</th><th>开始</th><th>时长</th><th>退出</th></tr></thead>
      <tbody>{''.join(run_rows) if run_rows else '<tr><td colspan="5" class="muted">暂无运行记录</td></tr>'}</tbody></table></div>
    </div>
    <div class="card">
      <h3>最近事件</h3>
      <div class="table-wrap"><table><thead><tr><th>时间</th><th>事件</th><th>详情</th></tr></thead>
      <tbody>{''.join(event_rows) if event_rows else '<tr><td colspan="3" class="muted">暂无事件</td></tr>'}</tbody></table></div>
    </div>
    """
    return ui_layout(config, "执行时间", "/timeline", content, status)


def ui_page_plan(config: dict[str, Any]) -> str:
    sections = [
        ("目标", EXECUTION_DIR / "goal.md"),
        ("计划", EXECUTION_DIR / "plan.md"),
        ("当前状态", EXECUTION_DIR / "current_state.md"),
    ]
    cards = []
    for title, path in sections:
        text = ui_read_text(path)
        body = f'<div class="markdown">{render_markdown(text)}</div>' if text else '<div class="empty">文件为空或不存在</div>'
        cards.append(f'<div class="card"><h3>{html_lib.escape(title)} <span class="muted small">{html_lib.escape(str(path.relative_to(PROJECT_ROOT)))}</span></h3>{body}</div>')
    content = f"""
    <div class="page-head">
      <div><h2>计划</h2><div class="sub">目标、Plan Book 与当前自然语言状态</div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/timeline')}">执行时间</a>
    </div>
    {''.join(cards)}
    """
    return ui_layout(config, "计划", "/plan", content)


def ui_page_docs(config: dict[str, Any], doc_id: str | None = None) -> str | None:
    base_path = config["base_path"]
    if not doc_id:
        doc_id = "notebook" if "notebook" in EXECUTION_DOCS else next(iter(EXECUTION_DOCS))
    if doc_id not in EXECUTION_DOCS:
        return None

    nav_rows = []
    for key, (label, path) in EXECUTION_DOCS.items():
        active = ' class="active"' if key == doc_id else ""
        relative = path.relative_to(PROJECT_ROOT)
        nav_rows.append(
            f'<a{active} href="{ui_url(base_path, "/docs")}?doc={quote(key)}">'
            f"<b>{html_lib.escape(label)}</b><br><span class=\"muted small\">{html_lib.escape(str(relative))}</span></a>"
        )

    label, path = EXECUTION_DOCS[doc_id]
    text = ui_read_text(path)
    body = (
        f'<div class="markdown">{render_markdown(text)}</div>'
        if text.strip()
        else '<div class="empty">文件为空或不存在</div>'
    )
    updated = "—"
    try:
        updated = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        pass

    content = f"""
    <div class="page-head">
      <div><h2>文档 · {html_lib.escape(label)}</h2><div class="sub">执行域固定文档 · 只读 · 最后修改 {html_lib.escape(updated)}</div></div>
      <a class="btn" href="{ui_url(base_path, '/knowledge')}">编辑知识库</a>
    </div>
    <div class="doc-layout">
      <div class="card"><div class="doc-group-label">执行域</div><div class="doc-nav">{''.join(nav_rows)}</div></div>
      <div class="card">{body}</div>
    </div>
    """
    return ui_layout(config, "文档", "/docs", content)


def ui_page_knowledge(config: dict[str, Any], selected: str | None = None, saved: bool = False) -> str | None:
    base_path = config["base_path"]
    files = editable_doc_files()
    ids = {item["id"] for item in files}
    if selected in (None, "") and files:
        selected = files[0]["id"]
    if selected and selected not in ids:
        return None

    current = next((item for item in files if item["id"] == selected), None)
    nav_html = ""
    for domain, (label, _root) in EDITABLE_DOC_ROOTS.items():
        nav_html += f'<div class="doc-group-label">{html_lib.escape(label)}</div>'
        linked = [item for item in files if item["domain"] == domain]
        if not linked:
            nav_html += '<div class="muted small" style="padding:4px 9px">暂无 Markdown 文件</div>'
            continue
        links = []
        for item in linked:
            active = ' class="active"' if item["id"] == selected else ""
            links.append(
                f'<a{active} href="{ui_url(base_path, "/knowledge")}?file={quote(item["id"], safe="")}">'
                f"{html_lib.escape(item['name'])}</a>"
            )
        nav_html += f'<div class="doc-nav">{"".join(links)}</div>'

    banner = ""
    if saved and current:
        banner = f'<div class="banner ok">已保存 {html_lib.escape(current["id"])}。下次唤醒 Edward 时会提醒先复核。</div>'

    editor_block = '<div class="empty">没有可编辑的 Markdown 文件。</div>'
    preview_block = ""
    if current:
        text = ui_read_text(current["path"])
        body = (
            f'<div class="markdown">{render_markdown(text)}</div>'
            if text.strip()
            else '<div class="empty">文件为空</div>'
        )
        preview_block = f'<div class="card"><h3>预览 <span class="muted small">{html_lib.escape(current["id"])}</span></h3>{body}</div>'
        editor_block = f"""
        <div class="card">
          <h3>编辑 <span class="muted small">{html_lib.escape(current["id"])}</span></h3>
          <form method="post" action="{ui_url(base_path, '/knowledge/save')}">
            <input type="hidden" name="csrf" value="{{CSRF}}">
            <input type="hidden" name="path" value="{html_lib.escape(current["id"])}">
            <div class="field"><label>Markdown 内容</label><textarea class="doc-editor" name="content">{html_lib.escape(text)}</textarea></div>
            <div class="reply-actions"><button class="btn primary" type="submit">保存文件</button></div>
          </form>
        </div>
        """

    entries = list(reversed(load_doc_edits().get("entries", [])[-10:]))
    edit_rows = []
    for entry in entries:
        consumed = entry.get("consumed_at")
        status = (
            f'<span class="badge green">已提醒 · {html_lib.escape(str(entry.get("consumed_run_id") or "—"))}</span>'
            if consumed
            else '<span class="badge amber">待提醒</span>'
        )
        edit_rows.append(
            "<tr>"
            f"<td class='muted'>{html_lib.escape(str(entry.get('ts') or '—'))}</td>"
            f"<td><code>{html_lib.escape(str(entry.get('path') or '—'))}</code></td>"
            f"<td>{entry.get('before_bytes')} → {entry.get('after_bytes')} B</td>"
            f"<td>{status}</td>"
            "</tr>"
        )
    edits_block = (
        '<div class="card"><h3>最近编辑</h3><div class="table-wrap"><table>'
        "<thead><tr><th>时间</th><th>文件</th><th>大小</th><th>提醒</th></tr></thead>"
        f"<tbody>{''.join(edit_rows)}</tbody></table></div></div>"
        if edit_rows
        else '<div class="card"><h3>最近编辑</h3><div class="empty">还没有编辑记录。</div></div>'
    )

    pending_count = len(pending_doc_edits())
    content = f"""
    <div class="page-head">
      <div><h2>知识库</h2><div class="sub">法典域只读遵守，知识域人 + Edward 共同维护 · 保存后提醒 Edward 复核</div></div>
      <span class="badge {'amber' if pending_count else ''}">待提醒 {pending_count} 条</span>
    </div>
    {banner}
    <div class="doc-layout">
      <div class="card">{nav_html}</div>
      <div>
        {preview_block}
        {editor_block}
        {edits_block}
      </div>
    </div>
    """
    return ui_layout(config, "知识库", "/knowledge", content)


def ui_page_reports(config: dict[str, Any]) -> str:
    reports = ui_reports_payload()
    rows = []
    for report in reports:
        reply = (
            '<span class="badge green">已回复</span>'
            if report["reply_exists"]
            else '<span class="badge amber">未回复</span>'
        )
        wake = report.get("wake")
        wake_badge = (
            '<span class="badge blue">会唤醒</span>'
            if wake is True
            else ('<span class="badge">不唤醒</span>' if wake is False else '<span class="muted">—</span>')
        )
        rows.append(
            "<tr>"
            f"<td><a href=\"{ui_url(config['base_path'], '/reports/' + quote(report['run_id']))}\"><code>{html_lib.escape(report['run_id'])}</code></a></td>"
            f"<td>{html_lib.escape(report['mtime'])}</td>"
            f"<td>{html_lib.escape(f'{report["size"] / 1024:.1f} KB')}</td>"
            f"<td>{reply}</td><td>{wake_badge}</td>"
            "</tr>"
        )
    content = f"""
    <div class="page-head">
      <div><h2>汇报</h2><div class="sub">每个班次一份报告 · 详情页可直接追加回复</div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/timeline')}">执行时间</a>
    </div>
    <div class="card">
      <div class="table-wrap"><table><thead><tr><th>run-id</th><th>时间</th><th>大小</th><th>回复</th><th>唤醒</th></tr></thead>
      <tbody>{''.join(rows) if rows else '<tr><td colspan="5" class="muted">还没有 report。Edward 上班后会生成第一份。</td></tr>'}</tbody></table></div>
    </div>
    """
    return ui_layout(config, "汇报", "/reports", content)


def ui_page_report(config: dict[str, Any], run_id: str, saved: str | None, wake_saved: str | None) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", run_id or ""):
        return None
    report_path = REPORTS_DIR / f"{run_id}.md"
    if not report_path.exists():
        return None
    report_text = ui_read_text(report_path)
    reply_path = REPLIES_DIR / f"{run_id}.md"
    reply_text = ui_read_text(reply_path)
    wake = ui_wake_marker(reply_text)

    banner = ""
    if saved:
        if wake_saved == "1":
            banner = '<div class="banner ok">已保存回复。Edward 将在约 5 秒内被唤醒。</div>'
        else:
            banner = '<div class="banner warn">已保存回复，但不提前唤醒；Edward 会在下一次定时班次读取它。</div>'

    reply_block = ""
    if reply_text:
        display_reply = re.sub(
            r"<!--\s*edward-wake:\s*(true|false)\s*-->",
            "",
            reply_text,
            flags=re.IGNORECASE,
        ).strip()
        reply_block = f"""
        <div class="card">
          <h3>已有回复 <span class="badge {'blue' if wake is not False else ''}">{'会唤醒' if wake is True else ('不唤醒' if wake is False else '未标记')}</span></h3>
          <div class="markdown">{render_markdown(display_reply)}</div>
        </div>
        """

    reply_form = f"""
    <div class="card">
      <h3>{'追加回复' if reply_text else '回复这份报告'}</h3>
      <form method="post" action="{ui_url(config['base_path'], '/reports/' + quote(run_id) + '/reply')}">
        <input type="hidden" name="csrf" value="{{CSRF}}">
        <div class="field"><label>我的反馈</label><textarea name="feedback" placeholder="说明你的判断、纠偏或需要 Edward 知道的信息"></textarea></div>
        <div class="form-grid">
          <div class="field"><label>决策 / 拍板</label><input name="decision" placeholder="例如：批准方案 A"></div>
          <div class="field"><label>解阻 / 资源</label><input name="unblock" placeholder="例如：已开通权限"></div>
          <div class="field"><label>目标 / 优先级调整</label><input name="priority" placeholder="例如：先做转化率"></div>
          <div class="field"><label>对下次唤醒的要求</label><input name="next_wake" placeholder="例如：明天 9 点后再跑"></div>
        </div>
        <div class="reply-actions">
          <button class="btn primary" type="submit" name="wake" value="1">保存并唤醒 Edward</button>
          <button class="btn ghost" type="submit" name="wake" value="0">仅保存，不唤醒</button>
        </div>
        <p class="muted small" style="margin:10px 0 0">追加会写入 <code>{html_lib.escape(str(reply_path.relative_to(PROJECT_ROOT)))}</code>。最新一条 <code>&lt;!-- edward-wake: true|false --&gt;</code> 决定是否提前唤醒。</p>
      </form>
    </div>
    """

    content = f"""
    <div class="page-head">
      <div><h2>报告 · {html_lib.escape(run_id)}</h2><div class="sub">写入 <code>{html_lib.escape(str(report_path.relative_to(PROJECT_ROOT)))}</code></div></div>
      <a class="btn" href="{ui_url(config['base_path'], '/reports')}">返回列表</a>
    </div>
    {banner}
    <div class="split">
      <div>
        <div class="card"><div class="markdown">{render_markdown(report_text)}</div></div>
        {reply_block}
      </div>
      <div class="sticky">{reply_form}</div>
    </div>
    """
    return ui_layout(config, f"报告 {run_id}", "/reports", content)


def ui_page_login(config: dict[str, Any], next_path: str, csrf: str, error: bool = False) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Edward · 登录</title><style>{UI_CSS}</style></head>
<body>
<main class="container"><div class="login card">
  <div class="brand" style="margin-bottom:18px"><div class="logo">E</div><div><h1>Edward</h1><p>Project Owner Workspace</p></div></div>
  <h2 style="margin:0 0 6px">需要访问 token</h2>
  <p class="muted small">这个 Edward UI 配置了局域网访问 token。输入后会在浏览器保存 cookie。</p>
  {'<div class="banner warn">token 不正确，请重试。</div>' if error else ''}
  <form method="post" action="{ui_url(config['base_path'], '/login')}">
    <input type="hidden" name="csrf" value="{html_lib.escape(csrf)}">
    <input type="hidden" name="next" value="{html_lib.escape(next_path)}">
    <div class="field"><label>访问 token</label><input type="password" name="token" autofocus></div>
    <button class="btn primary" type="submit">进入</button>
  </form>
</div></main>
</body></html>"""


def ui_cookie_header(config: dict[str, Any]) -> str:
    cookie = SimpleCookie()
    cookie[UI_COOKIE_NAME] = config.get("token", "")
    cookie[UI_COOKIE_NAME]["path"] = config["base_path"]
    cookie[UI_COOKIE_NAME]["httponly"] = True
    cookie[UI_COOKIE_NAME]["samesite"] = "Strict"
    return cookie.output(header="").strip()


def ui_config_url(config: dict[str, Any]) -> str:
    host = config["host"]
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    elif host == "::1":
        host = "[::1]"
    return f"http://{host}:{config['port']}{config['base_path']}"


def ui_public_url(config: dict[str, Any], server: ThreadingHTTPServer) -> str:
    host = config["host"]
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    elif host == "::1":
        host = "[::1]"
    port = server.server_address[1]
    return f"http://{host}:{port}{config['base_path']}"


def ui_make_handler(config: dict[str, Any], csrf: str):
    base_path = config["base_path"]
    token = config["token"]

    class Handler(BaseHTTPRequestHandler):
        server_version = "EdwardUI/0.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _subpath(self) -> str | None:
            path = unquote(urlparse(self.path).path)
            if base_path != "/" and path == base_path.rstrip("/"):
                self._redirect(base_path)
                return None
            if not path.startswith(base_path):
                self._send_error_page(404, "页面不存在")
                return None
            return "/" + path[len(base_path):]

        def _url(self, path: str) -> str:
            return ui_url(base_path, path)

        def _send_html(self, body: str, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _send_json(self, payload: Any, status: int = 200) -> None:
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _redirect(self, location: str, cookie: bool = False, status: int = 302) -> None:
            self.send_response(status)
            self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", ui_cookie_header(config))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_error_page(self, status: int, message: str) -> None:
            body = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Edward · {status}</title><style>{UI_CSS}</style></head><body><main class="container"><div class="login card"><div class="brand" style="margin-bottom:18px"><div class="logo">E</div><div><h1>Edward</h1><p>Project Owner Workspace</p></div></div><h2>{status}</h2><p class="muted">{html_lib.escape(message)}</p><a class="btn" href="{self._url('/')}">返回看板</a></div></main></body></html>"""
            self._send_html(body, status)

        def _authorized(self) -> bool:
            if not token:
                return True
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            morsel = cookie.get(UI_COOKIE_NAME)
            if morsel and secrets.compare_digest(morsel.value, token):
                return True
            query = parse_qs(urlparse(self.path).query)
            supplied = query.get("token", [None])[0]
            if supplied and secrets.compare_digest(supplied, token):
                return True
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer ") and secrets.compare_digest(auth[7:], token):
                return True
            return False

        def _handle_token_query(self) -> bool:
            if not token:
                return False
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query, keep_blank_values=True)
            supplied = query.get("token", [None])[0]
            if not supplied or not secrets.compare_digest(supplied, token):
                return False
            pairs = [
                (key, value)
                for key, values in query.items()
                if key != "token"
                for value in values
            ]
            location = parsed.path + (("?" + urlencode(pairs)) if pairs else "")
            self._redirect(location, cookie=True)
            return True

        def _safe_next(self, value: str | None) -> str:
            if value and value.startswith(base_path):
                return value
            return base_path

        def _read_form(self) -> dict[str, str]:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                length = 0
            if length > 2_000_000:
                raise ValueError("表单过大")
            body = self.rfile.read(length).decode("utf-8", "replace")
            parsed = parse_qs(body, keep_blank_values=True)
            return {key: values[-1] for key, values in parsed.items()}

        def _csrf_ok(self, form: dict[str, str]) -> bool:
            supplied = form.get("csrf", "")
            return bool(supplied) and secrets.compare_digest(supplied, csrf)

        def _mark_presence(self, source: str = "ui") -> None:
            try:
                touch_presence(source)
            except Exception as exc:  # noqa: BLE001 - presence must never break a request
                log_event("presence_touch_error", error=str(exc))

        def _serve_custom(self, relative: str) -> None:
            root = Path(config["document_root"]).resolve()
            cleaned = unquote(relative).lstrip("/")
            target = (root / cleaned).resolve() if cleaned else (root / "index.html").resolve()
            try:
                target.relative_to(root)
            except ValueError:
                self._send_error_page(404, "页面不存在")
                return
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                self._send_error_page(404, "自定义看板不存在")
                return
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            try:
                data = target.read_bytes()
            except OSError as exc:
                self._send_error_page(500, f"读取静态文件失败: {exc}")
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_type.startswith("text/html"):
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self' 'unsafe-inline' data: https:; img-src 'self' data: https:;",
                )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self) -> None:  # noqa: N802
            self._send_error_page(405, "不支持 HEAD")

        def do_GET(self) -> None:  # noqa: N802
            subpath = self._subpath()
            if subpath is None:
                return
            if self._handle_token_query():
                return

            if subpath == "/login":
                if not token:
                    self._redirect(self._url("/"))
                    return
                query = parse_qs(urlparse(self.path).query)
                next_path = self._safe_next(query.get("next", [None])[0])
                error = query.get("error", ["0"])[0] == "1"
                self._send_html(ui_page_login(config, next_path, csrf, error))
                return

            if not self._authorized():
                if subpath.startswith("/api/"):
                    self._send_json({"error": "unauthorized"}, 401)
                else:
                    self._redirect(self._url("/login") + "?next=" + quote(self.path, safe=""))
                return

            if subpath == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return

            if subpath == "/healthz":
                self._send_json({"ok": True, "version": VERSION})
                return

            if subpath == "/api/presence":
                self._mark_presence("ui")
                self._send_json({"ok": True, "presence": presence_snapshot()})
                return

            if not subpath.startswith("/api/"):
                self._mark_presence("ui")

            if subpath == "/":
                self._send_html(ui_page_dashboard(config))
                return

            if subpath == "/team":
                self._send_html(ui_page_team(config))
                return

            if subpath == "/todos":
                self._send_html(ui_page_todos(config))
                return

            if subpath == "/timeline":
                self._send_html(ui_page_timeline(config))
                return

            if subpath == "/plan":
                self._send_html(ui_page_plan(config))
                return

            if subpath == "/docs":
                query = parse_qs(urlparse(self.path).query)
                doc_id = query.get("doc", [None])[0]
                page = ui_page_docs(config, doc_id)
                if page is None:
                    self._send_error_page(404, "文档不存在")
                else:
                    self._send_html(page)
                return

            if subpath == "/knowledge":
                query = parse_qs(urlparse(self.path).query)
                selected = query.get("file", [None])[0]
                saved = query.get("saved", [None])[0] == "1"
                page = ui_page_knowledge(config, selected, saved)
                if page is None:
                    self._send_error_page(404, "知识文件不存在")
                else:
                    self._send_html(page.replace("{CSRF}", html_lib.escape(csrf)))
                return

            if subpath == "/reports":
                self._send_html(ui_page_reports(config))
                return

            report_match = re.fullmatch(r"/reports/([^/]+)", subpath)
            if report_match:
                run_id = unquote(report_match.group(1))
                query = parse_qs(urlparse(self.path).query)
                saved = query.get("saved", [None])[0]
                wake_saved = query.get("wake", [None])[0]
                page = ui_page_report(config, run_id, saved, wake_saved)
                if page is None:
                    self._send_error_page(404, "报告不存在")
                else:
                    self._send_html(page.replace("{CSRF}", html_lib.escape(csrf)))
                return

            if subpath == "/custom":
                self._redirect(self._url("/custom/"))
                return

            if subpath.startswith("/custom/"):
                self._serve_custom(subpath[len("/custom/"):])
                return

            if subpath == "/api/status":
                self._send_json(ui_status_payload())
                return

            if subpath == "/api/dashboard":
                self._send_json(
                    {
                        "metrics": load_metrics_config(),
                        "latest": load_json(DASHBOARD_LATEST_FILE, {}),
                    }
                )
                return

            if subpath == "/api/todos":
                self._send_json(ui_todos_payload())
                return

            if subpath == "/api/team":
                self._send_json(team_payload())
                return

            if subpath == "/api/reports":
                self._send_json({"reports": ui_reports_payload()})
                return

            if subpath == "/api/timeline":
                self._send_json(ui_timeline_payload())
                return

            self._send_error_page(404, "页面不存在")

        def do_POST(self) -> None:  # noqa: N802
            subpath = self._subpath()
            if subpath is None:
                return

            try:
                form = self._read_form()
            except ValueError as exc:
                self._send_error_page(400, str(exc))
                return

            if not self._csrf_ok(form):
                self._send_error_page(403, "CSRF token 无效")
                return

            self._mark_presence("ui")

            if subpath == "/login":
                if not token:
                    self._redirect(self._url("/"))
                    return
                supplied = form.get("token", "")
                next_path = self._safe_next(form.get("next"))
                if secrets.compare_digest(supplied, token):
                    self._redirect(next_path, cookie=True)
                else:
                    self._redirect(self._url("/login") + "?error=1&next=" + quote(next_path, safe=""))
                return

            if subpath == "/knowledge/save":
                if not self._authorized():
                    self._send_error_page(401, "请先登录")
                    return
                try:
                    entry = save_editable_doc(form.get("path", ""), form.get("content", ""))
                except ValueError as exc:
                    self._send_error_page(400, str(exc))
                    return
                except OSError as exc:
                    self._send_error_page(500, f"保存失败: {exc}")
                    return
                target = (
                    self._url("/knowledge")
                    + "?file="
                    + quote(str(entry.get("path") or ""), safe="")
                    + "&saved=1"
                )
                self._redirect(target, status=303)
                return

            reply_match = re.fullmatch(r"/reports/([^/]+)/reply", subpath)
            if reply_match:
                if not self._authorized():
                    self._send_error_page(401, "请先登录")
                    return
                run_id = unquote(reply_match.group(1))
                wake = form.get("wake", "0") == "1"
                try:
                    append_ui_reply(run_id, form, wake)
                except FileNotFoundError:
                    self._send_error_page(404, "报告不存在")
                    return
                except ValueError as exc:
                    self._send_error_page(400, str(exc))
                    return
                target = self._url(f"/reports/{quote(run_id)}") + f"?saved=1&wake={1 if wake else 0}"
                self._redirect(target)
                return

            self._send_error_page(405, "不支持 POST")

    return Handler


def ui_create_server(config: dict[str, Any], csrf: str | None = None) -> ThreadingHTTPServer:
    csrf_token = csrf or secrets.token_urlsafe(24)
    handler = ui_make_handler(config, csrf_token)
    server = ThreadingHTTPServer((config["host"], int(config["port"])), handler)
    server.daemon_threads = True
    setattr(server, "edward_csrf", csrf_token)
    setattr(server, "edward_config", config)
    return server


def ui_start_background(config: dict[str, Any]) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    server = ui_create_server(config)
    thread = threading.Thread(target=server.serve_forever, name="edward-ui", daemon=True)
    thread.start()
    return server, thread, ui_public_url(config, server)


def append_ui_reply(run_id: str, form: dict[str, str], wake: bool) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", run_id or ""):
        raise ValueError("run-id 非法")
    report_path = REPORTS_DIR / f"{run_id}.md"
    if not report_path.exists():
        raise FileNotFoundError(run_id)

    fields = [
        ("我的反馈", form.get("feedback", "").strip()),
        ("决策 / 拍板", form.get("decision", "").strip()),
        ("解阻 / 资源", form.get("unblock", "").strip()),
        ("目标 / 优先级调整", form.get("priority", "").strip()),
        ("对下次唤醒的要求", form.get("next_wake", "").strip()),
    ]
    if not any(value for _, value in fields):
        raise ValueError("至少填写一项回复内容")

    reply_path = REPLIES_DIR / f"{run_id}.md"
    existing = ui_read_text(reply_path)
    timestamp = now().strftime("%Y-%m-%d %H:%M")
    lines: list[str] = []
    if not existing:
        lines.append(f"# Report Reply · {run_id}\n")
    lines.append(f"\n## {timestamp} · 追加回复\n")
    for label, value in fields:
        if value:
            lines.append(f"### {label}\n\n{value}\n")
    lines.append(f"\n<!-- edward-wake: {'true' if wake else 'false'} -->\n")
    new_text = (existing.rstrip() + "\n" + "\n".join(lines)).lstrip() if existing else "\n".join(lines)
    write_text_atomic(reply_path, new_text)
    log_event("ui_reply", run_id=run_id, wake=wake, reply=str(reply_path))
    return reply_path


def reply_wants_wake(path: Path) -> bool:
    marker = ui_wake_marker(ui_read_text(path))
    return marker is not False


def cmd_ui(args: argparse.Namespace) -> int:
    ensure_ui_config()
    try:
        config = load_ui_config(args)
    except ValueError as exc:
        print(f"[edward] UI 配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        server = ui_create_server(config)
    except OSError as exc:
        print(f"[edward] UI 启动失败: {exc}", file=sys.stderr)
        return 1

    url = ui_public_url(config, server)
    print(f"Edward UI: {url}")
    if config["token"]:
        print("访问需要 token（EDWARD_UI_TOKEN 或 --ui-token）")
    print("按 Ctrl+C 停止")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edward.py",
        description="Edward project-owner scheduler (stdlib only)",
    )
    parser.add_argument("--version", action="version", version=f"edward {VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="创建 edward/ 三域工件目录")
    init_parser.add_argument(
        "--yes", action="store_true", help="依赖缺失时自动安装浏览器自动化依赖，不再询问"
    )
    init_parser.add_argument(
        "--install-browser-deps", dest="install_browser_deps", action="store_true",
        help="自动安装 Playwright + chromium（无需询问）",
    )
    init_parser.add_argument(
        "--no-browser-deps", dest="no_browser_deps", action="store_true",
        help="跳过浏览器依赖检测与安装",
    )
    init_parser.set_defaults(func=cmd_init)

    serve_parser = subparsers.add_parser("serve", help="启动调度服务")
    serve_parser.add_argument("--daemon", action="store_true", help="后台运行")
    serve_parser.add_argument("--once", action="store_true", help="只检查/执行一次后退出")
    serve_parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令，不调用 opencode")
    serve_parser.add_argument("--ui", action="store_true", help="强制启动本地 UI")
    serve_parser.add_argument("--no-ui", action="store_true", help="不启动本地 UI")
    serve_parser.add_argument(
        "--no-auto-collect", dest="no_auto_collect", action="store_true", help="不启动看板自动刷新线程"
    )
    serve_parser.add_argument("--ui-host", dest="ui_host", help="UI 监听地址")
    serve_parser.add_argument("--ui-port", dest="ui_port", type=int, help="UI 端口")
    serve_parser.add_argument("--ui-token", dest="ui_token", help="UI 访问 token")
    serve_parser.add_argument("--ui-base-path", dest="ui_base_path", help="UI URL 前缀，如 /edward/")
    serve_parser.add_argument("--ui-document-root", dest="ui_document_root", help="自定义看板静态根目录")
    serve_parser.set_defaults(func=cmd_serve)

    ui_parser = subparsers.add_parser("ui", help="启动本地 Web UI")
    ui_parser.add_argument("--host", dest="ui_host", help="监听地址，默认 127.0.0.1")
    ui_parser.add_argument("--port", dest="ui_port", type=int, help="端口，默认 8765")
    ui_parser.add_argument("--token", dest="ui_token", help="访问 token；局域网访问必填")
    ui_parser.add_argument("--base-path", dest="ui_base_path", help="URL 前缀，如 /edward/")
    ui_parser.add_argument("--document-root", dest="ui_document_root", help="自定义看板静态根目录")
    ui_parser.set_defaults(func=cmd_ui)

    schedule_parser = subparsers.add_parser("schedule", help="声明下一次唤醒时间")
    group = schedule_parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--in", dest="in_value", help="相对时间，如 6h、90m、2d")
    group.add_argument("--at", dest="at_value", help="ISO 时间，如 2026-10-18T09:00:00+08:00")
    schedule_parser.set_defaults(func=cmd_schedule)

    status_parser = subparsers.add_parser("status", help="查看调度与服务状态")
    status_parser.add_argument("--json", action="store_true", help="输出 JSON")
    status_parser.set_defaults(func=cmd_status)

    collect_parser = subparsers.add_parser("collect", help="运行固定采集脚本并刷新看板")
    collect_parser.add_argument("--metric", help="只采集指定指标 id")
    collect_parser.add_argument("--quiet", action="store_true", help="不打印摘要")
    collect_parser.add_argument("--json", action="store_true", help="输出 latest.json")
    collect_parser.set_defaults(func=cmd_collect)

    dashboard_parser = subparsers.add_parser("dashboard", help="从最新数据重新渲染看板")
    dashboard_parser.add_argument("--json", action="store_true", help="输出 latest.json")
    dashboard_parser.set_defaults(func=cmd_dashboard)

    refresh_parser = subparsers.add_parser(
        "refresh", help="定时刷新看板数据（独立进程；--once 供 cron/launchd 调用）"
    )
    refresh_parser.add_argument("--once", action="store_true", help="只刷新一次后退出（适合 cron）")
    refresh_parser.add_argument("--interval", help="刷新间隔，如 15m、1h；默认读 scheduler.collect_interval_minutes")
    refresh_parser.add_argument("--quiet", action="store_true", help="不打印每轮摘要")
    refresh_parser.add_argument("--json", action="store_true", help="--once 时输出 latest.json")
    refresh_parser.set_defaults(func=cmd_refresh)

    ensure_parser = subparsers.add_parser("ensure-daemon", help="守护进程未运行时自动拉起")
    ensure_parser.add_argument("--json", action="store_true", help="输出 JSON")
    ensure_parser.set_defaults(func=cmd_ensure_daemon)

    browser_parser = subparsers.add_parser(
        "browser", help="Playwright/WebDriver 平台操作：扫码登录存 cookie、用 cookie 跑脚本"
    )
    browser_sub = browser_parser.add_subparsers(dest="browser_command", required=True)

    browser_install = browser_sub.add_parser("install", help="安装浏览器内核（playwright install）")
    browser_install.add_argument("--browser", default="chromium", help="浏览器内核，默认 chromium")
    browser_install.set_defaults(func=cmd_browser)

    browser_login = browser_sub.add_parser("login", help="打开浏览器让人扫码登录并保存 cookie/storage_state")
    browser_login.add_argument("--platform", required=True, help="平台标识，如 grafana、jira")
    browser_login.add_argument("--url", required=True, help="登录页地址")
    browser_login.add_argument("--engine", choices=("playwright", "selenium"), default="playwright")
    browser_login.add_argument("--success-url-regex", dest="success_url_regex", help="登录成功后的 URL 正则")
    browser_login.add_argument("--success-selector", dest="success_selector", help="登录成功后出现的元素选择器")
    browser_login.add_argument("--timeout", type=int, default=600, help="等待登录超时秒数，默认 600")
    browser_login.add_argument(
        "--enter-to-finish", dest="enter_to_finish", action="store_true", help="登录后回车确认保存"
    )
    browser_login.set_defaults(func=cmd_browser)

    browser_do = browser_sub.add_parser("do", help="加载已保存的 cookie，执行固定操作脚本（recipe）")
    browser_do.add_argument("--platform", required=True, help="平台标识")
    browser_do.add_argument("--script", "-f", required=True, help="recipe JSON 路径")
    browser_do.add_argument("--headless", dest="headless", action="store_true", help="无头运行")
    browser_do.add_argument("--headed", dest="headless", action="store_false", help="有头运行（默认按 recipe）")
    browser_do.set_defaults(headless=None)
    browser_do.add_argument("--value-var", dest="value_var", help="把某个变量作为 value 输出，便于接入指标采集")
    browser_do.add_argument("--metric-id", dest="metric_id", help="覆盖输出 id，对接 metrics.json")
    browser_do.add_argument("--json", action="store_true", help="输出 JSON 结果")
    browser_do.set_defaults(func=cmd_browser)

    browser_list = browser_sub.add_parser("list", help="列出已登录的平台")
    browser_list.add_argument("--json", action="store_true", help="输出 JSON")
    browser_list.set_defaults(func=cmd_browser)

    browser_cookies = browser_sub.add_parser("cookies", help="查看某个平台保存的 cookie 概况")
    browser_cookies.add_argument("--platform", required=True, help="平台标识")
    browser_cookies.add_argument("--show-values", dest="show_values", action="store_true", help="打印 cookie 值")
    browser_cookies.add_argument("--json", action="store_true", help="输出 JSON")
    browser_cookies.set_defaults(func=cmd_browser)

    todo_parser = subparsers.add_parser("todo", help="管理跨班次待办清单")
    todo_sub = todo_parser.add_subparsers(dest="todo_command", required=True)

    todo_list = todo_sub.add_parser("list", help="列出待办")
    todo_list.add_argument("--all", action="store_true", help="包含已完成/已取消")
    todo_list.add_argument("--status", choices=TODO_STATUSES, help="只显示指定状态")
    todo_list.add_argument("--json", action="store_true", help="输出 JSON")
    todo_list.set_defaults(func=cmd_todo_list)

    todo_add = todo_sub.add_parser("add", help="新增待办")
    todo_add.add_argument("--title", "-t", required=True, help="待办标题")
    todo_add.add_argument("--description", "-d", default="", help="详细描述")
    todo_add.add_argument("--due", help="截止时间：ISO、now、2h、2d、in 2d；留空表示无截止")
    todo_add.add_argument("--priority", choices=TODO_PRIORITIES, default="medium", help="优先级，默认 medium")
    todo_add.add_argument("--source", choices=("self", "human"), default="self", help="来源，默认 self")
    todo_add.add_argument("--tag", action="append", default=[], help="标签，可重复")
    todo_add.add_argument("--notes", default="", help="备注")
    todo_add.add_argument("--json", action="store_true", help="输出 JSON")
    todo_add.set_defaults(func=cmd_todo_add)

    todo_update = todo_sub.add_parser("update", help="更新待办字段或状态")
    todo_update.add_argument("todo_id", help="待办 ID，如 T-0001 或 1")
    todo_update.add_argument("--title", "-t", help="新标题")
    todo_update.add_argument("--description", "-d", help="新描述；传空字符串清空")
    todo_update.add_argument("--notes", help="新备注；传空字符串清空")
    todo_update.add_argument("--due", help="新截止时间，或 clear 清空")
    todo_update.add_argument("--priority", choices=TODO_PRIORITIES, help="新优先级")
    todo_update.add_argument("--status", choices=TODO_STATUSES, help="新状态")
    todo_update.add_argument("--source", choices=("self", "human"), help="新来源")
    todo_update.add_argument("--add-tag", action="append", default=[], help="追加标签，可重复")
    todo_update.add_argument("--remove-tag", action="append", default=[], help="移除标签，可重复")
    todo_update.add_argument("--completed-at", help="状态改为 done 时使用的完成时间")
    todo_update.add_argument("--json", action="store_true", help="输出 JSON")
    todo_update.set_defaults(func=cmd_todo_update)

    todo_done = todo_sub.add_parser("done", help="标记待办完成")
    todo_done.add_argument("todo_id", help="待办 ID")
    todo_done.add_argument("--at", help="完成时间，默认当前时间")
    todo_done.add_argument("--json", action="store_true", help="输出 JSON")
    todo_done.set_defaults(func=cmd_todo_done)

    todo_start = todo_sub.add_parser("start", help="标记待办进行中")
    todo_start.add_argument("todo_id", help="待办 ID")
    todo_start.add_argument("--at", help="开始时间，默认当前时间")
    todo_start.add_argument("--json", action="store_true", help="输出 JSON")
    todo_start.set_defaults(func=cmd_todo_start)

    todo_delete = todo_sub.add_parser("delete", help="删除待办")
    todo_delete.add_argument("todo_id", help="待办 ID")
    todo_delete.add_argument("--json", action="store_true", help="输出 JSON")
    todo_delete.set_defaults(func=cmd_todo_delete)

    todo_show = todo_sub.add_parser("show", help="查看单个待办详情")
    todo_show.add_argument("todo_id", help="待办 ID")
    todo_show.add_argument("--json", action="store_true", help="输出 JSON")
    todo_show.set_defaults(func=cmd_todo_show)

    team_parser = subparsers.add_parser("team", help="管理团队编制协议与 subagent")
    team_sub = team_parser.add_subparsers(dest="team_command", required=True)

    team_init = team_sub.add_parser("init", help="创建团队协议草案")
    team_init.set_defaults(func=cmd_team_init)

    team_show = team_sub.add_parser("show", help="查看团队协议与排兵布阵")
    team_show.add_argument("--json", action="store_true", help="输出 JSON")
    team_show.set_defaults(func=cmd_team_show)

    team_status = team_sub.add_parser("status", help="查看批准与同步状态")
    team_status.add_argument("--json", action="store_true", help="输出 JSON")
    team_status.set_defaults(func=cmd_team_status)

    team_validate = team_sub.add_parser("validate", help="校验团队协议")
    team_validate.add_argument("--json", action="store_true", help="输出 JSON")
    team_validate.set_defaults(func=cmd_team_validate)

    team_approve = team_sub.add_parser("approve", help="记录人类批准并锁定设计")
    team_approve.add_argument("--by", required=True, help="批准人（人类领导，不能是 edward/agent）")
    team_approve.add_argument("--ref", required=True, help="评审依据，如 report-reply 文件或会议结论")
    team_approve.set_defaults(func=cmd_team_approve)

    team_sync = team_sub.add_parser("sync", help="把已批准协议同步为 opencode subagent")
    team_sync.add_argument("--json", action="store_true", help="输出 JSON")
    team_sync.set_defaults(func=cmd_team_sync)

    run_parser = subparsers.add_parser("run-now", help="立即触发一个班次")
    run_parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令")
    run_parser.set_defaults(func=cmd_run_now)

    work_mode_parser = subparsers.add_parser(
        "work-mode",
        help="查看/切换上班模式：auto 自动定时（默认必触发）| attended 有人在场才触发",
    )
    work_mode_parser.add_argument("mode", nargs="?", choices=WORK_MODES, help="要切换到的上班模式")
    work_mode_parser.add_argument(
        "--presence-ttl", dest="presence_ttl", help="有人在场判定窗口，如 5m、300s；默认 300s"
    )
    work_mode_parser.add_argument("--json", action="store_true", help="输出 JSON")
    work_mode_parser.set_defaults(func=cmd_work_mode)

    presence_parser = subparsers.add_parser("presence", help="记录一次人类在场心跳")
    presence_parser.add_argument("--source", default="cli", help="心跳来源标识，默认 cli")
    presence_parser.add_argument("--json", action="store_true", help="输出 JSON")
    presence_parser.set_defaults(func=cmd_presence)

    evolution_parser = subparsers.add_parser(
        "evolution", help="自我迭代（RSI）：自身KPI / 快照 / 自检 / 回滚 / 周期完成"
    )
    evolution_sub = evolution_parser.add_subparsers(dest="evolution_command", required=True)

    evo_metrics = evolution_sub.add_parser("metrics", help="计算并保存自身 KPI 快照 self-metrics.json")
    evo_metrics.add_argument("--json", action="store_true", help="输出 JSON")
    evo_metrics.add_argument("--no-save", dest="no_save", action="store_true", help="只计算不写入文件")
    evo_metrics.set_defaults(func=cmd_evolution)

    evo_snapshot = evolution_sub.add_parser("snapshot", help="备份受保护自身资源，供回滚")
    evo_snapshot.add_argument("--label", help="快照标签，建议用提案 ID")
    evo_snapshot.set_defaults(func=cmd_evolution)

    evo_verify = evolution_sub.add_parser("verify", help="校验自身资源完整性/脚本语法/关键章节")
    evo_verify.add_argument("--json", action="store_true", help="输出 JSON")
    evo_verify.set_defaults(func=cmd_evolution)

    evo_rollback = evolution_sub.add_parser("rollback", help="回滚到指定或最近一次自身资源快照")
    evo_rollback.add_argument("snapshot_id", nargs="?", help="快照 ID，缺省用最近一次")
    evo_rollback.add_argument("--json", action="store_true", help="输出 JSON")
    evo_rollback.set_defaults(func=cmd_evolution)

    evo_done = evolution_sub.add_parser("done", help="登记本轮自我迭代完成并重置复盘周期")
    evo_done.add_argument("--note", help="本轮自我迭代摘要")
    evo_done.set_defaults(func=cmd_evolution)

    pause_parser = subparsers.add_parser("pause", help="暂停调度")
    pause_parser.set_defaults(func=cmd_pause)

    resume_parser = subparsers.add_parser("resume", help="恢复调度")
    resume_parser.set_defaults(func=cmd_resume)

    stop_parser = subparsers.add_parser("stop", help="停止后台服务")
    stop_parser.set_defaults(func=cmd_stop)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    ensure_dirs()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
