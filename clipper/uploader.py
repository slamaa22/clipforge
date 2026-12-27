"""Multi-platform account linking (OAuth 2.0 / API / Upload-Post) & automated publisher for TikTok, YouTube Shorts & Instagram Reels."""
from __future__ import annotations

import json
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from .config import BROWSER_PROFILE_DIR, OUTPUT_DIR, SECRETS_DIR

YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
TIKTOK_SCOPES = "user.info.basic,video.upload,video.publish"


def _load_env_secrets() -> dict[str, str]:
    """Load optional credentials from secrets/accounts.env if present."""
    env_file = SECRETS_DIR / "accounts.env"
    data = dict(os.environ)
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def save_credentials(updates: dict[str, str | None]) -> None:
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    existing: dict[str, str] = {}
    env_file = SECRETS_DIR / "accounts.env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                existing[k.strip()] = v.strip()
    for k, v in updates.items():
        if v is None:
            continue
        if v.strip():
            existing[k.strip()] = v.strip()
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in existing.items()) + ("\n" if existing else ""),
        encoding="utf-8",
    )


def remove_credentials(keys: list[str]) -> None:
    env_file = SECRETS_DIR / "accounts.env"
    if not env_file.exists():
        return
    existing: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip() not in keys:
                existing[k.strip()] = v.strip()
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in existing.items()) + ("\n" if existing else ""),
        encoding="utf-8",
    )


def disconnect_platform(platform: str) -> dict[str, Any]:
    """Disconnect a linked platform or hub and clean stored tokens."""
    p = platform.lower().strip()
    if p == "upload_post":
        remove_credentials(["UPLOAD_POST_API_KEY", "UPLOAD_POST_USER"])
    elif p == "youtube":
        for fname in ("youtube_token.json", "client_secret.json"):
            fp = SECRETS_DIR / fname
            if fp.exists():
                fp.unlink()
    elif p == "tiktok":
        remove_credentials(["TIKTOK_ACCESS_TOKEN", "TIKTOK_REFRESH_TOKEN", "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"])
    elif p == "instagram":
        remove_credentials(["IG_ACCESS_TOKEN", "IG_USER_ID", "PUBLIC_BASE_URL"])
    return check_platform_readiness()


def check_platform_readiness() -> dict[str, Any]:
    """Inspect all connected upload providers and return safe, UI-ready status metadata."""
    env = _load_env_secrets()
    yt_oauth = (SECRETS_DIR / "youtube_token.json").exists()
    yt_secret = (SECRETS_DIR / "client_secret.json").exists()
    tiktok_token = bool(env.get("TIKTOK_ACCESS_TOKEN"))
    tiktok_oauth_app = bool(env.get("TIKTOK_CLIENT_KEY") and env.get("TIKTOK_CLIENT_SECRET"))
    ig_token = bool(env.get("IG_ACCESS_TOKEN") and env.get("IG_USER_ID"))
    public_base_url = env.get("PUBLIC_BASE_URL", "").strip()
    upload_post = bool(env.get("UPLOAD_POST_API_KEY") and env.get("UPLOAD_POST_USER"))
    upload_post_user = env.get("UPLOAD_POST_USER", "").strip()
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    browser_ready = BROWSER_PROFILE_DIR.exists() and any(BROWSER_PROFILE_DIR.iterdir())

    yt_ready = yt_oauth or upload_post
    tt_ready = tiktok_token or upload_post
    ig_ready = upload_post or (ig_token and bool(public_base_url))

    return {
        "youtube": {
            "connected": yt_ready,
            "api_ready": yt_oauth or yt_secret or upload_post,
            "oauth_configured": yt_secret,
            "oauth_authorized": yt_oauth,
            "browser_ready": browser_ready and has_display,
            "provider": "youtube_oauth" if yt_oauth else ("upload_post" if upload_post else ("oauth_pending" if yt_secret else "none")),
            "mode": "api" if (yt_oauth or yt_secret or upload_post) else ("browser" if (browser_ready and has_display) else "ready_for_setup"),
            "label": "Google OAuth verbunden" if yt_oauth else (f"Upload-Post ({upload_post_user})" if upload_post else ("Client-Secret bereit (Login offen)" if yt_secret else "Nicht verknüpft")),
        },
        "tiktok": {
            "connected": tt_ready,
            "api_ready": tiktok_token or upload_post,
            "oauth_configured": tiktok_oauth_app,
            "browser_ready": browser_ready and has_display,
            "provider": "tiktok_api" if tiktok_token else ("upload_post" if upload_post else "none"),
            "mode": "api" if (tiktok_token or upload_post) else ("browser" if (browser_ready and has_display) else "ready_for_setup"),
            "label": "TikTok API verbunden" if tiktok_token else (f"Upload-Post ({upload_post_user})" if upload_post else ("OAuth App bereit" if tiktok_oauth_app else "Nicht verknüpft")),
        },
        "instagram": {
            "connected": ig_ready,
            "api_ready": ig_token or upload_post,
            "has_meta_token": ig_token,
            "has_public_url": bool(public_base_url),
            "browser_ready": browser_ready and has_display,
            "provider": "upload_post" if upload_post else ("meta_graph" if ig_token else "none"),
            "mode": "api" if (ig_token or upload_post) else ("browser" if (browser_ready and has_display) else "ready_for_setup"),
            "label": f"Upload-Post ({upload_post_user})" if upload_post else ("Meta Graph API verbunden" if ig_ready else ("Meta Token gespeichert (Public URL fehlt)" if ig_token else "Nicht verknüpft")),
        },
        "upload_post": {
            "connected": upload_post,
            "user": upload_post_user,
        },
        "public_base_url": public_base_url,
    }


