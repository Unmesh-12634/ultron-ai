"""Per-user Web Setup & Test UI (/setup) for Ultron cloud & local deployments.

Lets each user configure their own AI provider key (NVIDIA / OpenRouter / OpenAI),
Telegram bot credentials, and Google OAuth connection, stored per user_id in Supabase.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ultron.server import google_oauth, supabase_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["setup"])

_PROVIDER_URLS = {
    "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
}

_DEFAULT_MODELS = {
    "nvidia": "nvidia/llama-3.1-nemotron-70b-instruct",
    "openrouter": "meta-llama/llama-3.3-70b-instruct:free",
    "openai": "gpt-4o-mini",
}


class SetupSaveRequest(BaseModel):
    user_id: str = "default"
    ai_provider: str = "nvidia"
    ai_api_key: str = ""
    ai_model: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    home_city: str = ""


class SetupTestRequest(BaseModel):
    user_id: str = "default"
    prompt: str = "Say hi in five words."


def _get_conn(conns: list[dict[str, Any]], provider: str) -> dict[str, Any] | None:
    for c in conns:
        if c.get("provider") == provider:
            return c
    return None


@router.get("/v1/setup/status")
def setup_status(user_id: str = "default") -> dict[str, Any]:
    uid = supabase_store._uid(user_id)
    conns: list[dict[str, Any]] = []
    if supabase_store.is_enabled():
        try:
            conns = supabase_store.list_connections(user_id=uid)
        except Exception as exc:
            logger.warning("list_connections failed: %s", exc)
    ai = _get_conn(conns, "ai")
    tg = _get_conn(conns, "telegram")
    ai_meta = (ai or {}).get("metadata") or {}
    tg_meta = (tg or {}).get("metadata") or {}
    return {
        "user_id": uid,
        "supabase": supabase_store.health_check(),
        "ai": {
            "configured": bool(ai_meta.get("api_key")),
            "provider": ai_meta.get("provider", "nvidia"),
            "model": ai_meta.get("model", _DEFAULT_MODELS["nvidia"]),
        },
        "telegram": {
            "configured": bool(tg_meta.get("bot_token")),
            "chat_id": tg_meta.get("chat_id", ""),
        },
        "google": google_oauth.google_auth_status(user_id=uid),
    }


@router.post("/v1/setup/save")
def setup_save(body: SetupSaveRequest) -> dict[str, Any]:
    if not supabase_store.is_enabled():
        raise HTTPException(status_code=503, detail="Supabase is not configured.")
    uid = supabase_store._uid(body.user_id)
    supabase_store.upsert_user(uid, home_city=body.home_city.strip())

    provider = body.ai_provider.strip().lower()
    if provider not in _PROVIDER_URLS:
        raise HTTPException(status_code=400, detail="Unsupported AI provider.")
    model = body.ai_model.strip() or _DEFAULT_MODELS[provider]

    if body.ai_api_key.strip():
        supabase_store.upsert_connection(
            provider="ai",
            account_label=provider,
            status="connected",
            metadata={
                "provider": provider,
                "model": model,
                "api_key": body.ai_api_key.strip(),
            },
            user_id=uid,
        )

    if body.telegram_bot_token.strip():
        supabase_store.upsert_connection(
            provider="telegram",
            account_label=body.telegram_chat_id.strip() or "default",
            status="connected",
            metadata={
                "bot_token": body.telegram_bot_token.strip(),
                "chat_id": body.telegram_chat_id.strip(),
            },
            user_id=uid,
        )

    return {"saved": True, "user_id": uid}


@router.post("/v1/setup/test")
def setup_test(body: SetupTestRequest) -> dict[str, Any]:
    if not supabase_store.is_enabled():
        raise HTTPException(status_code=503, detail="Supabase is not configured.")
    uid = supabase_store._uid(body.user_id)
    conns = supabase_store.list_connections(user_id=uid)
    ai = _get_conn(conns, "ai")
    meta = (ai or {}).get("metadata") or {}
    api_key = str(meta.get("api_key", "")).strip()
    provider = str(meta.get("provider", "nvidia")).strip().lower()
    model = str(meta.get("model", _DEFAULT_MODELS.get(provider, ""))).strip()
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="No AI API key saved for this user_id. Save your own key first.",
        )
    url = _PROVIDER_URLS.get(provider)
    if not url:
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider}")
    r = httpx.post(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [{"role": "user", "content": body.prompt}],
            "max_tokens": 120,
        },
        timeout=30,
    )
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"{provider} error: {r.text[:250]}")
    reply = r.json()["choices"][0]["message"]["content"]
    return {"ok": True, "provider": provider, "model": model, "reply": reply}


_SETUP_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Ultron — User Setup &amp; Test</title>
  <style>
    body{font-family:system-ui,-apple-system,sans-serif;background:#0d0f14;color:#e8ecf2;
      margin:0;padding:2rem}
    .wrap{max-width:680px;margin:0 auto}
    h1{margin:0 0 .4rem;color:#ff4d4d}
    .card{background:#161a23;border:1px solid #262c3a;border-radius:12px;
      padding:1.25rem;margin:1rem 0}
    label{display:block;font-size:.85rem;color:#9aa4b5;margin:.75rem 0 .25rem}
    input,select{width:100%;box-sizing:border-box;padding:.6rem .75rem;
      border-radius:8px;border:1px solid #2d3546;background:#0d0f14;color:#e8ecf2}
    button{margin-top:1rem;padding:.65rem 1.1rem;border-radius:8px;border:0;
      background:#ff4d4d;color:#fff;font-weight:600;cursor:pointer}
    button.sec{background:#252c3b;margin-left:.5rem}
    pre{background:#090b0f;border:1px solid #222836;border-radius:8px;padding:.75rem;
      overflow:auto;font-size:.85rem}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>ULTRON Setup &amp; Test</h1>
    <p>Each user enters their own API keys and connections.
      Data is isolated per <code>user_id</code> in Supabase.</p>

    <div class="card">
      <label>User ID</label>
      <input id="uid" value="default" placeholder="e.g. unmesh" />
      <label>Server API Key (OPENJARVIS_API_KEY)</label>
      <input id="srvkey" type="password" placeholder="Required on cloud server" />
      <button class="sec" onclick="loadStatus()">Load Status</button>
      <button class="sec" onclick="connectGoogle()">Sign in with Google</button>
    </div>

    <div class="card">
      <h3>Your Own AI Key (Required for AI Chat)</h3>
      <label>AI Provider</label>
      <select id="provider" onchange="syncModel()">
        <option value="nvidia">NVIDIA (nvapi-...)</option>
        <option value="openrouter">OpenRouter (sk-or-...)</option>
        <option value="openai">OpenAI (sk-...)</option>
      </select>
      <label>Model</label>
      <input id="model" value="nvidia/llama-3.1-nemotron-70b-instruct" />
      <label>Your API Key</label>
      <input id="apikey" type="password" placeholder="Paste your own API key" />
    </div>

    <div class="card">
      <h3>Telegram (Optional)</h3>
      <label>Telegram Bot Token</label>
      <input id="tgtoken" type="password" placeholder="123456:ABC..." />
      <label>Telegram Chat ID</label>
      <input id="tgchat" placeholder="Your numeric chat ID" />
      <label>Home City</label>
      <input id="city" placeholder="e.g. Chennai" />
    </div>

    <button onclick="saveSetup()">Save My Setup</button>
    <button class="sec" onclick="testAI()">Test My AI Key</button>

    <pre id="out">Ready.</pre>
  </div>
  <script>
    const defaults = {
      nvidia: 'nvidia/llama-3.1-nemotron-70b-instruct',
      openrouter: 'meta-llama/llama-3.3-70b-instruct:free',
      openai: 'gpt-4o-mini'
    };
    const $ = (id) => document.getElementById(id);
    const show = (v) => { $('out').textContent = JSON.stringify(v, null, 2); };
    $('srvkey').value = localStorage.getItem('ultron_srvkey') || '';
    function hdrs(json){
      const k = ($('srvkey').value || '').trim();
      if (k) localStorage.setItem('ultron_srvkey', k);
      const h = json ? {'Content-Type': 'application/json'} : {};
      if (k) h['Authorization'] = 'Bearer ' + k;
      return h;
    }
    function syncModel(){ $('model').value = defaults[$('provider').value]; }
    function uid(){ return encodeURIComponent($('uid').value || 'default'); }
    function connectGoogle(){
      window.open('/v1/auth/google/login?user_id=' + uid(), '_blank');
    }
    async function loadStatus(){
      const r = await fetch(
        '/v1/setup/status?user_id=' + uid(), {headers: hdrs(false)}
      );
      show(await r.json());
    }
    async function saveSetup(){
      const r = await fetch('/v1/setup/save', {
        method: 'POST', headers: hdrs(true),
        body: JSON.stringify({
          user_id: $('uid').value || 'default',
          ai_provider: $('provider').value,
          ai_api_key: $('apikey').value,
          ai_model: $('model').value,
          telegram_bot_token: $('tgtoken').value,
          telegram_chat_id: $('tgchat').value,
          home_city: $('city').value
        })
      });
      show(await r.json());
    }
    async function testAI(){
      $('out').textContent = 'Testing...';
      const r = await fetch('/v1/setup/test', {
        method: 'POST', headers: hdrs(true),
        body: JSON.stringify({ user_id: $('uid').value || 'default' })
      });
      show(await r.json());
    }
  </script>
</body>
</html>"""


@router.get("/setup", response_class=HTMLResponse)
def setup_page() -> HTMLResponse:
    return HTMLResponse(_SETUP_HTML)
