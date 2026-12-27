"""Twitch VOD discovery, audio/chat extraction, and segment downloading."""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


TWITCH_GQL_URL = "https://gql.twitch.tv/gql"
TWITCH_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
CHAT_QUERY_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


@dataclass
class VodInfo:
    vod_id: str
    url: str
    title: str
    uploader: str
    duration: float
    upload_date: str
    width: int
    height: int
    fps: float


def _yt_dlp_bin() -> str:
    venv_bin = Path(sys.executable).parent / "yt-dlp"
    return str(venv_bin) if venv_bin.exists() else "yt-dlp"


def list_channel_vods(channel: str, limit: int = 10) -> list[dict[str, Any]]:
    url = f"https://www.twitch.tv/{channel}/videos"
    cmd = [
        _yt_dlp_bin(),
        "--flat-playlist",
        "--dump-json",
        "--playlist-end",
        str(limit),
        url,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    vods = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        vods.append(
            {
                "id": item.get("id", ""),
                "title": item.get("title", ""),
                "duration": item.get("duration") or 0,
                "url": item.get("url") or f"https://www.twitch.tv/videos/{item.get('id', '').lstrip('v')}",
            }
        )
    return vods


def get_vod_metadata(vod_url_or_id: str) -> VodInfo:
    url = (
        vod_url_or_id
        if vod_url_or_id.startswith("http")
        else f"https://www.twitch.tv/videos/{vod_url_or_id.lstrip('v')}"
    )
    cmd = [_yt_dlp_bin(), "-J", url]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    d = json.loads(proc.stdout)
    vid = str(d.get("id", "")).lstrip("v")
    return VodInfo(
        vod_id=vid,
        url=url,
        title=d.get("title") or f"Twitch VOD {vid}",
        uploader=d.get("uploader") or "Streamer",
        duration=float(d.get("duration") or 0),
        upload_date=str(d.get("upload_date") or ""),
        width=int(d.get("width") or 1920),
        height=int(d.get("height") or 1080),
        fps=float(d.get("fps") or 60.0),
    )


def get_stream_url(vod_url: str, fmt: str = "1080p60/720p60/best") -> str:
    cmd = [_yt_dlp_bin(), "-g", "-f", fmt, vod_url]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return proc.stdout.strip().splitlines()[0]


def download_audio(vod_url: str, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and out_path.stat().st_size > 100_000:
        return out_path
    tmpl = str(out_path.with_suffix("")) + ".%(ext)s"
    cmd = [
        _yt_dlp_bin(),
        "-N",
        "16",
        "-f",
        "Audio_Only/bestaudio",
        "-o",
        tmpl,
        vod_url,
    ]
    subprocess.run(cmd, check=True)
    if out_path.exists():
        return out_path
    for cand in out_path.parent.glob(out_path.stem + ".*"):
        if cand.suffix in {".mp4", ".m4a", ".opus", ".webm"}:
            return cand
    raise FileNotFoundError(f"Audio download missing near {out_path}")


def download_chat(vod_id: str, out_path: Path, max_pages: int = 250) -> list[dict[str, Any]]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        return json.loads(out_path.read_text(encoding="utf-8"))

    clean_id = vod_id.lstrip("v")
    messages: list[dict[str, Any]] = []
    cursor: str | None = None

    for _ in range(max_pages):
        variables: dict[str, Any] = {"videoID": clean_id}
        if cursor:
            variables["cursor"] = cursor
        else:
            variables["contentOffsetSeconds"] = 0

        payload = [
            {
                "operationName": "VideoCommentsByOffsetOrCursor",
                "variables": variables,
                "extensions": {
                    "persistedQuery": {"version": 1, "sha256Hash": CHAT_QUERY_HASH}
                },
            }
        ]
        req = urllib.request.Request(
            TWITCH_GQL_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Client-Id": TWITCH_CLIENT_ID,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            break

        video = (data[0].get("data") or {}).get("video") or {}
        comments = video.get("comments") or {}
        edges = comments.get("edges") or []
        for edge in edges:
            node = edge.get("node") or {}
            msg = node.get("message") or {}
            messages.append(
                {
                    "offset": float(node.get("contentOffsetSeconds") or 0),
                    "user": (node.get("commenter") or {}).get("displayName") or "",
                    "text": "".join(
                        frag.get("text", "") for frag in (msg.get("fragments") or [])
                    ),
                }
            )
        if not (comments.get("pageInfo") or {}).get("hasNextPage") or not edges:
            break
        cursor = edges[-1].get("cursor")
        if not cursor:
            break

    out_path.write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")
    return messages


def download_clip_segment(
    stream_url: str,
    start: float,
    end: float,
    out_path: Path,
) -> Path:
    """Fast-seek HLS segment extraction at native 1080p60 into a clean local MP4."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(1.0, end - start)
    pre_seek = max(0.0, start - 3.0)
    fine_seek = start - pre_seek
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{pre_seek:.3f}",
        "-i",
        stream_url,
        "-ss",
        f"{fine_seek:.3f}",
        "-t",
        f"{duration:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "16",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(out_path),
        "-loglevel",
        "error",
    ]
    subprocess.run(cmd, check=True)
    return out_path