def build_youtube_oauth_url(redirect_uri: str) -> str:
    """Generate Google OAuth 2.0 consent URL for web-based YouTube Shorts linking."""
    from google_auth_oauthlib.flow import Flow

    client_secret_path = SECRETS_DIR / "client_secret.json"
    if not client_secret_path.exists():
        raise FileNotFoundError("Bitte zuerst die Google client_secret.json im YouTube-Bereich speichern.")
    flow = Flow.from_client_secrets_file(
        str(client_secret_path),
        scopes=YOUTUBE_SCOPES,
        redirect_uri=redirect_uri,
    )
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    return auth_url


def exchange_youtube_oauth_code(code: str, redirect_uri: str) -> dict[str, Any]:
    """Exchange Google OAuth callback code for persistent refreshable YouTube credentials."""
    from google_auth_oauthlib.flow import Flow

    client_secret_path = SECRETS_DIR / "client_secret.json"
    if not client_secret_path.exists():
        raise FileNotFoundError("client_secret.json fehlt.")
    flow = Flow.from_client_secrets_file(
        str(client_secret_path),
        scopes=YOUTUBE_SCOPES,
        redirect_uri=redirect_uri,
    )
    flow.fetch_token(code=code)
    creds = flow.credentials
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    (SECRETS_DIR / "youtube_token.json").write_text(creds.to_json(), encoding="utf-8")
    return {"ok": True, "message": "YouTube-Kanal erfolgreich per OAuth 2.0 verknüpft!"}


