"""Video probing, frame extraction, visual gameplay vs. menu detection, and facecam motion scoring."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from .config import DEFAULT_FACECAM

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?Video:.*?,\s*(\d{2,5})x(\d{2,5})")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?Audio:")


def probe_video_info(video_source: Path | str) -> dict[str, Any]:
    """Probe video duration, dimensions, fps, and audio presence using ffmpeg (no ffprobe required)."""
    cmd = ["ffmpeg", "-hide_banner", "-i", str(video_source)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    stderr = proc.stderr or ""

    duration = 0.0
    m_dur = _DURATION_RE.search(stderr)
    if m_dur:
        h, m, s = int(m_dur.group(1)), int(m_dur.group(2)), float(m_dur.group(3))
        duration = h * 3600.0 + m * 60.0 + s

    width, height = 1920, 1080
    m_vid = _VIDEO_STREAM_RE.search(stderr)
    has_video = bool(m_vid)
    if m_vid:
        width, height = int(m_vid.group(1)), int(m_vid.group(2))

    fps = 60.0
    m_fps = _FPS_RE.search(stderr)
    if m_fps:
        try:
            fps = float(m_fps.group(1))
        except ValueError:
            fps = 60.0

    has_audio = bool(_AUDIO_STREAM_RE.search(stderr))
    return {
        "duration": round(duration, 2),
        "width": width if has_video else 0,
        "height": height if has_video else 0,
        "fps": round(fps, 2),
        "has_video": has_video,
        "has_audio": has_audio,
    }


def extract_preview_frame(
    video_source: Path | str,
    out_path: Path,
    at_second: float = 15.0,
    width: int = 960,
) -> Path | None:
    """Extract a single JPEG preview frame from a local video or stream URL for facecam calibration."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{max(0.0, at_second):.2f}",
        "-i",
        str(video_source),
        "-vf",
        f"scale={width}:-2",
        "-frames:v",
        "1",
        "-q:v",
        "4",
        str(out_path),
        "-loglevel",
        "error",
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=25, check=True)
        return out_path if out_path.exists() else None
    except Exception:
        return None


def sample_two_frames(
    stream_url: str | Path,
    t: float,
    width: int = 640,
    height: int = 360,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Grab two RGB frames 1.5s apart from a local video or HLS stream for fast motion & menu analysis."""
    seek_t = max(0.0, t - 1.0)
    cmd = [
        "ffmpeg",
        "-ss",
        f"{seek_t:.2f}",
        "-i",
        str(stream_url),
        "-vf",
        f"fps=1/1.5,scale={width}:{height}",
        "-frames:v",
        "2",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-loglevel",
        "error",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15, check=True)
    except Exception:
        return None
    expected = width * height * 3 * 2
    if len(proc.stdout) < expected:
        return None
    arr = np.frombuffer(proc.stdout[:expected], dtype=np.uint8).reshape(2, height, width, 3)
    return arr[0], arr[1]


def score_visual_activity(
    stream_url: str | Path,
    t: float,
    facecam: dict[str, int] | None = None,
    facecam_enabled: bool = True,
) -> dict[str, Any]:
    """Check if stream at time t is active gameplay (not a static shop/lobby) and measure cam motion."""
    frames = sample_two_frames(stream_url, t, width=640, height=360)
    if frames is None:
        return {
            "is_static_menu": False,
            "game_motion": 10.0,
            "cam_motion": 5.0,
            "detail": 6.0,
            "visual_score": 0.5,
        }

    f1, f2 = frames
    cam = facecam or DEFAULT_FACECAM
    has_cam = facecam_enabled and cam.get("w", 0) >= 40 and cam.get("h", 0) >= 40

    if has_cam:
        sx, sy = 640 / 1920.0, 360 / 1080.0
        cx1 = max(0, min(638, int(cam["x"] * sx)))
        cy1 = max(0, min(358, int(cam["y"] * sy)))
        cx2 = max(cx1 + 2, min(640, int((cam["x"] + cam["w"]) * sx)))
        cy2 = max(cy1 + 2, min(360, int((cam["y"] + cam["h"]) * sy)))

        cam_diff = np.abs(f1[cy1:cy2, cx1:cx2].astype(np.float32) - f2[cy1:cy2, cx1:cx2].astype(np.float32))
        cam_motion = float(np.mean(cam_diff))

        # Gameplay area opposite to facecam horizontal side
        if cx1 < 320 and cx2 < 520:
            g1, g2 = f1[:, cx2:], f2[:, cx2:]
        elif cx1 > 120:
            g1, g2 = f1[:, :cx1], f2[:, :cx1]
        else:
            g1, g2 = f1, f2
    else:
        cam_motion = 5.0
        g1, g2 = f1, f2

    game_diff = np.abs(g1.astype(np.float32) - g2.astype(np.float32))
    game_motion = float(np.mean(game_diff))

    edge_x = np.abs(np.diff(g1.astype(np.float32), axis=1))
    detail = float(np.mean(edge_x))

    is_static_menu = game_motion < 2.2 or detail < 3.2
    visual_score = min(1.0, 0.6 * min(1.0, game_motion / 18.0) + 0.4 * min(1.0, cam_motion / 14.0))
    return {
        "is_static_menu": is_static_menu,
        "game_motion": round(game_motion, 2),
        "cam_motion": round(cam_motion, 2),
        "detail": round(detail, 2),
        "visual_score": round(visual_score, 3),
    }
