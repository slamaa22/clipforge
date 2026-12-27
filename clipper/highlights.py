"""Multi-signal Storytime + Rage/Laugh/Fail highlight detector, full-VOD Whisper scan & German viral metadata."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .config import DEFAULT_CHANNEL, DEFAULT_CREATOR_NAME, MAX_CLIP_DURATION, MIN_CLIP_DURATION, SAMPLES_DIR
from .vision import score_visual_activity


HYPE_CHAT_RE = re.compile(
    r"(kekw|omegalul|lul|haha+|lmao|pog|clip|wtf|digga|alter|bruder|bro|nein+|omg|insane|crazy|wild|goat|cheater|aim|clutch|ace|ausraster|10k|scam|verdoppelt|!{2,}|\?{2,})",
    re.IGNORECASE,
)

RAGE_FAIL_FUNNY_RE = re.compile(
    r"\b(was|wie|digga|alter|bruder|bro|nein|scheiße|kacke|bastard|idiot|dumm|warum|unmöglich|geil|schade|lol|haha|omg|oh mein gott|verdammt|hit|hitsound|runter|gesprungen|geholt|clutch|ace|headshot|tot|ausraster|krank|ehre|bodenlos|wild|wtf|schwanz)\b",
    re.IGNORECASE,
)

STORY_TOPIC_RE = re.compile(
    r"\b(gescammt|scam|scammer|abgezockt|abgezogen|betrug|betrogen|verloren|verlust|tausend|zehntausend|10\.?000|10k|euro|geld|krypto|crypto|bitcoin|memecoin|coin|aktien|hebel|knockout|bank|polizei|anzeige|sprachnachricht|strafprozess|gericht|krankenhaus|unfall|schlägerei|gefeuert|rausgeflogen|ex|freundin|freund|date|tinder|fremdgegangen|gelogen|lüge|verraten|geheimnis|beichte|peinlich|schlimmste|krasseste|verrückt|krank|nie vergessen|echt passiert|story|erzähl|stell dir vor|damals|automod|nordkorea|kim jong|clickbait|mr\.?\s*wissen)\b",
    re.IGNORECASE,
)

STORY_NARRATIVE_RE = re.compile(
    r"\b(und dann|auf einmal|plötzlich|ich hab|ich habe|wir haben|er hat|sie hat|der typ|die alte|weißt du|das ding ist|ehrlich gesagt|im ernst|kein scheiß|wirklich|einfach weg|stell dir vor|darum|deswegen|auf jeden fall)\b",
    re.IGNORECASE,
)

HOOK_OPENING_RE = re.compile(
    r"(\b(stell dir vor|wisst ihr|leute|digga|bruder|kein scheiß|ich wurde|wir wurden|warum|wie kann|nie wieder|geheimnis|anzeige|gescammt|10\.?000|10k|million|euro)\b|\?)",
    re.IGNORECASE,
)

TACTICAL_CALLOUT_RE = re.compile(
    r"\b(mitte|mid|heaven|hell|short|long|main|garage|lobby|ct|spawn|spike|eco|buy|drop|heal|smoke|flash|ult|one shot|low|hit|rotate|plant|defuse|site|a spot|b spot|c spot)\b",
    re.IGNORECASE,
)

BORING_SMALLTALK_RE = re.compile(
    r"\b(danke für den sub|danke für die bits|danke für den follow|watchtime|followage|willkommen im stream)\b",
    re.IGNORECASE,
)

GAMING_PROMPT_DE = (
    "Twitch Stream Deutsch, Valorant, Storytime, Digga, Alter, Bro, Euro, 10000, gescammt, "
    "Hitsound, Clutch, Ace, Ausraster, Schade, Bastard, Nein, Was, Warum."
)


def build_focus_regex(focus_topics: str | None) -> re.Pattern[str] | None:
    if not focus_topics or not focus_topics.strip():
        return None
    terms = [re.escape(t.strip()) for t in re.split(r"[,;\n]+", focus_topics) if len(t.strip()) >= 2]
    if not terms:
        return None
    return re.compile("|".join(terms), re.IGNORECASE)


@dataclass
class HighlightCandidate:
    clip_id: str
    vod_id: str
    peak_time: float
    start: float
    end: float
    duration: float
    viral_score: float
    audio_score: float
    chat_score: float
    speech_score: float
    transcript: str
    hook_text: str
    category: str
    tiktok_caption: str
    youtube_title: str
    youtube_description: str
    instagram_caption: str
    words: list[dict[str, Any]] = field(default_factory=list)
    layout: str = "gameplay"
    caption_style: str = "hormozi"
    rendered_path: str = ""
    thumbnail_path: str = ""
    upload_status: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def decode_audio_pcm(audio_path: Path, sample_rate: int = 16000) -> np.ndarray:
    cmd = [
        "ffmpeg",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-loglevel",
        "error",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def analyze_audio_peaks(audio_path: Path, sample_rate: int = 16000) -> dict[str, np.ndarray]:
    """Detect vocal scream/laugh/rage bursts (high-freq vocal energy jump + RMS explosion + peak)."""
    pcm_1d = decode_audio_pcm(audio_path, sample_rate=sample_rate)
    total_secs = len(pcm_1d) // sample_rate
    if total_secs == 0:
        return {"pcm": pcm_1d, "rms": np.zeros(1), "score": np.zeros(1)}

    pcm = pcm_1d[: total_secs * sample_rate].reshape(total_secs, sample_rate)
    rms = np.sqrt(np.mean(pcm * pcm, axis=1) + 1e-12)
    diff_pcm = np.diff(pcm, axis=1)
    vocal_hf = np.sqrt(np.mean(diff_pcm * diff_pcm, axis=1) + 1e-12)
    peak = np.max(np.abs(pcm), axis=1)

    k90 = np.ones(91, dtype=np.float32) / 91.0
    base_rms = np.convolve(rms, k90, mode="same")
    base_hf = np.convolve(vocal_hf, k90, mode="same")

    k3 = np.ones(3, dtype=np.float32) / 3.0
    burst_rms = np.convolve(rms, k3, mode="same")
    burst_hf = np.convolve(vocal_hf, k3, mode="same")

    jump_rms = np.maximum(0.0, burst_rms - base_rms)
    jump_hf = np.maximum(0.0, burst_hf - base_hf)

    def _norm(arr: np.ndarray) -> np.ndarray:
        p = float(np.percentile(arr, 99.5)) if len(arr) > 10 else float(np.max(arr))
        return np.clip(arr / max(p, 1e-6), 0.0, 1.5)

    rage_score = 0.45 * _norm(jump_hf) + 0.35 * _norm(jump_rms) + 0.20 * _norm(peak)
    return {
        "pcm_2d": pcm,
        "rms": rms,
        "score": np.clip(rage_score / 1.35, 0.0, 1.0),
    }


def analyze_chat_spikes(chat_messages: list[dict[str, Any]], total_secs: int) -> np.ndarray:
    """Compute per-second normalized chat velocity + hype emote density."""
    if total_secs <= 0:
        return np.zeros(1, dtype=np.float32)
    buckets = np.zeros(total_secs, dtype=np.float32)
    for msg in chat_messages:
        sec = int(msg.get("offset", 0))
        if 0 <= sec < total_secs:
            text = str(msg.get("text", ""))
            weight = 1.0
            if HYPE_CHAT_RE.search(text):
                weight += 1.5
            if len(text) >= 4 and sum(1 for c in text if c.isupper()) / max(len(text), 1) > 0.6:
                weight += 0.8
            buckets[sec] += weight

    if float(np.max(buckets)) == 0.0:
        return buckets

    kernel = np.ones(15, dtype=np.float32)
    conv = np.convolve(buckets, kernel, mode="same")
    p99 = float(np.percentile(conv[conv > 0], 98)) if np.any(conv > 0) else 1.0
    return np.clip(conv / max(p99, 1.0), 0.0, 1.0)


def select_candidate_peaks(
    audio_score: np.ndarray,
    chat_score: np.ndarray,
    top_k: int = 35,
    min_gap: int = 65,
    skip_start: int = 90,
    skip_end: int = 30,
) -> list[dict[str, float]]:
    """Select diverse non-overlapping highlight peaks across the entire VOD or uploaded stream."""
    n = len(audio_score)
    has_chat = float(np.max(chat_score)) > 0.05
    combined = (0.78 * audio_score + 0.22 * chat_score) if has_chat else audio_score.copy()

    eff_skip_start = min(skip_start, max(0, int(n * 0.08))) if n < 600 else skip_start
    eff_skip_end = min(skip_end, max(0, int(n * 0.05))) if n < 600 else skip_end
    eff_min_gap = min(min_gap, max(18, n // max(2, top_k))) if n < 300 else min_gap

    if n > eff_skip_start + eff_skip_end + 10:
        if eff_skip_start > 0:
            combined[:eff_skip_start] = 0.0
        if eff_skip_end > 0:
            combined[n - eff_skip_end :] = 0.0

    order = np.argsort(combined)[::-1]
    selected: list[dict[str, float]] = []
    for idx in order:
        t = int(idx)
        val = float(combined[t])
        if val <= 0.04:
            break
        if any(abs(t - s["peak_time"]) < eff_min_gap for s in selected):
            continue
        selected.append(
            {
                "peak_time": float(t),
                "combined_score": val,
                "audio_score": float(audio_score[t]),
                "chat_score": float(chat_score[t]),
            }
        )
        if len(selected) >= top_k:
            break

    return selected


def load_whisper_model(model_size: str = "small", cpu_threads: int = 6):
    from faster_whisper import WhisperModel

    return WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=cpu_threads)


def transcribe_pcm_slice(
    pcm_2d: np.ndarray,
    win_start: float,
    win_end: float,
    model,
    language: str = "de",
    word_timestamps: bool = False,
) -> list[dict[str, Any]]:
    s_idx = max(0, int(win_start))
    e_idx = min(len(pcm_2d), int(win_end))
    if e_idx <= s_idx:
        return []
    seg_pcm = pcm_2d[s_idx:e_idx].reshape(-1)
    segments, _ = model.transcribe(
        seg_pcm,
        language=language,
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 280},
        word_timestamps=word_timestamps,
        initial_prompt=GAMING_PROMPT_DE,
    )
    parsed = []
    for seg in segments:
        txt = seg.text.strip()
        if not txt:
            continue
        words = []
        if word_timestamps:
            for w in seg.words or []:
                wt = w.word.strip()
                if wt:
                    words.append(
                        {
                            "word": wt,
                            "start": round(s_idx + float(w.start), 3),
                            "end": round(s_idx + float(w.end), 3),
                        }
                    )
        parsed.append(
            {
                "start": round(s_idx + float(seg.start), 3),
                "end": round(s_idx + float(seg.end), 3),
                "text": txt,
                "words": words,
            }
        )
    return parsed


def transcribe_window(
    audio_path: Path,
    win_start: float,
    win_end: float,
    model,
    language: str = "de",
) -> list[dict[str, Any]]:
    """Extract audio slice as 16kHz float32 numpy array and run faster-whisper with exact word timestamps."""
    duration = max(1.0, win_end - win_start)
    cmd = [
        "ffmpeg",
        "-ss",
        f"{win_start:.3f}",
        "-i",
        str(audio_path),
        "-t",
        f"{duration:.3f}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "f32le",
        "-loglevel",
        "error",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    audio_np = np.frombuffer(proc.stdout, dtype=np.float32)
    if len(audio_np) == 0:
        return []

    segments, _ = model.transcribe(
        audio_np,
        language=language,
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 280},
        word_timestamps=True,
        initial_prompt=GAMING_PROMPT_DE,
    )
    parsed_segments = []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        words = []
        for w in seg.words or []:
            wt = w.word.strip()
            if wt:
                words.append(
                    {
                        "word": wt,
                        "start": round(win_start + float(w.start), 3),
                        "end": round(win_start + float(w.end), 3),
                    }
                )
        parsed_segments.append(
            {
                "start": round(win_start + float(seg.start), 3),
                "end": round(win_start + float(seg.end), 3),
                "text": text,
                "words": words,
            }
        )
    return parsed_segments


def _snap_clip_boundaries(
    segments: list[dict[str, Any]],
    peak_time: float,
    win_start: float,
    win_end: float,
) -> tuple[float, float, list[dict[str, Any]], str]:
    """Frame the peak tightly: ~12-16s setup before reaction + ~6-9s payoff after peak."""
    if not segments:
        start = max(win_start, peak_time - 13.0)
        end = min(win_end, peak_time + 9.0)
        return round(start, 2), round(end, 2), [], ""

    target_start = peak_time - 13.0
    target_end = peak_time + 8.5

    start_candidates = [s for s in segments if s["start"] <= peak_time - 3.0]
    if start_candidates:
        best_start_seg = min(start_candidates, key=lambda s: abs(s["start"] - target_start))
        clip_start = max(win_start, best_start_seg["start"] - 0.35)
    else:
        clip_start = max(win_start, segments[0]["start"] - 0.35)
    clip_start = min(clip_start, max(win_start, peak_time - 10.5))

    end_candidates = [
        s
        for s in segments
        if s["end"] >= peak_time + 1.8 and (s["end"] - clip_start) <= MAX_CLIP_DURATION
    ]
    if end_candidates:
        best_end_seg = min(end_candidates, key=lambda s: abs(s["end"] - target_end))
        clip_end = min(win_end, best_end_seg["end"] + 0.9)
    else:
        clip_end = min(win_end, clip_start + 26.0)

    if clip_end - clip_start < MIN_CLIP_DURATION:
        clip_end = min(win_end, clip_start + MIN_CLIP_DURATION)
        if clip_end - clip_start < MIN_CLIP_DURATION:
            clip_start = max(win_start, clip_end - MIN_CLIP_DURATION)

    clip_words: list[dict[str, Any]] = []
    texts: list[str] = []
    for seg in segments:
        if seg["end"] < clip_start or seg["start"] > clip_end:
            continue
        texts.append(seg["text"])
        for w in seg.get("words", []):
            if w["end"] >= clip_start and w["start"] <= clip_end:
                rel_s = max(0.0, round(w["start"] - clip_start, 3))
                rel_e = max(rel_s + 0.08, round(w["end"] - clip_start, 3))
                clip_words.append({"word": w["word"], "start": rel_s, "end": rel_e})

    return round(clip_start, 2), round(clip_end, 2), clip_words, " ".join(texts).strip()


def _snap_story_boundaries(
    segments: list[dict[str, Any]],
    target_start: float,
    target_end: float,
    win_start: float,
    win_end: float,
) -> tuple[float, float, list[dict[str, Any]], str]:
    """Snap Storytime clip cleanly to full sentence boundaries within [22s, MAX_CLIP_DURATION]."""
    if not segments:
        start = max(win_start, target_start)
        end = min(win_end, max(start + MIN_CLIP_DURATION, target_end))
        return round(start, 2), round(end, 2), [], ""

    # Pick natural sentence start near target_start
    start_seg = min(segments, key=lambda s: abs(s["start"] - target_start))
    clip_start = max(win_start, start_seg["start"] - 0.35)

    # Pick natural sentence end near target_end without exceeding MAX_CLIP_DURATION
    valid_ends = [
        s
        for s in segments
        if s["end"] >= clip_start + MIN_CLIP_DURATION and (s["end"] - clip_start) <= MAX_CLIP_DURATION - 0.8
    ]
    if valid_ends:
        # Prefer segment whose end is closest to target_end, biasing toward completing sentences
        sentence_ends = [s for s in valid_ends if s["text"].rstrip().endswith((".", "!", "?"))]
        pool = sentence_ends or valid_ends
        end_seg = min(pool, key=lambda s: abs(s["end"] - target_end))
        clip_end = min(win_end, end_seg["end"] + 0.7)
    else:
        clip_end = min(win_end, clip_start + min(MAX_CLIP_DURATION, max(MIN_CLIP_DURATION, target_end - target_start)))

    if clip_end - clip_start > MAX_CLIP_DURATION:
        clip_end = clip_start + MAX_CLIP_DURATION

    clip_words: list[dict[str, Any]] = []
    texts: list[str] = []
    for seg in segments:
        if seg["end"] < clip_start or seg["start"] > clip_end:
            continue
        texts.append(seg["text"])
        for w in seg.get("words", []):
            if w["end"] >= clip_start and w["start"] <= clip_end:
                rel_s = max(0.0, round(w["start"] - clip_start, 3))
                rel_e = max(rel_s + 0.08, round(w["end"] - clip_start, 3))
                clip_words.append({"word": w["word"], "start": rel_s, "end": rel_e})

    return round(clip_start, 2), round(clip_end, 2), clip_words, " ".join(texts).strip()


def _transcribe_vod_chunk_worker(args: tuple[int, int, int, str, str]) -> tuple[int, list[dict[str, Any]]]:
    chunk_idx, start_sec, end_sec, shm_path, model_size = args
    os.environ["OMP_NUM_THREADS"] = "4"
    from faster_whisper import WhisperModel

    pcm = np.load(shm_path, mmap_mode="r")
    s0 = start_sec * 16000
    s1 = min(len(pcm), end_sec * 16000)
    audio_slice = np.array(pcm[s0:s1], dtype=np.float32)
    model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=4)
    segs, _ = model.transcribe(
        audio_slice,
        language="de",
        beam_size=1,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        condition_on_previous_text=False,
        initial_prompt=GAMING_PROMPT_DE,
    )
    out = []
    for seg in segs:
        txt = seg.text.strip()
        if txt:
            out.append(
                {
                    "start": round(start_sec + float(seg.start), 2),
                    "end": round(start_sec + float(seg.end), 2),
                    "text": txt,
                }
            )
    return chunk_idx, out


def _select_pcm_tmp_dir(required_bytes: int, fallback_dir: Path) -> Path:
    """Use /dev/shm only when it has ample free space (Docker defaults to 64MB); otherwise use disk."""
    margin_bytes = required_bytes + 128 * 1024 * 1024
    shm = Path("/dev/shm")
    if shm.is_dir():
        try:
            if shutil.disk_usage(shm).free >= margin_bytes:
                return shm
        except OSError:
            pass
    fallback_dir.mkdir(parents=True, exist_ok=True)
    return fallback_dir


def transcribe_full_vod(
    audio_path: Path,
    vod_id: str,
    pcm_1d: np.ndarray | None = None,
    cache_path: Path | None = None,
    model_size: str = "tiny",
    num_workers: int = 4,
    chunk_sec: int = 600,
    progress_cb: Callable[[str, int, str], None] | None = None,
) -> list[dict[str, Any]]:
    """Transcribe entire VOD or uploaded stream in parallel with disk caching."""
    target_cache = cache_path or (SAMPLES_DIR / f"v{vod_id.lstrip('v')}_transcript.json")
    if target_cache.exists():
        try:
            cached = json.loads(target_cache.read_text(encoding="utf-8"))
            segs = cached.get("segments") or []
            if segs:
                if progress_cb:
                    progress_cb("transcribe", 42, f"Transkript aus Cache geladen ({len(segs)} Segmente).")
                return segs
        except Exception:
            pass

    if pcm_1d is None:
        pcm_1d = decode_audio_pcm(audio_path, sample_rate=16000)
    total_secs = len(pcm_1d) // 16000
    if total_secs <= 0:
        return []

    estimated_bytes = int(pcm_1d.nbytes)
    tmp_dir = _select_pcm_tmp_dir(estimated_bytes, target_cache.parent)
    tmp_file = tempfile.NamedTemporaryFile(dir=str(tmp_dir), prefix=f"vod_{vod_id}_", suffix=".npy", delete=False)
    tmp_path = Path(tmp_file.name)
    tmp_file.close()

    try:
        np.save(tmp_path, pcm_1d)
        chunks = [
            (i, s, min(total_secs, s + chunk_sec), str(tmp_path), model_size)
            for i, s in enumerate(range(0, total_secs, chunk_sec))
        ]
        results: dict[int, list[dict[str, Any]]] = {}
        done = 0
        total_chunks = max(1, len(chunks))
        eff_workers = min(num_workers, len(chunks), max(1, (os.cpu_count() or 2) // 2))
        if len(chunks) <= 1 or eff_workers <= 1:
            for item in chunks:
                idx, segs = _transcribe_vod_chunk_worker(item)
                results[idx] = segs
                done += 1
                if progress_cb:
                    pct = 18 + int(24 * (done / total_chunks))
                    progress_cb("transcribe", pct, f"Whisper KI transkribiert Stream ({done}/{total_chunks} Blöcke)...")
        else:
            with ProcessPoolExecutor(max_workers=eff_workers) as ex:
                futs = [ex.submit(_transcribe_vod_chunk_worker, item) for item in chunks]
                for fut in as_completed(futs):
                    idx, segs = fut.result()
                    results[idx] = segs
                    done += 1
                    if progress_cb:
                        pct = 18 + int(24 * (done / total_chunks))
                        progress_cb("transcribe", pct, f"Whisper KI transkribiert Stream ({done}/{total_chunks} Blöcke)...")
        all_segs: list[dict[str, Any]] = []
        for idx in sorted(results):
            all_segs.extend(results[idx])
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    target_cache.parent.mkdir(parents=True, exist_ok=True)
    target_cache.write_text(
        json.dumps({"vod_id": vod_id, "duration": total_secs, "segments": all_segs}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return all_segs


def extract_story_windows(
    segments: list[dict[str, Any]],
    total_secs: int,
    chat_score: np.ndarray | None = None,
    audio_score: np.ndarray | None = None,
    focus_topics: str | None = None,
    min_gap: int = 65,
    top_k: int = 30,
) -> list[dict[str, Any]]:
    """Scan full-VOD transcript for coherent Storytime / Realtalk / Shock / Comedy / Custom-Topic windows."""
    if not segments:
        return []

    focus_re = build_focus_regex(focus_topics)
    eff_min_gap = min(min_gap, max(20, total_secs // max(2, min(top_k, 8)))) if total_secs < 360 else min_gap
    min_dur = 10.0 if total_secs < 120 else 15.0

    windows: list[dict[str, Any]] = []
    n = len(segments)
    i = 0
    while i < n:
        w_start = float(segments[i]["start"])
        j = i
        win_segs: list[dict[str, Any]] = []
        while j < n and (float(segments[j]["end"]) - w_start) <= 52.0:
            if win_segs and (float(segments[j]["start"]) - float(win_segs[-1]["end"])) > 8.0:
                break
            win_segs.append(segments[j])
            j += 1

        if win_segs:
            w_end = float(win_segs[-1]["end"])
            dur = max(1.0, w_end - w_start)
            text = " ".join(s["text"] for s in win_segs).strip()
            words = text.split()
            word_count = len(words)

            # First ~15 words measure hook strength in opening 5 seconds
            opening_text = " ".join(words[:18])

            topic_hits = len(STORY_TOPIC_RE.findall(text))
            narr_hits = len(STORY_NARRATIVE_RE.findall(text))
            emo_hits = len(RAGE_FAIL_FUNNY_RE.findall(text))
            hook_hits = len(HOOK_OPENING_RE.findall(opening_text))
            focus_hits = len(focus_re.findall(text)) if focus_re else 0
            tactical_hits = len(TACTICAL_CALLOUT_RE.findall(text))
            boring_hits = len(BORING_SMALLTALK_RE.findall(text))

            if (word_count >= 35 or topic_hits >= 1 or focus_hits >= 1) and dur >= min_dur:
                c_bonus = 0.0
                if chat_score is not None and len(chat_score) > 0:
                    cs0 = max(0, min(len(chat_score) - 1, int(w_start)))
                    cs1 = max(cs0 + 1, min(len(chat_score), int(w_end)))
                    c_bonus = float(np.max(chat_score[cs0:cs1]))

                a_bonus = 0.0
                if audio_score is not None and len(audio_score) > 0:
                    as0 = max(0, min(len(audio_score) - 1, int(w_start)))
                    as1 = max(as0 + 1, min(len(audio_score), int(w_end)))
                    a_bonus = float(np.percentile(audio_score[as0:as1], 85))

                # Fast, engaged delivery (2.2 - 3.6 words/sec) boosts retention
                wps = word_count / dur
                pacing_bonus = min(1.0, max(0.0, (wps - 1.2) / 2.0))
                cohesion = min(1.0, word_count / 100.0)
                tactical_ratio = tactical_hits / max(1.0, word_count / 8.0)

                story_score = (
                    0.30 * min(1.0, topic_hits / 2.5)
                    + 0.20 * min(1.0, narr_hits / 3.5)
                    + 0.16 * cohesion
                    + 0.11 * min(1.0, emo_hits / 4.0)
                    + 0.09 * min(1.0, hook_hits / 2.0)
                    + 0.07 * pacing_bonus
                    + 0.07 * max(c_bonus, a_bonus)
                    + 0.35 * min(1.0, focus_hits / 1.5)
                    - 0.22 * min(1.0, tactical_ratio)
                    - 0.45 * min(1.0, float(boring_hits))
                )
                if story_score > 0.16:
                    windows.append(
                        {
                            "peak_time": round((w_start + w_end) / 2.0, 2),
                            "target_start": round(w_start, 2),
                            "target_end": round(w_end, 2),
                            "text": text,
                            "story_score": round(max(0.0, story_score), 4),
                            "topic_hits": topic_hits,
                            "focus_hits": focus_hits,
                            "narr_hits": narr_hits,
                            "hook_hits": hook_hits,
                            "chat_score": c_bonus,
                            "audio_window_score": a_bonus,
                            "source": "storytime",
                        }
                    )

        next_t = w_start + 14.0
        while i < n and float(segments[i]["start"]) < next_t:
            i += 1
        if i == 0:
            i += 1

    windows.sort(key=lambda w: w["story_score"], reverse=True)
    selected: list[dict[str, Any]] = []
    for w in windows:
        if any(abs(w["peak_time"] - s["peak_time"]) < eff_min_gap for s in selected):
            continue
        selected.append(w)
        if len(selected) >= top_k:
            break
    return selected


def _ollama_base_url() -> str | None:
    candidates = []
    env_host = os.environ.get("OLLAMA_HOST", "").strip()
    if env_host:
        candidates.append(env_host if env_host.startswith("http") else f"http://{env_host}")
    candidates.extend(["http://127.0.0.1:11434", "http://10.0.1.1:11434"])
    for base in candidates:
        base = base.rstrip("/")
        try:
            with urllib.request.urlopen(f"{base}/api/tags", timeout=2) as resp:
                if resp.status == 200:
                    return base
        except Exception:
            continue
    return None


def _query_ollama_viral_meta(
    transcript: str,
    game_hint: str = "VALORANT",
    creator_name: str = DEFAULT_CREATOR_NAME,
    channel: str = DEFAULT_CHANNEL,
    ollama_url: str | None = None,
) -> dict[str, Any] | None:
    """Ask local qwen2.5:7b to rate Storytime/Viral/Funny value and craft an authentic German hook."""
    if not transcript or len(transcript) < 12:
        return None
    base = ollama_url or _ollama_base_url()
    if not base:
        return None

    tag_handle = re.sub(r"[^a-z0-9_]", "", channel.lower()) or "twitchde"
    prompt = f"""Du bist ein Top-TikTok/Reels-Editor für den deutschen Streamer {creator_name} (Stream: {game_hint}).
