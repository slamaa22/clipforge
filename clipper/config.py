from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
SAMPLES_DIR = BASE_DIR / "samples"
OUTPUT_DIR = BASE_DIR / "output"
UPLOADS_DIR = BASE_DIR / "uploads"
BROWSER_PROFILE_DIR = BASE_DIR / "browser_profile"
SECRETS_DIR = BASE_DIR / "secrets"
SETTINGS_FILE = SECRETS_DIR / "studio_settings.json"

DEFAULT_CHANNEL = "ayzekat"
DEFAULT_CREATOR_NAME = "AyzekAT"

# Measured on AyzekAT 1920x1080 Valorant stream (top-left 16:9 facecam)
DEFAULT_FACECAM: dict[str, int] = {
    "x": 0,
    "y": 0,
    "w": 532,
    "h": 299,
}

# Facecam presets normalized for 1920x1080 reference (scaled proportionally to actual source resolution)
FACECAM_PRESETS: dict[str, dict[str, Any]] = {
    "top_left": {"label": "Oben Links (Standard)", "x": 0, "y": 0, "w": 532, "h": 299},
    "top_right": {"label": "Oben Rechts", "x": 1388, "y": 0, "w": 532, "h": 299},
    "bottom_left": {"label": "Unten Links", "x": 0, "y": 781, "w": 532, "h": 299},
    "bottom_right": {"label": "Unten Rechts", "x": 1388, "y": 781, "w": 532, "h": 299},
    "left_center": {"label": "Mitte Links", "x": 0, "y": 390, "w": 532, "h": 299},
    "fullscreen": {"label": "Keine Facecam (9:16 Vollbild)", "x": 0, "y": 0, "w": 0, "h": 0},
}

CAPTION_STYLES: dict[str, dict[str, str]] = {
    "hormozi": {
        "label": "Hormozi Gold",
        "description": "Klassischer viraler Gelb-Pop auf Bold-Weiß",
        "accent_hex": "#facc15",
        "bar_hex": "#8b5cf6",
    },
    "neon": {
        "label": "Cyber Neon",
        "description": "Twitch-Vibe mit Neon-Cyan Highlight",
        "accent_hex": "#22d3ee",
        "bar_hex": "#06b6d4",
    },
    "fire": {
        "label": "Viral Fire",
        "description": "Aggressive Orange-Rot Highlights für Rage & Storys",
        "accent_hex": "#fb923c",
        "bar_hex": "#f97316",
    },
}

DEFAULT_STUDIO_SETTINGS: dict[str, Any] = {
    "channel": DEFAULT_CHANNEL,
    "creator_name": DEFAULT_CREATOR_NAME,
    "autopilot_enabled": True,
    "auto_platforms": ["tiktok", "youtube", "instagram"],
    "privacy_status": "private",
    "max_clips": 5,
    "caption_style": "hormozi",
    "layout_mode": "auto",
    "facecam_enabled": True,
    "facecam": dict(DEFAULT_FACECAM),
    "focus_topics": "",
    "whisper_model": "small",
    "retention_bar": True,
}

# Viral clip length targets (seconds)
MIN_CLIP_DURATION = 18.0
MAX_CLIP_DURATION = 59.0
TARGET_CLIP_DURATION = 38.0


def load_studio_settings() -> dict[str, Any]:
    merged = dict(DEFAULT_STUDIO_SETTINGS)
    merged["facecam"] = dict(DEFAULT_FACECAM)
    merged["auto_platforms"] = list(DEFAULT_STUDIO_SETTINGS["auto_platforms"])
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k == "facecam" and isinstance(v, dict):
                        merged["facecam"] = {
                            "x": int(v.get("x", DEFAULT_FACECAM["x"])),
                            "y": int(v.get("y", DEFAULT_FACECAM["y"])),
                            "w": int(v.get("w", DEFAULT_FACECAM["w"])),
                            "h": int(v.get("h", DEFAULT_FACECAM["h"])),
                        }
                    elif k in merged:
                        merged[k] = v
        except Exception:
            pass
    return merged


def save_studio_settings(updates: dict[str, Any]) -> dict[str, Any]:
    current = load_studio_settings()
    for k, v in updates.items():
        if v is None:
            continue
        if k == "facecam" and isinstance(v, dict):
            current["facecam"] = {
                "x": max(0, int(v.get("x", current["facecam"]["x"]))),
                "y": max(0, int(v.get("y", current["facecam"]["y"]))),
                "w": max(0, int(v.get("w", current["facecam"]["w"]))),
                "h": max(0, int(v.get("h", current["facecam"]["h"]))),
            }
        elif k in current:
            current[k] = v
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current
