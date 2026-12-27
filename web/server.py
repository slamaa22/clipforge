"""Modern FastAPI Creator Studio & Full-Autopilot Stream-to-Shorts Server."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from clipper.config import (
    CAPTION_STYLES,
    DEFAULT_CHANNEL,
    FACECAM_PRESETS,
    OUTPUT_DIR,
    SECRETS_DIR,
    UPLOADS_DIR,
    load_studio_settings,
    save_studio_settings,
)
from clipper.highlights import _ollama_base_url
from clipper.pipeline import (
    _run_autopilot_uploads,
    delete_clip,
    load_all_manifests,
    manifest_path_for,
    rerender_clip,
    run_local_stream_pipeline,
    run_vod_pipeline,
    save_manifest,
)
from clipper.twitch import list_channel_vods
from clipper.uploader import (
    build_tiktok_oauth_url,
    build_youtube_oauth_url,
    check_platform_readiness,
    disconnect_platform,
    exchange_tiktok_oauth_code,
    exchange_youtube_oauth_code,
    open_login_browser,
    save_credentials,
    test_platform_connection,
    upload_clip,
)
from clipper.vision import extract_preview_frame, probe_video_info

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="ClipForge // Viral Stream Autopilot Studio")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

ALLOWED_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts", ".m4v", ".avi"}

JOB_LOCK = threading.Lock()
JOB_STATE: dict[str, Any] = {
    "running": False,
    "stage": "idle",
    "percent": 0,
    "message": "Bereit — lade einen Stream hoch oder importiere ein Twitch VOD.",
    "error": "",
    "active_vod_id": "",
    "logs": [],
}


def _reset_job(stage: str, percent: int, message: str) -> None:
    with JOB_LOCK:
        JOB_STATE["running"] = True
        JOB_STATE["stage"] = stage
        JOB_STATE["percent"] = percent
        JOB_STATE["message"] = message
        JOB_STATE["error"] = ""
        JOB_STATE["active_vod_id"] = ""
        JOB_STATE["logs"] = [{"ts": datetime.now().strftime("%H:%M:%S"), "stage": stage, "message": message}]


def _update_job(stage: str, percent: int, message: str) -> None:
    with JOB_LOCK:
        JOB_STATE["stage"] = stage
        JOB_STATE["percent"] = max(0, min(100, int(percent)))
        JOB_STATE["message"] = message
        logs = JOB_STATE["logs"]
        if not logs or logs[-1]["message"] != message:
            logs.append({"ts": datetime.now().strftime("%H:%M:%S"), "stage": stage, "message": message})
            if len(logs) > 40:
                del logs[:-40]


def _finish_job(vod_id: str = "", message: str = "Fertig!", error: str = "") -> None:
    with JOB_LOCK:
        JOB_STATE["running"] = False
        JOB_STATE["stage"] = "error" if error else "done"
        JOB_STATE["percent"] = JOB_STATE["percent"] if error else 100
        JOB_STATE["message"] = f"Fehler: {error}" if error else message
        JOB_STATE["error"] = error
        if vod_id:
            JOB_STATE["active_vod_id"] = vod_id
        JOB_STATE["logs"].append(
            {
                "ts": datetime.now().strftime("%H:%M:%S"),
                "stage": JOB_STATE["stage"],
                "message": JOB_STATE["message"],
            }
        )


def _job_snapshot() -> dict[str, Any]:
    with JOB_LOCK:
        return {
            "running": JOB_STATE["running"],
            "stage": JOB_STATE["stage"],
            "percent": JOB_STATE["percent"],
            "message": JOB_STATE["message"],
            "error": JOB_STATE["error"],
            "active_vod_id": JOB_STATE["active_vod_id"],
            "logs": list(JOB_STATE["logs"]),
        }


class ScanRequest(BaseModel):
    vod_url: str | None = None
    channel: str | None = None
    max_clips: int | None = None
    caption_style: str | None = None
    layout_mode: str | None = None
    focus_topics: str | None = None
    autopilot: bool | None = None
    auto_platforms: list[str] | None = None
    privacy_status: str | None = None
    facecam: dict[str, int] | None = None
    facecam_enabled: bool | None = None
    retention_bar: bool | None = None


class ProcessUploadRequest(BaseModel):
    stream_id: str
    title: str | None = None
    max_clips: int | None = None
    caption_style: str | None = None
    layout_mode: str | None = None
    focus_topics: str | None = None
    autopilot: bool | None = None
    auto_platforms: list[str] | None = None
    privacy_status: str | None = None
    facecam: dict[str, int] | None = None
    facecam_enabled: bool | None = None
    retention_bar: bool | None = None


class ClipUpdateRequest(BaseModel):
    start: float | None = None
    end: float | None = None
    hook_text: str | None = None
    tiktok_caption: str | None = None
    youtube_title: str | None = None
    youtube_description: str | None = None
    instagram_caption: str | None = None
    layout: str | None = None
    caption_style: str | None = None
    facecam: dict[str, int] | None = None
    retention_bar: bool = True


class UploadRequest(BaseModel):
    platform: str
    privacy_status: str = "private"


class BatchUploadRequest(BaseModel):
    platforms: list[str] = ["tiktok", "youtube", "instagram"]
    privacy_status: str = "private"


class CredentialsRequest(BaseModel):
    upload_post_api_key: str | None = None
    upload_post_user: str | None = None
    tiktok_access_token: str | None = None
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    youtube_client_secret_json: str | None = None
    ig_user_id: str | None = None
    ig_access_token: str | None = None
    public_base_url: str | None = None


class PlatformActionRequest(BaseModel):
    platform: str


class SettingsRequest(BaseModel):
    channel: str | None = None
    creator_name: str | None = None
    autopilot_enabled: bool | None = None
    auto_platforms: list[str] | None = None
    privacy_status: str | None = None
    max_clips: int | None = None
    caption_style: str | None = None
    layout_mode: str | None = None
    facecam_enabled: bool | None = None
    facecam: dict[str, int] | None = None
    focus_topics: str | None = None
    whisper_model: str | None = None
    retention_bar: bool | None = None


def _safe_filename(name: str) -> str:
    base = Path(name or "stream.mp4").name
    stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(base).stem).strip("._") or "stream"
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        ext = ".mp4"
    return f"{stem[:80]}{ext}"


def _public_origin(request: Request) -> str:
    """Resolve external origin accurately behind Coolify/Traefik HTTPS reverse proxy."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/")


