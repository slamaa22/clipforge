"""Twitch VOD discovery, audio/chat extraction, and segment downloading."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .vision import probe_video_info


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


_EXT_MAP_URI_RE = re.compile(r'URI="([^"]+)"')
_EXTINF_RE = re.compile(r"#EXTINF:([0-9.]+)")


def _fetch_url_bytes(url: str, timeout: float = 25.0, retries: int = 3) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ClipForge/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            if attempt + 1 == retries:
                break
    raise RuntimeError(f"Download fehlgeschlagen ({url}): {last_err}")


def parse_hls_segments(playlist_text: str, playlist_url: str) -> list[dict[str, Any]]:
    """Parse an HLS VOD playlist into timed segment descriptors (supports fMP4 #EXT-X-MAP and MPEG-TS)."""
    segments: list[dict[str, Any]] = []
    cur_map_uri: str | None = None
    cur_dur: float | None = None
    cum_t = 0.0

    for raw_line in playlist_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MAP:"):
            m = _EXT_MAP_URI_RE.search(line)
            if m:
                cur_map_uri = urllib.parse.urljoin(playlist_url, m.group(1))
        elif line.startswith("#EXTINF:"):
            m = _EXTINF_RE.match(line)
            if m:
                cur_dur = float(m.group(1))
        elif not line.startswith("#") and cur_dur is not None:
            seg_uri = urllib.parse.urljoin(playlist_url, line)
            segments.append(
                {
                    "uri": seg_uri,
                    "map_uri": cur_map_uri,
                    "start": cum_t,
                    "end": cum_t + cur_dur,
                    "duration": cur_dur,
                }
            )
            cum_t += cur_dur
            cur_dur = None

    return segments


def _select_hls_window(
    segments: list[dict[str, Any]],
    start: float,
    end: float,
    pad: float = 1.0,
) -> list[dict[str, Any]]:
    win_s = max(0.0, start - pad)
    win_e = max(win_s + 1.0, end + pad)
    selected = [s for s in segments if s["end"] > win_s and s["start"] < win_e]
    return selected


def _build_local_hls_source(
    selected: list[dict[str, Any]],
    tmp_dir: Path,
) -> tuple[Path, list[str]]:
    """Download selected HLS segments into a local container file readable by any ffmpeg version."""
    unique_maps = list(dict.fromkeys(s["map_uri"] for s in selected if s["map_uri"]))
    all_urls = unique_maps + [s["uri"] for s in selected]

    # Parallel HTTP fetch keeps 50s 1080p60 clip downloads around 1-3 seconds.
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(all_urls)))) as pool:
        futures = {u: pool.submit(_fetch_url_bytes, u) for u in all_urls}
        data_map = {u: fut.result() for u, fut in futures.items()}

    # Case 1: Classic MPEG-TS segments (no init map)
    if not unique_maps:
        local_ts = tmp_dir / "source.ts"
        with local_ts.open("wb") as fh:
            for seg in selected:
                fh.write(data_map[seg["uri"]])
        return local_ts, ["-i", str(local_ts)]

    # Case 2: Standard single-map fMP4 / CMAF (Twitch VOD default)
    if len(unique_maps) == 1:
        local_mp4 = tmp_dir / "source.mp4"
        with local_mp4.open("wb") as fh:
            fh.write(data_map[unique_maps[0]])
            for seg in selected:
                fh.write(data_map[seg["uri"]])
        return local_mp4, ["-i", str(local_mp4)]

    # Case 3: Rare multi-init discontinuity -> group by map_uri and use concat demuxer
    groups: list[list[dict[str, Any]]] = []
    for seg in selected:
        if not groups or groups[-1][0]["map_uri"] != seg["map_uri"]:
            groups.append([seg])
        else:
            groups[-1].append(seg)

    concat_list = tmp_dir / "concat.txt"
    entries: list[str] = []
    for idx, grp in enumerate(groups):
        part_path = tmp_dir / f"part_{idx}.mp4"
        m_uri = grp[0]["map_uri"]
        with part_path.open("wb") as fh:
            if m_uri:
                fh.write(data_map[m_uri])
            for seg in grp:
                fh.write(data_map[seg["uri"]])
        escaped = str(part_path).replace("'", "'\\''")
        entries.append(f"file '{escaped}'")
    concat_list.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return concat_list, ["-f", "concat", "-safe", "0", "-i", str(concat_list)]


def _validate_raw_clip(out_path: Path) -> None:
    if not out_path.exists() or out_path.stat().st_size < 10_000:
        size = out_path.stat().st_size if out_path.exists() else 0
        out_path.unlink(missing_ok=True)
        raise RuntimeError(f"Heruntergeladener Rohclip ist leer/zu klein ({size} Bytes): {out_path.name}")
    info = probe_video_info(out_path)
    if not info.get("has_video") or float(info.get("duration") or 0.0) < 1.0:
        out_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Heruntergeladener Rohclip enthält keinen gültigen Videostream ({info}): {out_path.name}"
        )


def download_clip_segment(
    stream_url: str,
    start: float,
    end: float,
    out_path: Path,
) -> Path:
    """Download a VOD clip segment reliably into a clean local MP4 (direct HLS chunk fetch + validated cut)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(1.0, end - start)

    # Fast, reliable path for Twitch CMAF/fMP4 and MPEG-TS HLS playlists (avoids FFmpeg 5.x -ss HLS bugs).
    if ".m3u8" in stream_url.lower():
        playlist_text = _fetch_url_bytes(stream_url, timeout=20.0).decode("utf-8", errors="replace")
        segments = parse_hls_segments(playlist_text, stream_url)
        selected = _select_hls_window(segments, start, end, pad=1.0)
        if not selected:
            raise RuntimeError(f"Keine HLS-Segmente für Zeitbereich {start:.1f}s–{end:.1f}s gefunden.")
        fine_seek = max(0.0, start - float(selected[0]["start"]))

        with tempfile.TemporaryDirectory(prefix="hls_seg_", dir=str(out_path.parent)) as td:
            _, input_args = _build_local_hls_source(selected, Path(td))
            cmd = [
                "ffmpeg",
                "-y",
                "-ss",
                f"{fine_seek:.3f}",
                *input_args,
                "-t",
                f"{duration:.3f}",
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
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
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                out_path.unlink(missing_ok=True)
                err = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(f"ffmpeg Segment-Schnitt fehlgeschlagen: {err[-600:] or f'exit {proc.returncode}'}")
        _validate_raw_clip(out_path)
        return out_path

    # Fallback for direct non-HLS video URLs
    pre_seek = max(0.0, start - 3.0)
    fine_seek = start - pre_seek
    cmd = [
        "ffmpeg",
        "-y",
        "-reconnect",
        "1",
        "-reconnect_streamed",
        "1",
        "-reconnect_delay_max",
        "5",
        "-ss",
        f"{pre_seek:.3f}",
        "-i",
        stream_url,
        "-ss",
        f"{fine_seek:.3f}",
        "-t",
        f"{duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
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
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        out_path.unlink(missing_ok=True)
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ffmpeg Download fehlgeschlagen: {err[-600:] or f'exit {proc.returncode}'}")
    _validate_raw_clip(out_path)
    return out_path
