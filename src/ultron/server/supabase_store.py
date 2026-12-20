"""Supabase REST persistence backend for Ultron memory, reminders, and KV state.

Activated automatically when SUPABASE_URL and SUPABASE_SECRET_KEY (or
SUPABASE_SERVICE_ROLE_KEY / SUPABASE_KEY) are set in the environment.
Uses PostgREST over httpx so no extra database driver is required.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def _config() -> tuple[str, str]:
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = (
        os.environ.get("SUPABASE_SECRET_KEY", "").strip()
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        or os.environ.get("SUPABASE_KEY", "").strip()
    )
    return url, key


def is_enabled() -> bool:
    url, key = _config()
    return bool(url and key)


def _headers(prefer: str | None = None) -> dict[str, str]:
    _, key = _config()
    h = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if prefer:
        h["Prefer"] = prefer
    return h


def _rest(path: str) -> str:
    url, _ = _config()
    return f"{url}/rest/v1/{path.lstrip('/')}"


def health_check() -> dict[str, Any]:
    if not is_enabled():
        return {"enabled": False, "ok": False}
    try:
        r = httpx.get(_rest(""), headers=_headers(), timeout=10)
        r.raise_for_status()
        paths = r.json().get("paths", {})
        tables = [
            t
            for t in ("/ultron_memory", "/ultron_reminders", "/ultron_kv")
            if t in paths
        ]
        return {"enabled": True, "ok": True, "tables": tables}
    except Exception as exc:
        logger.warning("Supabase health check failed: %s", exc)
        return {"enabled": True, "ok": False, "error": str(exc)}


def memory_facts(limit: int = 40) -> list[str]:
    r = httpx.get(
        _rest("ultron_memory"),
        headers=_headers(),
        params={"select": "fact", "order": "id.desc", "limit": str(limit)},
        timeout=10,
    )
    r.raise_for_status()
    return [row["fact"] for row in r.json()]


def remember(fact: str) -> None:
    r = httpx.post(
        _rest("ultron_memory"),
        headers=_headers("resolution=ignore-duplicates"),
        params={"on_conflict": "fact"},
        json={"fact": fact, "ts": time.time()},
        timeout=10,
    )
    r.raise_for_status()


def forget(words: str) -> int:
    r = httpx.delete(
        _rest("ultron_memory"),
        headers=_headers("return=representation"),
        params={"fact": f"ilike.*{words}*"},
        timeout=10,
    )
    r.raise_for_status()
    return len(r.json())


def add_reminder(due: float, text: str) -> None:
    r = httpx.post(
        _rest("ultron_reminders"),
        headers=_headers(),
        json={"due": due, "text": text, "done": 0},
        timeout=10,
    )
    r.raise_for_status()


def list_reminders() -> list[tuple[int, float, str]]:
    r = httpx.get(
        _rest("ultron_reminders"),
        headers=_headers(),
        params={"select": "id,due,text", "done": "eq.0", "order": "due.asc"},
        timeout=10,
    )
    r.raise_for_status()
    return [(int(row["id"]), float(row["due"]), str(row["text"])) for row in r.json()]


def cancel_reminder(key: str) -> int:
    params = (
        {"done": "eq.0", "id": f"eq.{int(key)}"}
        if key.isdigit()
        else {"done": "eq.0", "text": f"ilike.*{key}*"}
    )
    r = httpx.patch(
        _rest("ultron_reminders"),
        headers=_headers("return=representation"),
        params=params,
        json={"done": 1},
        timeout=10,
    )
    r.raise_for_status()
    return len(r.json())


def pop_due_reminders(now_ts: float) -> list[tuple[int, str]]:
    r = httpx.patch(
        _rest("ultron_reminders"),
        headers=_headers("return=representation"),
        params={"done": "eq.0", "due": f"lte.{now_ts}"},
        json={"done": 1},
        timeout=10,
    )
    r.raise_for_status()
    return [(int(row["id"]), str(row["text"])) for row in r.json()]


def kv_get(key: str) -> str | None:
    r = httpx.get(
        _rest("ultron_kv"),
        headers=_headers(),
        params={"select": "v", "k": f"eq.{key}", "limit": "1"},
        timeout=10,
    )
    r.raise_for_status()
    rows = r.json()
    return str(rows[0]["v"]) if rows else None


def kv_set(key: str, value: str) -> str:
    r = httpx.post(
        _rest("ultron_kv"),
        headers=_headers("resolution=merge-duplicates"),
        params={"on_conflict": "k"},
        json={"k": key, "v": value},
        timeout=10,
    )
    r.raise_for_status()
    return value
