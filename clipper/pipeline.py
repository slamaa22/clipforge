"""End-to-end Stream Upload & Twitch VOD -> Viral 9:16 Clips + Autopilot Multi-Platform Upload pipeline."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import (
    DEFAULT_CHANNEL,
    DEFAULT_CREATOR_NAME,
    DEFAULT_FACECAM,
    OUTPUT_DIR,
    SAMPLES_DIR,
)
from .editor import extract_thumbnail, render_vertical_clip
from .highlights import detect_highlights, load_whisper_model, transcribe_window
from .twitch import (
    download_audio,
    download_chat,
    download_clip_segment,
    get_stream_url,
    get_vod_metadata,
    list_channel_vods,
)
from .uploader import check_platform_readiness, upload_clip
from .vision import extract_preview_frame, probe_video_info


def folder_name_for(vod_id: str) -> str:
    clean = str(vod_id).strip()
    if clean.startswith(("v", "u")):
        return clean
    return f"v{clean}"


def _is_valid_video(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 10_000:
        return False
    try:
        info = probe_video_info(path)
        return bool(info.get("has_video")) and float(info.get("duration") or 0.0) >= 1.0
    except Exception:
        return False


def manifest_path_for(vod_id: str) -> Path:
    return OUTPUT_DIR / folder_name_for(vod_id) / "manifest.json"


def load_all_manifests() -> list[dict[str, Any]]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    files = list(OUTPUT_DIR.glob("*/manifest.json"))
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    results = []
    for p in files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("folder_name", p.parent.name)
            data.setdefault("source_type", "upload" if p.parent.name.startswith("u") else "twitch")
            results.append(data)
        except Exception:
            continue
    return results


def save_manifest(vod_id: str, data: dict[str, Any]) -> Path:
    mp = manifest_path_for(vod_id)
    mp.parent.mkdir(parents=True, exist_ok=True)
    data.setdefault("folder_name", mp.parent.name)
    mp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return mp


def extract_local_audio(video_path: Path, out_audio_path: Path) -> Path:
    """Extract clean mono 16kHz/AAC audio track from an uploaded stream file for fast Whisper scanning."""
    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    if out_audio_path.exists() and out_audio_path.stat().st_size > 10_000:
        return out_audio_path
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        str(out_audio_path),
        "-loglevel",
        "error",
    ]
    subprocess.run(cmd, check=True)
    return out_audio_path


def extract_local_clip_segment(
    video_path: Path,
    start: float,
    end: float,
    out_path: Path,
) -> Path:
    """Fast-seek exact segment cut from a local uploaded stream file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(1.0, end - start)
    pre_seek = max(0.0, start - 2.0)
    fine_seek = start - pre_seek
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{pre_seek:.3f}",
        "-i",
        str(video_path),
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


def _run_autopilot_uploads(
    vod_id: str,
    manifest: dict[str, Any],
    platforms: list[str],
    privacy_status: str = "private",
    progress_cb: Callable[[str, int, str], None] | None = None,
) -> dict[str, Any]:
    """Automatically upload all clips in manifest to all selected & connected platforms."""
    readiness = check_platform_readiness()
    active_platforms = [
        p for p in platforms if p in {"tiktok", "youtube", "instagram"} and readiness.get(p, {}).get("connected")
    ]
    clips = manifest.get("clips") or []
    summary = {"attempted": 0, "succeeded": 0, "failed": 0, "skipped_platforms": [p for p in platforms if p not in active_platforms]}

    if not active_platforms or not clips:
        if progress_cb:
            if not active_platforms:
                progress_cb("upload", 98, "Autopilot: Keine verbundenen Konten aktiv — Clips bereit im Studio!")
            else:
                progress_cb("upload", 98, "Keine Clips zum Hochladen vorhanden.")
        return summary

    total_ops = len(clips) * len(active_platforms)
    done = 0
    for clip in clips:
        for plat in active_platforms:
            done += 1
            pct = 86 + int(13 * (done / max(1, total_ops)))
            if progress_cb:
                progress_cb(
                    "upload",
                    pct,
                    f"Autopilot lädt Clip '{clip['hook_text'][:28]}' auf {plat.upper()} hoch ({done}/{total_ops})...",
                )
            res = upload_clip(plat, clip, privacy_status=privacy_status)
            clip.setdefault("upload_status", {})[plat] = res
            summary["attempted"] += 1
            if res.get("ok"):
                summary["succeeded"] += 1
            else:
                summary["failed"] += 1
        save_manifest(vod_id, manifest)
    return summary


