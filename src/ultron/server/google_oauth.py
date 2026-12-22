"""Real Google OAuth2 integration for OpenUltron (Gmail + Calendar + Profile).

Uses pure httpx against Google's OAuth2, Gmail, and Calendar REST APIs so it
works in minimal Docker/Render containers without extra SDK dependencies.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ultron.server import supabase_store

logger = logging.getLogger(__name__)

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]

WORKSPACE_SCOPES = [
    *SCOPES,
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
]

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
_CAL_BASE = "https://www.googleapis.com/calendar/v3/calendars/primary"

_PENDING_STATES: dict[str, str] = {}

router = APIRouter(prefix="/v1/auth/google", tags=["google-auth"])


def _home_dir() -> Path:
    env = os.environ.get("OPENJARVIS_HOME", "").strip()
    return Path(env) if env else (Path.home() / ".openjarvis")


def credentials_path() -> Path:
    return _home_dir() / "google_credentials.json"


def token_path() -> Path:
    return _home_dir() / "google_token.json"


def _client_creds() -> tuple[str, str] | None:
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and csec:
        return cid, csec
    cpath = credentials_path()
    if cpath.is_file():
        raw = json.loads(cpath.read_text(encoding="utf-8"))
        sec = raw.get("web") or raw.get("installed") or {}
        if sec.get("client_id") and sec.get("client_secret"):
            return str(sec["client_id"]), str(sec["client_secret"])
    return None


def is_configured() -> bool:
    return _client_creds() is not None


def _save_token(token_json: str, email: str = "", user_id: str | None = None) -> None:
    if supabase_store.is_enabled():
        try:
            supabase_store.save_google_token(token_json, email=email, user_id=user_id)
        except Exception as exc:
            logger.warning("Failed to save Google token to Supabase: %s", exc)
    tpath = token_path()
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(token_json, encoding="utf-8")
    except Exception:
        pass


def _load_token_json(user_id: str | None = None) -> str | None:
    if supabase_store.is_enabled():
        try:
            tok = supabase_store.get_google_token(user_id=user_id)
            if tok:
                return tok
        except Exception as exc:
            logger.warning("Failed to load Google token from Supabase: %s", exc)
    tpath = token_path()
    if tpath.is_file():
        return tpath.read_text(encoding="utf-8")
    return None


def is_connected(user_id: str | None = None) -> bool:
    return _load_token_json(user_id=user_id) is not None


def _access_token(user_id: str | None = None) -> str:
    raw = _load_token_json(user_id=user_id)
    if not raw:
        raise RuntimeError(
            "Google account not connected yet. "
            "Sign in at /v1/auth/google/login or run Connect Google.cmd."
        )
    data = json.loads(raw)
    tok = str(data.get("token") or data.get("access_token") or "")
    exp = float(data.get("expires_at", 0) or 0)
    if tok and (exp == 0 or time.time() < exp - 60):
        return tok
    refresh = str(data.get("refresh_token", ""))
    creds = _client_creds()
    if not refresh or not creds:
        if tok:
            return tok
        raise RuntimeError("Google OAuth token expired; please sign in again.")
    r = httpx.post(
        _TOKEN_URL,
        data={
            "client_id": creds[0],
            "client_secret": creds[1],
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    r.raise_for_status()
    refreshed = r.json()
    data["access_token"] = refreshed["access_token"]
    data["token"] = refreshed["access_token"]
    data["expires_at"] = time.time() + int(refreshed.get("expires_in", 3600))
    _save_token(json.dumps(data), user_id=user_id)
    return data["access_token"]


def _auth_headers(user_id: str | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {_access_token(user_id=user_id)}"}


def _fetch_userinfo(access_token: str) -> dict[str, str]:
    r = httpx.get(
        _USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15,
    )
    r.raise_for_status()
    info = r.json()
    return {
        "email": str(info.get("email", "")).strip(),
        "name": str(info.get("name", "")).strip(),
        "picture": str(info.get("picture", "")).strip(),
    }


def user_email(user_id: str | None = None) -> str:
    r = httpx.get(f"{_GMAIL_BASE}/profile", headers=_auth_headers(user_id), timeout=15)
    r.raise_for_status()
    return str(r.json().get("emailAddress", "")).strip()


def _header(headers: list[dict[str, str]], name: str) -> str:
    target = name.lower()
    for h in headers:
        if h.get("name", "").lower() == target:
            return str(h.get("value", "")).strip()
    return ""


def check_email(limit: int = 5, user_id: str | None = None) -> dict[str, Any]:
    """Read latest unread inbox messages via Gmail API without marking them read."""
    hdrs = _auth_headers(user_id)
    limit = max(1, min(int(limit or 5), 10))
    res = httpx.get(
        f"{_GMAIL_BASE}/messages",
        headers=hdrs,
        params={"q": "is:unread in:inbox", "maxResults": str(limit)},
        timeout=15,
    )
    res.raise_for_status()
    body = res.json()
    items = body.get("messages", []) or []
    unread_total = int(body.get("resultSizeEstimate", len(items)))
    out = []
    for item in items:
        mr = httpx.get(
            f"{_GMAIL_BASE}/messages/{item['id']}",
            headers=hdrs,
            params=[
                ("format", "metadata"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "Date"),
            ],
            timeout=15,
        )
        mr.raise_for_status()
        msg = mr.json()
        headers = msg.get("payload", {}).get("headers", [])
        snippet = re.sub(r"\s+", " ", str(msg.get("snippet", ""))).strip()[:300]
        out.append(
            {
                "from": _header(headers, "From"),
                "subject": _header(headers, "Subject") or "(no subject)",
                "date": _header(headers, "Date"),
                "preview": snippet,
            }
        )
    return {"unread_total": unread_total, "messages": out}


def send_email(to: str, subject: str, body: str, user_id: str | None = None) -> None:
    """Send an email via Gmail API (only called after explicit user confirmation)."""
    hdrs = _auth_headers(user_id)
    msg = EmailMessage()
    sender = user_email(user_id=user_id)
    if sender:
        msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    r = httpx.post(
        f"{_GMAIL_BASE}/messages/send",
        headers=hdrs,
        json={"raw": raw},
        timeout=15,
    )
    r.raise_for_status()


def _parse_day(raw: str | None) -> date:
    if not raw or str(raw).strip().lower() == "today":
        return date.today()
    if str(raw).strip().lower() == "tomorrow":
        return date.today() + timedelta(days=1)
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        return date.today()


def calendar_events(
    day: str | None = "today", days: int = 1, user_id: str | None = None
) -> list[dict[str, str]]:
    """List primary Google Calendar events for the given day range."""
    start = datetime.combine(_parse_day(day), datetime.min.time()).astimezone()
    end = start + timedelta(days=max(1, min(int(days or 1), 7)))
    r = httpx.get(
        f"{_CAL_BASE}/events",
        headers=_auth_headers(user_id),
        params={
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "25",
        },
        timeout=15,
    )
    r.raise_for_status()
    out = []
    for ev in r.json().get("items", []) or []:
        st = ev.get("start", {})
        if "dateTime" in st:
            when = datetime.fromisoformat(st["dateTime"]).astimezone()
            when_str = f"{when:%a %d %b} {when:%I:%M %p}"
        else:
            d = date.fromisoformat(st.get("date", start.date().isoformat()))
            when_str = f"{d:%a %d %b}"
        out.append(
            {
                "title": str(ev.get("summary", "(no title)"))[:120],
                "when": when_str,
                "location": str(ev.get("location", ""))[:80],
            }
        )
    return out


def add_calendar_event(
    title: str, start: datetime, minutes: int = 60, user_id: str | None = None
) -> dict[str, Any]:
    """Create an event directly on the user's primary Google Calendar."""
    local_start = start.astimezone()
    local_end = local_start + timedelta(minutes=minutes)
    r = httpx.post(
        f"{_CAL_BASE}/events",
        headers=_auth_headers(user_id),
        json={
            "summary": title,
            "start": {"dateTime": local_start.isoformat()},
            "end": {"dateTime": local_end.isoformat()},
        },
        timeout=15,
    )
    r.raise_for_status()
    created = r.json()
    return {
        "summary": created.get("summary", title),
        "htmlLink": created.get("htmlLink", ""),
    }


