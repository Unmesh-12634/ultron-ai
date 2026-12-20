"""Real Google OAuth2 integration for OpenUltron (Gmail + Calendar + Drive + Profile).

Supports:
- Env-var OAuth client (GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET) for cloud/Render
- File-based OAuth client ($OPENJARVIS_HOME/google_credentials.json) for local PC
- Per-user token persistence in Supabase (ultron_google_tokens + ultron_users)
  with automatic fallback to local $OPENJARVIS_HOME/google_token.json
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ultron.server import supabase_store

logger = logging.getLogger(__name__)

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
]

_PENDING_STATES: dict[str, str] = {}

router = APIRouter(prefix="/v1/auth/google", tags=["google-auth"])


def _home_dir() -> Path:
    env = os.environ.get("OPENJARVIS_HOME", "").strip()
    return Path(env) if env else (Path.home() / ".openjarvis")


def credentials_path() -> Path:
    return _home_dir() / "google_credentials.json"


def token_path() -> Path:
    return _home_dir() / "google_token.json"


def _client_config() -> dict[str, Any] | None:
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and csec:
        return {
            "web": {
                "client_id": cid,
                "client_secret": csec,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        }
    cpath = credentials_path()
    if cpath.is_file():
        return json.loads(cpath.read_text(encoding="utf-8"))
    return None


def is_configured() -> bool:
    return _client_config() is not None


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


def get_credentials(user_id: str | None = None):
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.credentials import Credentials

    raw = _load_token_json(user_id=user_id)
    if not raw:
        raise RuntimeError(
            "Google account not connected yet. "
            "Sign in at /v1/auth/google/login or run Connect Google.cmd."
        )
    creds = Credentials.from_authorized_user_info(json.loads(raw), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(GoogleRequest())
        _save_token(creds.to_json(), user_id=user_id)
    if not creds.valid:
        raise RuntimeError("Google OAuth token is invalid; please sign in again.")
    return creds


def _service(api: str, version: str, user_id: str | None = None):
    from googleapiclient.discovery import build

    return build(
        api,
        version,
        credentials=get_credentials(user_id=user_id),
        cache_discovery=False,
    )


def _fetch_userinfo(creds) -> dict[str, str]:
    from googleapiclient.discovery import build

    oauth2 = build("oauth2", "v2", credentials=creds, cache_discovery=False)
    info = oauth2.userinfo().get().execute()
    return {
        "email": str(info.get("email", "")).strip(),
        "name": str(info.get("name", "")).strip(),
        "picture": str(info.get("picture", "")).strip(),
    }


def connect_interactive(user_id: str | None = None) -> str:
    """Launch local browser OAuth2 login and save token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    cfg = _client_config()
    if cfg is None:
        raise FileNotFoundError(
            "Missing Google OAuth client: set GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET "
            f"or place {credentials_path()}."
        )
    flow = InstalledAppFlow.from_client_config(cfg, SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    info = _fetch_userinfo(creds)
    if supabase_store.is_enabled():
        uid = supabase_store._uid(user_id)
        supabase_store.upsert_user(
            uid,
            email=info["email"],
            name=info["name"],
            picture=info["picture"],
        )
    _save_token(creds.to_json(), email=info["email"], user_id=user_id)
    return info["email"]


def user_email(user_id: str | None = None) -> str:
    gmail = _service("gmail", "v1", user_id=user_id)
    profile = gmail.users().getProfile(userId="me").execute()
    return str(profile.get("emailAddress", "")).strip()


def _header(headers: list[dict[str, str]], name: str) -> str:
    target = name.lower()
    for h in headers:
        if h.get("name", "").lower() == target:
            return str(h.get("value", "")).strip()
    return ""


def check_email(limit: int = 5, user_id: str | None = None) -> dict[str, Any]:
    """Read latest unread inbox messages via Gmail API without marking them read."""
    gmail = _service("gmail", "v1", user_id=user_id)
    limit = max(1, min(int(limit or 5), 10))
    res = (
        gmail.users()
        .messages()
        .list(userId="me", q="is:unread in:inbox", maxResults=limit)
        .execute()
    )
    items = res.get("messages", []) or []
    unread_total = int(res.get("resultSizeEstimate", len(items)))
    out = []
    for item in items:
        msg = (
            gmail.users()
            .messages()
            .get(
                userId="me",
                id=item["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            )
            .execute()
        )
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
    gmail = _service("gmail", "v1", user_id=user_id)
    msg = EmailMessage()
    sender = user_email(user_id=user_id)
    if sender:
        msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    gmail.users().messages().send(userId="me", body={"raw": raw}).execute()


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
    cal = _service("calendar", "v3", user_id=user_id)
    start = datetime.combine(_parse_day(day), datetime.min.time()).astimezone()
    end = start + timedelta(days=max(1, min(int(days or 1), 7)))
    res = (
        cal.events()
        .list(
            calendarId="primary",
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=25,
        )
        .execute()
    )
    out = []
    for ev in res.get("items", []) or []:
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
    cal = _service("calendar", "v3", user_id=user_id)
    local_start = start.astimezone()
    local_end = local_start + timedelta(minutes=minutes)
    body = {
        "summary": title,
        "start": {"dateTime": local_start.isoformat()},
        "end": {"dateTime": local_end.isoformat()},
    }
    created = cal.events().insert(calendarId="primary", body=body).execute()
    return {
        "summary": created.get("summary", title),
        "htmlLink": created.get("htmlLink", ""),
    }


def _redirect_uri(request: Request) -> str:
    explicit = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    return str(request.url_for("google_oauth_callback"))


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
def google_oauth_login(request: Request, user_id: str | None = None):
    from google_auth_oauthlib.flow import Flow

    cfg = _client_config()
    if cfg is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Google OAuth is not configured "
                "(set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)."
            ),
        )
    uid = supabase_store._uid(user_id)
    flow = Flow.from_client_config(
        cfg, scopes=SCOPES, redirect_uri=_redirect_uri(request)
    )
    state = secrets.token_urlsafe(24)
    _PENDING_STATES[state] = uid
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
        state=state,
    )
    return RedirectResponse(auth_url)


@router.get("/callback", name="google_oauth_callback")
def google_oauth_callback(request: Request, code: str, state: str = ""):
    from google_auth_oauthlib.flow import Flow

    cfg = _client_config()
    if cfg is None:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured.")
    uid = _PENDING_STATES.pop(state, supabase_store._uid(None))
    flow = Flow.from_client_config(
        cfg, scopes=SCOPES, state=state, redirect_uri=_redirect_uri(request)
    )
    flow.fetch_token(code=code)
    creds = flow.credentials
    info = _fetch_userinfo(creds)
    if supabase_store.is_enabled():
        supabase_store.upsert_user(
            uid,
            email=info["email"],
            name=info["name"],
            picture=info["picture"],
        )
    _save_token(creds.to_json(), email=info["email"], user_id=uid)
    return HTMLResponse(
        f"<html><body style='font-family:sans-serif;padding:2rem;'>"
        f"<h2>Google Connected</h2>"
        f"<p>Signed in as <b>{info['email']}</b> (user_id: <code>{uid}</code>).</p>"
        f"<p>You can close this tab and return to Ultron.</p>"
        f"</body></html>"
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


if __name__ == "__main__":
    email_addr = connect_interactive()
    print(f"Connected Google account: {email_addr}")
