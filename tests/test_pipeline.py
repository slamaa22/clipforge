import tempfile
from pathlib import Path

from clipper.editor import build_ass_subtitles
from clipper.highlights import (
    _snap_clip_boundaries,
    _snap_story_boundaries,
    analyze_chat_spikes,
    extract_story_windows,
    select_candidate_peaks,
)
import numpy as np


def test_ass_subtitle_generation():
    words = [
        {"word": "Digga", "start": 0.2, "end": 0.5},
        {"word": "was", "start": 0.55, "end": 0.8},
        {"word": "war", "start": 0.85, "end": 1.1},
        {"word": "das", "start": 1.15, "end": 1.4},
    ]
    with tempfile.TemporaryDirectory() as td:
        ass = build_ass_subtitles(words, "UNREAL CLUTCH 💀", Path(td) / "test.ass", clip_duration=10.0)
        text = ass.read_text(encoding="utf-8")
        assert "UNREAL CLUTCH" in text
        assert "💀" not in text  # emojis stripped for libass compatibility
        assert "DIGGA" in text
        assert "\\c&H0000EAFF&" in text
        cap_lines = [ln for ln in text.splitlines() if ln.startswith("Dialogue: 1,")]
        assert len(cap_lines) == 4
        # Verify last word of chunk 1 does not overlap first word of chunk 2
        end_chunk1 = cap_lines[2].split(",")[2]
        start_chunk2 = cap_lines[3].split(",")[1]
        assert end_chunk1 <= start_chunk2

        ass_story = build_ass_subtitles(
            [
                {"word": "Um", "start": 0.1, "end": 0.3},
                {"word": "10", "start": 0.35, "end": 0.6},
                {"word": ".000", "start": 0.6, "end": 0.9},
                {"word": "Euro", "start": 0.95, "end": 1.3},
            ],
            "10.000 EURO SCAM 💀",
            Path(td) / "story.ass",
            clip_duration=30.0,
            caption_margin_v=760,
            hook_margin_v=110,
        )
        story_txt = ass_story.read_text(encoding="utf-8")
        assert ",760,1" in story_txt
        assert ",110,1" in story_txt
        assert "10.000" in story_txt


def test_peak_selection_spacing():
    audio = np.zeros(400, dtype=np.float32)
    audio[100] = 0.9
    audio[110] = 0.85  # too close to 100
    audio[260] = 0.8
    chat = np.zeros(400, dtype=np.float32)
    peaks = select_candidate_peaks(audio, chat, top_k=5, min_gap=95, skip_start=30, skip_end=20)
    times = [p["peak_time"] for p in peaks]
    assert 100.0 in times
    assert 260.0 in times
    assert 110.0 not in times


def test_snap_boundaries():
    segs = [
        {"start": 84.0, "end": 88.0, "text": "Achtung rechts", "words": [{"word": "Achtung", "start": 84.1, "end": 84.5}]},
        {"start": 98.0, "end": 102.0, "text": "Oh mein Gott!", "words": [{"word": "Oh", "start": 98.1, "end": 98.4}]},
        {"start": 105.0, "end": 110.0, "text": "Wie hab ich den geholt?", "words": [{"word": "Wie", "start": 105.1, "end": 105.4}]},
    ]
    start, end, words, transcript = _snap_clip_boundaries(segs, peak_time=99.0, win_start=74.0, win_end=124.0)
    assert end - start >= 18.0
    assert start <= 85.0
    assert "Oh mein Gott!" in transcript
    assert len(words) == 3


def test_snap_boundaries_silent_buildup():
    # Speech starts only at peak_time - 3.5s (silent clutch before scream): clip must still include buildup
    segs = [
        {"start": 95.5, "end": 103.0, "text": "Wie gibt das keinen Hit?!", "words": [{"word": "Wie", "start": 95.6, "end": 96.0}]},
    ]
    start, end, words, _ = _snap_clip_boundaries(segs, peak_time=99.0, win_start=79.0, win_end=115.0)
    assert start <= 88.5
    assert end - start >= 18.0
    assert len(words) == 1
    assert words[0]["start"] >= 7.0


def test_story_window_detection():
    segs = [
        {"start": 10.0, "end": 18.0, "text": "Achtung mitte one shot spike down heal mich bitte."},
        {"start": 20.0, "end": 26.0, "text": "Geh heaven rotier nach B spot."},
        {"start": 120.0, "end": 130.0, "text": "Digga stell dir vor ich wurde einfach um 10000 Euro gescammt damals."},
        {"start": 130.5, "end": 141.0, "text": "Und dann hat der Typ gesagt er schickt das Geld sofort zurück und auf einmal war alles weg."},
        {"start": 141.5, "end": 151.0, "text": "Ich hab der Polizei alles gezeigt aber das Geld war einfach weg, komplett krank."},
    ]
    windows = extract_story_windows(segs, total_secs=200, min_gap=60, top_k=5)
    assert len(windows) >= 1
    top = windows[0]
    assert top["topic_hits"] >= 2
    assert "gescammt" in top["text"].lower()
    assert 120.0 <= top["target_start"] <= 135.0