def _redirect_uri(request: Request) -> str:
    explicit = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    url = str(request.url_for("google_oauth_callback"))
    proto = request.headers.get("x-forwarded-proto", "")
    if proto == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    return url


@router.get("/status")
def google_auth_status(user_id: str | None = None) -> dict[str, Any]:
    uid = supabase_store._uid(user_id)
    connected = is_connected(user_id=uid)
    email = ""
    if connected:
        try:
            email = user_email(user_id=uid)
        except Exception:
            pass
    return {
        "configured": is_configured(),
        "connected": connected,
        "user_id": uid,
        "email": email,
        "supabase_enabled": supabase_store.is_enabled(),
    }


@router.get("/login")
def google_oauth_login(
    request: Request, user_id: str | None = None, workspace: bool = False
):
    creds = _client_creds()
    if creds is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Google OAuth is not configured "
                "(set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)."
            ),
        )
    uid = supabase_store._uid(user_id)
    state = secrets.token_urlsafe(24)
    _PENDING_STATES[state] = uid
    scopes = WORKSPACE_SCOPES if workspace else SCOPES
    qs = urlencode(
        {
            "client_id": creds[0],
            "redirect_uri": _redirect_uri(request),
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
        }
    )
    return RedirectResponse(f"{_AUTH_URL}?{qs}")


