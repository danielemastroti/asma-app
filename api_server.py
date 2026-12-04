"""
ASMA 2.0 - High Performance FastAPI Backend API
Conforms to SRS & PWA Architecture Blueprint.
Provides clean REST API endpoints for all asma_core services.
Deploy test: verify personal repertoire persistence across cloud deploys.
"""

from __future__ import annotations
import os
import io
import re
import json
import hmac
import hashlib
import base64
import time
from datetime import datetime
from html import escape as html_escape
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse, RedirectResponse, HTMLResponse, FileResponse
from pydantic import BaseModel, Field

from asma_core.models import Song, Repertoire, Setlist, SetlistItem, DeviceProfile, generate_uuid
from asma_core.storage_manager import StorageManager
from asma_core.music_engine import MusicEngine
from asma_core.aml_parser import AMLParser
from asma_core.pdf_engine import PDFEngine
from asma_core.printer_engine import PrinterEngine
from asma_core.export_engine import ExportEngine
from asma_core.import_engine import ImportEngine
from asma_core.web_importer import WebSongImporter
from asma_core.completeness_checker import CompletenessChecker
from asma_core.auth_manager import AuthManager
from asma_core.preferences_manager import PreferencesManager
from asma_core.device_manager import DeviceManager
from asma_core.audit_logger import AuditLogger
from asma_core.operation_logger import OperationLogger

import inspect

_fastapi_kwargs: Dict[str, Any] = {
    "title": "THE New ASMA - Live Band API",
    "description": "High-performance backend API for Live Stage, Setlists, AML and Device-Aware Sheet Music",
    "version": "2.0.0",
}
if "telemetry" in inspect.signature(FastAPI.__init__).parameters:
    _fastapi_kwargs["telemetry"] = {
        "tracing": False,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
        "auto_configure": False,
    }

app = FastAPI(**_fastapi_kwargs)

# Enable CORS for any frontend (localhost, Vercel, Cloudflare, tablet browsers)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_cache_control_header(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css", ".json")):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

# Core Singletons
storage = StorageManager()
auth_mgr = AuthManager()
pref_mgr = PreferencesManager()
device_mgr = DeviceManager()
audit = AuditLogger()
op_logger = OperationLogger()


# -----------------------------------------------------------------------------
# PYDANTIC SCHEMAS
# -----------------------------------------------------------------------------

class SongCreateRequest(BaseModel):
    title: str
    artist: Optional[str] = "Band"
    author: Optional[str] = ""
    genre: Optional[str] = ""
    bpm: Optional[int] = 120
    time_signature: Optional[str] = "4/4"
    capo: Optional[int] = 0
    key_current: Optional[str] = "C"
    aml_content: Optional[str] = ""
    repertoire_uuid: Optional[str] = None
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"
    comment: Optional[str] = "Nuovo brano"

class SongUpdateRequest(BaseModel):
    title: Optional[str] = None
    artist: Optional[str] = None
    author: Optional[str] = None
    genre: Optional[str] = None
    bpm: Optional[int] = None
    time_signature: Optional[str] = None
    capo: Optional[int] = None
    key_current: Optional[str] = None
    aml_content: Optional[str] = None
    tags: Optional[List[str]] = None
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"
    comment: Optional[str] = "Modifica brano"
    repertoire_uuid: Optional[str] = None

class TransposeRequest(BaseModel):
    semitones: int
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"
    repertoire_uuid: Optional[str] = None

class FormatMedleyPagesRequest(BaseModel):
    strategy: Optional[str] = "smart_fit"
    device: Optional[str] = "Huawei MediaPad M5"
    custom_breaks: Optional[List[int]] = None
    aml_content: Optional[str] = None
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"
    repertoire_uuid: Optional[str] = None
    save_to_db: Optional[bool] = False

class RepertoireCreateRequest(BaseModel):
    uuid: Optional[str] = None
    name: str
    description: Optional[str] = ""
    song_uuids: Optional[List[str]] = []
    is_official: Optional[bool] = False
    owner_email: Optional[str] = None
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class PromoteSongRequest(BaseModel):
    song_uuid: str
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class ForkSongRequest(BaseModel):
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class SetlistItemSchema(BaseModel):
    song_uuid: str
    is_medley: Optional[bool] = False
    medley_group_id: Optional[str] = None
    custom_key: Optional[str] = None
    custom_bpm: Optional[int] = None
    notes: Optional[str] = ""

class SetlistSaveRequest(BaseModel):
    uuid: Optional[str] = None
    title: str
    date: Optional[str] = ""
    description: Optional[str] = ""
    items: List[SetlistItemSchema] = []
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class ConvertTextRequest(BaseModel):
    raw_text: str
    title: Optional[str] = "Nuovo Brano"
    artist: Optional[str] = "Band"

class VisionImageItem(BaseModel):
    data: str
    mime_type: Optional[str] = "image/jpeg"

class VisionImportRequest(BaseModel):
    images: List[VisionImageItem]
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class ImportUrlRequest(BaseModel):
    url: str
    user_email: Optional[str] = "cico@band.org"
    user_name: Optional[str] = "Cico"

class UserPreferencesRequest(BaseModel):
    app_mode: Optional[str] = "simplified"
    score_display_mode: Optional[str] = "chords"
    device_name: Optional[str] = "Huawei MediaPad M5"
    layout_font_size: Optional[float] = 12.0
    layout_font_size_chords: Optional[float] = 13.0
    layout_columns: Optional[int] = 1
    layout_margin_lateral: Optional[float] = 10.0
    layout_margin_top: Optional[float] = 10.0
    layout_margin_bottom: Optional[float] = 14.0
    color_lyrics: Optional[str] = "#111111"
    color_chords: Optional[str] = "#B71C1C"
    color_aml_markup: Optional[str] = "#4A148C"
    stage_color_lyrics: Optional[str] = "#FFFFFF"
    stage_color_chords: Optional[str] = "#FFD600"
    stage_color_aml_markup: Optional[str] = "#38BDF8"

class AISettingsRequest(BaseModel):
    gemini_api_key: str


# -----------------------------------------------------------------------------
# 1. HEALTH & SYSTEM ENDPOINTS
# -----------------------------------------------------------------------------

@app.get("/api/health")
def get_health():
    """Healthcheck and database status."""
    songs = storage.list_songs()
    reps = storage.list_repertoires()
    sets = storage.list_setlists()
    turso_status = "connected" if storage.turso_client else "local_only"
    return {
        "status": "online",
        "app": "THE New ASMA",
        "version": "2.0.0",
        "turso_status": turso_status,
        "counts": {
            "songs": len(songs),
            "repertoires": len(reps),
            "setlists": len(sets)
        }
    }

@app.get("/api/auth/users")
def get_authorized_users():
    """Returns the list of authorized band members."""
    users = auth_mgr.list_users()
    return [
        {
            "email": u.email,
            "name": auth_mgr.BAND_PSEUDONYMS.get(u.email.lower()) or u.name,
            "role": u.role.value if hasattr(u.role, "value") else str(u.role),
        }
        for u in users
    ]


SESSION_COOKIE_NAME = "asma_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600
_FALLBACK_SESSION_SECRET = os.urandom(32).hex()


def _get_google_oauth_config() -> tuple[str, str]:
    """Loads Google OAuth2 client_id and client_secret from env vars or local config/secrets.toml."""
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and csec:
        return cid, csec

    candidate_paths = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "secrets.toml"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".secrets.toml"),
    ]
    for secrets_path in candidate_paths:
        if os.path.exists(secrets_path):
            try:
                import tomllib
                with open(secrets_path, "rb") as f:
                    data = tomllib.load(f)
                for section in ("auth", "google_auth"):
                    sec = data.get(section, {})
                    if isinstance(sec, dict):
                        cid = cid or str(sec.get("client_id", "")).strip()
                        csec = csec or str(sec.get("client_secret", "")).strip()
                if cid and csec:
                    break
            except Exception:
                pass
    return cid, csec


def _get_session_secret() -> str:
    env_sec = os.environ.get("SESSION_SECRET", "").strip()
    if env_sec:
        return env_sec
    _, csec = _get_google_oauth_config()
    if csec:
        return hashlib.sha256(f"asma_session::{csec}".encode("utf-8")).hexdigest()
    return _FALLBACK_SESSION_SECRET