def test_snap_story_boundaries():
    segs = [
        {"start": 115.0, "end": 120.0, "text": "Okay neue Runde.", "words": [{"word": "Okay", "start": 115.1, "end": 115.5}]},
        {"start": 122.0, "end": 135.0, "text": "Ich wurde um 10000 Euro gescammt.", "words": [{"word": "Ich", "start": 122.1, "end": 122.4}]},
        {"start": 135.5, "end": 152.0, "text": "Und das Geld war komplett weg!", "words": [{"word": "Und", "start": 135.6, "end": 136.0}]},
    ]
    start, end, words, txt = _snap_story_boundaries(segs, target_start=122.0, target_end=150.0, win_start=114.0, win_end=158.0)
    assert 20.0 <= (end - start) <= 59.0
    assert "gescammt" in txt
    assert len(words) == 2


def test_web_api_status():
    from fastapi.testclient import TestClient
    from web.server import app

    client = TestClient(app)
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "CLIPFORGE" in r_index.text
    assert "AYZEKAT" in r_index.text

    r_css = client.get("/static/styles.css")
    assert r_css.status_code == 200
    assert "--purple" in r_css.text

    r_js = client.get("/static/app.js")
    assert r_js.status_code == 200
    assert "uploadStreamFile" in r_js.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["ok"] is True

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    data = r_status.json()
    assert "platforms" in data
    assert "settings" in data
    assert "presets" in data
    assert "youtube" in data["platforms"]
    assert "tiktok" in data["platforms"]
    assert "instagram" in data["platforms"]


def test_chat_spike_analysis():
    msgs = [
        {"offset": 120, "user": "a", "text": "KEKW WAS EIN AUSRAASTER!!!"},
        {"offset": 121, "user": "b", "text": "OMEGALUL DIGGA"},
        {"offset": 122, "user": "c", "text": "CLIP THAT!!"},
        {"offset": 300, "user": "d", "text": "hallo"},
    ]
    scores = analyze_chat_spikes(msgs, total_secs=400)
    assert len(scores) == 400
    assert float(scores[121]) > float(scores[300])
    assert float(scores[121]) > 0.5


def test_story_comedy_and_realtalk_triggers():
    segs = [
        {"start": 10.0, "end": 22.0, "text": "Und Automod hat gerade Kim Jong-Un geflaggt, ich glaub Twitch ist gegen Nordkorea."},
        {"start": 23.0, "end": 35.0, "text": "Ich könnte machen Trying to Ragebait Kim Jong-Un im Livestream."},
        {"start": 120.0, "end": 135.0, "text": "Und genau in dem Moment schickt er mir eine Sprachnachricht wegen dem Geld."},
        {"start": 136.0, "end": 149.0, "text": "Auf einmal bin ich mit dem Hebel reingegangen und fast Knockout."},
    ]
    windows = extract_story_windows(segs, total_secs=200, min_gap=60, top_k=5)
    assert len(windows) >= 2
    texts = " ".join(w["text"].lower() for w in windows)
    assert "nordkorea" in texts
    assert "sprachnachricht" in texts


def test_focus_topics_boost():
    segs = [
        {"start": 10.0, "end": 26.0, "text": "Ja Leute heute spielen wir einfach ganz entspannt ein paar Runden zusammen im Stream und reden ein bisschen über dies und das."},
        {"start": 120.0, "end": 140.0, "text": "Leute ich muss euch unbedingt erzählen was gestern im Fitnessstudio mit meinem alten Mathelehrer passiert ist, komplett absurd."},
    ]
    windows = extract_story_windows(
        segs,
        total_secs=200,
        focus_topics="Fitnessstudio, Mathelehrer",
        min_gap=60,
        top_k=5,
    )
    assert len(windows) >= 1
    assert "fitnessstudio" in windows[0]["text"].lower()
    assert windows[0]["focus_hits"] >= 2