Bewerte EHRLICH wie viral und spannend dieser Clip für Zuschauer ist, die den Streamer NICHT kennen:
- Score 8-10: Echte krasse Storytime (z.B. um 10.000€ gescammt, krasses Erlebnis, Beichte, Drama), legendär lustiger Dialog oder irrer Moment.
- Score 5-7: Solide lustige Szene oder starker Ausraster mit echtem Kontext.
- Score 1-4: Langweilige Standard-Callouts ("ich bin tot", "hitsound", "mitte", "spike down"), Smalltalk oder Sub-Danke.

Transkript: "{transcript}"

Antworte NUR als JSON:
{{
  "fun_score": 1-10,
  "category": "Storytime|Realtalk|Comedy|Ausraster|Clutch",
  "hook_text": "PACKENDER HOOK PASSEND ZUM INHALT MAX 5 WÖRTER",
  "youtube_title": "Neugieriger Titel max 55 Zeichen #shorts",
  "tiktok_caption": "Kurze authentische Caption + relevante Hashtags #storytime #twitchde #{tag_handle} #fyp",
  "instagram_caption": "Kurze Reels Caption + Hashtags #twitchde #reels #storytime #{tag_handle}"
}}"""
    body = json.dumps(
        {
            "model": "qwen2.5:7b",
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.4, "num_predict": 220},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            outer = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(outer.get("response", "{}"))
            if "hook_text" in parsed and "youtube_title" in parsed:
                return parsed
    except Exception:
        return None
    return None


def _heuristic_viral_meta(
    transcript: str,
    audio_score: float,
    idx: int,
    story_score: float = 0.0,
    channel: str = DEFAULT_CHANNEL,
) -> dict[str, Any]:
    lower = transcript.lower()
    tag_handle = re.sub(r"[^a-z0-9_]", "", channel.lower()) or "twitchde"
    topic_hits = len(STORY_TOPIC_RE.findall(transcript))
    narr_hits = len(STORY_NARRATIVE_RE.findall(transcript))
    emo_hits = len(RAGE_FAIL_FUNNY_RE.findall(transcript))
    boring_penalty = 10 if BORING_SMALLTALK_RE.search(transcript) else 0

    if topic_hits >= 1 or story_score >= 0.45:
        category = "Storytime"
        if any(w in lower for w in ["10000", "10.000", "10k", "zehntausend", "scam", "gescammt"]):
            hooks = ["UM 10.000€ GESCAMMT 💀", "SO WURDE ICH GESCAMMT 😭"]
            yt_titles = ["Wie ich um 10.000€ gescammt wurde 💀 #shorts", "10.000€ einfach weg?! 😭 #shorts"]
        elif any(w in lower for w in ["polizei", "anzeige", "strafprozess", "gericht"]):
            hooks = ["DIREKT ZUR POLIZEI 💀", "ER LÜGT VOR GERICHT 😳"]
            yt_titles = ["Anzeige erstattet & er lügt weiter 💀 #shorts", "Krasse Polizei-Story im Stream 😳 #shorts"]
        elif any(w in lower for w in ["kim jong", "nordkorea", "automod"]):
            category = "Comedy"
            hooks = ["TWITCH BANNT KIM JONG-UN?! 😂", "AUTOMOD RASTET AUS 😂"]
            yt_titles = ["Twitch Automod bannt Kim Jong-Un?! 😂 #shorts", "Der wildeste Twitch-Ban Moment 😂 #shorts"]
        else:
            hooks = ["KRASSE STORYTIME 💀", "IHR GLAUBT DAS NICHT 😳", "REALTALK IM STREAM 🔥"]
            yt_titles = ["Diese Story glaubt mir keiner 💀 #shorts", "Was einfach passiert ist 😳 #shorts"]
        tags_tt = f"#storytime #realtalk #twitchde #{tag_handle} #fyp"
        tags_ig = f"#storytime #twitchdeutschland #realtalk #reels #{tag_handle}"
    elif any(w in lower for w in ["hitsound", "geholt", "clutch", "ace", "beide"]):
        category = "Rage / Clutch"
        hooks = ["WIE KEIN HIT?! 💀", "SO KNAPP AM CLUTCH 😭", "UNFASSBARES TIMING 💀"]
        yt_titles = ["Wie zählt der nicht?! 💀 #shorts", "Knapper geht es nicht 😭 #shorts"]
        tags_tt = f"#valorant #valorantclips #twitchde #{tag_handle} #fyp"
        tags_ig = f"#valorant #valorantdeutsch #twitchde #reels #{tag_handle}"
    elif any(w in lower for w in ["bastard", "schwanz", "warum", "scheiße", "dumm"]):
        category = "Ausraster"
        hooks = ["KOMPLETT AUSGERASTET 💀", "WARUM MACHT ER DAS?! 😭", "PURE VERZWEIFLUNG 😂"]
        yt_titles = ["Kompletter Ausraster im Stream 💀 #shorts", "Warum passiert mir das?! 😂 #shorts"]
        tags_tt = f"#twitchde #gamingclips #ausraster #{tag_handle} #fyp"
        tags_ig = f"#twitchde #gamingreels #ausraster #reels #{tag_handle}"
    else:
        category = "Comedy"
        hooks = ["WAS HAB ICH GEHÖRT?! 😂", "ER MEINT DAS ERNST 💀", "TWITCH DEUTSCHLAND MOMENT 😂"]
        yt_titles = ["Er hat es einfach gesagt 😂 #shorts", "Was war das gerade?! 💀 #shorts"]
        tags_tt = f"#twitchde #gamingclips #funny #{tag_handle} #fyp"
        tags_ig = f"#twitchde #gamingreels #funny #reels #{tag_handle}"

    words = transcript.split()
    pick = idx + len(words)
    hook = hooks[pick % len(hooks)]
    yt_title = yt_titles[pick % len(yt_titles)]
    snippet = " ".join(words[:10]) + ("..." if len(words) > 10 else "")
    fun_score = max(
        1,
        min(
            10,
            3 + topic_hits * 3 + narr_hits + emo_hits + (2 if audio_score > 0.75 else 0) - boring_penalty,
        ),
    )

    return {
        "fun_score": fun_score,
        "category": category,
        "hook_text": hook,
        "youtube_title": yt_title[:60],
        "tiktok_caption": f'"{snippet}" 💀 {tags_tt}',
        "instagram_caption": f"{hook} 👇\n\n{tags_ig}",
    }


def detect_highlights(
    vod_id: str,
    audio_path: Path,
    chat_messages: list[dict[str, Any]],
    stream_url: str | Path | None = None,
    facecam: dict[str, int] | None = None,
    facecam_enabled: bool = True,
    layout_mode: str = "auto",
    caption_style: str = "hormozi",
    focus_topics: str = "",
    creator_name: str = DEFAULT_CREATOR_NAME,
    channel: str = DEFAULT_CHANNEL,
    game_hint: str = "Stream",
    max_clips: int = 5,
    scan_candidates: int = 35,
    whisper_model_size: str = "small",
    transcript_cache_path: Path | None = None,
    progress_cb: Callable[[str, int, str], None] | None = None,
) -> list[HighlightCandidate]:
    """Full-Stream Storytime + Audio/Chat/Focus-Topic Multi-Signal Highlight Pipeline."""
    if progress_cb:
        progress_cb("analyze", 14, "Analysiere Audio-Spitzen, Lautstärke & Reaktions-Energie...")

    audio_metrics = analyze_audio_peaks(audio_path)
    audio_score = audio_metrics["score"]
    pcm_2d = audio_metrics.get("pcm_2d")
    pcm_1d = pcm_2d.reshape(-1) if pcm_2d is not None and len(pcm_2d) > 0 else None
    total_secs = len(audio_score)
    chat_score = analyze_chat_spikes(chat_messages, total_secs)

    # Track A: Full-Stream speech & Storytime scan
    if progress_cb:
        progress_cb("transcribe", 18, "Starte Whisper KI-Transkription des gesamten Streams...")
    full_segs = transcribe_full_vod(
        audio_path=audio_path,
        vod_id=vod_id,
        pcm_1d=pcm_1d,
        cache_path=transcript_cache_path,
        model_size="tiny",
        num_workers=4,
        progress_cb=progress_cb,
    )

    if progress_cb:
        progress_cb("detect", 46, "Suche Storytimes, Comedy, Realtalk & virale Hooks...")

    story_candidates = extract_story_windows(
        full_segs,
        total_secs=total_secs,
        chat_score=chat_score,
        audio_score=audio_score,
        focus_topics=focus_topics,
        min_gap=65,
        top_k=max(25, scan_candidates),
    )

    # Track B: Loud reaction / laugh / clutch peaks
    audio_peaks = select_candidate_peaks(audio_score, chat_score, top_k=20, min_gap=65, skip_start=60)
    for pk in audio_peaks:
        pk["source"] = "audio_peak"
        pk["story_score"] = 0.0
        pk["focus_hits"] = 0

    merged: list[dict[str, Any]] = []
    for st in story_candidates:
        pt = int(min(max(0, st["peak_time"]), max(0, total_secs - 1)))
        st["audio_score"] = max(float(st.get("audio_window_score", 0.0)), float(audio_score[pt]) if total_secs > 0 else 0.0)
        merged.append(st)
    for pk in audio_peaks:
        if any(abs(pk["peak_time"] - m["peak_time"]) < 45.0 for m in merged):
            continue
        merged.append(pk)

    # Fallback for very short streams with few words
    if not merged and total_secs >= 8:
        merged.append(
            {
                "peak_time": round(total_secs / 2.0, 2),
                "target_start": 0.0,
                "target_end": min(float(total_secs), MAX_CLIP_DURATION),
                "text": " ".join(s["text"] for s in full_segs).strip(),
                "story_score": 0.4,
                "topic_hits": 0,
                "focus_hits": 0,
                "audio_score": float(np.max(audio_score)) if len(audio_score) else 0.5,
                "chat_score": 0.0,
                "source": "storytime",
            }
        )

    if not merged:
        return []

    def _resolve_layout(is_static: bool, detail: float) -> str:
        if not facecam_enabled or layout_mode == "fullscreen":
            return "fullscreen"
        if layout_mode in {"gameplay", "story_cam"}:
            return layout_mode
        return "story_cam" if (is_static and detail < 2.2) else "gameplay"

    if stream_url:
        if progress_cb:
            progress_cb("detect", 52, f"Prüfe Bild-Dynamik & Facecam für {len(merged)} Kandidaten...")
        with ThreadPoolExecutor(max_workers=8) as ex:
            vis_results = list(
                ex.map(
                    lambda pk: score_visual_activity(stream_url, pk["peak_time"], facecam, facecam_enabled=facecam_enabled),
                    merged,
                )
            )
        filtered: list[dict[str, Any]] = []
        for pk, vis in zip(merged, vis_results):
            pk.update(vis)
            if pk.get("source") == "storytime":
                pk["layout"] = _resolve_layout(vis["is_static_menu"], float(vis.get("detail", 5.0)))
                filtered.append(pk)
            elif not vis["is_static_menu"] or not facecam_enabled:
                pk["layout"] = _resolve_layout(False, float(vis.get("detail", 5.0)))
                filtered.append(pk)
        merged = filtered or merged[:12]
    else:
        for pk in merged:
            pk["layout"] = _resolve_layout(False, 5.0)

    focus_re = build_focus_regex(focus_topics)
    fast_model = None
    pre_scored: list[dict[str, Any]] = []
    for idx, pk in enumerate(merged):
        txt = pk.get("text", "")
        if not txt:
            t = pk["peak_time"]
            ws = max(0.0, t - 18.0)
            we = min(float(total_secs), t + 14.0)
            if fast_model is None:
                fast_model = load_whisper_model("tiny", cpu_threads=6)
            if pcm_2d is not None and len(pcm_2d) > 0:
                segs = transcribe_pcm_slice(pcm_2d, ws, we, fast_model, language="de", word_timestamps=False)
            else:
                segs = transcribe_window(audio_path, ws, we, fast_model, language="de")
            txt = " ".join(s["text"] for s in segs).strip()

        if len(txt.split()) < 4 and len(merged) > 1:
            continue

        meta = _heuristic_viral_meta(
            txt,
            pk.get("audio_score", 0.0),
            idx,
            story_score=pk.get("story_score", 0.0),
            channel=channel,
        )
        fun = float(meta.get("fun_score", 5))
        if BORING_SMALLTALK_RE.search(txt):
            fun = max(1.0, fun - 4.0)

        focus_hits = int(pk.get("focus_hits", 0))
        if focus_re and focus_hits == 0:
            focus_hits = len(focus_re.findall(txt))
        focus_bonus = min(1.0, focus_hits / 1.5) * 18.0
        story_bonus = float(pk.get("story_score", 0.0))
        cam_bonus = min(1.0, float(pk.get("cam_motion", 5.0)) / 14.0)
        topic_bonus = min(1.0, float(pk.get("topic_hits", 0)) / 2.0)
        rank_score = (
            54.0 * (fun / 10.0)
            + 20.0 * story_bonus
            + 10.0 * topic_bonus
            + 7.0 * pk.get("audio_score", 0.0)
            + 5.0 * cam_bonus
            + focus_bonus
        )
        pre_scored.append({"pk": pk, "meta": meta, "rank_score": rank_score, "fast_text": txt, "focus_bonus": focus_bonus})

    pre_scored.sort(key=lambda x: x["rank_score"], reverse=True)

    ollama_url = _ollama_base_url()
    scored_pool: list[dict[str, Any]] = []
    llm_active = bool(ollama_url)
    if llm_active and progress_cb:
        progress_cb("detect", 58, "KI-Editor (Ollama) bewertet Top-Highlights & schreibt Hooks...")

    for rank_idx, item in enumerate(pre_scored):
        pk = item["pk"]
        txt = item["fast_text"]
        meta = item["meta"]
        if llm_active and rank_idx < 10:
            llm_meta = _query_ollama_viral_meta(
                txt,
                game_hint=game_hint,
                creator_name=creator_name,
                channel=channel,
                ollama_url=ollama_url,
            )
            if llm_meta:
                meta = llm_meta
            else:
                llm_active = False
        fun = float(meta.get("fun_score", 5))
        if BORING_SMALLTALK_RE.search(txt):
            fun = max(1.0, fun - 4.0)
        story_bonus = float(pk.get("story_score", 0.0))
        cam_bonus = min(1.0, float(pk.get("cam_motion", 5.0)) / 14.0)
        topic_bonus = min(1.0, float(pk.get("topic_hits", 0)) / 2.0)
        rank_score = (
            54.0 * (fun / 10.0)
            + 20.0 * story_bonus
            + 10.0 * topic_bonus
            + 7.0 * pk.get("audio_score", 0.0)
            + 5.0 * cam_bonus
            + float(item.get("focus_bonus", 0.0))
        )
        scored_pool.append({"pk": pk, "meta": meta, "rank_score": rank_score, "fast_text": txt})

    scored_pool.sort(key=lambda x: x["rank_score"], reverse=True)
    top_selected = scored_pool[:max_clips]

    if progress_cb:
        progress_cb("detect", 64, f"Erzeuge präzise Wort-Timings für {len(top_selected)} Top-Clips...")

    detail_model = load_whisper_model(whisper_model_size, cpu_threads=6)
    candidates: list[HighlightCandidate] = []
    tag_handle = re.sub(r"[^a-z0-9_]", "", channel.lower()) or "twitchde"
    for item in top_selected:
        pk = item["pk"]
        meta = item["meta"]
        t = pk["peak_time"]
        if pk.get("source") == "storytime":
            t_start = float(pk.get("target_start", t - 20.0))
            t_end = float(pk.get("target_end", t + 20.0))
            win_start = max(0.0, t_start - 7.0)
            win_end = min(float(total_secs), t_end + 7.0)
        else:
            win_start = max(0.0, t - 22.0)
            win_end = min(float(total_secs), t + 18.0)

        if pcm_2d is not None and len(pcm_2d) > 0:
            segs = transcribe_pcm_slice(pcm_2d, win_start, win_end, detail_model, language="de", word_timestamps=True)
        else:
            segs = transcribe_window(audio_path, win_start, win_end, detail_model, language="de")

        if pk.get("source") == "storytime":
            clip_start, clip_end, clip_words, transcript = _snap_story_boundaries(
                segs, float(pk.get("target_start", t - 18.0)), float(pk.get("target_end", t + 18.0)), win_start, win_end
            )
        else:
            clip_start, clip_end, clip_words, transcript = _snap_clip_boundaries(segs, t, win_start, win_end)

        if len(clip_words) < 3 and len(top_selected) > 1:
            continue
        duration = round(max(4.0, clip_end - clip_start), 2)
        viral_score = round(min(99.5, max(25.0, item["rank_score"])), 1)
        clean_id = vod_id.lstrip("v")
        prefix = "u" if vod_id.startswith("u") else "v"
        clip_id = f"{prefix}{clean_id}_{int(clip_start)}_{int(clip_end)}"
        yt_desc = (
            f"{meta['hook_text']}\n\n"
            f"Live auf Twitch: https://twitch.tv/{channel}\n\n"
            f"#shorts #twitchde #storytime #gaming #{tag_handle}"
        )
        candidates.append(
            HighlightCandidate(
                clip_id=clip_id,
                vod_id=vod_id,
                peak_time=round(t, 2),
                start=clip_start,
                end=clip_end,
                duration=duration,
                viral_score=viral_score,
                audio_score=round(pk.get("audio_score", 0.0) * 100, 1),
                chat_score=round(pk.get("chat_score", 0.0) * 100, 1),
                speech_score=round(float(meta.get("fun_score", 6)) * 10, 1),
                transcript=transcript,
                hook_text=str(meta["hook_text"]),
                category=str(meta.get("category", "Highlight")),
                tiktok_caption=str(meta["tiktok_caption"]),
                youtube_title=str(meta["youtube_title"]),
                youtube_description=yt_desc,
                instagram_caption=str(meta["instagram_caption"]),
                words=clip_words,
                layout=str(pk.get("layout", "gameplay")),
                caption_style=caption_style,
            )
        )

    candidates.sort(key=lambda c: c.viral_score, reverse=True)
    return candidates

