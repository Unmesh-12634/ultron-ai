"""Supabase REST persistence backend for Ultron memory, reminders, and KV state.

Activated automatically when SUPABASE_URL and SUPABASE_SECRET_KEY (or
SUPABASE_SERVICE_ROLE_KEY / SUPABASE_KEY) are set in the environment.
All records are isolated per user_id (defaults to ULTRON_USER_ID or 'default').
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


def _uid(user_id: str | None = None) -> str:
    val = (user_id or os.environ.get("ULTRON_USER_ID", "")).strip()
    return val or "default"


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
            for t in (
                "/ultron_users",
                "/ultron_google_tokens",
                "/ultron_memory",
                "/ultron_reminders",
                "/ultron_kv",
                "/ultron_messages",
            )
            if t in paths
        ]
        return {"enabled": True, "ok": True, "tables": tables}
    except Exception as exc:
        logger.warning("Supabase health check failed: %s", exc)
        return {"enabled": True, "ok": False, "error": str(exc)}


def memory_facts(limit: int = 40, user_id: str | None = None) -> list[str]:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_memory"),
        headers=_headers(),
        params={
            "select": "fact",
            "user_id": f"eq.{uid}",
            "order": "id.desc",
            "limit": str(limit),
        },
        timeout=10,
    )
    r.raise_for_status()
    return [row["fact"] for row in r.json()]


def remember(fact: str, user_id: str | None = None) -> None:
    uid = _uid(user_id)
    r = httpx.post(
        _rest("ultron_memory"),
        headers=_headers("resolution=ignore-duplicates"),
        params={"on_conflict": "user_id,fact"},
        json={"user_id": uid, "fact": fact, "ts": time.time()},
        timeout=10,
    )
    r.raise_for_status()


def forget(words: str, user_id: str | None = None) -> int:
    uid = _uid(user_id)
    r = httpx.delete(
        _rest("ultron_memory"),
        headers=_headers("return=representation"),
        params={"user_id": f"eq.{uid}", "fact": f"ilike.*{words}*"},
        timeout=10,
    )
    r.raise_for_status()
    return len(r.json())


def add_reminder(due: float, text: str, user_id: str | None = None) -> None:
    uid = _uid(user_id)
    r = httpx.post(
        _rest("ultron_reminders"),
        headers=_headers(),
        json={"user_id": uid, "due": due, "text": text, "done": 0},
        timeout=10,
    )
    r.raise_for_status()


def list_reminders(user_id: str | None = None) -> list[tuple[int, float, str]]:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_reminders"),
        headers=_headers(),
        params={
            "select": "id,due,text",
            "user_id": f"eq.{uid}",
            "done": "eq.0",
            "order": "due.asc",
        },
        timeout=10,
    )
    r.raise_for_status()
    return [(int(row["id"]), float(row["due"]), str(row["text"])) for row in r.json()]


def cancel_reminder(key: str, user_id: str | None = None) -> int:
    uid = _uid(user_id)
    params: dict[str, str] = {"user_id": f"eq.{uid}", "done": "eq.0"}
    if key.isdigit():
        params["id"] = f"eq.{int(key)}"
    else:
        params["text"] = f"ilike.*{key}*"
    r = httpx.patch(
        _rest("ultron_reminders"),
        headers=_headers("return=representation"),
        params=params,
        json={"done": 1},
        timeout=10,
    )
    r.raise_for_status()
    return len(r.json())


def pop_due_reminders(
    now_ts: float, user_id: str | None = None
) -> list[tuple[int, str]]:
    uid = _uid(user_id)
    r = httpx.patch(
        _rest("ultron_reminders"),
        headers=_headers("return=representation"),
        params={"user_id": f"eq.{uid}", "done": "eq.0", "due": f"lte.{now_ts}"},
        json={"done": 1},
        timeout=10,
    )
    r.raise_for_status()
    return [(int(row["id"]), str(row["text"])) for row in r.json()]


def kv_get(key: str, user_id: str | None = None) -> str | None:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_kv"),
        headers=_headers(),
        params={"select": "v", "user_id": f"eq.{uid}", "k": f"eq.{key}", "limit": "1"},
        timeout=10,
    )
    r.raise_for_status()
    rows = r.json()
    return str(rows[0]["v"]) if rows else None


def kv_set(key: str, value: str, user_id: str | None = None) -> str:
    uid = _uid(user_id)
    r = httpx.post(
        _rest("ultron_kv"),
        headers=_headers("resolution=merge-duplicates"),
        params={"on_conflict": "user_id,k"},
        json={"user_id": uid, "k": key, "v": value},
        timeout=10,
    )
    r.raise_for_status()
    return value


def upsert_user(
    user_id: str,
    email: str = "",
    name: str = "",
    picture: str = "",
    home_city: str = "",
) -> dict[str, Any]:
    now = time.time()
    payload: dict[str, Any] = {"user_id": user_id, "updated_at": now}
    if email:
        payload["email"] = email
    if name:
        payload["name"] = name
    if picture:
        payload["picture"] = picture
    if home_city:
        payload["home_city"] = home_city
    r = httpx.post(
        _rest("ultron_users"),
        headers=_headers("resolution=merge-duplicates,return=representation"),
        params={"on_conflict": "user_id"},
        json=payload,
        timeout=10,
    )
    r.raise_for_status()
    rows = r.json()
    return rows[0] if rows else payload


def get_user(user_id: str | None = None) -> dict[str, Any] | None:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_users"),
        headers=_headers(),
        params={"user_id": f"eq.{uid}", "limit": "1"},
        timeout=10,
    )
    r.raise_for_status()
    rows = r.json()
    return rows[0] if rows else None


def save_google_token(
    token_json: str, email: str = "", user_id: str | None = None
) -> None:
    uid = _uid(user_id)
    upsert_user(uid, email=email)
    r = httpx.post(
        _rest("ultron_google_tokens"),
        headers=_headers("resolution=merge-duplicates"),
        params={"on_conflict": "user_id"},
        json={
            "user_id": uid,
            "email": email,
            "token_json": token_json,
            "updated_at": time.time(),
        },
        timeout=10,
    )
    r.raise_for_status()


def get_google_token(user_id: str | None = None) -> str | None:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_google_tokens"),
        headers=_headers(),
        params={"select": "token_json", "user_id": f"eq.{uid}", "limit": "1"},
        timeout=10,
    )
    r.raise_for_status()
    rows = r.json()
    return str(rows[0]["token_json"]) if rows else None


def delete_google_token(user_id: str | None = None) -> None:
    uid = _uid(user_id)
    r = httpx.delete(
        _rest("ultron_google_tokens"),
        headers=_headers(),
        params={"user_id": f"eq.{uid}"},
        timeout=10,
    )
    r.raise_for_status()


def save_message(
    role: str,
    content: str,
    session_id: str = "default",
    user_id: str | None = None,
) -> None:
    uid = _uid(user_id)
    r = httpx.post(
        _rest("ultron_messages"),
        headers=_headers(),
        json={
            "user_id": uid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "ts": time.time(),
        },
        timeout=10,
    )
    r.raise_for_status()


def get_messages(
    session_id: str = "default",
    limit: int = 30,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    uid = _uid(user_id)
    r = httpx.get(
        _rest("ultron_messages"),
        headers=_headers(),
        params={
            "select": "role,content,ts",
            "user_id": f"eq.{uid}",
            "session_id": f"eq.{session_id}",
            "order": "id.desc",
            "limit": str(limit),
        },
        timeout=10,
    )
    r.raise_for_status()
    return list(reversed(r.json()))