def run_local_stream_pipeline(
    video_path: Path,
    title: str | None = None,
    stream_id: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    creator_name: str = DEFAULT_CREATOR_NAME,
    max_clips: int = 5,
    scan_candidates: int = 30,
    whisper_model: str = "small",
    facecam: dict[str, int] | None = None,
    facecam_enabled: bool = True,
    layout_mode: str = "auto",
    caption_style: str = "hormozi",
    focus_topics: str = "",
    retention_bar: bool = True,
    autopilot: bool = False,
    auto_platforms: list[str] | None = None,
    privacy_status: str = "private",
    progress_cb: Callable[[str, int, str], None] | None = None,
) -> dict[str, Any]:
    """Process an uploaded local stream video end-to-end into viral 9:16 clips + optional autopilot upload."""
    video_path = Path(video_path).resolve()
    if not video_path.exists():
        raise FileNotFoundError(f"Hochgeladene Stream-Datei nicht gefunden: {video_path}")

    sid = stream_id or f"u{int(time.time())}"
    if not sid.startswith("u"):
        sid = f"u{sid}"

    vod_dir = OUTPUT_DIR / sid
    raw_dir = vod_dir / "raw"
    final_dir = vod_dir / "clips"
    thumbs_dir = vod_dir / "thumbs"
    vod_dir.mkdir(parents=True, exist_ok=True)

    if progress_cb:
        progress_cb("ingest", 6, "Analysiere hochgeladene Stream-Datei (Auflösung, Länge, Audio)...")

    info = probe_video_info(video_path)
    duration = float(info.get("duration") or 0.0)
    if duration < 5.0:
        raise RuntimeError("Das hochgeladene Video ist kürzer als 5 Sekunden oder konnte nicht gelesen werden.")
    if not info.get("has_audio", True):
        raise RuntimeError("Das hochgeladene Video enthält keine Audiospur für die KI-Analyse.")

    preview_path = thumbs_dir / "preview_frame.jpg"
    extract_preview_frame(video_path, preview_path, at_second=min(15.0, max(1.0, duration * 0.15)))

    if progress_cb:
        progress_cb("ingest", 11, "Extrahiere Audiospur für Whisper KI...")
    audio_path = extract_local_audio(video_path, vod_dir / f"{sid}_audio.m4a")
    transcript_cache = vod_dir / f"{sid}_transcript.json"

    cam = facecam if facecam is not None else DEFAULT_FACECAM
    eff_cam = cam if facecam_enabled else {"x": 0, "y": 0, "w": 0, "h": 0}

    candidates = detect_highlights(
        vod_id=sid,
        audio_path=audio_path,
        chat_messages=[],
        stream_url=video_path,
        facecam=eff_cam,
        facecam_enabled=facecam_enabled,
        layout_mode=layout_mode,
        caption_style=caption_style,
        focus_topics=focus_topics,
        creator_name=creator_name,
        channel=channel,
        game_hint=title or "Stream",
        max_clips=max_clips,
        scan_candidates=max(scan_candidates, 30),
        whisper_model_size=whisper_model,
        transcript_cache_path=transcript_cache,
        progress_cb=progress_cb,
    )

    clips_out: list[dict[str, Any]] = []
    total_c = max(1, len(candidates))
    for idx, cand in enumerate(candidates, start=1):
        pct = 68 + int(18 * (idx / total_c))
        if progress_cb:
            progress_cb("render", pct, f"Schneide & rendere 9:16 Clip {idx}/{len(candidates)}: {cand.hook_text[:30]}...")
        raw_path = raw_dir / f"{cand.clip_id}_raw.mp4"
        extract_local_clip_segment(video_path, cand.start, cand.end, raw_path)

        final_path = final_dir / f"{cand.clip_id}_9x16.mp4"
        render_vertical_clip(
            raw_clip_path=raw_path,
            out_video_path=final_path,
            words=cand.words,
            hook_text=cand.hook_text,
            clip_duration=cand.duration,
            facecam=eff_cam,
            layout=cand.layout,
            caption_style=caption_style,
            retention_bar=retention_bar,
        )
        thumb_path = thumbs_dir / f"{cand.clip_id}.jpg"
        extract_thumbnail(final_path, thumb_path, at_second=min(2.0, cand.duration / 2))

        cand.rendered_path = str(final_path)
        cand.thumbnail_path = str(thumb_path)
        clips_out.append(cand.to_dict())

    manifest: dict[str, Any] = {
        "vod_id": sid,
        "folder_name": sid,
        "source_type": "upload",
        "source_path": str(video_path),
        "vod_url": "",
        "title": title or video_path.stem,
        "uploader": creator_name,
        "channel": channel,
        "upload_date": datetime.now().strftime("%Y%m%d"),
        "duration": duration,
        "video_info": info,
        "preview_frame": f"/media/{sid}/thumbs/preview_frame.jpg" if preview_path.exists() else "",
        "facecam": eff_cam,
        "facecam_enabled": facecam_enabled,
        "caption_style": caption_style,
        "audio_path": str(audio_path),
        "clips": clips_out,
    }
    save_manifest(sid, manifest)

    if autopilot and auto_platforms:
        auto_res = _run_autopilot_uploads(
            vod_id=sid,
            manifest=manifest,
            platforms=auto_platforms,
            privacy_status=privacy_status,
            progress_cb=progress_cb,
        )
        manifest["autopilot_summary"] = auto_res
        save_manifest(sid, manifest)

    if progress_cb:
        progress_cb("done", 100, f"Fertig! {len(clips_out)} virale Clips erstellt.")
    return manifest


