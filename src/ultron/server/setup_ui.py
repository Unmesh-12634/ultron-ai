"""Per-user Landing, Sign-In, Setup & Test UI (/setup) for Ultron.

Matches the dark holographic Ultron HUD (#ff2a1f) and routes users:
1. Landing & Sign-In (User ID + Server API Key or Sign in with Google)
2. If setup is incomplete -> Connections & AI Key Setup
3. If setup is complete -> Launch the real Ultron HUD (/ultron)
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
    ai_ok = bool(ai_meta.get("api_key"))
    return {
        "user_id": uid,
        "ready": ai_ok,
        "supabase": supabase_store.health_check(),
        "ai": {
            "configured": ai_ok,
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
  <title>ULTRON — Sign In &amp; Setup</title>
  <style>
    :root{--red:#ff2a1f;--bg:#07080c;--card:#0e1118;--bd:#232938;--tx:#eef2f7;--mt:#8b95a8}
    *{box-sizing:border-box}
    body{font-family:system-ui,-apple-system,sans-serif;background:radial-gradient(
      circle at 50% 0%,rgba(255,42,31,.16),var(--bg) 55%);color:var(--tx);
      margin:0;min-height:100vh;padding:2.5rem 1rem}
    .wrap{max-width:640px;margin:0 auto}
    .hero{text-align:center;margin-bottom:1.75rem}
    .orb{width:76px;height:76px;margin:0 auto 1rem;border-radius:50%;
      background:radial-gradient(circle at 35% 35%,#ff7a70,var(--red) 60%,#5c0704);
      box-shadow:0 0 38px rgba(255,42,31,.55),inset 0 0 18px rgba(255,255,255,.2)}
    h1{margin:0;letter-spacing:.22em;font-size:1.9rem;color:#fff}
    .sub{color:var(--mt);margin:.4rem 0 0;font-size:.95rem}
    .card{background:var(--card);border:1px solid var(--bd);border-radius:14px;
      padding:1.35rem;margin:1rem 0;box-shadow:0 12px 32px rgba(0,0,0,.35)}
    .card h3{margin:0 0 .5rem;font-size:1rem;letter-spacing:.04em}
    label{display:block;font-size:.82rem;color:var(--mt);margin:.75rem 0 .25rem}
    input,select{width:100%;padding:.65rem .8rem;border-radius:8px;
      border:1px solid var(--bd);background:#07080c;color:var(--tx)}
    .row{display:flex;gap:.6rem;flex-wrap:wrap;margin-top:1rem}
    button{padding:.68rem 1.15rem;border-radius:8px;border:0;background:var(--red);
      color:#fff;font-weight:600;cursor:pointer}
    button.sec{background:#1b2130;border:1px solid var(--bd)}
    button:hover{filter:brightness(1.08)}
    .hide{display:none}
    .pill{display:inline-block;padding:.2rem .6rem;border-radius:999px;font-size:.78rem;
      background:rgba(255,42,31,.15);color:#ff8a84;margin-bottom:.5rem}
    pre{background:#050609;border:1px solid var(--bd);border-radius:8px;
      padding:.8rem;overflow:auto;font-size:.82rem;margin-top:1rem}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hero">
      <div class="orb"></div>
      <h1>ULTRON</h1>
      <p class="sub">Personal AI Assistant &middot; Bring Your Own Keys</p>
    </div>

    <div class="card" id="signinCard">
      <span class="pill">Step 1 &middot; Sign In</span>
      <h3>Sign in to your workspace</h3>
      <label>User ID / Name</label>
      <input id="uid" value="default" placeholder="e.g. unmesh" />
      <label>Server API Key (OPENJARVIS_API_KEY)</label>
      <input id="srvkey" type="password" placeholder="Paste server API key" />
      <div class="row">
        <button onclick="signIn()">Sign In &amp; Check Setup</button>
        <button class="sec" onclick="connectGoogle()">Sign in with Google</button>
      </div>
    </div>

    <div class="card hide" id="readyCard">
      <span class="pill">Ready</span>
      <h3>Your Ultron workspace is configured</h3>
      <p class="sub" id="readySummary">All connections verified.</p>
      <div class="row">
        <button onclick="goMain()">Continue to ULTRON HUD &rarr;</button>
        <button class="sec" onclick="showSetup(true)">Edit Connections</button>
      </div>
    </div>

    <div class="hide" id="setupSection">
      <div class="card">
        <span class="pill">Step 2 &middot; AI Brain</span>
        <h3>Connect Your Own AI API Key</h3>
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
        <span class="pill">Optional Connections</span>
        <h3>Google, Telegram &amp; Location</h3>
        <label>Telegram Bot Token</label>
        <input id="tgtoken" type="password" placeholder="123456:ABC..." />
        <label>Telegram Chat ID</label>
        <input id="tgchat" placeholder="Your numeric chat ID" />
        <label>Home City</label>
        <input id="city" placeholder="e.g. Chennai" />
        <div class="row">
          <button onclick="saveAndTest()">Save &amp; Test Setup</button>
          <button class="sec" onclick="connectGoogle()">Connect Google</button>
          <button class="sec" onclick="goMain()">Open ULTRON HUD &rarr;</button>
        </div>
      </div>
    </div>

    <pre id="out">Sign in above to continue.</pre>
  </div>
  <script>
    const defaults = {
      nvidia: 'nvidia/llama-3.1-nemotron-70b-instruct',
      openrouter: 'meta-llama/llama-3.3-70b-instruct:free',
      openai: 'gpt-4o-mini'
    };
    const $ = (id) => document.getElementById(id);
    const show = (v) => { $('out').textContent = JSON.stringify(v, null, 2); };
    const qp = new URLSearchParams(window.location.search);
    $('uid').value =
      qp.get('user_id') || localStorage.getItem('ultron_uid') || 'default';
    $('srvkey').value = localStorage.getItem('ultron_srvkey') || '';
    if (qp.get('google') === 'connected' && $('srvkey').value) {
      setTimeout(signIn, 100);
    }
    function hdrs(json){
      const k = ($('srvkey').value || '').trim();
      const u = ($('uid').value || 'default').trim();
      localStorage.setItem('ultron_uid', u);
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
    function goMain(){ window.location.href = '/ultron'; }
    function showSetup(edit){
      $('setupSection').classList.toggle('hide', !edit);
    }
    async function signIn(){
      $('out').textContent = 'Checking account...';
      const r = await fetch(
        '/v1/setup/status?user_id=' + uid(), {headers: hdrs(false)}
      );
      const data = await r.json();
      show(data);
      if (!r.ok) return;
      if (data.ready){
        $('readySummary').textContent =
          'AI (' + data.ai.provider + ' / ' + data.ai.model + ') ready.';
        $('readyCard').classList.remove('hide');
        $('setupSection').classList.add('hide');
      } else {
        $('readyCard').classList.add('hide');
        $('setupSection').classList.remove('hide');
      }
    }
    async function saveAndTest(){
      $('out').textContent = 'Saving...';
      const sr = await fetch('/v1/setup/save', {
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
      const sd = await sr.json();
      if (!sr.ok){ show(sd); return; }
      $('out').textContent = 'Saved. Testing AI key...';
      const tr = await fetch('/v1/setup/test', {
        method: 'POST', headers: hdrs(true),
        body: JSON.stringify({ user_id: $('uid').value || 'default' })
      });
      const td = await tr.json();
      show(td);
      if (tr.ok && td.ok){
        $('readyCard').classList.remove('hide');
        $('readySummary').textContent = 'Verified! Launching ULTRON HUD...';
        setTimeout(goMain, 1200);
      }
    }
  </script>
</body>
</html>"""


@router.get("/setup", response_class=HTMLResponse)
def setup_page() -> HTMLResponse:
    return HTMLResponse(_SETUP_HTML, headers={"Cache-Control": "no-store"})


@router.get("/privacy", response_class=HTMLResponse)
def privacy_page() -> HTMLResponse:
    return HTMLResponse(
        "<html><body style='font-family:sans-serif;background:#07080c;"
        "color:#eef2f7;padding:2rem;max-width:640px;margin:0 auto;'>"
        "<h2>OpenUltron Privacy Policy</h2>"
        "<p>OpenUltron uses Google Sign-In solely to identify your account "
        "(email, name, and profile picture) and store your workspace "
        "configuration in your Supabase database. We do not sell or share "
        "your data with third parties.</p></body></html>"
    )