@router.get("/callback", name="google_oauth_callback")
def google_oauth_callback(request: Request, code: str, state: str = ""):
    creds = _client_creds()
    if creds is None:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured.")
    uid = _PENDING_STATES.pop(state, supabase_store._uid(None))
    tr = httpx.post(
        _TOKEN_URL,
        data={
            "code": code,
            "client_id": creds[0],
            "client_secret": creds[1],
            "redirect_uri": _redirect_uri(request),
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    if tr.status_code >= 400:
        raise HTTPException(
            status_code=400, detail=f"Google token exchange failed: {tr.text[:250]}"
        )
    tok_data = tr.json()
    tok_data["token"] = tok_data.get("access_token", "")
    tok_data["expires_at"] = time.time() + int(tok_data.get("expires_in", 3600))
    info = _fetch_userinfo(tok_data["access_token"])
    if supabase_store.is_enabled():
        supabase_store.upsert_user(
            uid,
            email=info["email"],
            name=info["name"],
            picture=info["picture"],
        )
    _save_token(json.dumps(tok_data), email=info["email"], user_id=uid)
    return HTMLResponse(
        f"<html><body style='font-family:sans-serif;background:#07080c;color:#eef2f7;"
        f"padding:2rem;'><h2>Google Connected</h2>"
        f"<p>Signed in as <b>{info['email']}</b> (user_id: <code>{uid}</code>).</p>"
        f"<p>Redirecting to ULTRON Setup...</p>"
        f"<script>(async()=>{{if(navigator.serviceWorker){{const rs=await "
        f"navigator.serviceWorker.getRegistrations();for(const r of rs)await "
        f"r.unregister();}}location.replace('/setup?google=connected&user_id="
        f"{uid}&email={info['email']}');}})();</script>"
        f"</body></html>",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/logout")
def google_oauth_logout(user_id: str | None = None) -> dict[str, Any]:
    uid = supabase_store._uid(user_id)
    if supabase_store.is_enabled():
        supabase_store.delete_google_token(user_id=uid)
    tpath = token_path()
    if tpath.is_file():
        tpath.unlink()
    return {"disconnected": True, "user_id": uid}
