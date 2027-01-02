"""Per-user Landing, Sign-In, Setup & Test UI (/setup) for Ultron.

Matches the dark holographic Ultron HUD (#ff2a1f) and routes users:
1. Landing & Sign-In (User ID + Server API Key or Continue with Google)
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
    "nvidia": "nvidia/nemotron-3.5-lightning-30b-a3b",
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
            "max_tokens": 256,
        },
        timeout=30,
    )
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"{provider} error: {r.text[:250]}")
    msg = r.json()["choices"][0]["message"]
    reply = msg.get("content") or msg.get("reasoning_content") or "OK"
    return {"ok": True, "provider": provider, "model": model, "reply": reply}


_SETUP_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>ULTRON — Sign In &amp; Workspace Setup</title>
  <style>
    :root{
      --red:#ff2a1f;--red2:#ff5c52;--bg:#06070b;--card:rgba(15,18,26,.88);
      --bd:rgba(255,255,255,.09);--tx:#f1f5f9;--mt:#8e9ab0;--ok:#22c55e;--warn:#f59e0b
    }
    *{box-sizing:border-box}
    body{
      font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
      background:
        radial-gradient(circle at 50% -10%,rgba(255,42,31,.22),transparent 52%),
        linear-gradient(rgba(255,255,255,.02) 1px,transparent 1px),
        linear-gradient(90deg,rgba(255,255,255,.02) 1px,transparent 1px),
        var(--bg);
      background-size:100% 100%,36px 36px,36px 36px,100% 100%;
      color:var(--tx);margin:0;min-height:100vh;padding:2.5rem 1rem 4rem
    }
    .wrap{max-width:560px;margin:0 auto}
    .hero{text-align:center;margin-bottom:1.8rem}
    .orb-ring{
      width:92px;height:92px;margin:0 auto 1rem;border-radius:50%;
      display:grid;place-items:center;border:1px solid rgba(255,42,31,.35);
      box-shadow:0 0 42px rgba(255,42,31,.25);position:relative
    }
    .orb{
      width:64px;height:64px;border-radius:50%;
      background:radial-gradient(circle at 35% 30%,#ff9890,var(--red) 58%,#450402);
      box-shadow:0 0 30px rgba(255,42,31,.65),inset 0 0 14px rgba(255,255,255,.25);
      animation:pulse 3s ease-in-out infinite
    }
    @keyframes pulse{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
    h1{margin:0;letter-spacing:.28em;font-size:1.75rem;font-weight:700;color:#fff}
    .sub{color:var(--mt);margin:.45rem 0 0;font-size:.9rem}
    .steps{display:flex;justify-content:center;gap:.5rem;margin-top:1.1rem;flex-wrap:wrap}
    .step{
      font-size:.74rem;padding:.28rem .7rem;border-radius:999px;
      border:1px solid var(--bd);color:var(--mt);background:rgba(255,255,255,.02)
    }
    .step.on{border-color:rgba(255,42,31,.55);color:#fff;background:rgba(255,42,31,.14)}
    .card{
      background:var(--card);backdrop-filter:blur(14px);border:1px solid var(--bd);
      border-radius:16px;padding:1.45rem;margin:1rem 0;
      box-shadow:0 20px 48px rgba(0,0,0,.45)
    }
    .card-hd{display:flex;justify-content:space-between;align-items:center;gap:.5rem}
    .card h3{margin:0;font-size:1.02rem;font-weight:600}
    .tag{
      font-size:.72rem;padding:.2rem .55rem;border-radius:999px;font-weight:600;
      background:rgba(255,255,255,.06);color:var(--mt)
    }
    .tag.ok{background:rgba(34,197,94,.16);color:#86efac}
    .tag.red{background:rgba(255,42,31,.16);color:#ff8a84}
    label{display:block;font-size:.8rem;color:var(--mt);margin:.85rem 0 .3rem}
    input,select{
      width:100%;padding:.7rem .85rem;border-radius:10px;font-size:.92rem;
      border:1px solid var(--bd);background:#080a0f;color:var(--tx);outline:none;
      transition:border-color .15s
    }
    input:focus,select:focus{border-color:rgba(255,42,31,.65)}
    .pw-wrap{position:relative}
    .pw-eye{
      position:absolute;right:.6rem;top:50%;transform:translateY(-50%);
      background:transparent;border:0;color:var(--mt);padding:.2rem .4rem;
      margin:0;font-size:.75rem;cursor:pointer
    }
    .grid2{display:grid;grid-template-columns:1fr 1fr;gap:.75rem}
    @media(max-width:520px){.grid2{grid-template-columns:1fr}}
    .row{display:flex;gap:.65rem;flex-wrap:wrap;margin-top:1.15rem}
    button.pri{
      flex:1;min-width:170px;padding:.75rem 1.2rem;border-radius:10px;border:0;
      background:linear-gradient(135deg,var(--red),#d91e14);color:#fff;
      font-weight:600;font-size:.92rem;cursor:pointer;
      box-shadow:0 6px 20px rgba(255,42,31,.3)
    }
    button.sec{
      padding:.75rem 1.05rem;border-radius:10px;border:1px solid var(--bd);
      background:#131722;color:var(--tx);font-weight:500;font-size:.88rem;cursor:pointer
    }
    button.gbtn{
      width:100%;display:flex;align-items:center;justify-content:center;gap:.6rem;
      padding:.72rem 1rem;border-radius:10px;border:1px solid var(--bd);
      background:#fff;color:#111827;font-weight:600;font-size:.9rem;cursor:pointer;
      margin-top:.75rem
    }
    button:hover{filter:brightness(1.06)}
    .div{
      display:flex;align-items:center;gap:.75rem;color:var(--mt);
      font-size:.75rem;margin:1rem 0 .25rem
    }
    .div::before,.div::after{content:"";flex:1;height:1px;background:var(--bd)}
    .status{
      border-radius:12px;padding:.85rem 1rem;font-size:.86rem;margin-top:1rem;
      border:1px solid var(--bd);background:rgba(255,255,255,.03)
    }
    .status.ok{border-color:rgba(34,197,94,.4);background:rgba(34,197,94,.08);color:#bbf7d0}
    .status.err{border-color:rgba(255,42,31,.5);background:rgba(255,42,31,.1);color:#fecaca}
    .badges{display:flex;gap:.45rem;flex-wrap:wrap;margin-top:.75rem}
    .hide{display:none}
    details{margin-top:.75rem;font-size:.78rem;color:var(--mt)}
    pre{
      background:#050609;border:1px solid var(--bd);border-radius:10px;
      padding:.8rem;overflow:auto;font-size:.78rem;color:#cbd5e1;margin:.5rem 0 0
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hero">
      <div class="orb-ring"><div class="orb"></div></div>
      <h1>ULTRON</h1>
      <p class="sub">Personal AI Workspace &middot; Bring Your Own Keys</p>
      <div class="steps">
        <span class="step on" id="st1">1. Sign In</span>
        <span class="step" id="st2">2. Connect &amp; Verify</span>
        <span class="step" id="st3">3. Launch HUD</span>
      </div>
    </div>

    <div class="card" id="signinCard">
      <div class="card-hd">
        <h3>Workspace Sign In</h3>
        <span class="tag red" id="gTag">Google: Checking</span>
      </div>
      <label>User ID / Workspace Name</label>
      <input id="uid" value="default" placeholder="e.g. unmesh" />
      <label>Server API Key (OPENJARVIS_API_KEY)</label>
      <div class="pw-wrap">
        <input id="srvkey" type="password" placeholder="Paste server API key" />
        <button class="pw-eye" type="button"
          onclick="togglePw('srvkey',this)">Show</button>
      </div>
      <div class="row">
        <button class="pri" onclick="signIn()">Sign In &amp; Continue</button>
      </div>
      <div class="div">or connect with Google</div>
      <button class="gbtn" type="button" onclick="connectGoogle()">
        <svg width="18" height="18" viewBox="0 0 24 24">
          <path fill="#EA4335" d="M12 4.8c1.8 0 3.3.6 4.5 1.8l3.4-3.4C17.9 1.2
            15.2 0 12 0 7.3 0 3.3 2.7 1.3 6.6l4 3.1C6.2 6.8 8.9 4.8 12 4.8z"/>
          <path fill="#4285F4" d="M23.3 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.4c-.3
            1.5-1.1 2.7-2.4 3.5l3.7 2.9c2.1-2 3.6-5 3.6-8.6z"/>
          <path fill="#FBBC05" d="M5.3 14.3c-.3-.8-.4-1.5-.4-2.3s.1-1.5.4-2.3l-4
            -3.1C.5 8.3 0 10.1 0 12s.5 3.7 1.3 5.4l4-3.1z"/>
          <path fill="#34A853" d="M12 24c3.2 0 6-1.1 8-2.9l-3.7-2.9c-1.1.7-2.5
            1.2-4.3 1.2-3.1 0-5.8-2.1-6.7-5l-4 3.1C3.3 21.3 7.3 24 12 24z"/>
        </svg>
        Continue with Google
      </button>
      <div class="badges" id="badges"></div>
    </div>

    <div class="card hide" id="readyCard">
      <div class="card-hd">
        <h3>Workspace Ready</h3>
        <span class="tag ok">Verified</span>
      </div>
      <p class="sub" id="readySummary">All connections active.</p>
      <div class="row">
        <button class="pri" onclick="goMain()">Launch ULTRON HUD &rarr;</button>
        <button class="sec" onclick="showSetup(true)">Edit Connections</button>
      </div>
    </div>

    <div class="hide" id="setupSection">
      <div class="card">
        <div class="card-hd">
          <h3>AI Brain Configuration</h3>
          <span class="tag" id="aiTag">Required</span>
        </div>
        <div class="grid2">
          <div>
            <label>AI Provider</label>
            <select id="provider" onchange="syncModel()">
              <option value="nvidia">NVIDIA NIM (nvapi-...)</option>
              <option value="openrouter">OpenRouter (sk-or-...)</option>
              <option value="openai">OpenAI (sk-...)</option>
            </select>
          </div>
          <div>
            <label>Model</label>
            <input id="model" value="nvidia/nemotron-3.5-lightning-30b-a3b" />
          </div>
        </div>
        <label>Your AI API Key</label>
        <div class="pw-wrap">
          <input id="apikey" type="password"
            placeholder="Paste your personal API key" />
          <button class="pw-eye" type="button"
            onclick="togglePw('apikey',this)">Show</button>
        </div>
      </div>

      <div class="card">
        <div class="card-hd">
          <h3>Channels &amp; Profile</h3>
          <span class="tag">Optional</span>
        </div>
        <div class="grid2">
          <div>
            <label>Telegram Bot Token</label>
            <input id="tgtoken" type="password" placeholder="123456:ABC..." />
          </div>
          <div>
            <label>Telegram Chat ID</label>
            <input id="tgchat" placeholder="Numeric chat ID" />
          </div>
        </div>
        <label>Home City (for weather &amp; morning brief)</label>
        <input id="city" placeholder="e.g. Chennai" />
        <div class="row">
          <button class="pri" onclick="saveAndTest()">Save &amp; Test Setup</button>
          <button class="sec" onclick="goMain()">Skip to HUD &rarr;</button>
        </div>
      </div>
    </div>

    <div class="status" id="msg">Enter your User ID and Server API Key to begin.</div>
    <details>
      <summary>Diagnostics JSON</summary>
      <pre id="out">{}</pre>
    </details>
  </div>
  <script>
    const defaults = {
      nvidia: 'nvidia/nemotron-3.5-lightning-30b-a3b',
      openrouter: 'meta-llama/llama-3.3-70b-instruct:free',
      openai: 'gpt-4o-mini'
    };
    const $ = (id) => document.getElementById(id);
    const qp = new URLSearchParams(window.location.search);
    $('uid').value =
      qp.get('user_id') || localStorage.getItem('ultron_uid') || 'default';
    $('srvkey').value = localStorage.getItem('ultron_srvkey') || '';
    function togglePw(id, btn){
      const el = $(id);
      el.type = el.type === 'password' ? 'text' : 'password';
      btn.textContent = el.type === 'password' ? 'Show' : 'Hide';
    }
    function note(text, kind){
      const m = $('msg');
      m.textContent = text;
      m.className = 'status' + (kind ? ' ' + kind : '');
    }
    function show(v){ $('out').textContent = JSON.stringify(v, null, 2); }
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
      localStorage.setItem('ultron_uid', ($('uid').value || 'default').trim());
      window.location.href = '/v1/auth/google/login?user_id=' + uid();
    }
    function goMain(){ window.location.href = '/ultron'; }
    function showSetup(edit){ $('setupSection').classList.toggle('hide', !edit); }
    function setStep(n){
      [1,2,3].forEach((i)=>$('st'+i).classList.toggle('on', i===n));
    }
    function renderBadges(d){
      const g = d.google || {};
      const sb = d.supabase || {};
      $('gTag').textContent = g.connected
        ? ('Google: ' + (g.email || 'Connected'))
        : 'Google: Not connected';
      $('gTag').className = 'tag ' + (g.connected ? 'ok' : 'red');
      $('aiTag').textContent = d.ai?.configured ? 'Configured' : 'Required';
      $('aiTag').className = 'tag ' + (d.ai?.configured ? 'ok' : 'red');
      const sbTxt = sb.ok
        ? 'Live (' + (sb.tables || []).length + ' tables)' : 'Offline';
      $('badges').innerHTML =
        '<span class="tag ' + (sb.ok ? 'ok' : 'red') + '">Supabase: ' +
        sbTxt + '</span>' +
        '<span class="tag ' + (d.ai?.configured ? 'ok' : '') + '">AI: ' +
        (d.ai?.configured ? d.ai.provider : 'Not set') + '</span>' +
        '<span class="tag ' + (d.telegram?.configured ? 'ok' : '') + '">Telegram: ' +
        (d.telegram?.configured ? 'Connected' : 'Optional') + '</span>';
    }
    async function signIn(){
      note('Checking workspace status...');
      const r = await fetch(
        '/v1/setup/status?user_id=' + uid(), {headers: hdrs(false)}
      );
      const data = await r.json();
      show(data);
      if (!r.ok){
        note(data.detail || 'Authentication failed. Check Server API Key.', 'err');
        return;
      }
      renderBadges(data);
      if (data.ready){
        setStep(3);
        $('readySummary').textContent =
          'AI (' + data.ai.provider + ' / ' + data.ai.model + ') is active.';
        $('readyCard').classList.remove('hide');
        $('setupSection').classList.add('hide');
        note('Signed in. Workspace is ready to launch.', 'ok');
      } else {
        setStep(2);
        $('readyCard').classList.add('hide');
        $('setupSection').classList.remove('hide');
        note('Signed in. Add your AI API key below to finish setup.');
      }
    }
    async function saveAndTest(){
      note('Saving configuration to Supabase...');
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
      if (!sr.ok){ show(sd); note(sd.detail || 'Save failed.', 'err'); return; }
      note('Saved! Testing your AI key live...');
      const tr = await fetch('/v1/setup/test', {
        method: 'POST', headers: hdrs(true),
        body: JSON.stringify({ user_id: $('uid').value || 'default' })
      });
      const td = await tr.json();
      show(td);
      if (tr.ok && td.ok){
        setStep(3);
        $('readyCard').classList.remove('hide');
        $('readySummary').textContent = 'AI verified: "' + td.reply + '"';
        note('All checks passed! Redirecting to ULTRON HUD...', 'ok');
        setTimeout(goMain, 1400);
      } else {
        note(td.detail || 'AI key test failed.', 'err');
      }
    }
    if ($('srvkey').value) signIn();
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
