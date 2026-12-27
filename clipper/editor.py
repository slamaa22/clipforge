"""Viral 9:16 Editor: Adaptive Facecam Split, Story-Cam Focus, Fullscreen 9:16, Styled Hormozi Captions & Retention Bar."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from .config import DEFAULT_FACECAM, FONTS_DIR
from .vision import probe_video_info


EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002700-\U000027BF"
    "\U00002600-\U000026FF"
    "\uFE0F"
    "]+",
    flags=re.UNICODE,
)

# ASS colors use &HAABBGGRR& (BGR order)
ASS_CAPTION_THEMES: dict[str, dict[str, str]] = {
    "hormozi": {
        "active_color": "&H0000EAFF&",   # Electric Gold/Yellow
        "base_color": "&H00FFFFFF&",     # Pure White
        "hook_fg": "&H0000EAFF",
        "hook_bg": "&HCC120B24",
        "accent_bar": "#7c3aed",
        "progress_bar": "#a855f7",
    },
    "neon": {
        "active_color": "&H00F2E600&",   # Cyber Cyan (#00E6F2)
        "base_color": "&H00FFFFFF&",
        "hook_fg": "&H00F2E600",
        "hook_bg": "&HCC180E2E",
        "accent_bar": "#06b6d4",
        "progress_bar": "#22d3ee",
    },
    "fire": {
        "active_color": "&H000080FF&",   # Vibrant Orange (#FF8000)
        "base_color": "&H00FFFFFF&",
        "hook_fg": "&H003CEBFF",
        "hook_bg": "&HCC120826",
        "accent_bar": "#f97316",
        "progress_bar": "#fb923c",
    },
}


def _strip_emoji_for_ass(text: str) -> str:
    cleaned = EMOJI_RE.sub("", text)
    return " ".join(cleaned.split()).strip()


def _ass_time(seconds: float) -> str:
    s = max(0.0, seconds)
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sec = s % 60
    return f"{h}:{m:02d}:{sec:05.2f}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def build_ass_subtitles(
    words: list[dict[str, Any]],
    hook_text: str,
    out_ass_path: Path,
    clip_duration: float,
    hook_duration: float = 3.6,
    caption_margin_v: int = 365,
    hook_margin_v: int = 695,
    caption_style: str = "hormozi",
) -> Path:
    """Create ASS subtitle file with styled Hook Banner + Hormozi active-word pop captions."""
    out_ass_path.parent.mkdir(parents=True, exist_ok=True)
    theme = ASS_CAPTION_THEMES.get(caption_style, ASS_CAPTION_THEMES["hormozi"])
    active_col = theme["active_color"]
    base_col = theme["base_color"]
    hook_fg = theme["hook_fg"]
    hook_bg = theme["hook_bg"]

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Montserrat Black,70,&H00FFFFFF,{hook_fg},&H00000000,&H99000000,-1,0,0,0,100,100,0,0,1,6,3,2,55,55,{caption_margin_v},1
Style: Hook,Montserrat Black,50,{hook_fg},&H00FFFFFF,&H00000000,{hook_bg},-1,0,0,0,100,100,1,0,3,14,0,8,50,50,{hook_margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []

    clean_hook = _strip_emoji_for_ass(hook_text).upper()
    if clean_hook:
        end_hook = min(clip_duration, hook_duration)
        events.append(
            f"Dialogue: 2,{_ass_time(0.05)},{_ass_time(end_hook)},Hook,,0,0,0,,{{\\fad(120,200)}}{_escape_ass(clean_hook)}"
        )

    merged_words: list[dict[str, Any]] = []
    for raw_w in words:
        token = str(raw_w.get("word", "")).strip()
        if not token:
            continue
        if (merged_words and token[0] in {".", ",", "-", "%", "!", "?", "€"} and len(token) > 1) or (
            merged_words and token in {".", ",", "!", "?", "%", "€"}
        ):
            merged_words[-1] = {
                "word": f"{merged_words[-1]['word']}{token}",
                "start": float(merged_words[-1]["start"]),
                "end": max(float(merged_words[-1]["end"]), float(raw_w["end"])),
            }
        else:
            merged_words.append(
                {
                    "word": token,
                    "start": float(raw_w["start"]),
                    "end": float(raw_w["end"]),
                }
            )

    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_len = 0
    for w in merged_words:
        token = w["word"]
        if cur and (len(cur) >= 3 or cur_len + len(token) + 1 > 17 or (w["start"] - cur[-1]["end"]) > 0.65):
            chunks.append(cur)
            cur = []
            cur_len = 0
        cur.append(w)
        cur_len += len(token) + 1
    if cur:
        chunks.append(cur)

    for chunk_idx, chunk in enumerate(chunks):
        next_chunk_start = float(chunks[chunk_idx + 1][0]["start"]) if chunk_idx + 1 < len(chunks) else clip_duration
        for active_idx, active_word in enumerate(chunk):
            st = float(active_word["start"])
            if active_idx + 1 < len(chunk):
                et = max(st + 0.05, float(chunk[active_idx + 1]["start"]))
            else:
                et = min(next_chunk_start, max(st + 0.10, float(active_word["end"]) + 0.08))
            et = min(clip_duration, et)
            if et <= st:
                continue

            parts: list[str] = []
            for j, w in enumerate(chunk):
                txt = _escape_ass(str(w["word"]).strip().upper())
                if j == active_idx:
                    parts.append(f"{{\\c{active_col}\\fscx108\\fscy108}}{txt}{{\\c{base_col}\\fscx100\\fscy100}}")
                else:
                    parts.append(txt)
            line = " ".join(parts)
            events.append(
                f"Dialogue: 1,{_ass_time(st)},{_ass_time(et)},Caption,,0,0,0,,{line}"
            )

    out_ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return out_ass_path


def _scale_facecam_to_source(
    facecam: dict[str, int],
    src_w: int,
    src_h: int,
) -> dict[str, int]:
    """Scale facecam coordinates from 1920x1080 reference to actual video resolution and clamp safely."""
    sx = src_w / 1920.0
    sy = src_h / 1080.0
    cx = max(0, min(src_w - 64, int(round(facecam["x"] * sx))))
    cy = max(0, min(src_h - 64, int(round(facecam["y"] * sy))))
    cw = max(64, min(src_w - cx, int(round(facecam["w"] * sx))))
    ch = max(64, min(src_h - cy, int(round(facecam["h"] * sy))))
    # Keep even dimensions for yuv420p
    cw = max(64, cw - (cw % 2))
    ch = max(64, ch - (ch % 2))
    return {"x": cx, "y": cy, "w": cw, "h": ch}


def render_vertical_clip(
    raw_clip_path: Path,
    out_video_path: Path,
    words: list[dict[str, Any]],
    hook_text: str,
    clip_duration: float,
    facecam: dict[str, int] | None = None,
    layout: str = "gameplay",
    caption_style: str = "hormozi",
    retention_bar: bool = True,
) -> Path:
    """Render 1080x1920 60fps: gameplay split, story_cam focus, or fullscreen 9:16 + styled captions + retention bar."""
    out_video_path.parent.mkdir(parents=True, exist_ok=True)
    theme = ASS_CAPTION_THEMES.get(caption_style, ASS_CAPTION_THEMES["hormozi"])
    accent_bar = theme["accent_bar"]
    progress_bar = theme["progress_bar"]

    info = probe_video_info(raw_clip_path)
    if not info.get("has_video", True) or not raw_clip_path.exists() or raw_clip_path.stat().st_size < 1024:
        raise RuntimeError(
            f"Rohclip enthält keinen gültigen Videostream (Größe: {raw_clip_path.stat().st_size if raw_clip_path.exists() else 0} Bytes): {raw_clip_path.name}"
        )
    src_w = max(320, int(info.get("width") or 1920))
    src_h = max(240, int(info.get("height") or 1080))
    actual_dur = max(1.0, float(info.get("duration") or clip_duration or 10.0))
    eff_dur = max(1.0, float(clip_duration or actual_dur))

    cam_raw = facecam if facecam is not None else DEFAULT_FACECAM
    if not cam_raw or cam_raw.get("w", 0) < 40 or cam_raw.get("h", 0) < 40:
        layout = "fullscreen"

    ass_path = out_video_path.with_suffix(".ass")
    if layout == "story_cam":
        build_ass_subtitles(
            words,
            hook_text,
            ass_path,
            clip_duration=eff_dur,
            hook_duration=4.2,
            caption_margin_v=760,
            hook_margin_v=110,
            caption_style=caption_style,
        )
    elif layout == "fullscreen":
        build_ass_subtitles(
            words,
            hook_text,
            ass_path,
            clip_duration=eff_dur,
            hook_duration=3.8,
            caption_margin_v=430,
            hook_margin_v=190,
            caption_style=caption_style,
        )
    else:
        build_ass_subtitles(
            words,
            hook_text,
            ass_path,
            clip_duration=eff_dur,
            caption_style=caption_style,
        )

    ass_escaped = str(ass_path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    fonts_escaped = str(FONTS_DIR).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")

    # Ambient center vertical slice crop for blurred background
    bg_crop_w = min(src_w, max(64, int(round(src_h * 9 / 16)) & ~1))
    bg_crop_x = max(0, (src_w - bg_crop_w) // 2)

    bar_input = f"color=c={progress_bar}:s=1080x10:d={eff_dur + 1.0:.2f}[pbar];" if retention_bar else ""

    if layout == "fullscreen":
        if src_w / max(1, src_h) < 0.75:
            # Source is already vertical
            base_chain = (
                f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
                f"crop=1080:1920,setsar=1[base];"
            )
        else:
            base_chain = (
                f"[0:v]crop={bg_crop_w}:{src_h}:{bg_crop_x}:0,"
                f"scale=1080:1920:flags=lanczos,setsar=1[base];"
            )
        if retention_bar:
            filter_complex = (
                f"{base_chain}"
                f"{bar_input}"
                f"[base][pbar]overlay=x='-w+(w*t/{eff_dur:.3f})':y=0:shortest=1[vbar];"
                f"[vbar]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
            )
        else:
            filter_complex = (
                f"{base_chain}"
                f"[base]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
            )
    elif layout == "story_cam":
        cam = _scale_facecam_to_source(cam_raw, src_w, src_h)
        post = (
            f"[v3][pbar]overlay=x='-w+(w*t/{eff_dur:.3f})':y=0:shortest=1[v4];"
            f"[v4]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
            if retention_bar
            else f"[v3]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
        )
        filter_complex = (
            f"[0:v]crop={cam['w']}:{cam['h']}:{cam['x']}:{cam['y']},"
            f"scale=1080:606:flags=lanczos,setsar=1[cam];"
            f"[0:v]crop={bg_crop_w}:{src_h}:{bg_crop_x}:0,scale=1080:1920:flags=bilinear,"
            f"gblur=sigma=36,eq=brightness=-0.42:saturation=0.85,setsar=1[bg];"
            f"{bar_input}"
            f"[bg]drawbox=x=0:y=254:w=1080:h=6:color={accent_bar}:t=fill[v1];"
            f"[v1][cam]overlay=0:260:shortest=1[v2];"
            f"[v2]drawbox=x=0:y=866:w=1080:h=6:color={accent_bar}:t=fill[v3];"
            f"{post}"
        )
    else:
        cam = _scale_facecam_to_source(cam_raw, src_w, src_h)
        # Smart gameplay crop: exclude facecam horizontally (works whether cam is left OR right!)
        cam_center_x = cam["x"] + cam["w"] / 2.0
        if cam_center_x <= src_w * 0.5 and (src_w - (cam["x"] + cam["w"])) >= src_w * 0.52:
            game_x = cam["x"] + cam["w"]
            game_crop_w = (src_w - game_x) & ~1
        elif cam_center_x > src_w * 0.5 and cam["x"] >= src_w * 0.52:
            game_x = 0
            game_crop_w = cam["x"] & ~1
        else:
            game_crop_w = int(round(src_w * 0.72)) & ~1
            game_x = max(0, (src_w - game_crop_w) // 2)

        game_crop_w = max(320, min(src_w - game_x, game_crop_w))
        game_out_h = max(600, min(920, int(round(src_h * 1080 / game_crop_w / 2) * 2)))

        post = (
            f"[v3][pbar]overlay=x='-w+(w*t/{eff_dur:.3f})':y=0:shortest=1[v4];"
            f"[v4]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
            if retention_bar
            else f"[v3]ass='{ass_escaped}':fontsdir='{fonts_escaped}'[vout]"
        )
        filter_complex = (
            f"[0:v]crop={cam['w']}:{cam['h']}:{cam['x']}:{cam['y']},"
            f"scale=1080:606:flags=lanczos,setsar=1[cam];"
            f"[0:v]crop={game_crop_w}:{src_h}:{game_x}:0,"
            f"scale=1080:{game_out_h}:flags=lanczos,setsar=1[game];"
            f"[0:v]crop={bg_crop_w}:{src_h}:{bg_crop_x}:0,scale=1080:1920:flags=bilinear,"
            f"gblur=sigma=32,eq=brightness=-0.38:saturation=0.9,setsar=1[bg];"
            f"{bar_input}"
            f"[bg][cam]overlay=0:0:shortest=1[v1];"
            f"[v1]drawbox=x=0:y=606:w=1080:h=6:color={accent_bar}:t=fill[v2];"
            f"[v2][game]overlay=0:612:shortest=1[v3];"
            f"{post}"
        )

    fade_out_start = max(0.3, eff_dur - 0.25)
    af_chain = f"loudnorm=I=-14:TP=-1.5:LRA=11,afade=t=in:st=0:d=0.12,afade=t=out:st={fade_out_start:.2f}:d=0.22"

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_clip_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
    ]
    if info.get("has_audio", True):
        cmd.extend(["-map", "0:a", "-af", af_chain, "-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.extend(["-an"])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "19",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "60",
            "-movflags",
            "+faststart",
            str(out_video_path),
            "-loglevel",
            "error",
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ffmpeg Render-Fehler ({out_video_path.name}): {err[-600:] or f'exit {proc.returncode}'}")
    return out_video_path


def extract_thumbnail(video_path: Path, out_image_path: Path, at_second: float = 2.0) -> Path:
    out_image_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{at_second:.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        str(out_image_path),
        "-loglevel",
        "error",
    ]
    subprocess.run(cmd, check=True)
    return out_image_path