def test_probe_and_adaptive_vertical_render():
    import subprocess
    from clipper.editor import render_vertical_clip
    from clipper.vision import probe_video_info

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        src_720 = td_path / "sample_720p.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", "testsrc=duration=2:size=1280x720:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(src_720), "-loglevel", "error",
            ],
            check=True,
        )
        info = probe_video_info(src_720)
        assert info["width"] == 1280
        assert info["height"] == 720
        assert info["duration"] >= 1.8
        assert info["has_audio"] is True

        words = [
            {"word": "10", "start": 0.1, "end": 0.4},
            {"word": ".000", "start": 0.4, "end": 0.8},
            {"word": "Euro", "start": 0.85, "end": 1.3},
        ]
        for layout, style in [("gameplay", "hormozi"), ("story_cam", "neon"), ("fullscreen", "fire")]:
            out_mp4 = td_path / f"out_{layout}_{style}.mp4"
            render_vertical_clip(
                raw_clip_path=src_720,
                out_video_path=out_mp4,
                words=words,
                hook_text="TEST HOOK 🔥",
                clip_duration=2.0,
                facecam={"x": 1388, "y": 0, "w": 532, "h": 299},  # top-right cam on 720p source!
                layout=layout,
                caption_style=style,
                retention_bar=True,
            )
            assert out_mp4.exists() and out_mp4.stat().st_size > 10_000
            out_info = probe_video_info(out_mp4)
            assert out_info["width"] == 1080
            assert out_info["height"] == 1920


def test_stream_upload_endpoint():
    import shutil
    import subprocess
    from fastapi.testclient import TestClient
    from clipper.config import UPLOADS_DIR
    from web.server import app

    client = TestClient(app)
    with tempfile.TemporaryDirectory() as td:
        mini = Path(td) / "test_stream.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", "testsrc=duration=2:size=640x360:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(mini), "-loglevel", "error",
            ],
            check=True,
        )
        res = client.post(
            "/api/upload-stream?filename=mein_stream.mp4",
            content=mini.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["stream_id"].startswith("u")
        assert body["video_info"]["width"] == 640
        assert body["preview_url"].startswith("/uploads/")

        r_prev = client.get(body["preview_url"])
        assert r_prev.status_code == 200

        # Clean up test upload artifact
        shutil.rmtree(UPLOADS_DIR / body["stream_id"], ignore_errors=True)


def test_select_pcm_tmp_dir_fallback(monkeypatch):
    import shutil
    from collections import namedtuple
    from clipper.highlights import _select_pcm_tmp_dir

    Usage = namedtuple("Usage", ["total", "used", "free"])
    with tempfile.TemporaryDirectory() as td:
        fallback = Path(td) / "disk_cache"
        # Simulate default Docker /dev/shm (64 MB) while needing 764 MB
        monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(64 * 1024**2, 0, 64 * 1024**2))
        chosen = _select_pcm_tmp_dir(764_160_000, fallback)
        assert chosen == fallback
        assert fallback.exists()

        # Simulate large /dev/shm (4 GB) -> uses fast RAM disk
        monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(4 * 1024**3, 0, 4 * 1024**3))
        chosen_shm = _select_pcm_tmp_dir(764_160_000, fallback)
        assert chosen_shm == Path("/dev/shm")


def test_parse_hls_segments_and_window():
    from clipper.twitch import _select_hls_window, parse_hls_segments

    fmp4_m3u8 = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-MAP:URI="init-0.mp4"
#EXTINF:10.000,
0.mp4
#EXTINF:10.000,
1.mp4
#EXTINF:10.000,
2.mp4
#EXT-X-ENDLIST
"""
    base = "https://cdn.example.com/vod/1080p60/index-dvr.m3u8"
    segs = parse_hls_segments(fmp4_m3u8, base)
    assert len(segs) == 3
    assert segs[0]["map_uri"] == "https://cdn.example.com/vod/1080p60/init-0.mp4"
    assert segs[1]["uri"] == "https://cdn.example.com/vod/1080p60/1.mp4"
    assert segs[1]["start"] == 10.0 and segs[1]["end"] == 20.0

    win = _select_hls_window(segs, start=12.0, end=22.0, pad=1.0)
    assert [s["uri"].split("/")[-1] for s in win] == ["1.mp4", "2.mp4"]

    ts_m3u8 = """#EXTM3U
#EXTINF:10.0,
0.ts
#EXTINF:10.0,
1.ts
"""
    ts_segs = parse_hls_segments(ts_m3u8, base)
    assert len(ts_segs) == 2
    assert ts_segs[0]["map_uri"] is None
    assert ts_segs[0]["uri"].endswith("/0.ts")


def test_empty_mp4_rejected():
    import pytest
    from clipper.editor import render_vertical_clip
    from clipper.pipeline import _is_valid_video
    from clipper.vision import probe_video_info

    with tempfile.TemporaryDirectory() as td:
        empty = Path(td) / "corrupt.mp4"
        empty.write_bytes(b"\x00" * 262)
        info = probe_video_info(empty)
        assert info["has_video"] is False
        assert info["width"] == 0 and info["height"] == 0
        assert _is_valid_video(empty) is False

        with pytest.raises(RuntimeError, match="keinen gültigen Videostream"):
            render_vertical_clip(
                raw_clip_path=empty,
                out_video_path=Path(td) / "out.mp4",
                words=[],
                hook_text="TEST",
                clip_duration=5.0,
            )