def _sign_session_payload(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_session_secret().encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_session_cookie(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.rsplit(".", 1)
        expected = hmac.new(_get_session_secret().encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
            return None
        email = str(payload.get("email", "")).strip().lower()
        if not email or not auth_mgr.is_email_allowed(email):
            return None
        return payload
    except Exception:
        return None


def _get_oauth_redirect_uri(request: Request) -> str:
    override = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if override:
        return override
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}/oauth2callback"


def _render_oauth_error_html(title: str, message: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html_escape(title)} - THE New ASMA</title>
  <style>
    body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
           background:#0f172a; color:#f8fafc; font-family:system-ui,-apple-system,sans-serif; padding:20px; }}
    .card {{ max-width:440px; width:100%; background:#1e293b; border:1px solid #334155;
            border-radius:14px; padding:28px; text-align:center; box-shadow:0 12px 32px rgba(0,0,0,0.45); }}
    .title {{ color:#f87171; font-size:18px; font-weight:800; margin-bottom:10px; }}
    .msg {{ color:#cbd5e1; font-size:14px; line-height:1.5; margin-bottom:22px; }}
    .btn {{ display:inline-block; background:#0284c7; color:#fff; text-decoration:none; font-weight:700;
           padding:11px 20px; border-radius:8px; font-size:14px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="title">{html_escape(title)}</div>
    <div class="msg">{html_escape(message)}</div>
    <a class="btn" href="/api/auth/google/login">🔄 Riprova con un altro account Google</a>
  </div>
</body>
</html>"""


@app.get("/api/auth/me")
def get_current_auth_user(request: Request):
    """Returns the currently authenticated Google band member from the signed session cookie."""
    cid, csec = _get_google_oauth_config()
    google_configured = bool(cid and csec)
    session_data = _verify_session_cookie(request.cookies.get(SESSION_COOKIE_NAME))
    if not session_data:
        return {"authenticated": False, "user": None, "google_configured": google_configured}

    email = session_data["email"]
    pseudonym = auth_mgr.BAND_PSEUDONYMS.get(email.lower())
    u = auth_mgr.get_user_by_email(email) or auth_mgr.authenticate_or_register_google(
        email, name=pseudonym or session_data.get("name", ""), picture_url=session_data.get("picture", "")
    )
    active_dev = pref_mgr.get_last_active_device(u.email) or pref_mgr.get_user_preference(u.email, "active_device")
    return {
        "authenticated": True,
        "google_configured": google_configured,
        "user": {
            "email": u.email,
            "name": pseudonym or u.name,
            "role": u.role.value if hasattr(u.role, "value") else str(u.role),
            "picture": getattr(u, "picture_url", "") or session_data.get("picture", ""),
            "active_device": active_dev or "Huawei MediaPad M5",
        },
    }

@app.get("/simulatore")
@app.get("/simulatore.html")
async def get_simulatore(request: Request):
    """Serves the device viewport simulator exclusively to authenticated Admin users."""
    session_data = _verify_session_cookie(request.cookies.get(SESSION_COOKIE_NAME))
    if not session_data:
        return HTMLResponse(
            _render_oauth_error_html(
                "🔒 Accesso Riservato all'Amministratore",
                "Effettua l'accesso con l'account Google Amministratore per aprire il simulatore dispositivi.",
            ),
            status_code=401,
        )

    email = str(session_data.get("email", "")).strip().lower()
    if not is_admin_email(email):
        return HTMLResponse(
            _render_oauth_error_html(
                "⛔ Accesso Negato",
                f"L'account '{email}' non dispone dei privilegi di Amministratore richiesti per accedere al simulatore.",
            ),
            status_code=403,
        )

    file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "simulatore.html")
    return FileResponse(file_path, media_type="text/html", headers={"Cache-Control": "no-store"})

def ensure_user_personal_repertoire(user_email: str, user_name: Optional[str] = None) -> Optional[Repertoire]:
    """Assicura che al primo collegamento del musicista venga creato il suo repertorio personale vuoto.
    Se esiste già un repertorio associato a questa email (controllo case-insensitive), restituisce quello esistente.
    Altrimenti crea un nuovo repertorio personale vuoto (song_uuids=[]), lo salva su disco e registra l'evento nell'audit log.
    """
    if not user_email or not user_email.strip():
        return None
    clean_email = user_email.strip().lower()

    all_reps = storage.list_repertoires()
    admin_emails = {"danyposta@gmail.com", "danyposta@yahoo.it"}
    for r in all_reps:
        if not getattr(r, "is_official", False):
            owner = (getattr(r, "owner_email", None) or "").strip().lower()
            if owner == clean_email:
                return r
            if clean_email in admin_emails and owner in admin_emails:
                return r

    # Non trovato: determina nome/pseudonimo per il repertorio personale
    u = auth_mgr.get_user_by_email(clean_email)
    pseudonym = auth_mgr.BAND_PSEUDONYMS.get(clean_email)
    display_name = (
        pseudonym
        or user_name
        or (u.name if u else None)
        or clean_email.split("@")[0].capitalize()
    )

    # Assicura unicità del nome repertorio
    existing_names = {(r.name or "").strip().lower() for r in all_reps}
    candidate_name = display_name
    if candidate_name.lower() in existing_names:
        candidate_name = f"{display_name} (Personale)"
    counter = 2
    while candidate_name.lower() in existing_names:
        candidate_name = f"{display_name} (Personale {counter})"
        counter += 1

    new_personal = Repertoire(
        name=candidate_name,
        description=f"Repertorio personale di {display_name}",
        is_official=False,
        owner_email=clean_email,
        song_uuids=[]
    )
    try:
        saved = storage.save_repertoire(new_personal, clean_email, display_name)
        try:
            audit.log(
                action="CREATE",
                entity_type="REPERTOIRE",
                entity_id=saved.uuid,
                user_email=clean_email,
                user_name=display_name,
                details={
                    "name": saved.name,
                    "reason": "auto_create_first_login",
                    "is_official": False
                }
            )
        except Exception:
            pass
        return saved
    except Exception as e:
        print(f"[REPERTOIRE] Errore creazione repertorio personale per {clean_email}: {e}")
        return None


@app.get("/api/auth/google/login")
def google_oauth_login(request: Request, mode: str = Query("simplified")):
    """Redirects top-level browser to Google OAuth2 account selection."""
    cid, csec = _get_google_oauth_config()
    if not cid or not csec:
        return HTMLResponse(
            _render_oauth_error_html(
                "Accesso Google non configurato",
                "Configura GOOGLE_CLIENT_ID e GOOGLE_CLIENT_SECRET nelle variabili d'ambiente del server prima di effettuare il login.",
            ),
            status_code=503,
        )
    safe_mode = "editing" if mode == "editing" else "simplified"
    redirect_uri = _get_oauth_redirect_uri(request)
    oauth_url = auth_mgr.build_google_oauth_url(cid, redirect_uri, state=f"asma_auth:{safe_mode}")
    return RedirectResponse(url=oauth_url, status_code=302)


@app.get("/oauth2callback")
def google_oauth_callback(
    request: Request,
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
):
    """Handles Google OAuth2 callback, verifies band allowlist, and sets signed session cookie."""
    if error or not code:
        return HTMLResponse(
            _render_oauth_error_html(
                "Autenticazione Google annullata",
                f"Google ha restituito un errore o l'accesso è stato annullato ({error or 'codice mancante'}).",
            ),
            status_code=400,
        )

    cid, csec = _get_google_oauth_config()
    if not cid or not csec:
        return HTMLResponse(
            _render_oauth_error_html("Configurazione OAuth mancante", "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET non impostati."),
            status_code=503,
        )

    redirect_uri = _get_oauth_redirect_uri(request)
    user_info = auth_mgr.exchange_google_code_for_user(code, cid, csec, redirect_uri)
    if not user_info or not user_info.get("email"):
        return HTMLResponse(
            _render_oauth_error_html(
                "Verifica Google non riuscita",
                "Impossibile verificare l'account Google. Verifica che il Redirect URI autorizzato includa " + redirect_uri,
            ),
            status_code=401,
        )

    email = str(user_info["email"]).strip().lower()
    if not auth_mgr.is_email_allowed(email):
        return HTMLResponse(
            _render_oauth_error_html(
                "❌ Accesso negato",
                f"L'account Google '{email}' non appartiene alla lista musicisti autorizzati della band ASMA.",
            ),
            status_code=403,
        )

    name = auth_mgr.BAND_PSEUDONYMS.get(email) or str(user_info.get("name") or "").strip()
    picture = str(user_info.get("picture") or "").strip()
    u = auth_mgr.authenticate_or_register_google(email, name=name, picture_url=picture)
    display_name = auth_mgr.BAND_PSEUDONYMS.get(email) or u.name

    # Assicura la creazione automatica del repertorio personale vuoto al primo accesso del musicista
    try:
        ensure_user_personal_repertoire(u.email, display_name)
    except Exception as e:
        print(f"[AUTH] Errore creazione repertorio personale al primo accesso per {u.email}: {e}")

    payload = {
        "email": u.email,
        "name": display_name,
        "role": u.role.value if hasattr(u.role, "value") else str(u.role),
        "picture": picture,
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    token = _sign_session_payload(payload)
    chosen_mode = "editing" if (state or "").endswith(":editing") else "simplified"

    # Registrazione Audit Log per il Login del musicista
    try:
        audit.log(
            action="LOGIN",
            entity_type="AUTH",
            entity_id=u.email,
            user_email=u.email,
            user_name=display_name,
            details={"provider": "google", "mode": chosen_mode, "role": payload["role"]}
        )
    except Exception:
        pass

    target_url = f"/?mode={chosen_mode}"
    resp = RedirectResponse(url=target_url, status_code=302)
    is_https = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return resp


@app.post("/api/auth/logout")
def google_oauth_logout(request: Request):
    """Clears the Google session cookie and logs user logout."""
    try:
        session_data = _verify_session_cookie(request.cookies.get(SESSION_COOKIE_NAME))
        if session_data:
            audit.log(
                action="LOGOUT",
                entity_type="AUTH",
                entity_id=session_data.get("email", ""),
                user_email=session_data.get("email", ""),
                user_name=session_data.get("name", ""),
                details={"provider": "google"}
            )
    except Exception:
        pass
    resp = JSONResponse({"status": "ok"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


# -----------------------------------------------------------------------------
# 2. REPERTOIRE ENDPOINTS
# -----------------------------------------------------------------------------

@app.get("/api/repertoires")
def list_repertoires(user_email: Optional[str] = Query(None)):
    """Lists all repertoires with accurate valid song counts, respecting access rules:
       - Official repertoire: visible to all musicians.
       - Personal repertoire: visible only to owner and admin.
       - Admin: sees all repertoires.
    """
    clean_user_email = user_email.strip().lower() if user_email else None

    # Se un musicista si collega per la prima volta, assicura la creazione del suo repertorio personale vuoto
    if clean_user_email:
        ensure_user_personal_repertoire(clean_user_email)

    all_reps = storage.list_repertoires()
    all_songs = storage.list_songs()
    valid_song_uuids = {s["uuid"] for s in all_songs}

    is_admin = False
    if clean_user_email:
        u = auth_mgr.get_user_by_email(clean_user_email)
        if u and u.can_admin():
            is_admin = True
        elif clean_user_email in ["danyposta@gmail.com", "danyposta@yahoo.it"]:
            is_admin = True
    else:
        is_admin = True

    result = []
    for r in all_reps:
        is_off = getattr(r, "is_official", False)
        owner = (getattr(r, "owner_email", None) or "").strip().lower()

        if not is_admin and clean_user_email:
            if not is_off and owner != clean_user_email:
                continue

        valid_count = len([uid for uid in r.song_uuids if uid in valid_song_uuids])
        result.append({
            "uuid": r.uuid,
            "name": r.name,
            "description": r.description,
            "is_official": is_off,
            "owner_email": getattr(r, "owner_email", None),
            "song_count": valid_count,
            "song_uuids": [uid for uid in r.song_uuids if uid in valid_song_uuids],
            "updated_at": r.updated_at
        })

    def _rep_sort_key(x):
        if x["is_official"]:
            return (0, x["name"])
        owner = (x.get("owner_email") or "").strip().lower()
        if clean_user_email and (owner == clean_user_email or (clean_user_email in ("danyposta@gmail.com", "danyposta@yahoo.it") and owner in ("danyposta@gmail.com", "danyposta@yahoo.it"))):
            return (1, x["name"])
        return (2, x["name"])

    result.sort(key=_rep_sort_key)
    return result

@app.get("/api/repertoires/{uuid}")
def get_repertoire(uuid: str):
    """Gets repertoire details and full song summaries inside it."""
    rep = storage.get_repertoire(uuid)
    if not rep:
        raise HTTPException(status_code=404, detail="Repertorio non trovato")

    songs_in_rep = []
    for uid in rep.song_uuids:
        s = storage.get_song(uid)
        if s:
            songs_in_rep.append({
                "uuid": s.uuid,
                "title": s.title,
                "artist": s.artist,
                "author": s.author,
                "key_current": s.key_current,
                "bpm": s.bpm,
                "duration_seconds": s.duration_seconds
            })
    return {
        "uuid": rep.uuid,
        "name": rep.name,
        "description": rep.description,
        "is_official": getattr(rep, "is_official", False),
        "owner_email": getattr(rep, "owner_email", None),
        "song_count": len(songs_in_rep),
        "songs": songs_in_rep,
        "updated_at": rep.updated_at
    }

@app.get("/api/repertoires/{uuid}/pdf")
def get_repertoire_pdf(
    uuid: str,
    device: str = Query("Huawei MediaPad M5", description="Nome profilo hardware di destinazione"),
    email: Optional[str] = Query(None, description="Email musicista per preferenze layout"),
    user_name: Optional[str] = Query(None, description="Pseudonimo musicista"),
    download: bool = Query(True, description="True per forzare il download come attachment"),
    a4: bool = Query(False, description="True per impaginare su foglio A4"),
    autoprint: bool = Query(False, description="True per iniettare comando di stampa diretta")
):
    """Generates a professional PDF catalog / song list for an entire repertoire or all songs."""
    import pymupdf
    official_rep = next((r for r in storage.list_repertoires() if r.is_official), None)
    # Default strictly to official band repertoire when __ALL__, official, or unspecified
    if uuid in ["__ALL__", "official", "__OFFICIAL__"] or not uuid or (official_rep and uuid == official_rep.uuid):
        rep = official_rep
        rep_name = "Repertorio Ufficiale Band"
        rep_desc = "Spartiti e brani ufficiali della band"
    else:
        rep = storage.get_repertoire(uuid) or official_rep
        rep_name = rep.name if rep else "Repertorio Ufficiale Band"
        rep_desc = getattr(rep, "description", None) if rep else "Spartiti e brani ufficiali della band"

    target_songs = []
    if rep and rep.song_uuids:
        for uid in rep.song_uuids:
            s = storage.get_song(uid)
            if s:
                target_songs.append(s)

    # Filter out test/dummy songs (e.g. Albachiara, Test Undo Song, Temp Transpose Song) and de-duplicate by title
    EXCLUDED_KEYWORDS = {"albachiara", "alba chiara", "test undo", "temp transpose", "unique test"}
    clean_songs = []
    seen_titles = set()
    for s in target_songs:
        title = (getattr(s, "title", None) or (s.get("title") if isinstance(s, dict) else "") or "").strip()
        norm = re.sub(r'[^a-zA-Z0-9]', '', title.lower())
        if not norm or any(k in title.lower() for k in EXCLUDED_KEYWORDS):
            continue
        if norm in seen_titles:
            continue
        seen_titles.add(norm)
        clean_songs.append(s)

    songs = clean_songs

    base_prof = resolve_device_profile(device)
    prof = DeviceProfile(
        name=base_prof.name,
        target_device=base_prof.target_device,
        device_type=base_prof.device_type,
        width_mm=base_prof.width_mm,
        height_mm=base_prof.height_mm,
        orientation=base_prof.orientation,
        columns=base_prof.columns,
        font_size_lyrics=base_prof.font_size_lyrics,
        font_size_chords=base_prof.font_size_chords,
        margin_top_mm=base_prof.margin_top_mm,
        margin_bottom_mm=base_prof.margin_bottom_mm,
        margin_left_mm=base_prof.margin_left_mm,
        margin_right_mm=base_prof.margin_right_mm,
        color_lyrics=getattr(base_prof, "color_lyrics", "#111111"),
        color_chords=getattr(base_prof, "color_chords", "#B71C1C"),
        color_aml_markup=getattr(base_prof, "color_aml_markup", "#4A148C")
    )

    if email:
        user_prefs = pref_mgr.get_preferences(email, prof.name)
        if user_prefs:
            if "layout_margin_lateral" in user_prefs:
                lat = float(user_prefs["layout_margin_lateral"])
                prof.margin_left_mm = lat
                prof.margin_right_mm = lat
            if "layout_margin_top" in user_prefs:
                prof.margin_top_mm = float(user_prefs["layout_margin_top"])
            if "layout_margin_bottom" in user_prefs:
                prof.margin_bottom_mm = float(user_prefs["layout_margin_bottom"])

    if a4 or "foglio" in device.lower():
        prof.width_mm = 210.0
        prof.height_mm = 297.0
        prof.target_device = "pc_a4"
        prof.device_type = "printable_a4"

    pseudonym = resolve_user_pseudonym(email, user_name)
    pdf_bytes = PDFEngine.generate_repertoire_pdf(
        rep_name,
        songs,
        profile=prof,
        user_name=pseudonym,
        description=rep_desc
    )

    if autoprint:
        try:
            doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            cat = doc.pdf_catalog()
            action_xref = doc.get_new_xref()
            doc.update_object(action_xref, "<< /S /JavaScript /JS (print\\(\\);) >>")
            doc.xref_set_key(cat, "OpenAction", f"{action_xref} 0 R")
            pdf_bytes = doc.tobytes(garbage=3)
        except Exception:
            pass

    clean_fn = re.sub(r'[^a-zA-Z0-9_\-]', '_', rep_name).strip('_') or "repertorio"
    filename = f"Repertorio_{clean_fn}.pdf"
    disp = "attachment" if download else "inline"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disp}; filename="{filename}"'
        }
    )

def is_admin_email(email: Optional[str]) -> bool:
    if not email:
        return False
    u = auth_mgr.get_user_by_email(email)
    if u and u.can_admin():
        return True
    return email.lower() in ["danyposta@gmail.com", "danyposta@yahoo.it"]

@app.post("/api/repertoires")
def save_repertoire(req: RepertoireCreateRequest):
    """Creates or updates a repertoire (Admin only for non-personal repertoires)."""
    is_admin = is_admin_email(req.user_email)

    if req.uuid:
        existing = storage.get_repertoire(req.uuid)
        if existing:
            if getattr(existing, "is_official", False) and not is_admin:
                raise HTTPException(status_code=403, detail="Solo l'amministratore può modificare il Repertorio Ufficiale")
            if getattr(existing, "owner_email", None) and getattr(existing, "owner_email") != req.user_email and not is_admin:
                raise HTTPException(status_code=403, detail="Permesso negato per questo repertorio")

            existing.name = req.name.strip()
            if req.description is not None:
                existing.description = req.description.strip()
            saved = storage.save_repertoire(existing, req.user_email, req.user_name)
            return {"status": "success", "repertoire": saved.to_dict()}

    if not is_admin and req.is_official:
        raise HTTPException(status_code=403, detail="Solo l'amministratore può creare repertori ufficiali")

    rep = Repertoire(
        uuid=req.uuid or "",
        name=req.name.strip(),
        description=req.description.strip() if req.description else "",
        song_uuids=req.song_uuids or [],
        is_official=req.is_official or False,
        owner_email=req.owner_email or (None if req.is_official else req.user_email)
    )
    saved = storage.save_repertoire(rep, req.user_email, req.user_name)
    return {"status": "success", "repertoire": saved.to_dict()}

def _clone_song_object(source_song: Song, shared_notes: Optional[str] = None) -> Song:
    """Creates a brand-new independent Song clone with a fresh UUID."""
    return Song(
        title=source_song.title,
        artist=source_song.artist,
        author=source_song.author,
        genre=source_song.genre,
        year=source_song.year,
        duration_seconds=source_song.duration_seconds,
        bpm=source_song.bpm,
        time_signature=source_song.time_signature,
        capo=source_song.capo,
        key_original=source_song.key_original,
        key_current=source_song.key_current,
        notation_system=source_song.notation_system,
        tags=list(source_song.tags) if source_song.tags else [],
        aml_content=source_song.aml_content,
        shared_notes=shared_notes if shared_notes is not None else source_song.shared_notes,
    )


def _resolve_personal_repertoire(user_email: Optional[str], user_name: Optional[str]) -> Repertoire:
    """Finds or creates a personal repertoire for the user.
    New and imported songs are strictly placed in personal repertoires, never directly into Official Band.
    """
    if user_email:
        rep = ensure_user_personal_repertoire(user_email, user_name)
        if rep:
            return rep

    all_reps = storage.list_repertoires()
    # 2. Match by user_name / pseudonym
    effective_name = (user_name or "").strip()
    if effective_name:
        clean_name = effective_name.lower()
        personal = next(
            (r for r in all_reps if not getattr(r, "is_official", False) and r.name.strip().lower() == clean_name),
            None
        )
        if personal:
            return personal

    # 3. Create personal repertoire if none exists
    rep_name = effective_name or "Personale"
    new_rep = Repertoire(
        name=rep_name,
        description=f"Repertorio personale di {rep_name}",
        is_official=False,
        owner_email=user_email,
        song_uuids=[]
    )
    return storage.save_repertoire(new_rep, user_email or "system", effective_name or "Utente")


def _ensure_personal_copy_if_shared(
    song: Song,
    repertoire_uuid: Optional[str],
    user_email: Optional[str],
    user_name: Optional[str],
):
    """Copy-On-Write isolation: when editing/transposing inside a personal repertoire
    where song.uuid is also referenced by another repertoire (e.g., Official Band),
    clone into a fresh UUID and rebind only that personal repertoire to the clone.
    """
    if not repertoire_uuid:
        return song, False

    all_reps = storage.list_repertoires()
    target_rep = next((r for r in all_reps if r.uuid == repertoire_uuid), None)
    if not target_rep or getattr(target_rep, "is_official", False):
        return song, False
    if song.uuid not in target_rep.song_uuids:
        return song, False

    other_reps = [r for r in all_reps if r.uuid != target_rep.uuid and song.uuid in r.song_uuids]
    if not other_reps:
        return song, False

    actor_name = user_name or "Utente"
    cloned = _clone_song_object(song, shared_notes=f"Versione personale di {actor_name}")
    saved_clone = storage.save_song(
        cloned,
        user_email or "system",
        actor_name,
        "Copia personale separata automaticamente dal repertorio condiviso",
    )
    target_rep.song_uuids = [
        saved_clone.uuid if su == song.uuid else su for su in target_rep.song_uuids
    ]
    storage.save_repertoire(target_rep, user_email or "system", actor_name)
    return saved_clone, True


@app.post("/api/repertoires/promote-song")
def promote_song_to_official(req: PromoteSongRequest):
    """Promotes a personal song into the Official Band Repertoire:
    - If a song with the same title already exists in Official, overwrites the Official copy
      and automatically deletes the personal copy.
    - If it is a new song, moves it from personal repertoire(s) into Official.
    """
    all_reps = storage.list_repertoires()
    official_rep = next((r for r in all_reps if getattr(r, "is_official", False)), None)
    if not official_rep:
        official_rep = all_reps[0] if all_reps else None
    if not official_rep:
        raise HTTPException(status_code=404, detail="Repertorio Ufficiale non trovato")
    song = storage.get_song(req.song_uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    if req.song_uuid in official_rep.song_uuids:
        return {
            "status": "success",
            "action": "already_official",
            "song_uuid": req.song_uuid,
            "song_title": song.title,
            "repertoire_uuid": official_rep.uuid,
            "repertoire_name": official_rep.name,
        }

    # Find if Official already contains a song with matching title
    clean_title = song.title.strip().upper()
    existing_official = None
    for off_uid in official_rep.song_uuids:
        candidate = storage.get_song(off_uid)
        if candidate and candidate.title.strip().upper() == clean_title:
            existing_official = candidate
            break

    # Remove personal copy link from any non-official repertoire containing req.song_uuid
    for r in all_reps:
        if r.uuid != official_rep.uuid and req.song_uuid in r.song_uuids:
            storage.remove_song_from_repertoire(req.song_uuid, r.uuid, req.user_email, req.user_name)

    if existing_official:
        # Overwrite Official song content/metadata keeping its Official UUID intact
        existing_official.title = song.title
        existing_official.artist = song.artist
        existing_official.author = song.author
        existing_official.genre = song.genre
        existing_official.year = song.year
        existing_official.duration_seconds = song.duration_seconds
        existing_official.bpm = song.bpm
        existing_official.time_signature = song.time_signature
        existing_official.capo = song.capo
        existing_official.key_original = song.key_original
        existing_official.key_current = song.key_current
        existing_official.notation_system = song.notation_system
        existing_official.tags = list(song.tags) if song.tags else []
        existing_official.aml_content = song.aml_content
        existing_official.shared_notes = ""

        saved_official = storage.save_song(
            existing_official,
            req.user_email,
            req.user_name,
            f"Versione ufficiale sovrascritta da copia personale di {req.user_name}",
        )
        storage.delete_song(req.song_uuid, req.user_email, req.user_name)
        storage.reload_from_disk()

        try:
            audit.log(
                action="PROMOTE",
                entity_type="SONG",
                entity_id=saved_official.uuid,
                user_email=req.user_email,
                user_name=req.user_name,
                details={"title": saved_official.title, "action": "overwritten_in_official"}
            )
        except Exception:
            pass

        default_base = os.path.abspath(os.path.join(os.path.dirname(__file__), "data"))
        if os.path.abspath(storage._base_dir) == default_base and getattr(storage, "turso_client", None) and storage.turso_client.is_configured:
            try:
                storage.turso_client.push_song(saved_official.to_dict())
                storage.turso_client.soft_delete_song(req.song_uuid)
                storage.turso_client.push_repertoires([r.to_dict() for r in storage.list_repertoires()])
            except Exception:
                pass

        return {
            "status": "success",
            "action": "overwritten",
            "song_uuid": saved_official.uuid,
            "song_title": saved_official.title,
            "removed_personal_uuid": req.song_uuid,
            "repertoire_uuid": official_rep.uuid,
            "repertoire_name": official_rep.name,
        }

    # New song: simply move from personal to Official preserving UUID and history
    if song.shared_notes and song.shared_notes.startswith("Versione personale di"):
        song.shared_notes = ""
        song = storage.save_song(
            song,
            req.user_email,
            req.user_name,
            f"Brano spostato nel Repertorio Ufficiale da {req.user_name}",
        )

    official_rep = storage.get_repertoire(official_rep.uuid) or official_rep
    if req.song_uuid not in official_rep.song_uuids:
        official_rep.song_uuids.append(req.song_uuid)
        storage.save_repertoire(official_rep, req.user_email, req.user_name)

    storage.reload_from_disk()
    try:
        audit.log(
            action="PROMOTE",
            entity_type="SONG",
            entity_id=song.uuid,
            user_email=req.user_email,
            user_name=req.user_name,
            details={"title": song.title, "action": "moved_to_official"}
        )
    except Exception:
        pass
    default_base = os.path.abspath(os.path.join(os.path.dirname(__file__), "data"))
    if os.path.abspath(storage._base_dir) == default_base and getattr(storage, "turso_client", None) and storage.turso_client.is_configured:
        try:
            storage.turso_client.push_song(song.to_dict())
            storage.turso_client.push_repertoires([r.to_dict() for r in storage.list_repertoires()])
        except Exception:
            pass

    return {
        "status": "success",
        "action": "moved",
        "song_uuid": song.uuid,
        "song_title": song.title,
        "repertoire_uuid": official_rep.uuid,
        "repertoire_name": official_rep.name,
    }

@app.delete("/api/repertoires/{uuid}")
def delete_repertoire(uuid: str, user_email: str = "cico@band.org", user_name: str = "Cico"):
    """Deletes a repertoire safely (Admin only or owner of personal repertoire)."""
    rep = storage.get_repertoire(uuid)
    if not rep:
        raise HTTPException(status_code=404, detail="Repertorio non trovato")
    if getattr(rep, "is_official", False):
        raise HTTPException(status_code=400, detail="Il Repertorio Ufficiale della Band non può essere eliminato")

    is_admin = is_admin_email(user_email)
    is_owner = (getattr(rep, "owner_email", None) or "").strip().lower() == (user_email or "").strip().lower()
    if not (is_admin or is_owner):
        raise HTTPException(status_code=403, detail="Solo l'amministratore può eliminare questo repertorio")

    success = storage.delete_repertoire(uuid, user_email, user_name)
    if not success:
        raise HTTPException(status_code=404, detail="Repertorio non trovato")
    return {"status": "success", "deleted_uuid": uuid}

@app.post("/api/songs/{uuid}/fork-personal")
def fork_song_personal(uuid: str, req: ForkSongRequest):
    """Creates an independent personal copy of the song in the user's personal repertoire."""
    source_song = storage.get_song(uuid)
    if not source_song:
        raise HTTPException(status_code=404, detail="Brano sorgente non trovato")

    target_rep = _resolve_personal_repertoire(req.user_email, req.user_name)

    can_add, reason = storage.can_add_song_to_repertoire(target_rep.uuid, source_song.title)
    if not can_add:
        raise HTTPException(status_code=409, detail=reason)

    cloned_song = _clone_song_object(source_song, shared_notes=f"Versione personale di {req.user_name}")
    saved = storage.save_song(cloned_song, req.user_email, req.user_name, f"Copia personale creata da {req.user_name}")
    try:
        storage.move_song_to_repertoire(saved.uuid, target_rep.uuid, req.user_email, req.user_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        audit.log(
            action="FORK",
            entity_type="SONG",
            entity_id=saved.uuid,
            user_email=req.user_email,
            user_name=req.user_name,
            details={"title": saved.title, "source_uuid": source_song.uuid, "target_repertoire": target_rep.name}
        )
    except Exception:
        pass
    return {
        "status": "success",
        "cloned_song": saved.to_dict(),
        "target_repertoire_uuid": target_rep.uuid,
        "target_repertoire_name": target_rep.name
    }


# -----------------------------------------------------------------------------
# 3. SONGS ENDPOINTS
# -----------------------------------------------------------------------------

@app.get("/api/songs")
def list_songs(
    repertoire_uuid: Optional[str] = Query(None, description="Filtra per repertorio (__ALL__ per archivio intero)"),
    search: Optional[str] = Query(None, description="Filtra per testo nel titolo o autore"),
    user_email: Optional[str] = Query(None, description="Email musicista per scoping permessi")
):
    """Lists songs filtered by repertoire, user role, and optional text search."""
    all_songs = sorted(storage.list_songs(), key=lambda s: s["title"].lower())
    all_reps = storage.list_repertoires()

    is_admin = is_admin_email(user_email) if user_email else True

    clean_user_email = user_email.strip().lower() if user_email else None
    if clean_user_email and not is_admin:
        # Non-admin musician: can ONLY see songs in Official Repertoire and their own Personal Repertoire
        visible_reps = [
            r for r in all_reps
            if getattr(r, "is_official", False) or (getattr(r, "owner_email", None) or "").strip().lower() == clean_user_email
        ]
        visible_song_uuids = set()
        for r in visible_reps:
            visible_song_uuids.update(r.song_uuids)

        if repertoire_uuid and repertoire_uuid != "__ALL__":
            target_rep = next((r for r in visible_reps if r.uuid == repertoire_uuid), None)
            if target_rep:
                allowed_uids = set(target_rep.song_uuids)
                all_songs = [s for s in all_songs if s["uuid"] in allowed_uids]
            else:
                all_songs = []
        else:
            all_songs = [s for s in all_songs if s["uuid"] in visible_song_uuids]

        # In assigned_repertoires, only include repertoires visible to this user
        for s in all_songs:
            s_reps = [r.name for r in visible_reps if s["uuid"] in r.song_uuids]
            s["assigned_repertoires"] = s_reps
    else:
        # Admin or unscoped API call
        if repertoire_uuid and repertoire_uuid != "__ALL__":
            rep = storage.get_repertoire(repertoire_uuid)
            if rep:
                allowed_uids = set(rep.song_uuids)
                all_songs = [s for s in all_songs if s["uuid"] in allowed_uids]
            else:
                all_songs = []
        elif repertoire_uuid != "__ALL__":
            # Default: only return songs assigned to at least one active repertoire (eliminates unassigned orphan residues)
            valid_rep_uids = set()
            for r in all_reps:
                valid_rep_uids.update(r.song_uuids)
            all_songs = [s for s in all_songs if s["uuid"] in valid_rep_uids]

        # Include repertoire names for each song
        for s in all_songs:
            s_reps = [r.name for r in all_reps if s["uuid"] in r.song_uuids]
            s["assigned_repertoires"] = s_reps

    from asma_core.music_engine import MusicEngine
    for s in all_songs:
        raw_k = s.get("key_current", "C")
        s["key_current"] = MusicEngine.convert_notation(raw_k, "ITA") if raw_k else "DO"

    if search and search.strip():
        kw = search.strip().lower()
        all_songs = [
            s for s in all_songs
            if (kw in s["title"].lower() or kw in s.get("artist", "").lower() or kw in s.get("author", "").lower())
        ]

    return all_songs

@app.get("/api/songs/web-search")
def search_songs_online(
    title: str = Query(..., description="Titolo del brano"),
    artist: Optional[str] = Query("", description="Artista opzionale"),
    limit: int = Query(10, ge=1, le=20)
):
    """Searches online chord portals (Accordi e Spartiti, Ultimate Guitar) for candidate charts."""
    clean_title = title.strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Il titolo del brano è obbligatorio")

    clean_artist = (artist or "").strip()
    try:
        candidates = WebSongImporter.search_online_candidates(clean_title, clean_artist, limit=limit)
        return {
            "status": "success",
            "query": {"title": clean_title, "artist": clean_artist},
            "count": len(candidates),
            "candidates": candidates
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Errore ricerca online: {str(e)}")

@app.get("/api/songs/{uuid}")
def get_song(uuid: str):
    """Returns single song data, revisions count, and assigned repertoires."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    all_reps = storage.list_repertoires()
    assigned = [r.name for r in all_reps if song.uuid in r.song_uuids]
    
    ita_key = MusicEngine.convert_notation(song.key_current, "ITA") if song.key_current else "-"
    orig_ita = MusicEngine.convert_notation(song.key_original, "ITA") if song.key_original else "-"

    res = song.to_dict()
    res["key_current"] = ita_key
    res["key_original"] = orig_ita
    res["key_current_ita"] = ita_key
    res["key_original_ita"] = orig_ita
    res["assigned_repertoires"] = assigned
    return res

@app.post("/api/songs")
def create_song(req: SongCreateRequest):
    """Creates a new song, stores AML, and adds strictly to personal repertoire.
    Imported and newly created songs NEVER enter the official band repertoire directly.
    They enter the official repertoire only after explicit promotion ('/api/repertoires/promote-song').
    """
    clean_aml = CompletenessChecker.clean_autocompleted_tags(req.aml_content or "{verse}\n[DO]Testo iniziale...\n")
    song = Song(
        title=req.title.strip().upper(),
        artist=req.artist.strip() if req.artist else "Band",
        author=req.author.strip() if req.author else "",
        genre=req.genre.strip() if req.genre else "",
        bpm=req.bpm or 120,
        time_signature=req.time_signature or "4/4",
        capo=req.capo or 0,
        key_original=req.key_current or "C",
        key_current=req.key_current or "C",
        aml_content=clean_aml
    )
    if CompletenessChecker.is_medley(song.title, clean_aml):
        song.completeness_status = "MEDLEY"
        song.completeness_ratio = 1.0

    all_reps = storage.list_repertoires()
    target_rep_uuid = req.repertoire_uuid
    target_rep = next((r for r in all_reps if r.uuid == target_rep_uuid), None) if target_rep_uuid else None

    # CRITICAL SECURITY & WORKFLOW RULE:
    # Newly created or imported songs NEVER go to the Official Band Repertoire directly.
    # If the target is missing, __ALL__, official, or points to an official repertoire,
    # strictly resolve to the user's personal repertoire.
    if not target_rep or getattr(target_rep, "is_official", False) or target_rep_uuid in ["__ALL__", "official", "__OFFICIAL__"]:
        target_rep = _resolve_personal_repertoire(req.user_email, req.user_name)
        target_rep_uuid = target_rep.uuid

    if target_rep_uuid:
        can_add, reason = storage.can_add_song_to_repertoire(target_rep_uuid, song.title)
        if not can_add:
            raise HTTPException(status_code=409, detail=reason)

    saved = storage.save_song(song, req.user_email, req.user_name, req.comment or "Creazione brano")
    if target_rep_uuid:
        storage.move_song_to_repertoire(saved.uuid, target_rep_uuid, req.user_email, req.user_name)
    return {
        "status": "success",
        "song": saved.to_dict(),
        "target_repertoire_uuid": target_rep_uuid,
        "target_repertoire_name": getattr(target_rep, "name", "Personale")
    }

@app.put("/api/songs/{uuid}")
def update_song(uuid: str, req: SongUpdateRequest):
    """Updates song attributes and AML body, creating a new revision snapshot."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    song, was_detached = _ensure_personal_copy_if_shared(
        song, req.repertoire_uuid, req.user_email, req.user_name
    )

    if not was_detached:
        all_reps = storage.list_repertoires()
        official_rep = next((r for r in all_reps if getattr(r, "is_official", False)), None)
        if official_rep and song.uuid in official_rep.song_uuids:
            raise HTTPException(
                status_code=403,
                detail="I brani del Repertorio Ufficiale non possono essere modificati direttamente. Crea prima una copia personale nel tuo repertorio e promuovila a ufficiale quando completata."
            )

    if req.title is not None and req.title.strip().upper() != song.title.strip().upper():
        new_title = req.title.strip().upper()
        all_reps = storage.list_repertoires()
        for r in all_reps:
            if song.uuid in r.song_uuids:
                can_add, reason = storage.can_add_song_to_repertoire(r.uuid, new_title, exclude_song_uuid=song.uuid)
                if not can_add:
                    raise HTTPException(status_code=409, detail=reason)
        song.title = new_title
    if req.artist is not None:
        song.artist = req.artist.strip()
    if req.author is not None:
        song.author = req.author.strip()
    if req.genre is not None:
        song.genre = req.genre.strip()
    if req.bpm is not None:
        song.bpm = req.bpm
    if req.time_signature is not None:
        song.time_signature = req.time_signature
    if req.capo is not None:
        song.capo = req.capo
    if req.key_current is not None:
        song.key_current = req.key_current
    if req.aml_content is not None:
        song.aml_content = CompletenessChecker.clean_autocompleted_tags(req.aml_content)
    if req.tags is not None:
        song.tags = req.tags
    if CompletenessChecker.is_medley(song.title, song.aml_content):
        song.completeness_status = "MEDLEY"
        song.completeness_ratio = 1.0

    saved = storage.save_song(song, req.user_email, req.user_name, req.comment or "Modifica brano")
    return {"status": "success", "song": saved.to_dict(), "detached_copy": was_detached}

@app.delete("/api/songs/{uuid}")
def delete_song(
    uuid: str,
    user_email: str = "danyposta@gmail.com",
    user_name: str = "Admin",
    repertoire_uuid: Optional[str] = None,
):
    """Soft deletes song into trash, or detaches from repertoire_uuid if shared across repertoires.
    Protected: Only Admin can delete or detach songs from the Official Band Repertoire.
    """
    all_reps = storage.list_repertoires()
    containing_reps = [r for r in all_reps if uuid in r.song_uuids]
    target_rep = next((r for r in all_reps if r.uuid == repertoire_uuid), None) if repertoire_uuid else None

    # Protezione del Repertorio Ufficiale:
    # Se il brano appartiene al Repertorio Ufficiale e si tenta di eliminarlo o rimuoverlo dall'Ufficiale,
    # solo l'amministratore (is_admin_email) è autorizzato a procedere!
    is_admin = is_admin_email(user_email)
    affects_official = any(getattr(r, "is_official", False) for r in containing_reps) if (not target_rep or getattr(target_rep, "is_official", False)) else False
    if affects_official and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="I brani del Repertorio Ufficiale possono essere eliminati solo dall'Amministratore."
        )

    if repertoire_uuid and len(containing_reps) > 1 and any(r.uuid == repertoire_uuid for r in containing_reps):
        removed = storage.remove_song_from_repertoire(uuid, repertoire_uuid, user_email, user_name)
        if not removed:
            raise HTTPException(status_code=404, detail="Brano non trovato nel repertorio specificato")
        return {"status": "success", "deleted_uuid": uuid, "detached_only": True}

    success = storage.delete_song(uuid, user_email, user_name)
    if not success:
        raise HTTPException(status_code=404, detail="Brano non trovato")
    return {"status": "success", "deleted_uuid": uuid}

@app.post("/api/songs/{uuid}/restore")
def restore_song(uuid: str, user_email: str = "cico@band.org", user_name: str = "Cico"):
    """Restores a soft-deleted song from trash (Immediate protected Undo)."""
    restored = storage.restore_song(uuid, user_email, user_name)
    if not restored:
        raise HTTPException(status_code=404, detail="Brano non trovato nel cestino o già ripristinato")
    return {"status": "success", "song": restored.to_dict()}

@app.post("/api/songs/convert-text")
def convert_raw_text(req: ConvertTextRequest):
    """Converts traditional chords-over-lyrics or ChordPro into official AML markup."""
    text = req.raw_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Testo non fornito")

    # If already bracketed ChordPro with metadata directives
    if "{" in text and "}" in text and any(d in text.lower() for d in ["title:", "t:", "artist:", "key:"]):
        song = ImportEngine.import_from_chordpro(text)
    else:
        song = ImportEngine.import_from_traditional(text, default_title=req.title or "Nuovo Brano")

    song_title = song.title or req.title or "Nuovo Brano"
    song_artist = song.artist or req.artist or "Band"
    chk = CompletenessChecker.check_completeness(song_title, song_artist, song.aml_content or "")
    return {
        "status": "success",
        "title": song_title,
        "artist": song_artist,
        "key": song.key_current or "C",
        "bpm": song.bpm or 120,
        "capo": song.capo or 0,
        "aml": song.aml_content,
        "completeness": chk
    }

@app.post("/api/songs/import-url")
def import_song_from_url(req: ImportUrlRequest):
    """Fetches chords and lyrics from public URL and returns AML-ready structure."""
    if not req.url or not req.url.startswith("http"):
        raise HTTPException(status_code=400, detail="URL non valido")
    try:
        song = WebSongImporter.fetch_from_url(req.url)
        song_title = song.title or "Nuovo Brano"
        song_artist = song.artist or "Band"
        chk = CompletenessChecker.check_completeness(song_title, song_artist, song.aml_content or "")
        return {
            "status": "success",
            "title": song_title,
            "artist": song_artist,
            "key": song.key_current or "C",
            "bpm": song.bpm or 120,
            "capo": song.capo or 0,
            "aml": song.aml_content,
            "completeness": chk
        }
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Errore importazione web: {str(e)}")

@app.post("/api/songs/import-vision")
def import_song_from_vision(req: VisionImportRequest):
    """Transcribes photographed sheet music pages into AML format using Gemini Vision."""
    if not req.images:
        raise HTTPException(status_code=400, detail="Nessuna immagine fornita")
    try:
        from asma_core.ai_service import BandAIService
        image_dicts = [{"data": img.data, "mime_type": img.mime_type or "image/jpeg"} for img in req.images]
        res = BandAIService.transcribe_sheet_music_images(image_dicts)
        return {
            "status": "success",
            "title": res.get("title", "Nuovo Brano"),
            "artist": res.get("artist", ""),
            "key": res.get("key", "DO"),
            "bpm": res.get("bpm", 120),
            "capo": res.get("capo", 0),
            "aml": res.get("aml_content", "")
        }
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Errore trascrizione Vision: {str(e)}")

@app.post("/api/songs/{uuid}/transpose")
def transpose_song(uuid: str, req: TransposeRequest):
    """Transposes song AML and keys by +/- N semitones."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    if req.semitones == 0:
        return {"status": "noop", "song": song.to_dict()}

    song, was_detached = _ensure_personal_copy_if_shared(
        song, req.repertoire_uuid, req.user_email, req.user_name
    )

    if not was_detached:
        all_reps = storage.list_repertoires()
        official_rep = next((r for r in all_reps if getattr(r, "is_official", False)), None)
        if official_rep and song.uuid in official_rep.song_uuids:
            raise HTTPException(
                status_code=403,
                detail="I brani del Repertorio Ufficiale non possono essere modificati direttamente. Crea prima una copia personale nel tuo repertorio e promuovila a ufficiale quando completata."
            )

    song.aml_content = AMLParser.transpose_preserving_format(song.aml_content, semitones=req.semitones)
    if song.key_current and song.key_current != "-":
        try:
            song.key_current = MusicEngine.transpose_chord(song.key_current, req.semitones)
        except Exception:
            pass

    saved = storage.save_song(song, req.user_email, req.user_name, f"Trasposizione ({req.semitones:+d} semitoni)")
    return {"status": "success", "song": saved.to_dict(), "detached_copy": was_detached}


@app.post("/api/medley/format-pages")
def format_raw_medley_pages(req: FormatMedleyPagesRequest):
    """
    Formats medley pages based on device profile without requiring a saved song UUID.
    Returns formatted AML and fragment analysis with assigned pages.
    """
    raw_aml = req.aml_content or ""
    if not raw_aml.strip():
        raise HTTPException(status_code=400, detail="Contenuto AML non fornito")

    formatted_aml, fragments = AMLParser.format_medley_pages(
        raw_aml,
        strategy=req.strategy or "smart_fit",
        target_device=req.device or "Huawei MediaPad M5",
        custom_breaks=req.custom_breaks
    )

    total_pages = max([f.get("page", 1) for f in fragments], default=1) if fragments else 1
    return {
        "status": "success",
        "formatted_aml": formatted_aml,
        "fragments": fragments,
        "total_pages": total_pages,
        "device": req.device or "Huawei MediaPad M5",
        "strategy": req.strategy or "smart_fit"
    }


@app.post("/api/songs/{uuid}/format-medley-pages")
def format_song_medley_pages(uuid: str, req: FormatMedleyPagesRequest):
    """
    Formats the pages of a medley song based on target device profile.
    If save_to_db is True, updates the song in the personal repertoire.
    """
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    source_aml = req.aml_content if req.aml_content is not None else song.aml_content
    formatted_aml, fragments = AMLParser.format_medley_pages(
        source_aml,
        strategy=req.strategy or "smart_fit",
        target_device=req.device or "Huawei MediaPad M5",
        custom_breaks=req.custom_breaks
    )

    total_pages = max([f.get("page", 1) for f in fragments], default=1) if fragments else 1

    was_detached = False
    saved_song = song
    if req.save_to_db:
        song, was_detached = _ensure_personal_copy_if_shared(
            song, req.repertoire_uuid, req.user_email, req.user_name
        )
        if not was_detached:
            all_reps = storage.list_repertoires()
            official_rep = next((r for r in all_reps if getattr(r, "is_official", False)), None)
            if official_rep and song.uuid in official_rep.song_uuids:
                raise HTTPException(
                    status_code=403,
                    detail="I brani del Repertorio Ufficiale non possono essere modificati direttamente. Crea prima una copia personale nel tuo repertorio e promuovila a ufficiale quando completata."
                )

        song.aml_content = formatted_aml
        saved_song = storage.save_song(
            song,
            req.user_email,
            req.user_name,
            f"Impaginazione Medley ({req.device or 'Dispositivo'})"
        )

    return {
        "status": "success",
        "song": saved_song.to_dict(),
        "detached_copy": was_detached,
        "formatted_aml": formatted_aml,
        "fragments": fragments,
        "total_pages": total_pages,
        "device": req.device or "Huawei MediaPad M5",
        "strategy": req.strategy or "smart_fit"
    }


# -----------------------------------------------------------------------------
# 4. PDF GENERATION & PRINT ENDPOINTS
# -----------------------------------------------------------------------------

def resolve_user_pseudonym(email: Optional[Any] = None, fallback_name: Optional[Any] = None) -> str:
    """Resolves the musician's pseudonym (e.g. Cico, Sentimental, Maurino) based on email or name."""
    if fallback_name is not None and not isinstance(fallback_name, str):
        fallback_name = getattr(fallback_name, "default", None)
    if fallback_name and isinstance(fallback_name, str) and fallback_name.strip():
        clean = re.sub(r'\(.*?\)', '', fallback_name).strip()
        if clean:
            return clean
    if email is not None and not isinstance(email, str):
        email = getattr(email, "default", None)
    if not email or not isinstance(email, str):
        return ""
    email_clean = email.strip().lower()
    users_path = os.path.join(os.path.dirname(__file__), "data", "users.json")
    if os.path.exists(users_path):
        try:
            with open(users_path, "r", encoding="utf-8") as f:
                users = json.load(f)
                for u in users:
                    if u.get("email", "").strip().lower() == email_clean:
                        n = u.get("name", "").strip()
                        clean_n = re.sub(r'\(.*?\)', '', n).strip()
                        if clean_n:
                            return clean_n
        except Exception:
            pass
    try:
        all_reps = storage.list_repertoires()
        for r in all_reps:
            if getattr(r, "owner_email", None) == email_clean and not getattr(r, "is_official", False):
                clean_r = re.sub(r'\(.*?\)', '', r.name).strip()
                if clean_r:
                    return clean_r
    except Exception:
        pass
    local = email_clean.split("@")[0]
    return local.capitalize()


def resolve_device_profile(device_name: Optional[Any]) -> DeviceProfile:
    """Finds exact or fuzzy matched device profile, supporting common aliases and punctuation variations."""
    if not device_name or not isinstance(device_name, str):
        device_str = getattr(device_name, "default", None) if device_name else None
        if not isinstance(device_str, str):
            device_str = "Huawei MediaPad M5"
    else:
        device_str = device_name

    # 1. Exact match
    prof = device_mgr.get_device_by_name(device_str)
    if prof:
        return prof
    d_clean = device_str.strip().lower()

    # 2. Direct keyword / alias mapping
    if "a4" in d_clean or "stampabile" in d_clean:
        prof = device_mgr.get_device_by_name("Foglio a 4 stampabile")
        if prof:
            return prof
    if "ipad" in d_clean:
        prof = device_mgr.get_device_by_name('IPad 10.2" (7/8/9 gen) & pro 2019')
        if prof:
            return prof
    if "matepad" in d_clean:
        prof = device_mgr.get_device_by_name('Huawei MatePad / Tablet (10.4"/11")')
        if prof:
            return prof
    if "mediapad" in d_clean or "m5" in d_clean:
        prof = device_mgr.get_device_by_name("Huawei MediaPad M5")
        if prof:
            return prof
    if "pixel" in d_clean:
        prof = device_mgr.get_device_by_name("Pixel 8 pro")
        if prof:
            return prof
    if "samsung" in d_clean or "galaxy" in d_clean:
        prof = device_mgr.get_device_by_name("Samsung Galaxy tab s7,s8,s9 & A9+")
        if prof:
            return prof
    if "xiaomi" in d_clean:
        prof = device_mgr.get_device_by_name("Xiaomi pad 8 pro")
        if prof:
            return prof
    if "iphone" in d_clean:
        prof = device_mgr.get_device_by_name("Iphone smartphone generico")
        if prof:
            return prof
    if "oppo" in d_clean:
        prof = device_mgr.get_device_by_name("oppo find x5")
        if prof:
            return prof

    # 3. Normalized alphanumeric matching (stripping quotes, slashes, spaces)
    norm_query = re.sub(r'[^a-z0-9]', '', d_clean)
    if norm_query:
        for d in device_mgr.list_devices():
            norm_d = re.sub(r'[^a-z0-9]', '', d.name.lower())
            if norm_query in norm_d or norm_d in norm_query:
                return d

    # 4. Standard substring check
    for d in device_mgr.list_devices():
        if d_clean in d.name.lower() or d.name.lower() in d_clean:
            return d
    return device_mgr.get_device_by_name("Huawei MediaPad M5") or DeviceProfile(name=device_str)


@app.get("/api/songs/{uuid}/pdf")
def get_song_pdf(
    uuid: str,
    device: str = Query("Huawei MediaPad M5", description="Nome profilo hardware di destinazione"),
    chords: bool = Query(True, description="True per spartito con accordi, False per solo testo cantante"),
    columns: Optional[int] = Query(None, description="Forza 1 o 2 colonne"),
    email: Optional[str] = Query(None, description="Email musicista per caricare preferenze da Turso DB"),
    user_name: Optional[str] = Query(None, description="Pseudonimo musicista (es. Cico, Sentimental)"),
    download: bool = Query(False, description="True per forzare il download con header attachment"),
    font_size: Optional[float] = Query(None, description="Override dimensione font testo"),
    font_size_chords: Optional[float] = Query(None, description="Override dimensione font accordi"),
    margin_lateral: Optional[float] = Query(None, description="Override margini laterali (mm)"),
    margin_top: Optional[float] = Query(None, description="Override margine superiore (mm)"),
    transpose: int = Query(0, description="Trasposizione temporanea al volo (semitoni) senza salvare sul DB"),
    a4: bool = Query(False, description="True per impaginare su foglio A4 mantenendo la formattazione del device"),
    autoprint: bool = Query(False, description="True per iniettare comando di stampa automatica diretta")
):
    """Generates and streams formatted device-aware PDF for display or download."""
    import pymupdf
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    transpose_val = int(transpose) if (isinstance(transpose, int) or (isinstance(transpose, str) and transpose.lstrip('-+').isdigit())) else 0
    if transpose_val != 0:
        transposed_aml = AMLParser.transpose_preserving_format(song.aml_content, semitones=transpose_val)
        transposed_key = song.key_current
        if transposed_key and transposed_key != "-":
            try:
                transposed_key = MusicEngine.transpose_chord(transposed_key, transpose_val)
            except Exception:
                pass
        song = Song(
            uuid=song.uuid,
            title=song.title,
            artist=song.artist,
            author=song.author,
            genre=song.genre,
            year=song.year,
            duration_seconds=song.duration_seconds,
            bpm=song.bpm,
            time_signature=song.time_signature,
            capo=song.capo,
            key_original=song.key_original,
            key_current=transposed_key,
            notation_system=song.notation_system,
            tags=list(song.tags) if song.tags else [],
            aml_content=transposed_aml,
            shared_notes=song.shared_notes,
            current_revision=song.current_revision,
            created_at=song.created_at,
            updated_at=song.updated_at,
        )

    base_prof = resolve_device_profile(device)

    # Clona il profilo per non mutare l'istanza globale
    prof = DeviceProfile(
        name=base_prof.name,
        target_device=base_prof.target_device,
        device_type=base_prof.device_type,
        width_mm=base_prof.width_mm,
        height_mm=base_prof.height_mm,
        orientation=base_prof.orientation,
        columns=base_prof.columns,
        font_size_lyrics=base_prof.font_size_lyrics,
        font_size_chords=base_prof.font_size_chords,
        margin_top_mm=base_prof.margin_top_mm,
        margin_bottom_mm=base_prof.margin_bottom_mm,
        margin_left_mm=base_prof.margin_left_mm,
        margin_right_mm=base_prof.margin_right_mm,
        color_lyrics=getattr(base_prof, "color_lyrics", "#111111"),
        color_chords=getattr(base_prof, "color_chords", "#B71C1C"),
        color_aml_markup=getattr(base_prof, "color_aml_markup", "#4A148C")
    )

    # Se passata l'email del musicista, applica le preferenze personali caricate da Turso DB
    if email:
        user_prefs = pref_mgr.get_preferences(email, prof.name)
        if user_prefs:
            if "layout_font_size" in user_prefs:
                prof.font_size_lyrics = float(user_prefs["layout_font_size"])
            if "layout_font_size_chords" in user_prefs:
                prof.font_size_chords = float(user_prefs["layout_font_size_chords"])
            if "layout_columns" in user_prefs:
                prof.columns = int(user_prefs["layout_columns"])
            if "layout_margin_lateral" in user_prefs:
                lat = float(user_prefs["layout_margin_lateral"])
                prof.margin_left_mm = lat
                prof.margin_right_mm = lat
            if "layout_margin_top" in user_prefs:
                prof.margin_top_mm = float(user_prefs["layout_margin_top"])
            if "layout_margin_bottom" in user_prefs:
                prof.margin_bottom_mm = float(user_prefs["layout_margin_bottom"])
            if "color_lyrics" in user_prefs:
                prof.color_lyrics = user_prefs["color_lyrics"]
            elif "layout_color_text" in user_prefs:
                prof.color_lyrics = user_prefs["layout_color_text"]
            if "color_chords" in user_prefs:
                prof.color_chords = user_prefs["color_chords"]
            elif "layout_color_chords" in user_prefs:
                prof.color_chords = user_prefs["layout_color_chords"]
            if "color_aml_markup" in user_prefs:
                prof.color_aml_markup = user_prefs["color_aml_markup"]
            elif "layout_color_aml" in user_prefs:
                prof.color_aml_markup = user_prefs["layout_color_aml"]

    if columns is not None:
        prof.columns = columns
    if font_size is not None:
        prof.font_size_lyrics = font_size
    if font_size_chords is not None:
        prof.font_size_chords = font_size_chords
    if margin_lateral is not None:
        prof.margin_left_mm = margin_lateral
        prof.margin_right_mm = margin_lateral
    if margin_top is not None:
        prof.margin_top_mm = margin_top

    if a4 or "foglio" in device.lower():
        prof.width_mm = 210.0
        prof.height_mm = 297.0
        prof.target_device = "pc_a4"
        prof.device_type = "printable_a4"

    pseudonym = resolve_user_pseudonym(email, user_name)
    pdf_bytes = PDFEngine.generate_song_pdf(
        song,
        profile=prof,
        include_chords=chords,
        use_cache=not (a4 or autoprint or download or bool(user_name)),
        user_name=pseudonym
    )

    if autoprint:
        try:
            doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            cat = doc.pdf_catalog()
            action_xref = doc.get_new_xref()
            doc.update_object(action_xref, "<< /S /JavaScript /JS (print\\(\\);) >>")
            doc.xref_set_key(cat, "OpenAction", f"{action_xref} 0 R")
            pdf_bytes = doc.tobytes(garbage=3)
        except Exception:
            pass
    filename = re.sub(r'[^a-zA-Z0-9_\-]', '_', song.title).strip('_') or "brano"

    disp = "attachment" if download else "inline"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disp}; filename="{filename}.pdf"'
        }
    )

_pdf_pages_cache: Dict[str, List[str]] = {}

@app.get("/api/songs/{uuid}/pdf/preview")
def get_song_pdf_preview(
    uuid: str,
    device: str = Query("Huawei MediaPad M5", description="Nome profilo hardware di destinazione"),
    chords: bool = Query(True, description="True per spartito con accordi, False per solo testo"),
    columns: Optional[int] = Query(None, description="Forza 1 o 2 colonne"),
    email: Optional[str] = Query(None, description="Email musicista per preferenze"),
    user_name: Optional[str] = Query(None, description="Pseudonimo musicista"),
    font_size: Optional[float] = Query(None, description="Override dimensione font testo"),
    font_size_chords: Optional[float] = Query(None, description="Override dimensione font accordi"),
    margin_lateral: Optional[float] = Query(None, description="Override margini laterali"),
    margin_top: Optional[float] = Query(None, description="Override margine superiore (mm)"),
    margin_bottom: Optional[float] = Query(None, description="Override margine inferiore (mm)"),
    transpose: int = Query(0, description="Trasposizione temporanea al volo (semitoni) senza salvare sul DB")
):
    """
    Renders high-resolution formatted PDF pages as base64 images for real sheet-music preview.
    Matches 100% the layout, font size, chord wrapping, and page distribution of exported PDF.
    """
    import base64
    import pymupdf
    import gc

    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    transpose_val = int(transpose) if (isinstance(transpose, int) or (isinstance(transpose, str) and transpose.lstrip('-+').isdigit())) else 0
    if transpose_val != 0:
        transposed_aml = AMLParser.transpose_preserving_format(song.aml_content, semitones=transpose_val)
        transposed_key = song.key_current
        if transposed_key and transposed_key != "-":
            try:
                transposed_key = MusicEngine.transpose_chord(transposed_key, transpose_val)
            except Exception:
                pass
        song = Song(
            uuid=song.uuid,
            title=song.title,
            artist=song.artist,
            author=song.author,
            genre=song.genre,
            year=song.year,
            duration_seconds=song.duration_seconds,
            bpm=song.bpm,
            time_signature=song.time_signature,
            capo=song.capo,
            key_original=song.key_original,
            key_current=transposed_key,
            notation_system=song.notation_system,
            tags=list(song.tags) if song.tags else [],
            aml_content=transposed_aml,
            shared_notes=song.shared_notes,
            current_revision=song.current_revision,
            created_at=song.created_at,
            updated_at=song.updated_at,
        )

    base_prof = resolve_device_profile(device)
    prof = DeviceProfile(
        name=base_prof.name,
        target_device=base_prof.target_device,
        device_type=base_prof.device_type,
        width_mm=base_prof.width_mm,
        height_mm=base_prof.height_mm,
        orientation=base_prof.orientation,
        columns=base_prof.columns,
        font_size_lyrics=base_prof.font_size_lyrics,
        font_size_chords=base_prof.font_size_chords,
        margin_top_mm=base_prof.margin_top_mm,
        margin_bottom_mm=base_prof.margin_bottom_mm,
        margin_left_mm=base_prof.margin_left_mm,
        margin_right_mm=base_prof.margin_right_mm,
        color_lyrics=getattr(base_prof, "color_lyrics", "#111111"),
        color_chords=getattr(base_prof, "color_chords", "#B71C1C"),
        color_aml_markup=getattr(base_prof, "color_aml_markup", "#4A148C")
    )

    email_clean = email.strip() if (isinstance(email, str) and email.strip()) else None
    if email_clean:
        user_prefs = pref_mgr.get_preferences(email_clean, prof.name)
        if user_prefs:
            if "layout_font_size" in user_prefs:
                prof.font_size_lyrics = float(user_prefs["layout_font_size"])
            if "layout_font_size_chords" in user_prefs:
                prof.font_size_chords = float(user_prefs["layout_font_size_chords"])
            if "layout_columns" in user_prefs:
                prof.columns = int(user_prefs["layout_columns"])
            if "layout_margin_lateral" in user_prefs:
                lat = float(user_prefs["layout_margin_lateral"])
                prof.margin_left_mm = lat
                prof.margin_right_mm = lat
            if "layout_margin_top" in user_prefs:
                prof.margin_top_mm = float(user_prefs["layout_margin_top"])
            if "layout_margin_bottom" in user_prefs:
                prof.margin_bottom_mm = float(user_prefs["layout_margin_bottom"])
            if "color_lyrics" in user_prefs:
                prof.color_lyrics = user_prefs["color_lyrics"]
            elif "layout_color_text" in user_prefs:
                prof.color_lyrics = user_prefs["layout_color_text"]
            if "color_chords" in user_prefs:
                prof.color_chords = user_prefs["color_chords"]
            elif "layout_color_chords" in user_prefs:
                prof.color_chords = user_prefs["layout_color_chords"]
            if "color_aml_markup" in user_prefs:
                prof.color_aml_markup = user_prefs["color_aml_markup"]
            elif "layout_color_aml" in user_prefs:
                prof.color_aml_markup = user_prefs["layout_color_aml"]

    col_val = columns if isinstance(columns, int) else None
    if col_val is not None:
        prof.columns = col_val
    font_val = font_size if isinstance(font_size, (int, float)) else None
    if font_val is not None:
        prof.font_size_lyrics = float(font_val)
    font_chords_val = font_size_chords if isinstance(font_size_chords, (int, float)) else None
    if font_chords_val is not None:
        prof.font_size_chords = float(font_chords_val)
    margin_lat_val = margin_lateral if isinstance(margin_lateral, (int, float)) else None
    if margin_lat_val is not None:
        prof.margin_left_mm = float(margin_lat_val)
        prof.margin_right_mm = float(margin_lat_val)
    margin_top_val = margin_top if isinstance(margin_top, (int, float)) else None
    if margin_top_val is not None:
        prof.margin_top_mm = float(margin_top_val)
    margin_bot_val = margin_bottom if isinstance(margin_bottom, (int, float)) else None
    if margin_bot_val is not None:
        prof.margin_bottom_mm = float(margin_bot_val)

    chords_val = chords if isinstance(chords, bool) else (getattr(chords, "default", True) is not False)
    pseudonym = resolve_user_pseudonym(email_clean, user_name)
    cache_key = (
        f"v3_{song.uuid}_{song.updated_at}_{transpose_val}_{prof.name}_{prof.columns}_{prof.font_size_lyrics}_"
        f"{prof.font_size_chords}_{prof.margin_left_mm}_{prof.margin_top_mm}_{prof.margin_bottom_mm}_{prof.color_lyrics}_{prof.color_chords}_"
        f"{prof.color_aml_markup}_{chords_val}_{pseudonym}"
    )

    if cache_key in _pdf_pages_cache:
        cached_pages = _pdf_pages_cache[cache_key]
        return {
            "uuid": song.uuid,
            "title": song.title,
            "total_pages": len(cached_pages),
            "device": prof.name,
            "chords": chords_val,
            "columns": prof.columns,
            "pages": cached_pages
        }

    pdf_bytes = PDFEngine.generate_song_pdf(song, profile=prof, include_chords=chords_val, use_cache=(transpose_val == 0), user_name=pseudonym)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pages_b64 = []
    try:
        for page in doc:
            pix = page.get_pixmap(dpi=96)
            jpg_data = pix.tobytes("jpeg", jpg_quality=82)
            b64 = "data:image/jpeg;base64," + base64.b64encode(jpg_data).decode("ascii")
            pages_b64.append(b64)
            del pix
    finally:
        doc.close()
        del doc
        del pdf_bytes

    if len(_pdf_pages_cache) >= 6:
        for k in list(_pdf_pages_cache.keys())[:3]:
            _pdf_pages_cache.pop(k, None)
    gc.collect()

    _pdf_pages_cache[cache_key] = pages_b64

    return {
        "uuid": song.uuid,
        "title": song.title,
        "total_pages": len(pages_b64),
        "device": prof.name,
        "chords": chords,
        "columns": prof.columns,
        "pages": pages_b64
    }

@app.get("/api/songs/{uuid}/export/{export_format}")
def export_song_file(uuid: str, export_format: str):
    """Exports song in standard music formats (songbook, mobilesheets, chordpro, onsong)."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    clean_t = re.sub(r'[\\/*?:"<>|]', '', song.title).strip() or "brano"
    fmt = export_format.lower()

    if fmt in ["songbook", "sb"]:
        content = ExportEngine.export_for_songbookpro(song)
        ext = "pro"
    elif fmt in ["mobilesheets", "ms"]:
        content = ExportEngine.export_for_mobilesheets(song)
        ext = "pro"
    elif fmt in ["chordpro", "cho"]:
        content = ExportEngine.export_to_chordpro(song.aml_content)
        ext = "cho"
    elif fmt in ["onsong", "os"]:
        content = ExportEngine.export_for_onsong(song)
        ext = "onsong"
    else:
        raise HTTPException(status_code=400, detail="Formato di esportazione non supportato")

    return Response(
        content=content.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{clean_t}.{ext}"'
        }
    )


# -----------------------------------------------------------------------------
# 5. SETLISTS ENDPOINTS
# -----------------------------------------------------------------------------

def format_date_ddmmyyyy(date_val: Optional[str]) -> str:
    if not date_val:
        return ""
    s = str(date_val).strip()
    parts = s.split("T")[0].split("-")
    if len(parts) == 3 and len(parts[0]) == 4:
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return s


@app.get("/api/setlists")
def list_setlists():
    """Lists all active setlists with item counts and total duration."""
    all_sets = storage.list_setlists()
    result = []
    for s in all_sets:
        result.append({
            "uuid": s.uuid,
            "title": s.title,
            "date": format_date_ddmmyyyy(s.date),
            "raw_date": s.date,
            "description": s.description,
            "item_count": len(s.items),
            "updated_at": s.updated_at
        })
    return result

@app.get("/api/setlists/{uuid}")
def get_setlist(uuid: str):
    """Gets setlist with full resolved song details for every item."""
    s = storage.get_setlist(uuid)
    if not s:
        raise HTTPException(status_code=404, detail="Scaletta non trovata")

    from asma_core.music_engine import MusicEngine
    resolved_items = []
    total_duration = 0
    for idx, item in enumerate(s.items):
        song = storage.get_song(item.song_uuid)
        dur = song.duration_seconds if song else 0
        total_duration += dur
        raw_k = item.custom_key or (song.key_current if song else "-")
        ita_k = MusicEngine.convert_notation(raw_k, "ITA") if raw_k and raw_k != "-" else "-"
        resolved_items.append({
            "index": idx + 1,
            "song_uuid": item.song_uuid,
            "title": song.title if song else "Brano non trovato",
            "artist": song.artist if song else "",
            "key": ita_k,
            "bpm": item.custom_bpm or (song.bpm if song else 120),
            "duration_seconds": dur,
            "is_medley": item.is_medley,
            "medley_group_id": item.medley_group_id,
            "notes": item.notes
        })

    return {
        "uuid": s.uuid,
        "title": s.title,
        "date": format_date_ddmmyyyy(s.date),
        "raw_date": s.date,
        "description": s.description,
        "total_songs": len(resolved_items),
        "total_duration_seconds": total_duration,
        "items": resolved_items,
        "updated_at": s.updated_at
    }

@app.post("/api/setlists")
def save_setlist(req: SetlistSaveRequest):
    """Creates or updates a setlist without intrusive popovers."""
    items = [
        SetlistItem(
            song_uuid=it.song_uuid,
            is_medley=it.is_medley or False,
            medley_group_id=it.medley_group_id,
            custom_key=it.custom_key,
            custom_bpm=it.custom_bpm,
            notes=it.notes or ""
        )
        for it in req.items
    ]
    setlist_uuid = req.uuid.strip() if (req.uuid and req.uuid.strip()) else generate_uuid()
    setlist = Setlist(
        uuid=setlist_uuid,
        title=req.title.strip(),
        date=req.date.strip() if req.date else "",
        description=req.description.strip() if req.description else "",
        items=items
    )
    saved = storage.save_setlist(setlist, req.user_email, req.user_name)
    return {"status": "success", "setlist": saved.to_dict()}

@app.post("/api/setlists/{uuid}/songs/{song_uuid}")
def add_song_to_setlist(uuid: str, song_uuid: str, user_email: str = "cico@band.org", user_name: str = "Cico"):
    """Adds a single song to the end of a setlist in 1 click."""
    s = storage.get_setlist(uuid)
    if not s:
        raise HTTPException(status_code=404, detail="Scaletta non trovata")
    song = storage.get_song(song_uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    s.items.append(SetlistItem(song_uuid=song_uuid))
    saved = storage.save_setlist(s, user_email, user_name)
    return {
        "status": "success",
        "setlist_uuid": s.uuid,
        "setlist_title": s.title,
        "song_uuid": song.uuid,
        "song_title": song.title,
        "total_items": len(s.items)
    }

@app.delete("/api/setlists/{uuid}")
def delete_setlist(uuid: str, user_email: str = "cico@band.org", user_name: str = "Cico"):
    """Deletes setlist into trash."""
    success = storage.delete_setlist(uuid, user_email, user_name)
    if not success:
        raise HTTPException(status_code=404, detail="Scaletta non trovata")
    return {"status": "success", "deleted_uuid": uuid}

@app.get("/api/setlists/{uuid}/pdf")
def get_setlist_pdf(
    uuid: str,
    device: str = Query("Huawei MediaPad M5", description="Nome profilo hardware di destinazione"),
    chords: bool = Query(True, description="True per spartiti con accordi, False per solo testi cantante"),
    columns: Optional[int] = Query(None, description="Forza 1 o 2 colonne"),
    email: Optional[str] = Query(None, description="Email musicista per caricare preferenze da Turso DB"),
    user_name: Optional[str] = Query(None, description="Pseudonimo musicista"),
    download: bool = Query(False, description="True per forzare il download con header attachment"),
    font_size: Optional[float] = Query(None, description="Override dimensione font testo"),
    font_size_chords: Optional[float] = Query(None, description="Override dimensione font accordi"),
    margin_lateral: Optional[float] = Query(None, description="Override margini laterali (mm)"),
    margin_top: Optional[float] = Query(None, description="Override margine superiore (mm)"),
    a4: bool = Query(False, description="True per impaginare su foglio A4 mantenendo la formattazione del device"),
    autoprint: bool = Query(False, description="True per iniettare comando di stampa automatica diretta")
):
    """Generates consolidated setlist PDF (cover + index + songs) for tablet display or print."""
    import pymupdf
    s = storage.get_setlist(uuid)
    if not s:
        raise HTTPException(status_code=404, detail="Scaletta non trovata")

    resolved_songs = []
    for item in s.items:
        song = storage.get_song(item.song_uuid)
        if song:
            resolved_songs.append(song)

    base_prof = resolve_device_profile(device)
    prof = DeviceProfile(
        name=base_prof.name,
        target_device=base_prof.target_device,
        device_type=base_prof.device_type,
        width_mm=base_prof.width_mm,
        height_mm=base_prof.height_mm,
        orientation=base_prof.orientation,
        columns=base_prof.columns,
        font_size_lyrics=base_prof.font_size_lyrics,
        font_size_chords=base_prof.font_size_chords,
        margin_top_mm=base_prof.margin_top_mm,
        margin_bottom_mm=base_prof.margin_bottom_mm,
        margin_left_mm=base_prof.margin_left_mm,
        margin_right_mm=base_prof.margin_right_mm,
        color_lyrics=getattr(base_prof, "color_lyrics", "#111111"),
        color_chords=getattr(base_prof, "color_chords", "#B71C1C"),
        color_aml_markup=getattr(base_prof, "color_aml_markup", "#4A148C")
    )

    if email:
        user_prefs = pref_mgr.get_preferences(email, prof.name)
        if user_prefs:
            if "layout_font_size" in user_prefs:
                prof.font_size_lyrics = float(user_prefs["layout_font_size"])
            if "layout_font_size_chords" in user_prefs:
                prof.font_size_chords = float(user_prefs["layout_font_size_chords"])
            if "layout_columns" in user_prefs:
                prof.columns = int(user_prefs["layout_columns"])
            if "layout_margin_lateral" in user_prefs:
                lat = float(user_prefs["layout_margin_lateral"])
                prof.margin_left_mm = lat
                prof.margin_right_mm = lat
            if "layout_margin_top" in user_prefs:
                prof.margin_top_mm = float(user_prefs["layout_margin_top"])
            if "layout_margin_bottom" in user_prefs:
                prof.margin_bottom_mm = float(user_prefs["layout_margin_bottom"])
            if "color_lyrics" in user_prefs:
                prof.color_lyrics = user_prefs["color_lyrics"]
            elif "layout_color_text" in user_prefs:
                prof.color_lyrics = user_prefs["layout_color_text"]
            if "color_chords" in user_prefs:
                prof.color_chords = user_prefs["color_chords"]
            elif "layout_color_chords" in user_prefs:
                prof.color_chords = user_prefs["layout_color_chords"]
            if "color_aml_markup" in user_prefs:
                prof.color_aml_markup = user_prefs["color_aml_markup"]
            elif "layout_color_aml" in user_prefs:
                prof.color_aml_markup = user_prefs["layout_color_aml"]

    if columns is not None:
        prof.columns = columns
    if font_size is not None:
        prof.font_size_lyrics = font_size
    if font_size_chords is not None:
        prof.font_size_chords = font_size_chords
    if margin_lateral is not None:
        prof.margin_left_mm = margin_lateral
        prof.margin_right_mm = margin_lateral
    if margin_top is not None:
        prof.margin_top_mm = margin_top

    if a4 or "foglio" in device.lower():
        prof.width_mm = 210.0
        prof.height_mm = 297.0
        prof.target_device = "pc_a4"
        prof.device_type = "printable_a4"

    pseudonym = resolve_user_pseudonym(email, user_name)
    pdf_bytes = PDFEngine.generate_setlist_pdf(s, resolved_songs, profile=prof, include_chords=chords, user_name=pseudonym)

    if autoprint:
        try:
            doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            cat = doc.pdf_catalog()
            action_xref = doc.get_new_xref()
            doc.update_object(action_xref, "<< /S /JavaScript /JS (print\\(\\);) >>")
            doc.xref_set_key(cat, "OpenAction", f"{action_xref} 0 R")
            pdf_bytes = doc.tobytes(garbage=3)
        except Exception:
            pass
    disp = "attachment" if download else "inline"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disp}; filename="SCALETTA_LIVE.pdf"'
        }
    )


# -----------------------------------------------------------------------------
# 6. HARDWARE DEVICES & USER PREFERENCES
# -----------------------------------------------------------------------------

@app.get("/api/users")
def list_users():
    """Lists registered band members and their roles."""
    users = auth_mgr.list_users()
    return [
        {
            "name": auth_mgr.BAND_PSEUDONYMS.get(u.email.lower()) or u.name,
            "email": u.email,
            "role": u.role.value if hasattr(u.role, 'value') else str(u.role),
            "picture_url": getattr(u, "picture_url", "")
        }
        for u in users
    ]

@app.get("/api/devices")
def list_devices():
    """Lists all pre-configured hardware profiles (Huawei, iPad, A4, etc.)."""
    profiles = device_mgr.list_devices()
    return [
        {
            "name": p.name,
            "target_device": p.target_device,
            "device_type": p.device_type,
            "width_mm": p.width_mm,
            "height_mm": p.height_mm,
            "orientation": p.orientation,
            "columns": p.columns
        }
        for p in profiles
    ]

@app.get("/api/preferences/{email}")
def get_user_preferences(email: str, device: Optional[str] = None):
    """Retrieves synced preferences for user and device category."""
    saved_active_dev = pref_mgr.get_last_active_device(email) or pref_mgr.get_user_preference(email, "active_device")
    req_device = device.strip() if (device and device.strip() and device.strip().lower() not in ("auto", "none", "null")) else None
    chosen_device = req_device or saved_active_dev or "Huawei MediaPad M5"
    prof = resolve_device_profile(chosen_device)
    dev_name = prof.name if prof else chosen_device
    prefs = pref_mgr.get_preferences(email, dev_name)
    app_mode = prefs.get("app_mode") or pref_mgr.get_user_preference(email, "app_mode", default="simplified")
    default_score_mode = "lyrics" if ("cico" in email.lower() or "acicchelli" in email.lower()) else "chords"
    score_mode = prefs.get("score_display_mode") or pref_mgr.get_user_preference(email, "score_display_mode", default=default_score_mode)
    prefs["app_mode"] = app_mode
    prefs["score_display_mode"] = score_mode
    prefs["active_device"] = dev_name
    # Normalizza i campi colore per compatibilità incrociata Streamlit & PWA
    if "layout_color_text" in prefs and "color_lyrics" not in prefs:
        prefs["color_lyrics"] = prefs["layout_color_text"]
    if "layout_color_chords" in prefs and "color_chords" not in prefs:
        prefs["color_chords"] = prefs["layout_color_chords"]
    if "layout_color_aml" in prefs and "color_aml_markup" not in prefs:
        prefs["color_aml_markup"] = prefs["layout_color_aml"]

    # Valori predefiniti per la palette Teleprompter Modalità Palco (sfondo nero)
    prefs.setdefault("stage_color_lyrics", "#FFFFFF")
    prefs.setdefault("stage_color_chords", "#FFD600")
    prefs.setdefault("stage_color_aml_markup", "#38BDF8")
    return prefs

@app.post("/api/preferences/{email}")
def save_user_preferences(email: str, req: UserPreferencesRequest):
    """Persists user & device preferences to Turso Cloud DB."""
    prof = resolve_device_profile(req.device_name)
    dev_name = prof.name if prof else (req.device_name or "Huawei MediaPad M5")
    c_lyric = req.color_lyrics or "#111111"
    c_chord = req.color_chords or "#B71C1C"
    c_aml = req.color_aml_markup or "#4A148C"
    c_stage_lyric = req.stage_color_lyrics or "#FFFFFF"
    c_stage_chord = req.stage_color_chords or "#FFD600"
    c_stage_aml = req.stage_color_aml_markup or "#38BDF8"
    payload = {
        "app_mode": req.app_mode or "simplified",
        "score_display_mode": req.score_display_mode or "chords",
        "layout_font_size": req.layout_font_size or 12.0,
        "layout_font_size_chords": req.layout_font_size_chords or 13.0,
        "layout_columns": req.layout_columns or 1,
        "layout_margin_lateral": req.layout_margin_lateral if req.layout_margin_lateral is not None else 10.0,
        "layout_margin_top": req.layout_margin_top if req.layout_margin_top is not None else 10.0,
        "layout_margin_bottom": req.layout_margin_bottom if req.layout_margin_bottom is not None else 14.0,
        "color_lyrics": c_lyric,
        "layout_color_text": c_lyric,
        "color_chords": c_chord,
        "layout_color_chords": c_chord,
        "color_aml_markup": c_aml,
        "layout_color_aml": c_aml,
        "stage_color_lyrics": c_stage_lyric,
        "stage_color_chords": c_stage_chord,
        "stage_color_aml_markup": c_stage_aml
    }
    pref_mgr.set_user_preference(email, "app_mode", payload["app_mode"])
    pref_mgr.set_user_preference(email, "score_display_mode", payload["score_display_mode"])
    pref_mgr.set_user_preference(email, "active_device", dev_name)
    pref_mgr.set_last_active_device(email, dev_name)
    pref_mgr.save_preferences(email, dev_name, payload)
    return {"status": "success", "saved": payload, "active_device": dev_name}


@app.get("/api/settings/ai")
def get_ai_settings():
    """Returns whether Gemini Vision AI API key is configured (masked)."""
    from asma_core.ai_service import BandAIService
    k = BandAIService.get_api_key()
    masked = f"{k[:6]}...{k[-4:]}" if k and len(k) > 10 else ("Configurata" if k else "")
    return {"configured": bool(k), "masked_key": masked}


@app.post("/api/settings/ai")
def save_ai_settings(req: AISettingsRequest):
    """Saves Gemini Vision AI API key persistently into Turso band_settings."""
    from asma_core.ai_service import BandAIService
    if not req.gemini_api_key or not req.gemini_api_key.strip():
        raise HTTPException(status_code=400, detail="Chiave API non valida")
    ok = BandAIService.save_api_key(req.gemini_api_key.strip())
    if not ok:
        raise HTTPException(status_code=500, detail="Impossibile salvare la chiave su Turso DB")
    return {"status": "success", "configured": True}


# -----------------------------------------------------------------------------
# 6.8. LIVE PERFORMANCE SUGGESTIONS (GEMINI AI FREE / DETERMINISTIC HEURISTICS)
# -----------------------------------------------------------------------------
@app.get("/api/songs/{uuid}/ai-suggestions")
def get_song_ai_suggestions(
    uuid: str,
    musician: str = Query("band", description="Musician identifier: band, cico, mingo, puma, red, maurino, sentimental")
):
    """Provides tailored live performance advice for specific musician or whole band."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")
    from asma_core.ai_service import BandAIService
    res = BandAIService.generate_live_suggestions(song, musician)
    return {
        "status": "success",
        "uuid": song.uuid,
        "title": song.title,
        "artist": song.artist,
        "key": song.key_current,
        "bpm": song.bpm,
        "musicians": BandAIService.get_musician_list(),
        "suggestions": res
    }


# -----------------------------------------------------------------------------
# 6.9. OFFICIAL DYNAMIC USER MANUAL (PDF & METADATA)
# -----------------------------------------------------------------------------
from asma_core.manual_engine import ManualEngine

@app.get("/api/manual/pdf")
def download_official_manual_pdf():
    """Generates and serves the complete auto-updating official PDF user manual."""
    try:
        pdf_bytes = ManualEngine.generate_manual_pdf()
        filename = f"manuale_ufficiale_the_new_asma_{datetime.now().strftime('%Y%m%d')}.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"'
            }
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Errore generazione manuale PDF: {str(e)}")

@app.get("/api/manual")
def get_manual_metadata():
    """Returns chapters list and markdown structure of the manual."""
    return {
        "status": "success",
        "title": "THE NEW ASMA 2.0 — Manuale Utente Ufficiale",
        "chapters": ManualEngine.get_chapters_metadata(),
        "markdown": ManualEngine.get_manual_markdown()
    }



# -----------------------------------------------------------------------------
# 7. LIVE STAGE TELEPROMPTER PAYLOAD
# -----------------------------------------------------------------------------

@app.get("/api/stage/song/{uuid}")
def get_stage_song_payload(uuid: str):
    """Provides high-performance pre-parsed lines and chords for 60fps teleprompter."""
    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato")

    # Parse AML directly into structured sections
    try:
        doc = AMLParser.parse(song.aml_content)
        sections = []
        for sec in doc.sections:
            lines = []
            for item in sec.items:
                aml_str = item.to_aml() if hasattr(item, "to_aml") else str(item)
                lines.append(aml_str)
            sections.append({
                "type": sec.section_type.value if hasattr(sec.section_type, "value") else str(sec.section_type),
                "title": getattr(sec, "title", None) or sec.section_type.value,
                "lines": lines
            })
    except Exception:
        sections = []

    return {
        "uuid": song.uuid,
        "title": song.title,
        "artist": song.artist,
        "key_current": song.key_current,
        "bpm": song.bpm,
        "capo": song.capo,
        "aml_content": song.aml_content,
        "sections": sections
    }


# -----------------------------------------------------------------------------
# 7.5. CHANGELOG & ADMIN DATABASE BACKUP / RESTORE
# -----------------------------------------------------------------------------
from asma_core.changelog_engine import ChangelogEngine
from asma_core.backup_engine import BackupEngine

@app.get("/api/changelog")
def get_changelog():
    """Returns the official changelog list grouped by date (single version per day). Public to all users."""
    return {
        "status": "success",
        "latest_version": ChangelogEngine.get_latest_version(),
        "entries": ChangelogEngine.get_entries()
    }

class ChangelogEntryRequest(BaseModel):
    user_email: str
    version: Optional[str] = None
    date_str: Optional[str] = None
    title: Optional[str] = None
    new_features: Optional[List[str]] = None
    improvements: Optional[List[str]] = None
    bug_fixes: Optional[List[str]] = None
    security: Optional[List[str]] = None

@app.post("/api/changelog/entry")
def record_changelog_entry(req: ChangelogEntryRequest):
    """Adds or merges entries into the daily changelog (Admin only)."""
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Operazione consentita solo all'amministratore.")
    entry = ChangelogEngine.record_entry(
        version=req.version,
        date_str=req.date_str,
        title=req.title,
        new_features=req.new_features,
        improvements=req.improvements,
        bug_fixes=req.bug_fixes,
        security=req.security
    )
    return {"status": "success", "entry": entry}

@app.get("/api/admin/backup")
def export_database_backup(
    user_email: str = Query(..., description="Email utente admin"),
    user_name: Optional[str] = Query("Admin", description="Nome admin")
):
    """Exports full database dump (songs, repertoires, setlists, users, preferences, changelog). Admin only."""
    if not is_admin_email(user_email):
        raise HTTPException(status_code=403, detail="Accesso negato: operazione riservata all'amministratore.")

    backup_dict = BackupEngine.create_backup(user_email, user_name or "Admin", storage, auth_mgr, pref_mgr)
    now_clean = datetime.now().strftime("%Y-%m-%d_%H-%M")
    filename = f"asma_backup_{now_clean}.json"
    content = json.dumps(backup_dict, indent=2, ensure_ascii=False)
    return Response(
        content=content.encode("utf-8"),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )

class DatabaseRestoreRequest(BaseModel):
    user_email: str
    user_name: Optional[str] = "Admin"
    backup_data: Dict[str, Any]

@app.post("/api/admin/restore")
def restore_database_backup(req: DatabaseRestoreRequest):
    """Restores full database from provided backup dump. Admin only."""
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Accesso negato: operazione riservata all'amministratore.")

    try:
        res = BackupEngine.restore_backup(
            backup_dict=req.backup_data,
            admin_email=req.user_email,
            admin_name=req.user_name or "Admin",
            storage=storage,
            auth_mgr=auth_mgr,
            pref_mgr=pref_mgr
        )
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Errore durante il ripristino: {str(e)}")


# -----------------------------------------------------------------------------
# AUDIT LOG & USAGE ANALYTICS (15 DAYS RETENTION - ADMIN ONLY)
# -----------------------------------------------------------------------------

class ClientAuditEventRequest(BaseModel):
    action: str
    entity_type: str = "SYSTEM"
    entity_id: str = ""
    user_email: str = "unknown"
    user_name: str = "Unknown"
    details: Dict[str, Any] = {}

@app.post("/api/audit-log/event")
def log_client_audit_event(req: ClientAuditEventRequest):
    """Logs client-side user operations (e.g. stage mode, PDF downloads, profile switches)."""
    entry = audit.log(
        action=req.action,
        entity_type=req.entity_type,
        entity_id=req.entity_id,
        user_email=req.user_email,
        user_name=req.user_name,
        details=req.details
    )
    return {"status": "ok", "uuid": entry.uuid}

@app.get("/api/audit-log")
def get_audit_log(
    user_email: str = Query("danyposta@gmail.com", description="Email utente per verifica privilegi admin"),
    limit: int = Query(500, le=2000),
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    user_filter: Optional[str] = Query(None),
    days: int = Query(15, le=30),
):
    """Protected: Returns audit log records and usage analytics for Admin only (15 days retention)."""
    if not is_admin_email(user_email):
        raise HTTPException(
            status_code=403,
            detail="Accesso negato: il registro di audit è riservato esclusivamente all'Amministratore."
        )

    audit.prune_retention()
    entries = audit.get_entries(
        limit=limit,
        action_filter=action,
        entity_filter=entity_type,
        user_filter=user_filter,
        days_retention=days
    )
    stats = audit.get_statistics(days=days)
    return {
        "status": "ok",
        "retention_days": audit.RETENTION_DAYS,
        "total_returned": len(entries),
        "stats": stats,
        "entries": [e.to_dict() for e in entries]
    }

@app.get("/api/audit-log/download")
def download_audit_log(
    user_email: str = Query("danyposta@gmail.com", description="Email admin"),
    format: str = Query("csv", description="Formato download (csv o json)"),
    days: int = Query(15, le=30),
):
    """Protected: Exports audit log for Admin only."""
    if not is_admin_email(user_email):
        raise HTTPException(
            status_code=403,
            detail="Accesso negato: il download del registro di audit è riservato all'Amministratore."
        )

    audit.prune_retention()
    entries = audit.get_entries(limit=5000, days_retention=days)

    if format.lower() == "json":
        data = [e.to_dict() for e in entries]
        return Response(
            content=json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=audit_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"}
        )
    else:
        import io
        import csv
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Timestamp (ISO)", "Azione", "Tipo Entita", "ID Entita", "Email Musicista", "Nome Musicista", "Dettagli"])
        for e in entries:
            writer.writerow([
                e.timestamp,
                e.action,
                e.entity_type,
                e.entity_id,
                e.user_email,
                e.user_name,
                json.dumps(e.details, ensure_ascii=False) if e.details else ""
            ])
        csv_data = output.getvalue()
        return Response(
            content=csv_data.encode("utf-8"),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=audit_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"}
        )


# -----------------------------------------------------------------------------
# 7.6. SONG COMPLETENESS (LRCLIB), AI AUTO-COMPLETION, UNDO & ADMIN BATCH OPS
# -----------------------------------------------------------------------------

class CheckCompletenessRequest(BaseModel):
    title: str
    artist: Optional[str] = ""
    aml: str

class CompleteAiRequest(BaseModel):
    title: str
    artist: Optional[str] = ""
    key: Optional[str] = "C"
    aml: str
    official_lyrics: Optional[str] = None

class UndoSongRequest(BaseModel):
    user_email: str
    user_name: Optional[str] = "Musicista"

class AdminAuditCompletenessRequest(BaseModel):
    user_email: str
    repertoire_uuid: Optional[str] = None

class AdminBatchCompleteAiRequest(BaseModel):
    user_email: str
    user_name: Optional[str] = "Admin"
    song_uuids: List[str]

class AdminBatchFinalizeRequest(BaseModel):
    user_email: str
    user_name: Optional[str] = "Admin"
    song_uuids: List[str]


@app.post("/api/songs/check-completeness")
def check_single_song_completeness(req: CheckCompletenessRequest):
    """Checks song lyric completeness against LRCLIB API. Open to all users."""
    res = CompletenessChecker.check_completeness(req.title, req.artist or "", req.aml)
    return {"status": "success", "result": res}


@app.post("/api/songs/complete-ai")
def complete_single_song_ai(req: CompleteAiRequest):
    """
    Autocompletes truncated chord sheet using Gemini LLM.
    Wraps newly added sections in [AUTO-COMPLETATO]...[/AUTO-COMPLETATO].
    Open to all users during import and personal editing.
    """
    if CompletenessChecker.is_medley(req.title, req.aml):
        raise HTTPException(status_code=400, detail="I brani Medley sono protetti e non possono essere modificati dall'AI.")

    official_lyrics = req.official_lyrics
    if not official_lyrics:
        official_lyrics = CompletenessChecker.fetch_official_lyrics_lrclib(req.title, req.artist or "") or ""

    try:
        completed_aml, ok = CompletenessChecker.complete_song_with_llm(
            title=req.title,
            artist=req.artist or "",
            key=req.key or "C",
            aml_content=req.aml,
            official_lyrics=official_lyrics
        )
        if not ok:
            return {
                "status": "unchanged",
                "completed_aml": completed_aml,
                "official_lyrics": official_lyrics,
                "message": "Nessuna sezione mancante rilevata o brano non indicizzato su LRCLIB."
            }
        return {
            "status": "success",
            "completed_aml": completed_aml,
            "official_lyrics": official_lyrics
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Errore autocompletamento AI: {str(e)}")


@app.post("/api/songs/{uuid}/undo")
def undo_song_changes(uuid: str, req: UndoSongRequest):
    """
    Restores the previous snapshot (content and completeness status) of a song.
    Open exclusively to Admin users.
    """
    # RBAC: Only Admin can undo changes (non-admins copy to personal to edit)
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Operazione consentita solo agli amministratori.")

    song = storage.get_song(uuid)
    if not song:
        raise HTTPException(status_code=404, detail="Brano non trovato.")

    if not song.previous_content:
        raise HTTPException(status_code=400, detail="Nessuno snapshot precedente disponibile per questo brano.")

    prev_c = song.previous_content
    prev_s = song.previous_status or "INCOMPLETO"
    prev_r = getattr(song, "previous_ratio", None)

    # Save current as previous to allow toggle/redo
    curr_c = song.aml_content
    curr_s = song.completeness_status
    curr_r = song.completeness_ratio

    song.aml_content = prev_c
    song.previous_content = curr_c
    song.previous_status = curr_s
    song.previous_ratio = curr_r

    if prev_r is not None:
        song.completeness_ratio = prev_r
        song.completeness_status = prev_s
    elif CompletenessChecker.is_medley(song.title, song.aml_content):
        song.completeness_status = "MEDLEY"
        song.completeness_ratio = 1.0
    else:
        chk = CompletenessChecker.check_completeness(song.title, song.artist, song.aml_content)
        song.completeness_status = chk["status"]
        song.completeness_ratio = chk["completeness_ratio"]
        if chk.get("official_lyrics"):
            song.official_lyrics = chk["official_lyrics"]

    saved = storage.save_song(song, req.user_email, req.user_name or "Musicista", "Ripristino snapshot precedente (UNDO)")
    audit.log(
        action="SONG_UNDO_RESTORE",
        entity_type="song",
        entity_id=song.uuid,
        user_email=req.user_email,
        user_name=req.user_name or "Musicista",
        details={"restored_status": prev_s}
    )
    return {"status": "success", "song": saved.to_dict()}


@app.post("/api/admin/repertoire/audit-completeness")
def admin_audit_repertoire_completeness(req: AdminAuditCompletenessRequest):
    """
    Scans songs in the Official Repertoire against LRCLIB.
    Skips DEFINITIVO and MEDLEY (marks MEDLEY as 'MEDLEY').
    Admin only (HTTP 403 Forbidden for non-admins).
    """
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Operazione consentita solo agli utenti con ruolo Amministratore.")

    all_reps = storage.list_repertoires()
    official_rep = next((r for r in all_reps if getattr(r, "is_official", False)), None)
    target_rep = next((r for r in all_reps if r.uuid == req.repertoire_uuid), official_rep) if req.repertoire_uuid else official_rep

    if not target_rep:
        raise HTTPException(status_code=404, detail="Repertorio Ufficiale non trovato.")

    audited_count = 0
    incomplete_count = 0
    complete_count = 0
    medley_count = 0
    unverified_count = 0
    skipped_definitivo = 0
    updated_songs = []

    for s_uuid in target_rep.song_uuids:
        s = storage.get_song(s_uuid)
        if not s:
            continue

        # 0. Rule: Medley songs are strictly excluded and protected
        if CompletenessChecker.is_medley(s.title, s.aml_content):
            if s.completeness_status != "MEDLEY":
                s.completeness_status = "MEDLEY"
                s.completeness_ratio = 1.0
                storage.save_song(s, req.user_email, "Admin", "Contrassegno automatico Medley", preserve_timestamps=True, bump_revision=False)
            medley_count += 1
            updated_songs.append(s.to_dict())
            continue

        # Skip DEFINITIVO and already COMPLETO songs (including those with [AUTO-COMPLETATO])
        # This protects AI-completed songs and verified complete songs from automated LRCLIB ratio downgrades.
        if s.completeness_status in ("DEFINITIVO", "COMPLETO") or "[AUTO-COMPLETATO]" in (s.aml_content or ""):
            if s.completeness_status == "DEFINITIVO":
                skipped_definitivo += 1
            else:
                if s.completeness_status != "COMPLETO":
                    s.completeness_status = "COMPLETO"
                    s.completeness_ratio = 1.0
                    storage.save_song(s, req.user_email, "Admin", "Preservato stato COMPLETO (contiene sezioni AI)", preserve_timestamps=True, bump_revision=False)
                complete_count += 1
            updated_songs.append(s.to_dict())
            continue

        # 1. Run check against LRCLIB
        chk = CompletenessChecker.check_completeness(s.title, s.artist, s.aml_content)
        s.completeness_status = chk["status"]
        s.completeness_ratio = chk["completeness_ratio"]
        if chk.get("official_lyrics"):
            s.official_lyrics = chk["official_lyrics"]

        storage.save_song(s, req.user_email, "Admin", f"Audit completezza LRCLIB: {chk['status']}")
        audited_count += 1
        if chk["status"] == "INCOMPLETO":
            incomplete_count += 1
        elif chk["status"] == "COMPLETO":
            complete_count += 1
        elif chk["status"] == "NON_VERIFICATO":
            unverified_count += 1

        updated_songs.append(s.to_dict())
        time.sleep(0.12)  # Gentle rate-limit pause for LRCLIB

    audit.log(
        action="ADMIN_AUDIT_COMPLETENESS",
        entity_type="repertoire",
        entity_id=target_rep.uuid,
        user_email=req.user_email,
        user_name="Admin",
        details={
            "audited": audited_count,
            "incomplete": incomplete_count,
            "complete": complete_count,
            "medley": medley_count,
            "unverified": unverified_count
        }
    )

    return {
        "status": "success",
        "audited_count": audited_count,
        "incomplete_count": incomplete_count,
        "complete_count": complete_count,
        "medley_count": medley_count,
        "unverified_count": unverified_count,
        "skipped_definitivo": skipped_definitivo,
        "songs": updated_songs
    }


@app.post("/api/admin/repertoire/batch-complete-ai")
def admin_batch_complete_ai(req: AdminBatchCompleteAiRequest):
    """
    Completes selected incomplete songs using LLM.
    Strictly skips any MEDLEY songs and saves UNDO snapshot for each song.
    Admin only (HTTP 403 Forbidden for non-admins).
    """
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Operazione consentita solo agli utenti con ruolo Amministratore.")

    completed_list: List[str] = []
    skipped_list: List[Dict[str, str]] = []

    for s_uuid in req.song_uuids:
        s = storage.get_song(s_uuid)
        if not s:
            continue

        # Rule: Medleys are NEVER autocompleted
        if CompletenessChecker.is_medley(s.title, s.aml_content):
            skipped_list.append({"uuid": s_uuid, "title": s.title, "reason": "Medley escluso categoricamente da modifiche AI."})
            continue

        if s.completeness_status == "DEFINITIVO":
            skipped_list.append({"uuid": s_uuid, "title": s.title, "reason": "Brano già contrassegnato come DEFINITIVO."})
            continue

        # Save snapshot for UNDO before modifying
        s.previous_content = s.aml_content
        s.previous_status = s.completeness_status
        s.previous_ratio = s.completeness_ratio

        off_lyrics = s.official_lyrics or CompletenessChecker.fetch_official_lyrics_lrclib(s.title, s.artist) or ""

        try:
            completed_aml, ok = CompletenessChecker.complete_song_with_llm(
                title=s.title,
                artist=s.artist,
                key=s.key_current,
                aml_content=s.aml_content,
                official_lyrics=off_lyrics
            )
            if ok:
                s.aml_content = completed_aml
                if off_lyrics:
                    s.official_lyrics = off_lyrics
                s.completeness_status = "COMPLETO"
                s.completeness_ratio = 1.0
                storage.save_song(s, req.user_email, req.user_name or "Admin", "Completamento automatico AI [AUTO-COMPLETATO]")
                completed_list.append(s.uuid)
            else:
                # If the AI checked the song and determined that no sections are missing,
                # then any previous INCOMPLETO flag was a false-positive (e.g. foreign spoken intro/duet on LRCLIB).
                # The song is validated as COMPLETO!
                if s.completeness_status == "INCOMPLETO":
                    s.completeness_status = "COMPLETO"
                    s.completeness_ratio = 1.0
                    if off_lyrics:
                        s.official_lyrics = off_lyrics
                    storage.save_song(s, req.user_email, req.user_name or "Admin", "Convalida AI: sezioni musicali già integre e complete")
                    completed_list.append(s.uuid)
                else:
                    reason = "L'AI ha confrontato il testo con LRCLIB: tutte le sezioni risultano già presenti." if off_lyrics else "Testo ufficiale non disponibile su LRCLIB e nessuna sezione mancante dedotta dall'AI."
                    skipped_list.append({"uuid": s_uuid, "title": s.title, "reason": reason})
        except Exception as e:
            skipped_list.append({"uuid": s_uuid, "title": s.title, "reason": str(e)})

    audit.log(
        action="ADMIN_BATCH_COMPLETE_AI",
        entity_type="repertoire",
        entity_id="batch",
        user_email=req.user_email,
        user_name=req.user_name or "Admin",
        details={"completed_count": len(completed_list), "skipped_count": len(skipped_list)}
    )

    return {
        "status": "success",
        "completed_count": len(completed_list),
        "skipped_count": len(skipped_list),
        "completed_uuids": completed_list,
        "completed_songs": completed_list,
        "skipped_details": skipped_list,
        "skipped_songs": skipped_list
    }


@app.post("/api/admin/repertoire/batch-finalize")
def admin_batch_finalize_songs(req: AdminBatchFinalizeRequest):
    """
    Consolidates selected songs by stripping [AUTO-COMPLETATO] tags and setting status to DEFINITIVO.
    Saves snapshot for UNDO before finalizing.
    Admin only (HTTP 403 Forbidden for non-admins).
    """
    if not is_admin_email(req.user_email):
        raise HTTPException(status_code=403, detail="Operazione consentita solo agli utenti con ruolo Amministratore.")

    finalized_list: List[str] = []

    for s_uuid in req.song_uuids:
        s = storage.get_song(s_uuid)
        if not s:
            continue

        # Save snapshot for UNDO before modifying
        s.previous_content = s.aml_content
        s.previous_status = s.completeness_status
        s.previous_ratio = s.completeness_ratio

        # Clean tags and consolidate
        s.aml_content = CompletenessChecker.clean_autocompleted_tags(s.aml_content)
        s.completeness_status = "DEFINITIVO"
        storage.save_song(s, req.user_email, req.user_name or "Admin", "Brano reso Definitivo (tag rimossi)")
        finalized_list.append(s.uuid)

    audit.log(
        action="ADMIN_BATCH_FINALIZE",
        entity_type="repertoire",
        entity_id="batch",
        user_email=req.user_email,
        user_name=req.user_name or "Admin",
        details={"finalized_count": len(finalized_list)}
    )

    return {
        "status": "success",
        "finalized_count": len(finalized_list),
        "finalized_uuids": finalized_list,
        "finalized_songs": finalized_list
    }


# -----------------------------------------------------------------------------
# 8. PWA STATIC FILES MOUNT (Serves PWA directly from FastAPI)
# -----------------------------------------------------------------------------
from fastapi.staticfiles import StaticFiles

if os.path.exists("frontend"):
    app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("api_server:app", host="0.0.0.0", port=port, reload=False)
