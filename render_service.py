"""Headless Render service for automatic HLS refresh and stable IPTV URLs.

A single web service runs the refresh scheduler, starts FFmpeg stream-copy jobs,
serves stable channel master playlists, and serves generated HLS segments.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, JSONResponse

from stream_core import HEADERS, get_audio_video_from_page, sanitize_filename

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("live-checker-render")

CONFIG_PATH = Path(os.getenv("CHANNEL_CONFIG_PATH", "render_config.json"))
OUTPUT_ROOT = Path(os.getenv("HLS_OUTPUT_DIR", "/tmp/live-checker-hls"))
REFRESH_HOURS = max(1, int(os.getenv("REFRESH_INTERVAL_HOURS", "4")))
REFRESH_SECONDS = REFRESH_HOURS * 3600
KEEPALIVE_SECONDS = max(60, int(os.getenv("KEEPALIVE_INTERVAL_SECONDS", "300")))
KEEPALIVE_ENABLED = os.getenv("KEEPALIVE_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
USER_AGENT = HEADERS["User-Agent"]

state_lock = threading.RLock()
refresh_cycle_lock = threading.Lock()
stop_event = threading.Event()
active_generations: dict[str, str] = {}
generation_dirs: dict[tuple[str, str], Path] = {}
processes: dict[str, subprocess.Popen] = {}
channel_specs: dict[str, dict[str, Any]] = {}
last_refresh_at: str | None = None
last_refresh_results: list[dict[str, Any]] = []
service_started_at = datetime.now(timezone.utc).isoformat()

app = FastAPI(title="Live Checker HLS Service", version="1.0.0")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_slug(value: str, fallback: str = "channel") -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", (value or "").strip().lower()).strip("_")
    return (slug or fallback)[:64]


def load_config() -> list[dict[str, Any]]:
    if not CONFIG_PATH.is_file():
        logger.warning("Channel config not found at %s; service will start with no channels", CONFIG_PATH)
        return []
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Could not read {CONFIG_PATH}: {exc}") from exc

    items = raw.get("channels", []) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise RuntimeError("render_config.json must contain a 'channels' array")

    normalized: list[dict[str, Any]] = []
    used: set[str] = set()
    for i, source in enumerate(items, start=1):
        if not isinstance(source, dict):
            continue
        name = str(source.get("name") or f"Channel {i}").strip()
        mode = str(source.get("mode") or "page").strip().lower()
        slug = make_slug(str(source.get("slug") or name), f"channel_{i}")
        base = slug
        suffix = 2
        while slug in used:
            slug = f"{base}_{suffix}"
            suffix += 1
        used.add(slug)

        if mode == "fixed":
            video = str(source.get("video_url") or "").strip()
            audio = str(source.get("audio_url") or "").strip()
            if not video:
                logger.warning("Skipping fixed channel %s: no video_url", name)
                continue
            normalized.append({
                "name": name,
                "slug": slug,
                "mode": "fixed",
                "video_url": video,
                "audio_url": audio,
            })
        elif mode == "page":
            page_url = str(source.get("page_url") or "").strip()
            if not page_url:
                logger.warning("Skipping normal channel %s: no page_url", name)
                continue
            normalized.append({
                "name": name,
                "slug": slug,
                "mode": "page",
                "page_url": page_url,
            })
        elif mode == "direct":
            video = str(source.get("video_url") or "").strip()
            audio = str(source.get("audio_url") or "").strip()
            if video:
                normalized.append({"name": name, "slug": slug, "mode": "direct", "video_url": video, "audio_url": audio})
        else:
            logger.warning("Skipping channel %s: unsupported mode %s", name, mode)
    return normalized


def ffmpeg_command(video_url: str, audio_url: str, output_dir: Path, referer: str | None = None) -> list[str]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg executable is missing from the Render image")
    output_dir.mkdir(parents=True, exist_ok=True)
    playlist_path = output_dir / "stream.m3u8"
    segment_pattern = output_dir / "segment_%06d.ts"

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y"]
    safe_referer = (referer or "").replace("\r", "").replace("\n", "")

    def add_input(url: str) -> None:
        if url.lower().startswith(("http://", "https://")):
            cmd.extend([
                "-rw_timeout", "20000000",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-user_agent", USER_AGENT,
            ])
            if safe_referer:
                cmd.extend(["-headers", f"Referer: {safe_referer}\r\n"])
        cmd.extend(["-i", url])

    add_input(video_url)
    if audio_url:
        add_input(audio_url)
        cmd.extend(["-map", "0:v:0?", "-map", "1:a:0?"])
    else:
        cmd.extend(["-map", "0:v:0?", "-map", "0:a:0?"])

    cmd.extend([
        "-c", "copy", "-max_muxing_queue_size", "2048",
        "-f", "hls", "-hls_time", "6", "-hls_list_size", "10",
        "-hls_start_number_source", "epoch",
        "-hls_flags", "delete_segments+append_list+omit_endlist+independent_segments+temp_file",
        "-hls_segment_filename", str(segment_pattern),
        str(playlist_path),
    ])
    return cmd


def stop_process(proc: subprocess.Popen | None) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def start_channel_process(spec: dict[str, Any], video_url: str, audio_url: str, referer: str | None) -> tuple[str, Path, subprocess.Popen]:
    slug = spec["slug"]
    generation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:6]
    output_dir = OUTPUT_ROOT / slug / generation
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "ffmpeg.log"
    cmd = ffmpeg_command(video_url, audio_url, output_dir, referer=referer)

    with log_path.open("ab") as log_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_file,
            close_fds=True,
        )

    playlist_path = output_dir / "stream.m3u8"
    deadline = time.monotonic() + 35
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if playlist_path.is_file() and playlist_path.stat().st_size > 20:
            try:
                content = playlist_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            has_segment = any(
                line.strip() and not line.startswith("#") and line.strip().lower().endswith((".ts", ".m4s"))
                for line in content.splitlines()
            )
            if "#EXTM3U" in content and has_segment:
                ready = True
                break
        time.sleep(0.5)

    if not ready:
        try:
            detail = log_path.read_text(encoding="utf-8", errors="ignore")[-2000:]
        except OSError:
            detail = ""
        stop_process(proc)
        shutil.rmtree(output_dir, ignore_errors=True)
        raise RuntimeError(detail.strip() or "FFmpeg did not produce a playable HLS playlist within 35 seconds")
    return generation, output_dir, proc


def resolve_channel_source(spec: dict[str, Any]) -> tuple[str, str, str | None, str]:
    mode = spec["mode"]
    if mode in {"fixed", "direct"}:
        return spec["video_url"], spec.get("audio_url", ""), None, "fixed links"
    page_url = spec["page_url"]
    video, audio, message = get_audio_video_from_page(page_url)
    if not video and audio and ("Direct Audio" in (message or "") or "Audio Only" in (message or "")):
        video, audio = audio, ""
    if not video:
        raise RuntimeError(message or "Could not extract a video/source M3U8 URL")
    referer = None
    if "dailymotion.com" in page_url.lower() or "dmcdn.net" in page_url.lower():
        referer = "https://www.dailymotion.com/"
    return video, audio or "", referer, message


def refresh_channel(spec: dict[str, Any], force: bool = False) -> dict[str, Any]:
    slug = spec["slug"]
    existing_proc = processes.get(slug)
    active_generation = active_generations.get(slug)
    if spec["mode"] == "fixed" and not force and active_generation and existing_proc and existing_proc.poll() is None:
        return {"slug": slug, "name": spec["name"], "status": "kept", "message": "fixed source; no re-extraction needed"}

    try:
        video, audio, referer, extraction_message = resolve_channel_source(spec)
        generation, output_dir, proc = start_channel_process(spec, video, audio, referer)
        with state_lock:
            old_proc = processes.get(slug)
            active_generations[slug] = generation
            generation_dirs[(slug, generation)] = output_dir
            processes[slug] = proc
        if old_proc is not proc:
            stop_process(old_proc)
        logger.info("Channel %s refreshed (%s): %s", slug, spec["mode"], extraction_message)
        return {"slug": slug, "name": spec["name"], "status": "running", "message": extraction_message, "generation": generation}
    except Exception as exc:
        logger.exception("Refresh failed for channel %s", slug)
        # Keep the previous stream running/servable if refresh did not succeed.
        return {"slug": slug, "name": spec["name"], "status": "error", "message": str(exc)[:500]}


def refresh_all_channels() -> list[dict[str, Any]]:
    global last_refresh_at, last_refresh_results, channel_specs
    with refresh_cycle_lock:
        return _refresh_all_channels_locked()


def _refresh_all_channels_locked() -> list[dict[str, Any]]:
    global last_refresh_at, last_refresh_results, channel_specs
    try:
        specs = load_config()
    except Exception as exc:
        logger.exception("Config load failed")
        results = [{"status": "config_error", "message": str(exc)}]
        with state_lock:
            last_refresh_at = utc_now()
            last_refresh_results = results
        return results

    with state_lock:
        channel_specs = {item["slug"]: item for item in specs}

    results: list[dict[str, Any]] = []
    for spec in specs:
        if stop_event.is_set():
            break
        # Every 4-hour cycle: normal page channels are re-extracted; fixed links are preserved.
        results.append(refresh_channel(spec, force=False))

    # Drop processes for channels removed from the config.
    valid_slugs = {item["slug"] for item in specs}
    for slug in list(processes):
        if slug not in valid_slugs:
            stop_process(processes.pop(slug, None))
            active_generations.pop(slug, None)

    with state_lock:
        last_refresh_at = utc_now()
        last_refresh_results = results
    logger.info("Refresh cycle complete: %d configured channels", len(specs))
    return results


def cleanup_old_generations(max_age_seconds: int = 3600) -> None:
    now = time.time()
    with state_lock:
        active_pairs = {(slug, gen) for slug, gen in active_generations.items()}
        old_pairs = list(generation_dirs.items())
    for (slug, generation), path in old_pairs:
        if (slug, generation) in active_pairs:
            continue
        try:
            age = now - path.stat().st_mtime
            if age > max_age_seconds:
                shutil.rmtree(path, ignore_errors=True)
                with state_lock:
                    generation_dirs.pop((slug, generation), None)
        except FileNotFoundError:
            with state_lock:
                generation_dirs.pop((slug, generation), None)


def scheduler_loop() -> None:
    logger.info("Background refresh scheduler started; interval=%s hours", REFRESH_HOURS)
    while not stop_event.is_set():
        refresh_all_channels()
        next_refresh = time.monotonic() + REFRESH_SECONDS
        while not stop_event.is_set() and time.monotonic() < next_refresh:
            stop_event.wait(30)
            # Repair dead FFmpeg processes before the next four-hour extraction cycle.
            with state_lock:
                specs = list(channel_specs.values())
            for spec in specs:
                proc = processes.get(spec["slug"])
                if proc is None or proc.poll() is not None:
                    logger.warning("FFmpeg process stopped for %s; attempting recovery", spec["slug"])
                    refresh_channel(spec, force=True)
            cleanup_old_generations()


def keepalive_loop() -> None:
    """Best-effort public health request to keep a Free web service from idling out."""
    base_url = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not KEEPALIVE_ENABLED or not base_url:
        logger.info("Self keepalive disabled or public URL unavailable")
        return
    while not stop_event.wait(KEEPALIVE_SECONDS):
        try:
            # This public URL request reaches the service through its regular HTTP endpoint.
            requests.get(base_url + "/health", timeout=15, headers={"User-Agent": "LiveChecker-KeepAlive/1.0"})
        except Exception as exc:
            logger.warning("Keepalive request failed: %s", exc)


def require_admin(token: str | None) -> None:
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=404, detail="Admin endpoint is disabled")
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid admin token")


@app.on_event("startup")
def on_startup() -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    stop_event.clear()
    threading.Thread(target=scheduler_loop, name="channel-refresh", daemon=True).start()
    threading.Thread(target=keepalive_loop, name="service-keepalive", daemon=True).start()


@app.on_event("shutdown")
def on_shutdown() -> None:
    stop_event.set()
    for proc in list(processes.values()):
        stop_process(proc)


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "Live Checker HLS Service",
        "health": "/health",
        "playlist": "/playlist.m3u",
        "refresh_interval_hours": REFRESH_HOURS,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    with state_lock:
        active = {
            slug: {
                "generation": generation,
                "running": bool(processes.get(slug) and processes[slug].poll() is None),
            }
            for slug, generation in active_generations.items()
        }
        return {
            "status": "ok",
            "started_at": service_started_at,
            "last_refresh_at": last_refresh_at,
            "refresh_interval_hours": REFRESH_HOURS,
            "configured_channels": len(channel_specs),
            "active_channels": len(active),
            "channels": active,
            "last_refresh_results": last_refresh_results,
        }


@app.get("/playlist.m3u", response_class=PlainTextResponse)
def playlist(request: Request) -> PlainTextResponse:
    base = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url).rstrip("/" )).rstrip("/")
    lines = ["#EXTM3U"]
    with state_lock:
        specs = list(channel_specs.values())
        active = dict(active_generations)
    for spec in specs:
        if spec["slug"] not in active:
            continue
        lines.append(f'#EXTINF:-1,{spec["name"]}')
        lines.append(f"{base}/channels/{quote(spec['slug'])}/master.m3u8")
    return PlainTextResponse("\n".join(lines) + "\n", media_type="audio/x-mpegurl", headers={"Cache-Control": "no-store"})


@app.get("/channels/{slug}/master.m3u8")
def channel_master(slug: str, request: Request) -> PlainTextResponse:
    with state_lock:
        generation = active_generations.get(slug)
        spec = channel_specs.get(slug)
    if not generation or not spec:
        raise HTTPException(status_code=404, detail="Channel is not active")
    base = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or str(request.base_url).rstrip("/" )).rstrip("/")
    variant_url = f"{base}/channels/{quote(slug)}/media/{quote(generation)}/stream.m3u8"
    name = str(spec.get("name", slug)).replace("\r", " ").replace("\n", " ").replace('"', "'")
    body = "\n".join([
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f'#EXT-X-STREAM-INF:BANDWIDTH=6000000,NAME="{name}"',
        variant_url,
        "",
    ])
    return PlainTextResponse(body, media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.get("/channels/{slug}/media/{generation}/{filename:path}")
def channel_media(slug: str, generation: str, filename: str) -> FileResponse:
    with state_lock:
        directory = generation_dirs.get((slug, generation))
    if not directory:
        raise HTTPException(status_code=404, detail="Stream generation not found")
    safe_name = Path(filename).name
    if safe_name != filename or safe_name in {"", ".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid media path")
    path = directory / safe_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="HLS media file not found")
    suffix = path.suffix.lower()
    media_type = {
        ".m3u8": "application/vnd.apple.mpegurl",
        ".ts": "video/mp2t",
        ".m4s": "video/iso.segment",
        ".mp4": "video/mp4",
    }.get(suffix, "application/octet-stream")
    headers = {"Cache-Control": "no-store" if suffix == ".m3u8" else "public, max-age=30"}
    return FileResponse(path, media_type=media_type, headers=headers)


@app.post("/admin/refresh")
def admin_refresh(x_admin_token: str | None = Header(default=None)) -> JSONResponse:
    require_admin(x_admin_token)
    results = refresh_all_channels()
    return JSONResponse({"results": results})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("render_service:app", host="0.0.0.0", port=int(os.getenv("PORT", "10000")), log_level=LOG_LEVEL.lower())