def run_vod_pipeline(
    vod_url_or_id: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    creator_name: str | None = None,
    max_clips: int = 5,
    scan_candidates: int = 10,
    whisper_model: str = "small",
    facecam: dict[str, int] | None = None,
    facecam_enabled: bool = True,
    layout_mode: str = "auto",
    caption_style: str = "hormozi",
    focus_topics: str = "",
    retention_bar: bool = True,
    autopilot: bool = False,
    auto_platforms: list[str] | None = None,
    privacy_status: str = "private",
    progress_cb: Callable[[str, int, str], None] | None = None,
) -> dict[str, Any]:
    """Scan a Twitch VOD, detect top viral highlights, download 1080p60 segments, render 9:16 clips & optionally auto-upload."""
    if progress_cb:
        progress_cb("ingest", 4, f"Suche Twitch VOD für Kanal '{channel}'...")

    if not vod_url_or_id:
        vods = list_channel_vods(channel, limit=3)
        if not vods:
            raise RuntimeError(f"Keine VODs für Twitch-Kanal '{channel}' gefunden.")
        vod_url_or_id = vods[0]["url"]

    vod = get_vod_metadata(vod_url_or_id)
    folder = folder_name_for(vod.vod_id)
    vod_dir = OUTPUT_DIR / folder
    raw_dir = vod_dir / "raw"
    final_dir = vod_dir / "clips"
    thumbs_dir = vod_dir / "thumbs"
    vod_dir.mkdir(parents=True, exist_ok=True)

    if progress_cb:
        progress_cb("ingest", 9, f"Lade Audio & Chat für '{vod.title}' ({vod.duration/60:.0f} Min)...")

    sample_audio = SAMPLES_DIR / f"v{vod.vod_id}_audio.mp4"
    audio_path = sample_audio if sample_audio.exists() else (vod_dir / f"v{vod.vod_id}_audio.mp4")
    audio_path = download_audio(vod.url, audio_path)

    sample_chat = SAMPLES_DIR / f"v{vod.vod_id}_chat.json"
    chat_path = sample_chat if sample_chat.exists() else (vod_dir / f"v{vod.vod_id}_chat.json")
    chat_messages = download_chat(vod.vod_id, chat_path)

    sample_transcript = SAMPLES_DIR / f"v{vod.vod_id}_transcript.json"
    transcript_cache = sample_transcript if sample_transcript.exists() else (vod_dir / f"v{vod.vod_id}_transcript.json")

    stream_url = get_stream_url(vod.url, fmt="1080p60/720p60/best")
    preview_path = thumbs_dir / "preview_frame.jpg"
    if not preview_path.exists():
        extract_preview_frame(stream_url, preview_path, at_second=min(180.0, max(10.0, vod.duration * 0.1)))

    cam = facecam if facecam is not None else DEFAULT_FACECAM
    eff_cam = cam if facecam_enabled else {"x": 0, "y": 0, "w": 0, "h": 0}
    eff_creator = creator_name or vod.uploader or DEFAULT_CREATOR_NAME

    candidates = detect_highlights(
        vod_id=vod.vod_id,
        audio_path=audio_path,
        chat_messages=chat_messages,
        stream_url=stream_url,
        facecam=eff_cam,
        facecam_enabled=facecam_enabled,
        layout_mode=layout_mode,
        caption_style=caption_style,
        focus_topics=focus_topics,
        creator_name=eff_creator,
        channel=channel,
        game_hint="VALORANT",
        max_clips=max_clips,
        scan_candidates=max(scan_candidates, 30),
        whisper_model_size=whisper_model,
        transcript_cache_path=transcript_cache,
        progress_cb=progress_cb,
    )

    clips_out: list[dict[str, Any]] = []
    total_c = max(1, len(candidates))
    # Refresh stream URL after long transcription so signed URLs are never stale.
    try:
        stream_url = get_stream_url(vod.url, fmt="1080p60/720p60/best")
    except Exception:
        pass
    for idx, cand in enumerate(candidates, start=1):
        pct = 68 + int(18 * (idx / total_c))
        if progress_cb:
            progress_cb("render", pct, f"Schneide & rendere 9:16 Clip {idx}/{len(candidates)}: {cand.hook_text[:30]}...")
        raw_path = raw_dir / f"{cand.clip_id}_raw.mp4"
        if not _is_valid_video(raw_path):
            raw_path.unlink(missing_ok=True)
            download_clip_segment(stream_url, cand.start, cand.end, raw_path)

        final_path = final_dir / f"{cand.clip_id}_9x16.mp4"
        render_vertical_clip(
            raw_clip_path=raw_path,
            out_video_path=final_path,
            words=cand.words,
            hook_text=cand.hook_text,
            clip_duration=cand.duration,
            facecam=eff_cam,
            layout=cand.layout,
            caption_style=caption_style,
            retention_bar=retention_bar,
        )
        thumb_path = thumbs_dir / f"{cand.clip_id}.jpg"
        extract_thumbnail(final_path, thumb_path, at_second=min(2.0, cand.duration / 2))

        cand.rendered_path = str(final_path)
        cand.thumbnail_path = str(thumb_path)
        clips_out.append(cand.to_dict())

    manifest: dict[str, Any] = {
        "vod_id": vod.vod_id,
        "folder_name": folder,
        "source_type": "twitch",
        "vod_url": vod.url,
        "title": vod.title,
        "uploader": eff_creator,
        "channel": channel,
        "upload_date": vod.upload_date,
        "duration": vod.duration,
        "preview_frame": f"/media/{folder}/thumbs/preview_frame.jpg" if preview_path.exists() else "",
        "facecam": eff_cam,
        "facecam_enabled": facecam_enabled,
        "caption_style": caption_style,
        "audio_path": str(audio_path),
        "clips": clips_out,
    }
    save_manifest(vod.vod_id, manifest)

    if autopilot and auto_platforms:
        auto_res = _run_autopilot_uploads(
            vod_id=vod.vod_id,
            manifest=manifest,
            platforms=auto_platforms,
            privacy_status=privacy_status,
            progress_cb=progress_cb,
        )
        manifest["autopilot_summary"] = auto_res
        save_manifest(vod.vod_id, manifest)

    if progress_cb:
        progress_cb("done", 100, f"Fertig! {len(clips_out)} virale Clips gespeichert.")
    return manifest