def build_tiktok_oauth_url(redirect_uri: str, state: str = "clipforge") -> str:
    """Generate TikTok OAuth v2 authorization URL."""
    env = _load_env_secrets()
    client_key = env.get("TIKTOK_CLIENT_KEY", "").strip()
    if not client_key:
        raise ValueError("Bitte zuerst TIKTOK_CLIENT_KEY & TIKTOK_CLIENT_SECRET speichern (oder direkt Access Token nutzen).")
    params = urllib.parse.urlencode(
        {
            "client_key": client_key,
            "scope": TIKTOK_SCOPES,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    return f"https://www.tiktok.com/v2/auth/authorize/?{params}"


def exchange_tiktok_oauth_code(code: str, redirect_uri: str) -> dict[str, Any]:
    """Exchange TikTok OAuth callback code for access & refresh tokens."""
    env = _load_env_secrets()
    client_key = env.get("TIKTOK_CLIENT_KEY", "").strip()
    client_secret = env.get("TIKTOK_CLIENT_SECRET", "").strip()
    if not client_key or not client_secret:
        raise ValueError("TIKTOK_CLIENT_KEY oder TIKTOK_CLIENT_SECRET fehlt.")
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            "https://open.tiktokapis.com/v2/oauth/token/",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": client_key,
                "client_secret": client_secret,
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
        )
        data = resp.json()
    access_token = data.get("access_token") or (data.get("data") or {}).get("access_token")
    refresh_token = data.get("refresh_token") or (data.get("data") or {}).get("refresh_token")
    if not access_token:
        raise RuntimeError(f"TikTok OAuth Token-Fehler: {data}")
    save_credentials({"TIKTOK_ACCESS_TOKEN": access_token, "TIKTOK_REFRESH_TOKEN": refresh_token or ""})
    return {"ok": True, "message": "TikTok-Konto erfolgreich per OAuth verknüpft!"}


def test_platform_connection(platform: str) -> dict[str, Any]:
    """Run a live non-destructive verification check against the configured API."""
    env = _load_env_secrets()
    p = platform.lower().strip()

    if p == "upload_post":
        api_key = env.get("UPLOAD_POST_API_KEY", "").strip()
        user = env.get("UPLOAD_POST_USER", "").strip()
        if not api_key or not user:
            return {"ok": False, "message": "API Key oder Profil-Name fehlt."}
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    "https://api.upload-post.com/api/uploadposts/users",
                    headers={"Authorization": f"Apikey {api_key}"},
                )
            if resp.status_code < 400:
                return {"ok": True, "message": f"Upload-Post API erreichbar & authentifiziert (Profil: {user})."}
            return {"ok": False, "message": f"Upload-Post Antwort ({resp.status_code}): {resp.text[:180]}"}
        except Exception as exc:
            return {"ok": False, "message": f"Verbindungsfehler: {exc}"}

    if p == "youtube":
        token_path = SECRETS_DIR / "youtube_token.json"
        if not token_path.exists():
            return {"ok": False, "message": "Noch kein YouTube OAuth Token vorhanden. Klicke auf 'Mit Google verbinden'."}
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_file(str(token_path), YOUTUBE_SCOPES)
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                token_path.write_text(creds.to_json(), encoding="utf-8")
            return {"ok": bool(creds.valid), "message": "YouTube OAuth Token ist gültig & uploadbereit!"}
        except Exception as exc:
            return {"ok": False, "message": f"YouTube Token ungültig: {exc}"}

    if p == "tiktok":
        token = env.get("TIKTOK_ACCESS_TOKEN", "").strip()
        if not token:
            return {"ok": False, "message": "Kein TIKTOK_ACCESS_TOKEN hinterlegt."}
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    "https://open.tiktokapis.com/v2/user/info/?fields=display_name,avatar_url",
                    headers={"Authorization": f"Bearer {token}"},
                )
            data = resp.json()
            if resp.status_code < 400 and data.get("error", {}).get("code", "ok") == "ok":
                name = ((data.get("data") or {}).get("user") or {}).get("display_name") or "TikTok Account"
                return {"ok": True, "message": f"TikTok verbunden als {name}!"}
            return {"ok": False, "message": f"TikTok API: {str(data)[:180]}"}
        except Exception as exc:
            return {"ok": False, "message": f"TikTok Fehler: {exc}"}

    if p == "instagram":
        ig_token = env.get("IG_ACCESS_TOKEN", "").strip()
        ig_user = env.get("IG_USER_ID", "").strip()
        if not ig_token or not ig_user:
            return {"ok": False, "message": "IG_USER_ID oder IG_ACCESS_TOKEN fehlt."}
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    f"https://graph.facebook.com/v21.0/{ig_user}",
                    params={"fields": "id,username", "access_token": ig_token},
                )
            data = resp.json()
            if resp.status_code < 400 and data.get("id"):
                uname = data.get("username", ig_user)
                return {"ok": True, "message": f"Instagram Business/Creator verbunden: @{uname}!"}
            return {"ok": False, "message": f"Meta Graph API: {str(data)[:180]}"}
        except Exception as exc:
            return {"ok": False, "message": f"Instagram Fehler: {exc}"}

    return {"ok": False, "message": f"Unbekannte Plattform: {platform}"}


