# ClipForge // Viral Stream Autopilot Studio

Moderne Web-Plattform & vollautomatische KI-Clipping-Pipeline: **Stream hochladen** (MP4/MKV/MOV/WebM per Drag & Drop) oder **Twitch VOD importieren**, **TikTok / YouTube Shorts / Instagram Reels verknüpfen** — und alles läuft vollautomatisch ab.

## Was alles automatisch passiert (Autopilot)
1. **Stream Ingest:** Multi-GB Streaming-Upload direkt von deiner OBS-Aufnahme oder 1-Klick Twitch-VOD Import inkl. Chat-Analyse.
2. **Whisper KI-Transkription:** Parallele Full-Stream-Transkription + präzise Wort-Timings.
3. **Viral-Highlight & Storytime-KI:** Erkennt Storytimes, Realtalk, Comedy, Ausraster, Sprach-Energie, Opening-Hooks sowie optionale **Fokus-Themen / Keywords** (z. B. `10.000€ Scam, Polizei, Politik`) — optional verstärkt durch lokales `qwen2.5:7b` (Ollama).
4. **9:16 Viral-Schnitt ([`editor.py`](clipper/editor.py)):**
   - **Auflösungs-adaptives Cropping** (720p, 1080p, 1440p, 4K — Facecam links, rechts, unten oder Vollbild 9:16)
   - **3 Layouts:** `Gameplay Split`, `Story-Cam Fokus`, `Vollbild 9:16`
   - **3 Virale Caption-Styles:** `Hormozi Gold`, `Cyber Neon`, `Viral Fire` (Montserrat Black + animierter Wort-Pop)
   - **Animierter Retention-Fortschrittsbalken**, 3s Hook-Banner & `-14 LUFS` Audio-Mastering mit weichen Fades
5. **Multi-Plattform Auto-Upload ([`uploader.py`](clipper/uploader.py)):**
   - **All-in-One Hub (Upload-Post):** 1 API-Key für TikTok, YouTube Shorts & Instagram Reels gleichzeitig
   - **YouTube Shorts:** Direkter Google OAuth 2.0 Web-Login direkt über die Website
   - **TikTok:** Direct Access Token oder TikTok OAuth 2.0
   - **Instagram Reels:** Direkter Meta Graph API v21.0 Publish (oder via Upload-Post)

## Website & Studio starten

```bash
cd /home/maxi/.t3/projects/politik/twitch-clipper

# Moderne Website & Autopilot Studio starten (http://127.0.0.1:8765)
./run_studio.sh

# Oder lokal per CLI eine Stream-Aufnahme verarbeiten:
uv run python -m clipper.pipeline local /pfad/zum/stream.mp4 --max-clips 5

# Oder Twitch VOD per CLI scannen:
uv run python -m clipper.pipeline run --channel ayzekat --max-clips 5
```

## Tests ausführen

```bash
uv run --with pytest python -m pytest tests/test_pipeline.py -v
```