def rerender_clip(
    vod_id: str,
    clip_id: str,
    new_start: float | None = None,
    new_end: float | None = None,
    new_hook: str | None = None,
    new_tiktok_caption: str | None = None,
    new_youtube_title: str | None = None,
    new_youtube_description: str | None = None,
    new_instagram_caption: str | None = None,
    new_layout: str | None = None,
    new_caption_style: str | None = None,
    new_facecam: dict[str, int] | None = None,
    retention_bar: bool = True,
) -> dict[str, Any]:
    """Update metadata, layout, caption style, or trim boundaries for a clip and re-render its 9:16 MP4."""
    mp = manifest_path_for(vod_id)
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    target = next((c for c in manifest["clips"] if c["clip_id"] == clip_id), None)
    if not target:
        raise KeyError(f"Clip {clip_id} nicht gefunden.")

    trim_changed = False
    if new_start is not None and abs(new_start - target["start"]) > 0.05:
        target["start"] = round(max(0.0, float(new_start)), 2)
        trim_changed = True
    if new_end is not None and abs(new_end - target["end"]) > 0.05:
        target["end"] = round(float(new_end), 2)
        trim_changed = True
    target["duration"] = round(max(3.0, target["end"] - target["start"]), 2)

    if new_hook is not None:
        target["hook_text"] = new_hook
    if new_tiktok_caption is not None:
        target["tiktok_caption"] = new_tiktok_caption
    if new_youtube_title is not None:
        target["youtube_title"] = new_youtube_title
    if new_youtube_description is not None:
        target["youtube_description"] = new_youtube_description
    if new_instagram_caption is not None:
        target["instagram_caption"] = new_instagram_caption
    if new_layout in {"gameplay", "story_cam", "fullscreen"}:
        target["layout"] = new_layout
    if new_caption_style in {"hormozi", "neon", "fire"}:
        target["caption_style"] = new_caption_style

    vod_dir = OUTPUT_DIR / folder_name_for(vod_id)
    raw_path = vod_dir / "raw" / f"{clip_id}_raw.mp4"
    if trim_changed or not _is_valid_video(raw_path):
        raw_path.unlink(missing_ok=True)
        if manifest.get("source_type") == "upload" and manifest.get("source_path"):
            extract_local_clip_segment(Path(manifest["source_path"]), target["start"], target["end"], raw_path)
        else:
            stream_url = get_stream_url(manifest["vod_url"], fmt="1080p60/720p60/best")
            download_clip_segment(stream_url, target["start"], target["end"], raw_path)

        audio_path = Path(manifest["audio_path"])
        if audio_path.exists():
            model = load_whisper_model("small")
            pad_s = max(0.0, target["start"] - 4.0)
            pad_e = target["end"] + 4.0
            segs = transcribe_window(audio_path, pad_s, pad_e, model, language="de")
            rel_words = []
            texts = []
            for seg in segs:
                if seg["end"] < target["start"] or seg["start"] > target["end"]:
                    continue
                seg_words = [
                    w for w in seg.get("words", [])
                    if w["end"] >= target["start"] and w["start"] <= target["end"]
                ]
                if seg_words:
                    texts.append(" ".join(w["word"] for w in seg_words))
                for w in seg_words:
                    rel_words.append(
                        {
                            "word": w["word"],
                            "start": max(0.0, round(w["start"] - target["start"], 3)),
                            "end": max(0.1, round(w["end"] - target["start"], 3)),
                        }
                    )
            target["words"] = rel_words
            target["transcript"] = " ".join(texts).strip()

    cam = new_facecam or manifest.get("facecam") or DEFAULT_FACECAM
    final_path = Path(target["rendered_path"])
    render_vertical_clip(
        raw_clip_path=raw_path,
        out_video_path=final_path,
        words=target["words"],
        hook_text=target["hook_text"],
        clip_duration=target["duration"],
        facecam=cam,
        layout=target.get("layout", "gameplay"),
        caption_style=target.get("caption_style", "hormozi"),
        retention_bar=retention_bar,
    )
    thumb_path = Path(target["thumbnail_path"])
    extract_thumbnail(final_path, thumb_path, at_second=min(2.0, target["duration"] / 2))
    save_manifest(vod_id, manifest)
    return target