def upload_youtube_api(
    video_path: Path,
    title: str,
    description: str,
    privacy_status: str = "private",
) -> dict[str, Any]:
    """Upload video as YouTube Short via official YouTube Data API v3."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    token_path = SECRETS_DIR / "youtube_token.json"
    client_secret_path = SECRETS_DIR / "client_secret.json"

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), YOUTUBE_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not client_secret_path.exists():
                raise FileNotFoundError(
                    "YouTube OAuth fehlt: Bitte unter 'Konten verknüpfen' client_secret.json speichern & mit Google verbinden."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), YOUTUBE_SCOPES)
            creds = flow.run_local_server(port=8766, open_browser=False)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": ["shorts", "twitch", "storytime", "gaming", "clips"],
            "categoryId": "20",
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    vid_id = response.get("id", "")
    return {
        "ok": True,
        "platform": "youtube",
        "mode": "api",
        "privacy": privacy_status,
        "video_id": vid_id,
        "url": f"https://youtube.com/shorts/{vid_id}",
        "message": f"YouTube Short hochgeladen ({privacy_status}): https://youtube.com/shorts/{vid_id}",
    }


def upload_tiktok_inbox_api(video_path: Path, access_token: str) -> dict[str, Any]:
    """Upload MP4 into TikTok Creator Inbox (appears directly as a Draft in TikTok App)."""
    file_size = video_path.stat().st_size
    init_url = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    payload = {
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": file_size,
            "chunk_size": file_size,
            "total_chunk_count": 1,
        }
    }
    with httpx.Client(timeout=120.0) as client:
        resp = client.post(init_url, headers=headers, json=payload)
        data = resp.json()
        if resp.status_code >= 400 or data.get("error", {}).get("code", "ok") != "ok":
            return {"ok": False, "platform": "tiktok", "error": f"TikTok API Fehler: {data}"}
        upload_url = data["data"]["upload_url"]
        publish_id = data["data"].get("publish_id", "")

        video_bytes = video_path.read_bytes()
        put_headers = {
            "Content-Range": f"bytes 0-{file_size - 1}/{file_size}",
            "Content-Type": "video/mp4",
        }
        put_resp = client.put(upload_url, headers=put_headers, content=video_bytes)
        if put_resp.status_code >= 400:
            return {"ok": False, "platform": "tiktok", "error": f"TikTok Upload fehlgeschlagen: {put_resp.text}"}

    return {
        "ok": True,
        "platform": "tiktok",
        "mode": "api_inbox_draft",
        "publish_id": publish_id,
        "message": "Clip als Entwurf in deinen TikTok-Posteingang geladen!",
    }


def upload_instagram_reels_api(
    caption: str,
    ig_user_id: str,
    ig_access_token: str,
    public_video_url: str,
) -> dict[str, Any]:
    """Publish a 9:16 video directly to Instagram Reels via official Meta Graph API v21.0."""
    base = "https://graph.facebook.com/v21.0"
    with httpx.Client(timeout=60.0) as client:
        create_resp = client.post(
            f"{base}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "video_url": public_video_url,
                "caption": caption[:2200],
                "share_to_feed": "true",
                "access_token": ig_access_token,
            },
        )
        create_data = create_resp.json()
        container_id = create_data.get("id")
        if create_resp.status_code >= 400 or not container_id:
            return {"ok": False, "platform": "instagram", "error": f"Instagram Container Fehler: {create_data}"}

        # Poll container processing status up to ~90s
        for _ in range(30):
            st_resp = client.get(
                f"{base}/{container_id}",
                params={"fields": "status_code,status", "access_token": ig_access_token},
            )
            st_data = st_resp.json()
            code = st_data.get("status_code", "")
            if code == "FINISHED":
                break
            if code in {"ERROR", "EXPIRED"}:
                return {"ok": False, "platform": "instagram", "error": f"Instagram Verarbeitung fehlgeschlagen: {st_data}"}
            time.sleep(3)

        pub_resp = client.post(
            f"{base}/{ig_user_id}/media_publish",
            data={"creation_id": container_id, "access_token": ig_access_token},
        )
        pub_data = pub_resp.json()
        if pub_resp.status_code >= 400 or not pub_data.get("id"):
            return {"ok": False, "platform": "instagram", "error": f"Instagram Publish Fehler: {pub_data}"}

    media_id = pub_data["id"]
    return {
        "ok": True,
        "platform": "instagram",
        "mode": "meta_graph_api",
        "media_id": media_id,
        "message": f"Instagram Reel erfolgreich veröffentlicht (ID: {media_id})!",
    }


def upload_via_upload_post(
    platform: str,
    video_path: Path,
    title: str,
    caption: str,
    api_key: str,
    user_id: str,
    privacy_status: str = "private",
) -> dict[str, Any]:
    """Universal multi-platform uploader (Upload-Post API) supporting TikTok, YouTube Shorts, Instagram Reels."""
    url = "https://api.upload-post.com/api/upload"
    headers = {"Authorization": f"Apikey {api_key}"}
    with video_path.open("rb") as fh:
        files = {"video": (video_path.name, fh, "video/mp4")}
        data: dict[str, Any] = {
            "user": user_id,
            "platform[]": platform,
            "title": (title or caption)[:100],
            "description": caption,
        }
        if platform == "youtube":
            data["privacyStatus"] = privacy_status
        elif platform == "tiktok" and privacy_status == "private":
            data["privacy_level"] = "SELF_ONLY"
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, headers=headers, data=data, files=files)
    if resp.status_code >= 400:
        return {"ok": False, "platform": platform, "error": f"Upload-Post Fehler: {resp.text[:300]}"}
    try:
        body = resp.json()
    except Exception:
        body = {}
    return {
        "ok": True,
        "platform": platform,
        "mode": "upload_post_api",
        "privacy": privacy_status,
        "response": body,
        "message": f"Erfolgreich an {platform.upper()} übermittelt ({privacy_status})!",
    }


def open_login_browser() -> str:
    """Open a persistent Chromium window when a desktop display is available."""
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise RuntimeError(
            "Kein Desktop-Display (DISPLAY/WAYLAND) aktiv. Verbinde deine Konten direkt im Tab 'Konten verknüpfen'."
        )
    from playwright.sync_api import sync_playwright

    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 860},
            args=["--disable-blink-features=AutomationControlled"],
        )
        urls = [
            "https://www.tiktok.com/tiktokstudio/upload",
            "https://studio.youtube.com/",
            "https://www.instagram.com/",
        ]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(urls[0])
        for u in urls[1:]:
            tab = ctx.new_page()
            tab.goto(u)
        ctx.wait_for_event("close", timeout=600_000)
    return "Browser-Session gespeichert."


def _build_public_media_url(video_path: Path, public_base_url: str) -> str | None:
    if not public_base_url:
        return None
    try:
        rel = video_path.resolve().relative_to(OUTPUT_DIR.resolve())
        parts = rel.parts
        if len(parts) == 3:
            return f"{public_base_url.rstrip('/')}/media/{parts[0]}/{parts[1]}/{parts[2]}"
    except Exception:
        return None
    return None


def upload_clip(
    platform: str,
    clip_data: dict[str, Any],
    privacy_status: str = "private",
) -> dict[str, Any]:
    """Dispatch upload for a clip to YouTube Shorts, TikTok, or Instagram Reels."""
    video_path = Path(clip_data["rendered_path"])
    if not video_path.exists():
        return {"ok": False, "platform": platform, "error": "Gerendertes Video nicht gefunden."}

    env = _load_env_secrets()

    if env.get("UPLOAD_POST_API_KEY") and env.get("UPLOAD_POST_USER"):
        cap_map = {
            "tiktok": clip_data.get("tiktok_caption", ""),
            "youtube": clip_data.get("youtube_description", ""),
            "instagram": clip_data.get("instagram_caption", ""),
        }
        return upload_via_upload_post(
            platform=platform,
            video_path=video_path,
            title=clip_data.get("youtube_title", clip_data.get("hook_text", "Highlight")),
            caption=cap_map.get(platform, ""),
            api_key=env["UPLOAD_POST_API_KEY"],
            user_id=env["UPLOAD_POST_USER"],
            privacy_status=privacy_status,
        )

    if platform == "youtube":
        if (SECRETS_DIR / "youtube_token.json").exists() or (SECRETS_DIR / "client_secret.json").exists():
            try:
                return upload_youtube_api(
                    video_path=video_path,
                    title=clip_data.get("youtube_title", "Twitch Highlight #shorts"),
                    description=clip_data.get("youtube_description", ""),
                    privacy_status=privacy_status,
                )
            except Exception as exc:
                return {"ok": False, "platform": "youtube", "error": str(exc)}
        return {
            "ok": False,
            "platform": "youtube",
            "error": "YouTube noch nicht verknüpft. Öffne 'Konten verknüpfen' für 1-Klick Google OAuth oder Upload-Post.",
        }

    if platform == "tiktok":
        if env.get("TIKTOK_ACCESS_TOKEN"):
            return upload_tiktok_inbox_api(video_path, env["TIKTOK_ACCESS_TOKEN"])
        return {
            "ok": False,
            "platform": "tiktok",
            "error": "TikTok noch nicht verknüpft. Öffne 'Konten verknüpfen' für TikTok API oder Upload-Post.",
        }

    if platform == "instagram":
        ig_token = env.get("IG_ACCESS_TOKEN", "").strip()
        ig_user = env.get("IG_USER_ID", "").strip()
        pub_base = env.get("PUBLIC_BASE_URL", "").strip()
        if ig_token and ig_user:
            pub_url = _build_public_media_url(video_path, pub_base)
            if not pub_url:
                return {
                    "ok": False,
                    "platform": "instagram",
                    "error": "Für direkte Instagram Graph API wird eine öffentliche Domain/Tunnel-URL (PUBLIC_BASE_URL) benötigt — oder nutze Upload-Post.",
                }
            return upload_instagram_reels_api(
                caption=clip_data.get("instagram_caption", ""),
                ig_user_id=ig_user,
                ig_access_token=ig_token,
                public_video_url=pub_url,
            )
        return {
            "ok": False,
            "platform": "instagram",
            "error": "Instagram noch nicht verknüpft. Öffne 'Konten verknüpfen' für Upload-Post oder Meta Graph API.",
        }

    return {"ok": False, "platform": platform, "error": f"Unbekannte Plattform: {platform}"}