@app.get("/", response_class=HTMLResponse)
def index():
    html_path = WEB_DIR / "index.html"
    return html_path.read_text(encoding="utf-8")


@app.get("/api/health")
def api_health():
    return {"ok": True, "service": "clipforge"}


@app.get("/api/status")
def api_status():
    return {
        "scan": _job_snapshot(),
        "platforms": check_platform_readiness(),
        "settings": load_studio_settings(),
        "presets": {
            "facecam": FACECAM_PRESETS,
            "captions": CAPTION_STYLES,
        },
        "ollama_ready": bool(_ollama_base_url()),
        "manifests": load_all_manifests(),
    }


@app.get("/api/settings")
def api_get_settings():
    return {"settings": load_studio_settings()}


@app.post("/api/settings")
def api_save_settings(req: SettingsRequest):
    updated = save_studio_settings(req.model_dump(exclude_none=True))
    return {"ok": True, "settings": updated}


@app.get("/api/vods/{channel}")
def api_channel_vods(channel: str):
    try:
        clean_ch = re.sub(r"[^a-zA-Z0-9_]", "", channel.strip()) or DEFAULT_CHANNEL
        return {"vods": list_channel_vods(clean_ch, limit=8)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/upload-stream")
async def api_upload_stream(
    request: Request,
    filename: str = Query(default="stream.mp4"),
):
    """Stream raw binary video upload directly to disk (handles multi-GB streams cleanly with constant RAM)."""
    safe_name = _safe_filename(filename)
    stream_id = f"u{int(time.time())}"
    target_dir = UPLOADS_DIR / stream_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / safe_name

    total_bytes = 0
    try:
        with target_path.open("wb") as fh:
            async for chunk in request.stream():
                if chunk:
                    fh.write(chunk)
                    total_bytes += len(chunk)
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Upload abgebrochen: {exc}")

    if total_bytes < 1024:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Hochgeladene Datei ist leer oder zu klein.")

    info = probe_video_info(target_path)
    preview_path = target_dir / "preview.jpg"
    preview_at = min(15.0, max(1.0, float(info.get("duration") or 10.0) * 0.15))
    has_preview = extract_preview_frame(target_path, preview_path, at_second=preview_at) is not None

    meta = {
        "stream_id": stream_id,
        "filename": safe_name,
        "title": Path(safe_name).stem.replace("_", " "),
        "file_path": str(target_path),
        "size_bytes": total_bytes,
        "video_info": info,
        "preview_url": f"/uploads/{stream_id}/preview.jpg" if has_preview else "",
    }
    (target_dir / "upload_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, **meta}


@app.post("/api/process-upload")
def api_process_upload(req: ProcessUploadRequest):
    if _job_snapshot()["running"]:
        return {"ok": False, "message": "Eine Verarbeitung läuft bereits."}

    meta_file = UPLOADS_DIR / req.stream_id / "upload_meta.json"
    if not meta_file.exists():
        raise HTTPException(status_code=404, detail="Hochgeladener Stream nicht gefunden.")
    upload_meta = json.loads(meta_file.read_text(encoding="utf-8"))
    video_path = Path(upload_meta["file_path"])
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Video-Datei nicht mehr vorhanden.")

    settings = load_studio_settings()
    max_clips = req.max_clips if req.max_clips is not None else int(settings["max_clips"])
    caption_style = req.caption_style or settings["caption_style"]
    layout_mode = req.layout_mode or settings["layout_mode"]
    focus_topics = req.focus_topics if req.focus_topics is not None else settings["focus_topics"]
    autopilot = req.autopilot if req.autopilot is not None else bool(settings["autopilot_enabled"])
    auto_platforms = req.auto_platforms if req.auto_platforms is not None else list(settings["auto_platforms"])
    privacy_status = req.privacy_status or settings["privacy_status"]
    facecam = req.facecam if req.facecam is not None else settings["facecam"]
    facecam_enabled = req.facecam_enabled if req.facecam_enabled is not None else bool(settings["facecam_enabled"])
    retention_bar = req.retention_bar if req.retention_bar is not None else bool(settings["retention_bar"])

    _reset_job("ingest", 3, f"Starte Autopilot für '{req.title or upload_meta['title']}'...")

    def _worker():
        try:
            manifest = run_local_stream_pipeline(
                video_path=video_path,
                title=req.title or upload_meta["title"],
                stream_id=req.stream_id,
                channel=settings["channel"],
                creator_name=settings["creator_name"],
                max_clips=max(1, min(12, max_clips)),
                whisper_model=settings["whisper_model"],
                facecam=facecam,
                facecam_enabled=facecam_enabled,
                layout_mode=layout_mode,
                caption_style=caption_style,
                focus_topics=focus_topics,
                retention_bar=retention_bar,
                autopilot=autopilot,
                auto_platforms=auto_platforms,
                privacy_status=privacy_status,
                progress_cb=_update_job,
            )
            n_clips = len(manifest.get("clips") or [])
            auto_sum = manifest.get("autopilot_summary")
            if autopilot and auto_sum and auto_sum.get("attempted"):
                msg = (
                    f"Autopilot abgeschlossen: {n_clips} Clips erstellt & "
                    f"{auto_sum['succeeded']}/{auto_sum['attempted']} Uploads erfolgreich!"
                )
            else:
                msg = f"Fertig! {n_clips} virale 9:16 Clips im Studio bereit."
            _finish_job(vod_id=manifest["vod_id"], message=msg)
        except Exception as exc:
            _finish_job(error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "message": "Stream-Autopilot gestartet."}


@app.post("/api/scan")
def api_scan(req: ScanRequest):
    if _job_snapshot()["running"]:
        return {"ok": False, "message": "Scan läuft bereits."}

    settings = load_studio_settings()
    channel = (req.channel or settings["channel"] or DEFAULT_CHANNEL).strip()
    max_clips = req.max_clips if req.max_clips is not None else int(settings["max_clips"])
    caption_style = req.caption_style or settings["caption_style"]
    layout_mode = req.layout_mode or settings["layout_mode"]
    focus_topics = req.focus_topics if req.focus_topics is not None else settings["focus_topics"]
    autopilot = req.autopilot if req.autopilot is not None else bool(settings["autopilot_enabled"])
    auto_platforms = req.auto_platforms if req.auto_platforms is not None else list(settings["auto_platforms"])
    privacy_status = req.privacy_status or settings["privacy_status"]
    facecam = req.facecam if req.facecam is not None else settings["facecam"]
    facecam_enabled = req.facecam_enabled if req.facecam_enabled is not None else bool(settings["facecam_enabled"])
    retention_bar = req.retention_bar if req.retention_bar is not None else bool(settings["retention_bar"])

    _reset_job("ingest", 2, "Starte Twitch VOD-Pipeline...")

    def _worker():
        try:
            manifest = run_vod_pipeline(
                vod_url_or_id=req.vod_url,
                channel=channel,
                creator_name=settings["creator_name"],
                max_clips=max(1, min(12, max_clips)),
                whisper_model=settings["whisper_model"],
                facecam=facecam,
                facecam_enabled=facecam_enabled,
                layout_mode=layout_mode,
                caption_style=caption_style,
                focus_topics=focus_topics,
                retention_bar=retention_bar,
                autopilot=autopilot,
                auto_platforms=auto_platforms,
                privacy_status=privacy_status,
                progress_cb=_update_job,
            )
            n_clips = len(manifest.get("clips") or [])
            auto_sum = manifest.get("autopilot_summary")
            if autopilot and auto_sum and auto_sum.get("attempted"):
                msg = (
                    f"Autopilot abgeschlossen: {n_clips} Clips erstellt & "
                    f"{auto_sum['succeeded']}/{auto_sum['attempted']} Uploads erfolgreich!"
                )
            else:
                msg = f"Fertig! {n_clips} virale 9:16 Clips im Studio bereit."
            _finish_job(vod_id=manifest["vod_id"], message=msg)
        except Exception as exc:
            _finish_job(error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "message": "Pipeline gestartet."}


@app.post("/api/clips/{vod_id}/{clip_id}/rerender")
def api_rerender(vod_id: str, clip_id: str, req: ClipUpdateRequest):
    try:
        updated = rerender_clip(
            vod_id=vod_id,
            clip_id=clip_id,
            new_start=req.start,
            new_end=req.end,
            new_hook=req.hook_text,
            new_tiktok_caption=req.tiktok_caption,
            new_youtube_title=req.youtube_title,
            new_youtube_description=req.youtube_description,
            new_instagram_caption=req.instagram_caption,
            new_layout=req.layout,
            new_caption_style=req.caption_style,
            new_facecam=req.facecam,
            retention_bar=req.retention_bar,
        )
        return {"ok": True, "clip": updated}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.delete("/api/clips/{vod_id}/{clip_id}")
def api_delete_clip(vod_id: str, clip_id: str):
    removed = delete_clip(vod_id, clip_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Clip nicht gefunden.")
    return {"ok": True}


@app.post("/api/clips/{vod_id}/{clip_id}/upload")
def api_upload(vod_id: str, clip_id: str, req: UploadRequest):
    mp = manifest_path_for(vod_id)
    if not mp.exists():
        raise HTTPException(status_code=404, detail="Manifest nicht gefunden.")
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    clip = next((c for c in manifest["clips"] if c["clip_id"] == clip_id), None)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip nicht gefunden.")

    if req.platform == "all":
        results = {}
        ok_count = 0
        for plat in ("tiktok", "youtube", "instagram"):
            res = upload_clip(plat, clip, privacy_status=req.privacy_status)
            clip.setdefault("upload_status", {})[plat] = res
            results[plat] = res
            if res.get("ok"):
                ok_count += 1
        save_manifest(vod_id, manifest)
        return {
            "ok": ok_count > 0,
            "results": results,
            "message": f"{ok_count}/3 Plattformen erfolgreich hochgeladen.",
            "error": "" if ok_count > 0 else "Keine Plattform verbunden oder Upload fehlgeschlagen.",
        }

    result = upload_clip(req.platform, clip, privacy_status=req.privacy_status)
    clip.setdefault("upload_status", {})[req.platform] = result
    save_manifest(vod_id, manifest)
    return result


@app.post("/api/manifests/{vod_id}/upload-all")
def api_upload_all(vod_id: str, req: BatchUploadRequest):
    if _job_snapshot()["running"]:
        return {"ok": False, "message": "Es läuft bereits ein Vorgang."}
    mp = manifest_path_for(vod_id)
    if not mp.exists():
        raise HTTPException(status_code=404, detail="Manifest nicht gefunden.")

    _reset_job("upload", 85, "Starte automatischen Multi-Plattform-Upload für alle Clips...")

    def _worker():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
            summary = _run_autopilot_uploads(
                vod_id=vod_id,
                manifest=manifest,
                platforms=req.platforms,
                privacy_status=req.privacy_status,
                progress_cb=_update_job,
            )
            if summary["attempted"] == 0:
                _finish_job(
                    vod_id=vod_id,
                    error="Keine der ausgewählten Plattformen ist verknüpft. Bitte verbinde zuerst deine Konten.",
                )
            else:
                _finish_job(
                    vod_id=vod_id,
                    message=f"Batch-Upload fertig: {summary['succeeded']}/{summary['attempted']} Uploads erfolgreich!",
                )
        except Exception as exc:
            _finish_job(error=str(exc))

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "message": "Batch-Upload gestartet."}


@app.post("/api/credentials")
def api_credentials(req: CredentialsRequest):
    updates: dict[str, str | None] = {}
    if req.upload_post_api_key:
        updates["UPLOAD_POST_API_KEY"] = req.upload_post_api_key
    if req.upload_post_user is not None and req.upload_post_user.strip():
        updates["UPLOAD_POST_USER"] = req.upload_post_user
    if req.tiktok_access_token:
        updates["TIKTOK_ACCESS_TOKEN"] = req.tiktok_access_token
    if req.tiktok_client_key:
        updates["TIKTOK_CLIENT_KEY"] = req.tiktok_client_key
    if req.tiktok_client_secret:
        updates["TIKTOK_CLIENT_SECRET"] = req.tiktok_client_secret
    if req.ig_user_id:
        updates["IG_USER_ID"] = req.ig_user_id
    if req.ig_access_token:
        updates["IG_ACCESS_TOKEN"] = req.ig_access_token
    if req.public_base_url is not None and req.public_base_url.strip():
        updates["PUBLIC_BASE_URL"] = req.public_base_url.rstrip("/")

    if updates:
        save_credentials(updates)

    if req.youtube_client_secret_json and req.youtube_client_secret_json.strip():
        raw_json = req.youtube_client_secret_json.strip()
        try:
            json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Ungültiges JSON für YouTube client_secret.json: {exc}")
        SECRETS_DIR.mkdir(parents=True, exist_ok=True)
        (SECRETS_DIR / "client_secret.json").write_text(raw_json, encoding="utf-8")

    return {"ok": True, "platforms": check_platform_readiness()}


@app.post("/api/credentials/test")
def api_test_credentials(req: PlatformActionRequest):
    return test_platform_connection(req.platform)


@app.post("/api/credentials/disconnect")
def api_disconnect_credentials(req: PlatformActionRequest):
    platforms = disconnect_platform(req.platform)
    return {"ok": True, "platforms": platforms}


@app.get("/api/oauth/youtube/start")
def api_youtube_oauth_start(request: Request):
    redirect_uri = _public_origin(request) + "/api/oauth/youtube/callback"
    try:
        auth_url = build_youtube_oauth_url(redirect_uri)
        return {"ok": True, "auth_url": auth_url, "redirect_uri": redirect_uri}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/oauth/youtube/callback")
def api_youtube_oauth_callback(request: Request, code: str = "", error: str = ""):
    if error or not code:
        return RedirectResponse(url=f"/?tab=accounts&oauth_error=youtube:{error or 'abgebrochen'}")
    redirect_uri = _public_origin(request) + "/api/oauth/youtube/callback"
    try:
        exchange_youtube_oauth_code(code, redirect_uri)
        return RedirectResponse(url="/?tab=accounts&oauth_ok=youtube")
    except Exception as exc:
        return RedirectResponse(url=f"/?tab=accounts&oauth_error=youtube:{exc}")


@app.get("/api/oauth/tiktok/start")
def api_tiktok_oauth_start(request: Request):
    redirect_uri = _public_origin(request) + "/api/oauth/tiktok/callback"
    try:
        auth_url = build_tiktok_oauth_url(redirect_uri)
        return {"ok": True, "auth_url": auth_url, "redirect_uri": redirect_uri}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/oauth/tiktok/callback")
def api_tiktok_oauth_callback(request: Request, code: str = "", error: str = ""):
    if error or not code:
        return RedirectResponse(url=f"/?tab=accounts&oauth_error=tiktok:{error or 'abgebrochen'}")
    redirect_uri = _public_origin(request) + "/api/oauth/tiktok/callback"
    try:
        exchange_tiktok_oauth_code(code, redirect_uri)
        return RedirectResponse(url="/?tab=accounts&oauth_ok=tiktok")
    except Exception as exc:
        return RedirectResponse(url=f"/?tab=accounts&oauth_error=tiktok:{exc}")


@app.post("/api/connect-accounts")
def api_connect_accounts():
    try:
        import os

        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return {
                "ok": False,
                "message": "Headless-Server erkannt: Verbinde deine Konten direkt im Tab 'Konten verknüpfen'.",
            }
        threading.Thread(target=open_login_browser, daemon=True).start()
        return {"ok": True, "message": "Browser-Fenster wird geöffnet."}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


@app.get("/media/{vod_dir}/{sub}/{filename}")
def serve_media(vod_dir: str, sub: str, filename: str):
    if sub not in {"clips", "thumbs", "raw"}:
        raise HTTPException(status_code=403, detail="Forbidden")
    target = (OUTPUT_DIR / vod_dir / sub / filename).resolve()
    if not str(target).startswith(str(OUTPUT_DIR.resolve())) or not target.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)


@app.get("/uploads/{stream_id}/{filename}")
def serve_upload_asset(stream_id: str, filename: str):
    if not filename.endswith((".jpg", ".jpeg", ".png")):
        raise HTTPException(status_code=403, detail="Forbidden")
    target = (UPLOADS_DIR / stream_id / filename).resolve()
    if not str(target).startswith(str(UPLOADS_DIR.resolve())) or not target.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(target)