def delete_clip(vod_id: str, clip_id: str) -> bool:
    mp = manifest_path_for(vod_id)
    if not mp.exists():
        return False
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    before = len(manifest.get("clips") or [])
    remaining = []
    for c in manifest.get("clips") or []:
        if c["clip_id"] == clip_id:
            for key in ("rendered_path", "thumbnail_path"):
                p = Path(c.get(key) or "")
                if p.exists():
                    p.unlink(missing_ok=True)
            ass = Path(c.get("rendered_path") or "").with_suffix(".ass")
            if ass.exists():
                ass.unlink(missing_ok=True)
            continue
        remaining.append(c)
    manifest["clips"] = remaining
    save_manifest(vod_id, manifest)
    return len(remaining) < before


def main():
    parser = argparse.ArgumentParser(description="AyzekAT Viral Clip Studio & Autopilot")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Scan Twitch VOD & render viral 9:16 clips")
    p_run.add_argument("--channel", default=DEFAULT_CHANNEL)
    p_run.add_argument("--vod", default=None, help="Twitch VOD URL or ID")
    p_run.add_argument("--max-clips", type=int, default=5)
    p_run.add_argument("--candidates", type=int, default=10)
    p_run.add_argument("--whisper", default="small")

    p_local = sub.add_parser("local", help="Process local uploaded stream video into viral 9:16 clips")
    p_local.add_argument("video", help="Path to local stream MP4/MKV/MOV file")
    p_local.add_argument("--title", default=None)
    p_local.add_argument("--max-clips", type=int, default=5)
    p_local.add_argument("--whisper", default="small")

    p_srv = sub.add_parser("serve", help="Start Modern Viral Clip Studio Web App")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)

    sub.add_parser("connect", help="Open Chromium to log into TikTok, YouTube & Instagram")

    args = parser.parse_args()
    if args.cmd == "run":
        run_vod_pipeline(
            vod_url_or_id=args.vod,
            channel=args.channel,
            max_clips=args.max_clips,
            scan_candidates=args.candidates,
            whisper_model=args.whisper,
        )
    elif args.cmd == "local":
        run_local_stream_pipeline(
            video_path=Path(args.video),
            title=args.title,
            max_clips=args.max_clips,
            whisper_model=args.whisper,
        )
    elif args.cmd == "serve":
        import uvicorn
        uvicorn.run("web.server:app", host=args.host, port=args.port, reload=False)
    elif args.cmd == "connect":
        from .uploader import open_login_browser
        open_login_browser()


if __name__ == "__main__":
    main()
