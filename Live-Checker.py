"""
Live Stream Checker - M3U8 Only
- Takes main page links for channels
- Extracts video m3u8 and audio m3u8
- Uses FFmpeg stream-copy to mux available audio/video into HLS
- Supports up to 200 channels
- One persistent output file: final.m3u8 (updated, not recreated)
- All English, white background, brown shades
- Dynamic Copy buttons: one per channel / per link
Requires: Python 3, requests (optional), ffmpeg in PATH
"""

import os
import json
import datetime
import re
import threading
import subprocess
import shutil
import time
from pathlib import Path
import tkinter as tk
from tkinter import messagebox
from urllib.parse import urljoin

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False
    import urllib.request
    import urllib.error

MAX_CHANNELS = 200
OUTPUT_DIR = "output"
FINAL_FILE = "final.m3u8"
CHANNELS_FILE = "channels.json"
MANUAL_FILE = "manual_links.json"

# Colors - brown shades, white background
BG_WHITE = "#FFFFFF"
DARK_BROWN = "#5C3A21"
MEDIUM_BROWN = "#8B5E3C"
LIGHT_BROWN = "#C8A97E"
BEIGE_BG = "#F5EFE6"
LIGHT_BEIGE = "#FAF6F0"
BORDER_COLOR = "#D2B48C"
TEXT_DARK = "#3A2317"
TEXT_WHITE = "#FFFFFF"
GREEN = "#2E7D32"
RED = "#B71C1C"
ORANGE = "#EF6C00"
GRAY = "#757575"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.google.com/",
}



def sanitize_filename(name):
    name = re.sub(r"[^A-Za-z0-9_-]", "_", name.strip())
    if not name:
        name = "channel"
    return name[:50]


def fetch_text(url, timeout=15):
    try:
        if HAS_REQUESTS:
            r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
            if r.status_code == 200:
                return r.text
            return None
        else:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None


def extract_m3u8_links(html, base_url):
    if not html:
        return []
    # Fix escaped slashes in JSON / JS
    html = html.replace("\\/", "/")
    html = html.replace("\\u0026", "&")
    patterns = [
        r'https?://[^\s"\'<>\\]+?\.m3u8(?:\?[^\s"\'<>\\]*)?',
        r'//[^\s"\'<>\\]+?\.m3u8(?:\?[^\s"\'<>\\]*)?',
        r'/[^\s"\'<>\\]+?\.m3u8(?:\?[^\s"\'<>\\]*)?',
        r'"([^"]+?\.m3u8[^"]*)"',
        r"'([^']+?\.m3u8[^']*)'",
    ]
    found = []
    for pat in patterns:
        for m in re.findall(pat, html):
            link = m
            if link.startswith("//"):
                link = "https:" + link
            elif link.startswith("/"):
                link = urljoin(base_url, link)
            elif not link.startswith("http"):
                link = urljoin(base_url, link)
            # Clean trailing chars
            link = link.strip().rstrip(",;")
            if ".m3u8" in link and link not in found:
                found.append(link)
    return found


def parse_master_m3u8(content, base_url):
    lines = content.splitlines()
    if "#EXT-X-STREAM-INF" not in content:
        return None, None, False
    audio_uri = None
    for line in lines:
        if line.startswith("#EXT-X-MEDIA") and "TYPE=AUDIO" in line:
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                audio_uri = urljoin(base_url, m.group(1))
                break
    variants = []
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            bw_m = re.search(r"BANDWIDTH=(\d+)", line)
            bw = int(bw_m.group(1)) if bw_m else 0
            if i + 1 < len(lines):
                nxt = lines[i + 1].strip()
                if nxt and not nxt.startswith("#"):
                    full = urljoin(base_url, nxt)
                    variants.append((bw, full))
    if variants:
        variants.sort(key=lambda x: x[0], reverse=True)
        best_video = variants[0][1]
        return best_video, audio_uri, True
    return None, None, False


def extract_dailymotion_id(html, page_url):
    patterns = [
        r'dailymotion\.com/embed/video/([a-zA-Z0-9]+)',
        r'dailymotion\.com/video/([a-zA-Z0-9]+)',
        r'data-video-id=[\"\']([a-zA-Z0-9]+)',
        r'"video_id"\s*:\s*"([a-zA-Z0-9]+)"',
        r'/dm/\d+/\d+/([a-z0-9]{6,8})/',
    ]
    for pat in patterns:
        m = re.search(pat, html or "")
        if m:
            return m.group(1)
    return None

def get_dailymotion_links(video_id):
    for meta_url in [f"https://www.dailymotion.com/player/metadata/video/{video_id}", f"https://www.dailymotion.com/embed/video/{video_id}"]:
        content = fetch_text(meta_url, timeout=15)
        if not content:
            continue
        links = extract_m3u8_links(content, meta_url)
        if not links:
            continue
        audio_c = []
        video_c = []
        for link in links:
            low = link.lower()
            if "aac" in low:
                bm = re.search(r'aac-(\d+)', low)
                br = int(bm.group(1)) if bm else 0
                audio_c.append((br, link))
            elif "h264" in low:
                bm = re.search(r'h264-(\d+)', low)
                br = int(bm.group(1)) if bm else 0
                video_c.append((br, link))
        video = None
        audio = None
        if video_c:
            video_c.sort(key=lambda x: x[0], reverse=True)
            video = video_c[0][1]
        if audio_c:
            audio_c.sort(key=lambda x: x[0], reverse=True)
            audio = audio_c[0][1]
        if video:
            return video, audio, "OK - Dailymotion"
    return None, None, "No Dailymotion"

def get_links_via_browser(page_url):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, None, "Playwright not installed"
    found = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.on("response", lambda r: found.append(r.url) if ".m3u8" in r.url and r.url not in found else None)
            try:
                page.goto(page_url, timeout=30000, wait_until="networkidle")
                page.wait_for_timeout(8000)
            except Exception:
                pass
            browser.close()
    except Exception as e:
        return None, None, f"Browser error: {e}"
    if not found:
        return None, None, "No m3u8 in Network"
    audio_c = []
    video_c = []
    for link in found:
        low = link.lower()
        if "aac" in low:
            audio_c.append(link)
        elif "h264" in low:
            video_c.append(link)
    video = None
    audio = None
    if video_c:
        best = None
        best_br = -1
        for l in video_c:
            m = re.search(r'h264-(\d+)', l.lower())
            br = int(m.group(1)) if m else 0
            if br > best_br:
                best_br = br
                best = l
        video = best
    if audio_c:
        audio = audio_c[-1]
    if video:
        return video, audio, "OK - Browser Network"
    return None, None, "No valid m3u8"

def get_audio_video_from_page(page_url):
    # AUTO-REFRESH: If link is old expired Dailymotion (dmcdn.net with sec2), extract ID and get FRESH link by ID - no need for main page
    if "dmcdn.net" in page_url.lower() or "dailymotion" in page_url.lower():
        old_id = extract_dailymotion_id(page_url, page_url)
        if old_id:
            fv, fa, fm = get_dailymotion_links(old_id)
            if fv:
                return fv, fa, "OK - Auto Refreshed by ID"
    if ".m3u8" in page_url.lower():
        low = page_url.lower()
        if "aac" in low:
            return None, page_url, "OK - Direct Audio"
        return page_url, None, "OK - Direct Combined"
    html = fetch_text(page_url, timeout=20)
    if html is None:
        v, a, m = get_links_via_browser(page_url)
        if v:
            return v, a, m
        return None, None, "Page not reachable"
    dm_id = extract_dailymotion_id(html, page_url)
    if dm_id:
        v, a, m = get_dailymotion_links(dm_id)
        if v:
            return v, a, m
    js_urls = re.findall(r'<script[^>]+src=["\']([^"\']+\.js[^"\']*)', html)
    for js_url in js_urls[:8]:
        js_content = fetch_text(urljoin(page_url, js_url), timeout=10)
        if not js_content:
            continue
        js_dm = extract_dailymotion_id(js_content, page_url)
        if js_dm:
            v, a, m = get_dailymotion_links(js_dm)
            if v:
                return v, a, m
    links = extract_m3u8_links(html, page_url)
    if not links:
        v, a, m = get_links_via_browser(page_url)
        if v:
            return v, a, m
        return None, None, "No m3u8 found"
    video_candidate = None
    audio_candidate = None
    for link in links:
        content = fetch_text(link, timeout=15)
        if content is None:
            continue
        if "#EXT-X-STREAM-INF" in content:
            video, audio, _ = parse_master_m3u8(content, link)
            if video and audio:
                return video, audio, "OK"
            if video and not audio:
                return video, None, "OK - Combined"
            if video:
                video_candidate = video
        elif "#EXTINF" in content or "#EXT-X-TARGETDURATION" in content:
            lower = link.lower()
            if "audio" in lower:
                if not audio_candidate:
                    audio_candidate = link
            else:
                if not video_candidate:
                    video_candidate = link
        else:
            if not video_candidate:
                video_candidate = link
    if video_candidate and audio_candidate:
        return video_candidate, audio_candidate, "OK"
    if video_candidate:
        return video_candidate, None, "OK - Combined"
    if audio_candidate:
        return audio_candidate, None, "OK - Audio Only"
    return None, None, "No valid m3u8"


def generate_combined_master(video_url, audio_url, output_path, referer=None):
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:6",
    ]
    if referer:
        safe_referer = str(referer).replace("\r", "").replace("\n", "")
        lines.append(f"#EXTVLCOPT:http-referrer={safe_referer}")
    lines.extend([
        "#EXTVLCOPT:http-user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Audio",DEFAULT=YES,AUTOSELECT=YES,LANGUAGE="en",URI="{audio_url}"',
        '#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=640x360,AUDIO="audio"',
        video_url,
        "",
    ])
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return True


def build_ffmpeg_command(video_url, audio_url, output_dir, referer=None):
    """Build a stream-copy HLS command. Audio/video remain in one media stream."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found in PATH. Install FFmpeg first.")

    os.makedirs(output_dir, exist_ok=True)
    playlist_path = os.path.join(output_dir, "stream.m3u8")
    segment_pattern = os.path.join(output_dir, "segment_%06d.ts")

    # Use unique segment names so a source refresh cannot overwrite an older segment.
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y"]
    safe_referer = str(referer).replace("\r", "").replace("\n", "") if referer else None

    def add_input(url):
        if str(url).lower().startswith(("http://", "https://")):
            cmd.extend([
                "-rw_timeout", "20000000",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-user_agent", HEADERS["User-Agent"],
            ])
            if safe_referer:
                cmd.extend(["-headers", f"Referer: {safe_referer}\r\n"])
        cmd.extend(["-i", url])

    add_input(video_url)
    if audio_url:
        add_input(audio_url)
        cmd += ["-map", "0:v:0?", "-map", "1:a:0?"]
    else:
        # A source may already contain muxed audio/video, or only one media type.
        cmd += ["-map", "0:v:0?", "-map", "0:a:0?"]

    cmd += [
        "-c", "copy", "-max_muxing_queue_size", "2048",
        "-f", "hls", "-hls_time", "6", "-hls_list_size", "10",
        "-hls_start_number_source", "epoch",
        "-hls_flags", "delete_segments+append_list+omit_endlist+independent_segments+temp_file",
        "-hls_segment_filename", segment_pattern,
        playlist_path,
    ]
    return cmd


def start_ffmpeg_hls(video_url, audio_url, output_dir, referer=None, startup_timeout=30):
    """Start FFmpeg in the background and wait until its HLS playlist is usable."""
    if not video_url:
        raise ValueError("Missing video/source M3U8 URL")
    os.makedirs(output_dir, exist_ok=True)
    # Clean stale local test output only. The Render worker manages its own generations.
    for name in os.listdir(output_dir):
        target = os.path.join(output_dir, name)
        try:
            if os.path.isfile(target) or os.path.islink(target):
                os.remove(target)
            elif os.path.isdir(target):
                shutil.rmtree(target)
        except OSError:
            pass

    cmd = build_ffmpeg_command(video_url, audio_url, output_dir, referer=referer)
    log_path = os.path.join(output_dir, "ffmpeg.log")
    log_handle = open(log_path, "ab")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_handle,
            creationflags=creationflags,
        )
    finally:
        log_handle.close()

    playlist_path = os.path.join(output_dir, "stream.m3u8")
    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if os.path.isfile(playlist_path) and os.path.getsize(playlist_path) > 20:
            try:
                content = Path(playlist_path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            has_segment = any(line.strip() and not line.startswith("#") and line.strip().lower().endswith((".ts", ".m4s"))
                              for line in content.splitlines())
            if "#EXTM3U" in content and has_segment:
                return proc
        time.sleep(0.4)

    # On failure, include the tail of FFmpeg's log to make troubleshooting possible.
    try:
        log_tail = Path(log_path).read_text(encoding="utf-8", errors="ignore")[-1800:]
    except OSError:
        log_tail = ""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    detail = log_tail.strip() or "FFmpeg did not create a playable HLS playlist within the startup timeout."
    raise RuntimeError(detail)


def write_channel_master(output_dir, channel_name):
    """Create one stable local master URL pointing to FFmpeg's muxed HLS media playlist."""
    master_path = os.path.join(output_dir, "master.m3u8")
    safe_name = str(channel_name).replace("\r", " ").replace("\n", " ").replace('"', "'")
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f'#EXT-X-STREAM-INF:BANDWIDTH=6000000,NAME="{safe_name}"',
        "stream.m3u8",
        "",
    ]
    Path(master_path).write_text("\n".join(lines), encoding="utf-8")
    return master_path


class LiveCheckerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Live Stream Checker - M3U8")
        self.root.geometry("1150x950")
        self.root.configure(bg=BG_WHITE)

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.output_dir = os.path.join(self.base_dir, OUTPUT_DIR)
        self.final_path = os.path.join(self.base_dir, FINAL_FILE)
        self.channels_path = os.path.join(self.base_dir, CHANNELS_FILE)
        self.manual_path = os.path.join(self.base_dir, MANUAL_FILE)
        self._save_after_id = None
        self._is_loading = False
        os.makedirs(self.output_dir, exist_ok=True)

        # Data
        # intermediate_results: list of dict {name, video, audio, status, final}
        self.intermediate_results = []
        self.fixed_channel_rows = []
        self.final_results = []
        self.ffmpeg_processes = {}

        self.build_ui()
        self.load_saved_channels()
        self.load_manual_links()
        self.load_existing_final()

    # ---------- UI BUILD ----------
    def build_ui(self):
        # Header
        header = tk.Frame(self.root, bg=DARK_BROWN, height=55)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text="LIVE STREAM CHECKER  -  M3U8 ONLY", bg=DARK_BROWN, fg=TEXT_WHITE,
                 font=("Arial", 14, "bold")).pack(side="left", padx=15, pady=10)
        tk.Label(header, text="200 Channels  |  FFmpeg HLS", bg=DARK_BROWN, fg=LIGHT_BROWN,
                 font=("Arial", 10)).pack(side="right", padx=15)

        # BOX 1 - CHECK / CONTROLS
        box1 = tk.LabelFrame(self.root, text="  BOX 1 - CHECK CONTROLS  ", bg=BG_WHITE, fg=DARK_BROWN,
                             font=("Arial", 10, "bold"), highlightbackground=BORDER_COLOR)
        box1.pack(fill="x", padx=10, pady=(8, 2))

        btn_style = {"bg": DARK_BROWN, "fg": TEXT_WHITE, "font": ("Arial", 10, "bold"),
                     "relief": "flat", "padx": 12, "pady": 6, "cursor": "hand2"}
        btn_light = {"bg": MEDIUM_BROWN, "fg": TEXT_WHITE, "font": ("Arial", 10, "bold"),
                     "relief": "flat", "padx": 12, "pady": 6, "cursor": "hand2"}

        tk.Button(box1, text="CHECK ALL", command=self.check_all_thread, **btn_style).pack(side="left", padx=5, pady=6)
        tk.Button(box1, text="RE-CHECK DEAD ONLY", command=self.recheck_dead_thread, **btn_light).pack(side="left", padx=5, pady=6)
        tk.Button(box1, text="CLEAR ALL", command=self.clear_all, bg=LIGHT_BROWN, fg=TEXT_DARK,
                  font=("Arial", 10, "bold"), relief="flat", padx=12, pady=6, cursor="hand2").pack(side="left", padx=5, pady=6)
        tk.Button(box1, text="OPEN FINAL FILE", command=self.open_final_file, bg=LIGHT_BROWN, fg=TEXT_DARK,
                  font=("Arial", 10, "bold"), relief="flat", padx=12, pady=6, cursor="hand2").pack(side="left", padx=5, pady=6)
        tk.Button(box1, text="COPY ALL FINAL", command=self.copy_all_final, bg=BEIGE_BG, fg=DARK_BROWN,
                  font=("Arial", 10, "bold"), relief="flat", padx=12, pady=6, cursor="hand2").pack(side="left", padx=5, pady=6)

        self.status_label = tk.Label(box1, text="Ready - Paste 1 to 200 channels in BOX 2", bg=BG_WHITE, fg=TEXT_DARK,
                                     font=("Arial", 10))
        self.status_label.pack(side="left", padx=10)
        self.autosave_label = tk.Label(box1, text="Auto-Save: ON", bg=BG_WHITE, fg=GREEN, font=("Arial", 9, "bold"))
        self.autosave_label.pack(side="left", padx=8)
        tk.Button(box1, text="IMPORT MY FILE (.m3u)", command=self.import_m3u_file, bg=GREEN, fg=TEXT_WHITE,
                  font=("Arial", 9, "bold"), relief="flat", padx=10, pady=6, cursor="hand2").pack(side="left", padx=5, pady=6)
        tk.Button(box1, text="PASTE NETWORK LINKS", command=self.paste_network_links_dialog, bg=ORANGE, fg=TEXT_WHITE,
                  font=("Arial", 9, "bold"), relief="flat", padx=10, pady=6, cursor="hand2").pack(side="left", padx=5, pady=6)

        ffmpeg_ok = "FFmpeg: FOUND" if shutil.which("ffmpeg") else "FFmpeg: NOT FOUND - Install ffmpeg"
        fg = GREEN if shutil.which("ffmpeg") else RED
        tk.Label(box1, text=ffmpeg_ok, bg=BG_WHITE, fg=fg, font=("Arial", 9, "bold")).pack(side="right", padx=8)

        # BOX 2 - INPUT
        box2 = tk.LabelFrame(self.root, text="  BOX 2 - INPUT : Channel Name + Main Live Page Link (Up to 30)  ",
                             bg=BG_WHITE, fg=DARK_BROWN, font=("Arial", 10, "bold"))
        box2.pack(fill="x", padx=10, pady=5)
        # Header row for BOX 2
        hdr = tk.Frame(box2, bg=BEIGE_BG)
        hdr.pack(fill="x", padx=5, pady=(5, 0))
        tk.Label(hdr, text="#", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=4).pack(side="left")
        tk.Label(hdr, text="Channel Name", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=28).pack(side="left")
        tk.Label(hdr, text="Main Live Page Link", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=68).pack(side="left")
        tk.Label(hdr, text="Status", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=12).pack(side="left")
        tk.Label(hdr, text="Action", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=12).pack(side="left")

        self.input_canvas_outer, self.input_inner = self.make_scroll_area(box2, height=190)
        self.input_rows = []
        for i in range(MAX_CHANNELS):
            self.add_input_row(i)

        # BOX 4 - INTERMEDIATE (Video + Audio)
        box4 = tk.LabelFrame(self.root, text="  BOX 4 - CHECK RESULT : Channel + Video M3U8 + Audio M3U8  ",
                             bg=BG_WHITE, fg=DARK_BROWN, font=("Arial", 10, "bold"))
        box4.pack(fill="x", padx=10, pady=5)
        hdr4 = tk.Frame(box4, bg=BEIGE_BG)
        hdr4.pack(fill="x", padx=5, pady=(5, 0))
        tk.Label(hdr4, text="Channel", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=22).pack(side="left")
        tk.Label(hdr4, text="Video M3U8 Link", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=52).pack(side="left")
        tk.Label(hdr4, text="Audio M3U8 Link", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=52).pack(side="left")
        tk.Label(hdr4, text="Copy Buttons appear automatically per channel", bg=BEIGE_BG, fg=MEDIUM_BROWN,
                 font=("Arial", 8, "italic")).pack(side="left", padx=5)

        # First two BOX 4 rows are reserved for channels with permanent Video/Audio URLs.
        fixed_box = tk.Frame(box4, bg=BEIGE_BG)
        fixed_box.pack(fill="x", padx=5, pady=(4, 2))
        for fixed_idx in range(2):
            fixed_row = tk.Frame(fixed_box, bg=LIGHT_BEIGE if fixed_idx % 2 else BG_WHITE)
            fixed_row.pack(fill="x", pady=1)
            row_bg = LIGHT_BEIGE if fixed_idx % 2 else BG_WHITE
            tk.Label(fixed_row, text=f"FIXED {fixed_idx + 1}", bg=row_bg, fg=ORANGE,
                     font=("Arial", 9, "bold"), width=4, anchor="w").pack(side="left", padx=2)
            name_entry = tk.Entry(fixed_row, width=18, font=("Arial", 8), bg=BG_WHITE)
            name_entry.pack(side="left", padx=2)
            name_entry.insert(0, f"Fixed Channel {fixed_idx + 1}")
            video_entry = tk.Entry(fixed_row, width=52, font=("Arial", 8), bg=BG_WHITE)
            video_entry.pack(side="left", padx=2)
            audio_entry = tk.Entry(fixed_row, width=52, font=("Arial", 8), bg=BG_WHITE)
            audio_entry.pack(side="left", padx=2)
            for entry in (name_entry, video_entry, audio_entry):
                entry.bind("<KeyRelease>", self.save_manual_links_event)
                entry.bind("<FocusOut>", self.save_manual_links_event)
            self.fixed_channel_rows.append({"name_entry": name_entry, "video_entry": video_entry,
                                            "audio_entry": audio_entry})

        self.inter_canvas_outer, self.inter_inner = self.make_scroll_area(box4, height=145)
        self.inter_row_widgets = []

        # CONVERT BUTTON - below BOX 4
        convert_frame = tk.Frame(self.root, bg=BG_WHITE)
        convert_frame.pack(fill="x", padx=10, pady=2)
        action_row = tk.Frame(convert_frame, bg=BG_WHITE)
        action_row.pack(fill="x", padx=5, pady=4)
        tk.Button(action_row, text="CONVERT  -  Run FFmpeg and Build M3U8",
                  command=self.convert_all_thread, bg=DARK_BROWN, fg=TEXT_WHITE,
                  font=("Arial", 11, "bold"), relief="flat", padx=15, pady=9, cursor="hand2").pack(side="left", fill="x", expand=True, padx=(0, 4))
        tk.Button(action_row, text="EXPORT FOR RENDER",
                  command=self.export_render_config, bg=GREEN, fg=TEXT_WHITE,
                  font=("Arial", 10, "bold"), relief="flat", padx=15, pady=9, cursor="hand2").pack(side="left", padx=(4, 0))
        tk.Label(convert_frame, text="CONVERT starts FFmpeg stream-copy HLS locally. EXPORT FOR RENDER saves channel source settings for the 4-hour server refresh.",
                 bg=BG_WHITE, fg=MEDIUM_BROWN, font=("Arial", 9, "italic")).pack()

        # BOX 3 - FINAL
        box3 = tk.LabelFrame(self.root, text="  BOX 3 - FINAL RESULT : Channel + Ready Combined M3U8  ",
                             bg=BG_WHITE, fg=DARK_BROWN, font=("Arial", 10, "bold"))
        box3.pack(fill="x", padx=10, pady=5)
        hdr3 = tk.Frame(box3, bg=BEIGE_BG)
        hdr3.pack(fill="x", padx=5, pady=(5, 0))
        tk.Label(hdr3, text="Channel", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=26).pack(side="left")
        tk.Label(hdr3, text="Final Ready M3U8 Link / File", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=78).pack(side="left")
        tk.Label(hdr3, text="Copy", bg=BEIGE_BG, fg=DARK_BROWN, font=("Arial", 9, "bold"), width=12).pack(side="left")

        self.final_canvas_outer, self.final_inner = self.make_scroll_area(box3, height=170)
        self.final_row_widgets = []

        # Footer
        footer = tk.Frame(self.root, bg=BG_WHITE)
        footer.pack(fill="x", padx=10, pady=2)
        tk.Label(footer, text="Output file is always the SAME file:  final.m3u8  in the same folder as this script. Every check / convert updates that same file, no new file per check.",
                 bg=BG_WHITE, fg=TEXT_DARK, font=("Arial", 9)).pack(side="left")

    def make_scroll_area(self, parent, height=170):
        outer = tk.Frame(parent, bg=BG_WHITE)
        outer.pack(fill="x", padx=5, pady=5)
        canvas = tk.Canvas(outer, bg=BG_WHITE, height=height, highlightthickness=1, highlightbackground=BORDER_COLOR)
        scrollbar = tk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG_WHITE)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        return outer, inner

    def add_input_row(self, idx):
        row = tk.Frame(self.input_inner, bg=BG_WHITE)
        row.pack(fill="x", pady=1)
        # Alternate row color
        bg = BG_WHITE if idx % 2 == 0 else LIGHT_BEIGE
        row.configure(bg=bg)
        tk.Label(row, text=str(idx + 1), bg=bg, fg=TEXT_DARK, font=("Arial", 9), width=4).pack(side="left")
        name_e = tk.Entry(row, width=28, font=("Arial", 9), bg=BG_WHITE, fg=TEXT_DARK, highlightbackground=BORDER_COLOR, highlightthickness=1)
        name_e.pack(side="left", padx=2)
        link_e = tk.Entry(row, width=68, font=("Arial", 9), bg=BG_WHITE, fg=TEXT_DARK, highlightbackground=BORDER_COLOR, highlightthickness=1)
        link_e.pack(side="left", padx=2)
        name_e.bind("<KeyRelease>", self.schedule_auto_save)
        name_e.bind("<FocusOut>", self.schedule_auto_save)
        link_e.bind("<KeyRelease>", self.schedule_auto_save)
        link_e.bind("<FocusOut>", self.schedule_auto_save)
        status_l = tk.Label(row, text="Empty", bg=bg, fg=GRAY, font=("Arial", 9), width=12)
        status_l.pack(side="left", padx=2)
        # Re-check button per row - for dead channels
        re_btn = tk.Button(row, text="Re-Check", command=lambda i=idx: self.recheck_single_thread(i),
                           bg=LIGHT_BROWN, fg=TEXT_DARK, font=("Arial", 8, "bold"), relief="flat", padx=6, pady=2, cursor="hand2")
        re_btn.pack(side="left", padx=2)
        self.input_rows.append({"name_entry": name_e, "link_entry": link_e, "status": status_l, "row_frame": row})

    def schedule_auto_save(self, event=None):
        if self._is_loading:
            return
        try:
            if self._save_after_id:
                self.root.after_cancel(self._save_after_id)
        except Exception:
            pass
        self._save_after_id = self.root.after(600, self.save_channels_auto)
    def save_channels_auto(self):
        if self._is_loading:
            return
        try:
            data = []
            for r in self.input_rows:
                name = r["name_entry"].get().strip()
                link = r["link_entry"].get().strip()
                if name or link:
                    data.append({"name": name, "link": link})
            with open(self.channels_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            try:
                now = datetime.datetime.now().strftime("%H:%M:%S")
                if hasattr(self, "autosave_label"):
                    self.autosave_label.config(text=f"Auto-Saved: {len(data)} channels - {now}", fg=GREEN)
            except Exception:
                pass
        except Exception:
            pass
    def load_saved_channels(self):
        if not os.path.exists(self.channels_path):
            return
        try:
            self._is_loading = True
            with open(self.channels_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for i, item in enumerate(data[:MAX_CHANNELS]):
                self.input_rows[i]["name_entry"].delete(0, tk.END)
                self.input_rows[i]["name_entry"].insert(0, item.get("name", ""))
                self.input_rows[i]["link_entry"].delete(0, tk.END)
                self.input_rows[i]["link_entry"].insert(0, item.get("link", ""))
                self.input_rows[i]["status"].config(text="Saved", fg=GRAY)
            if data:
                self.set_status(f"Loaded {len(data)} saved channels from {CHANNELS_FILE}")
        except Exception:
            pass
        finally:
            self._is_loading = False
    def stop_local_ffmpeg_processes(self):
        for proc in list(self.ffmpeg_processes.values()):
            try:
                if proc and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except Exception:
                pass
        self.ffmpeg_processes.clear()

    def on_close(self):
        try:
            self.save_channels_auto()
            self.save_manual_links()
        except Exception:
            pass
        self.stop_local_ffmpeg_processes()
        try:
            self.root.destroy()
        except Exception:
            pass
    def paste_network_links_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Paste Network Links - Video + Audio")
        win.geometry("700x300")
        win.configure(bg=BG_WHITE)
        tk.Label(win, text="Paste Network Links (from Browser -> Network)", bg=BG_WHITE, fg=DARK_BROWN, font=("Arial", 11, "bold")).pack(pady=8)
        tk.Label(win, text="Channel Name:", bg=BG_WHITE, fg=TEXT_DARK, font=("Arial", 10)).pack(anchor="w", padx=15)
        name_e = tk.Entry(win, width=80, font=("Arial", 10))
        name_e.pack(padx=15, pady=2, fill="x")
        tk.Label(win, text="Video M3U8 Link (live-h264-...m3u8):", bg=BG_WHITE, fg=TEXT_DARK, font=("Arial", 10)).pack(anchor="w", padx=15)
        video_e = tk.Entry(win, width=80, font=("Arial", 9))
        video_e.pack(padx=15, pady=2, fill="x")
        tk.Label(win, text="Audio M3U8 Link (live-aac-...m3u8):", bg=BG_WHITE, fg=TEXT_DARK, font=("Arial", 10)).pack(anchor="w", padx=15)
        audio_e = tk.Entry(win, width=80, font=("Arial", 9))
        audio_e.pack(padx=15, pady=2, fill="x")
        def save_manual():
            name = name_e.get().strip() or f"Channel {len(self.intermediate_results)+1}"
            video = video_e.get().strip()
            audio = audio_e.get().strip()
            if not video:
                messagebox.showwarning("Missing", "Paste at least Video M3U8 link")
                return
            used = [r["index"] for r in self.intermediate_results]
            nxt = 2
            while nxt in used:
                nxt += 1
            self.intermediate_results.append({"index": nxt, "name": name, "video": video, "audio": audio, "status": "Live - Manual", "final": ""})
            self.refresh_intermediate_ui()
            self.save_manual_links()
            self.set_status(f"Manual Network links added for {name} - Now press CONVERT")
            win.destroy()
        tk.Button(win, text="ADD TO BOX 4", command=save_manual, bg=DARK_BROWN, fg=TEXT_WHITE, font=("Arial", 11, "bold"), relief="flat", padx=15, pady=8).pack(pady=12)
    def import_m3u_file(self):
        from tkinter import filedialog
        fpath = filedialog.askopenfilename(title="Choose your M3U file (90 channels)", filetypes=[("M3U files", "*.m3u *.m3u8"), ("All files", "*.*")])
        if not fpath:
            return
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception as e:
            messagebox.showerror("Error", f"Cannot read file: {e}")
            return
        # Parse #EXTINF:-1,Name  + next line URL
        lines = content.splitlines()
        items = []
        cur_name = ""
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#EXTINF"):
                # After comma is name
                if "," in line:
                    cur_name = line.split(",", 1)[1].strip()
                else:
                    cur_name = "Channel"
            elif line.startswith("http"):
                if cur_name:
                    items.append({"name": cur_name, "link": line})
                    cur_name = ""
        if not items:
            messagebox.showinfo("No Channels", "No channels found in this file")
            return
        # Fill BOX 2, keep existing if any, fill empty rows first
        self._is_loading = True
        try:
            # Find first empty row
            idx = 0
            for r in self.input_rows:
                if not r["name_entry"].get().strip() and not r["link_entry"].get().strip():
                    break
                idx += 1
            added = 0
            for it in items:
                if idx >= len(self.input_rows):
                    break
                self.input_rows[idx]["name_entry"].delete(0, tk.END)
                self.input_rows[idx]["name_entry"].insert(0, it["name"][:40])
                self.input_rows[idx]["link_entry"].delete(0, tk.END)
                self.input_rows[idx]["link_entry"].insert(0, it["link"])
                self.input_rows[idx]["status"].config(text="Imported", fg=GRAY)
                idx += 1
                added += 1
            self.set_status(f"Imported {added} channels from your file - Now press CHECK ALL")
            self.save_channels_auto()
            if len(items) > added:
                messagebox.showinfo("Imported", f"Imported {added} channels.")
            else:
                messagebox.showinfo("Done", f"Imported {added} channels - Press CHECK ALL")
        finally:
            self._is_loading = False
    def save_manual_links_event(self, event=None):
        self.save_manual_links()

    def save_manual_links(self):
        try:
            fixed = []
            for row in self.fixed_channel_rows:
                name = row["name_entry"].get().strip()
                video = row["video_entry"].get().strip()
                audio = row["audio_entry"].get().strip()
                fixed.append({"name": name, "video": video, "audio": audio})
            channels = [{"name": it["name"], "video": it["video"], "audio": it["audio"]}
                        for it in self.intermediate_results]
            with open(self.manual_path, "w", encoding="utf-8") as f:
                json.dump({"fixed_channels": fixed, "channels": channels}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def load_manual_links(self):
        if not os.path.exists(self.manual_path):
            return
        try:
            with open(self.manual_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            # New format stores the two permanent rows separately. Old list format remains supported.
            if isinstance(saved, dict):
                fixed = saved.get("fixed_channels", [])
                for i, it in enumerate(fixed[:2]):
                    row = self.fixed_channel_rows[i]
                    row["name_entry"].delete(0, tk.END)
                    row["name_entry"].insert(0, it.get("name", f"Fixed Channel {i+1}"))
                    row["video_entry"].insert(0, it.get("video", ""))
                    row["audio_entry"].insert(0, it.get("audio", ""))
                data = saved.get("channels", [])
            else:
                data = saved
            for i, it in enumerate(data):
                self.intermediate_results.append({"index": i, "name": it.get("name", ""),
                    "video": it.get("video", ""), "audio": it.get("audio", ""),
                    "status": "Saved - Manual", "final": ""})
            if data:
                self.refresh_intermediate_ui()
            if data or any(r["video_entry"].get().strip() for r in self.fixed_channel_rows):
                self.set_status("Loaded saved fixed and manual Video+Audio links")
        except Exception:
            pass
    # ---------- COPY ----------
    def copy_to_clipboard(self, text):
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()
        self.set_status("Copied to clipboard")

    def set_status(self, msg):
        try:
            self.status_label.config(text=msg)
        except Exception:
            pass

    # ---------- CHECK ----------
    def get_input_channels(self):
        channels = []
        for i, r in enumerate(self.input_rows):
            name = r["name_entry"].get().strip()
            link = r["link_entry"].get().strip()
            if link:
                if not name:
                    name = f"Channel {i+1}"
                channels.append((i, name, link))
        return channels

    def check_all_thread(self):
        t = threading.Thread(target=self.check_all, daemon=True)
        t.start()

    def recheck_dead_thread(self):
        t = threading.Thread(target=self.check_dead_only, daemon=True)
        t.start()

    def recheck_single_thread(self, idx):
        t = threading.Thread(target=lambda: self.check_single(idx), daemon=True)
        t.start()

    def check_all(self):
        channels = self.get_input_channels()
        if not channels:
            self.root.after(0, lambda: messagebox.showinfo("No Channels", "Paste at least one main live page link in BOX 2"))
            return
        self.root.after(0, lambda: self.set_status(f"Checking {len(channels)} channels... Please wait"))
        # Clear previous intermediate if full re-check
        self.intermediate_results = []
        self.root.after(0, self.refresh_intermediate_ui_empty)
        for idx, name, link in channels:
            self.check_single(idx, update_ui=True, name_override=name, link_override=link)
        self.root.after(0, lambda: self.set_status(f"Check finished - {len(self.intermediate_results)} channels processed"))
        self.root.after(0, self.refresh_intermediate_ui)

    def check_dead_only(self):
        channels = self.get_input_channels()
        if not channels:
            return
        dead_indices = []
        for idx, name, link in channels:
            status_text = self.input_rows[idx]["status"].cget("text")
            if status_text in ("Dead", "No m3u8", "Error"):
                dead_indices.append((idx, name, link))
        if not dead_indices:
            self.root.after(0, lambda: self.set_status("No dead channels to re-check"))
            return
        self.root.after(0, lambda: self.set_status(f"Re-checking {len(dead_indices)} dead channels..."))
        for idx, name, link in dead_indices:
            self.check_single(idx, update_ui=True, name_override=name, link_override=link)
        self.root.after(0, self.refresh_intermediate_ui)
        self.root.after(0, lambda: self.set_status("Re-check dead finished"))

    def check_single(self, idx, update_ui=False, name_override=None, link_override=None):
        if name_override is None:
            name = self.input_rows[idx]["name_entry"].get().strip() or f"Channel {idx+1}"
            link = self.input_rows[idx]["link_entry"].get().strip()
        else:
            name = name_override
            link = link_override
        if not link:
            return
        self.root.after(0, lambda: self.update_input_status(idx, "Checking...", ORANGE))
        video, audio, msg = get_audio_video_from_page(link)
        if video is None and audio and "Direct Audio" in msg:
            video = audio
            audio = ""
        if video:
            # Update or add in intermediate_results
            existing = None
            for item in self.intermediate_results:
                if item["index"] == idx:
                    existing = item
                    break
            if existing:
                existing.update({"name": name, "video": video, "audio": audio or "", "status": "Live"})
            else:
                self.intermediate_results.append({"index": idx, "name": name, "video": video, "audio": audio or "", "status": "Live", "final": ""})
            self.root.after(0, lambda: self.update_input_status(idx, "Live", GREEN))
        else:
            self.root.after(0, lambda: self.update_input_status(idx, "Dead", RED))
            # Keep old result if exists, but mark dead
            for item in self.intermediate_results:
                if item["index"] == idx:
                    item["status"] = "Dead"
        if update_ui:
            self.root.after(0, self.refresh_intermediate_ui)

    def update_input_status(self, idx, text, color):
        try:
            lbl = self.input_rows[idx]["status"]
            lbl.config(text=text, fg=color)
        except Exception:
            pass

    # ---------- INTERMEDIATE UI - Dynamic Copy Buttons ----------
    def refresh_intermediate_ui_empty(self):
        for w in self.inter_inner.winfo_children():
            w.destroy()
        self.inter_row_widgets = []

    def refresh_intermediate_ui(self):
        try:
            self.save_manual_links()
        except Exception:
            pass
        # Clear and rebuild - number of Copy buttons = number of channels
        for w in self.inter_inner.winfo_children():
            w.destroy()
        self.inter_row_widgets = []
        # Sort by index
        sorted_results = sorted(self.intermediate_results, key=lambda x: x["index"])
        for item in sorted_results:
            row = tk.Frame(self.inter_inner, bg=BG_WHITE)
            row.pack(fill="x", pady=2, padx=2)
            bg = BG_WHITE if item["index"] % 2 == 0 else LIGHT_BEIGE
            row.configure(bg=bg)
            tk.Label(row, text=item["name"], bg=bg, fg=TEXT_DARK, font=("Arial", 9, "bold"), width=22, anchor="w").pack(side="left", padx=2)
            v_entry = tk.Entry(row, width=52, font=("Arial", 8), bg=BG_WHITE, fg=TEXT_DARK)
            v_entry.insert(0, item["video"])
            v_entry.pack(side="left", padx=2)
            a_entry = tk.Entry(row, width=52, font=("Arial", 8), bg=BG_WHITE, fg=TEXT_DARK)
            a_entry.insert(0, item["audio"] if item["audio"] else "Combined - No separate audio")
            a_entry.pack(side="left", padx=2)
            # Dynamic Copy Buttons - created per channel automatically
            # If 1 channel -> 1 set of buttons, if 2 channels -> 2 sets, etc.
            btn_v = tk.Button(row, text="Copy Video", command=lambda t=item["video"]: self.copy_to_clipboard(t),
                              bg=DARK_BROWN, fg=TEXT_WHITE, font=("Arial", 8, "bold"), relief="flat", padx=6, pady=2, cursor="hand2")
            btn_v.pack(side="left", padx=2)
            if item["audio"]:
                btn_a = tk.Button(row, text="Copy Audio", command=lambda t=item["audio"]: self.copy_to_clipboard(t),
                                  bg=MEDIUM_BROWN, fg=TEXT_WHITE, font=("Arial", 8, "bold"), relief="flat", padx=6, pady=2, cursor="hand2")
                btn_a.pack(side="left", padx=2)
            else:
                tk.Label(row, text="Combined", bg=bg, fg=GREEN, font=("Arial", 8, "bold")).pack(side="left", padx=2)
            self.inter_row_widgets.append(row)

    # ---------- RENDER CONFIG EXPORT ----------
    def export_render_config(self):
        """Export clean source settings for the headless Render service."""
        channels = []
        used_slugs = set()

        def unique_slug(name, index):
            base = sanitize_filename(name).lower().strip("_") or f"channel_{index}"
            candidate = base
            suffix = 2
            while candidate in used_slugs:
                candidate = f"{base}_{suffix}"
                suffix += 1
            used_slugs.add(candidate)
            return candidate

        for fixed_idx, row in enumerate(self.fixed_channel_rows, start=1):
            name = row["name_entry"].get().strip() or f"Fixed Channel {fixed_idx}"
            video = row["video_entry"].get().strip()
            audio = row["audio_entry"].get().strip()
            if video or audio:
                if not video:
                    messagebox.showwarning("Missing fixed video URL", f"FIXED {fixed_idx}: enter the Video M3U8 URL.")
                    return
                channels.append({
                    "name": name,
                    "slug": unique_slug(name, len(channels) + 1),
                    "mode": "fixed",
                    "video_url": video,
                    "audio_url": audio,
                })

        for idx, row in enumerate(self.input_rows, start=1):
            name = row["name_entry"].get().strip() or f"Channel {idx}"
            page_url = row["link_entry"].get().strip()
            if page_url:
                channels.append({
                    "name": name,
                    "slug": unique_slug(name, len(channels) + 1),
                    "mode": "page",
                    "page_url": page_url,
                })

        if not channels:
            messagebox.showinfo("No channels", "Add the two fixed channels and/or normal channel page links before exporting.")
            return

        config = {
            "schema_version": 1,
            "refresh_interval_hours": 4,
            "channels": channels,
        }
        config_path = os.path.join(self.base_dir, "render_config.json")
        temp_path = config_path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        os.replace(temp_path, config_path)
        fixed_count = sum(1 for item in channels if item["mode"] == "fixed")
        page_count = sum(1 for item in channels if item["mode"] == "page")
        messagebox.showinfo(
            "Render config exported",
            f"Saved {config_path}\n\nFixed channels: {fixed_count}\nNormal page channels: {page_count}\nTotal: {len(channels)}\n\nCopy this file's contents into Render Secret Files as render_config.json when deploying.",
        )

    # ---------- CONVERT ----------
    def convert_all_thread(self):
        t = threading.Thread(target=self.convert_all, daemon=True)
        t.start()

    def convert_all(self):
        has_fixed = any(r["video_entry"].get().strip() for r in self.fixed_channel_rows)
        if not self.intermediate_results and not has_fixed:
            self.root.after(0, lambda: messagebox.showinfo("No Data", "Add fixed links or check channels first in BOX 4, then Convert"))
            return
        if not shutil.which("ffmpeg"):
            self.root.after(0, lambda: messagebox.showerror("FFmpeg missing", "FFmpeg is required. Install it and make sure ffmpeg.exe is in PATH."))
            return

        self.root.after(0, lambda: self.set_status("Starting FFmpeg for each channel..."))
        items_to_convert = []
        for fixed_idx, row in enumerate(self.fixed_channel_rows):
            name = row["name_entry"].get().strip() or f"Fixed Channel {fixed_idx + 1}"
            video = row["video_entry"].get().strip()
            audio = row["audio_entry"].get().strip()
            if video:
                items_to_convert.append({"index": fixed_idx - 2, "name": name, "video": video,
                                         "audio": audio, "fixed": True, "page_url": ""})

        for item in sorted(self.intermediate_results, key=lambda x: x["index"]):
            copied = dict(item)
            idx = copied.get("index", 0)
            copied["fixed"] = False
            copied["page_url"] = self.input_rows[idx]["link_entry"].get().strip() if 0 <= idx < len(self.input_rows) else ""
            items_to_convert.append(copied)

        results = []
        started_count = 0
        for sequence, item in enumerate(items_to_convert, start=1):
            name = item.get("name") or f"Channel {sequence}"
            video = (item.get("video") or "").strip()
            audio = (item.get("audio") or "").strip()
            page_url = (item.get("page_url") or "").strip()

            # Refresh ordinary page links at Convert time; fixed rows remain untouched.
            if not item.get("fixed") and page_url and ".m3u8" not in page_url.lower():
                try:
                    fresh_video, fresh_audio, extract_message = get_audio_video_from_page(page_url)
                    if fresh_video:
                        video = fresh_video
                        audio = fresh_audio or ""
                        item["video"] = video
                        item["audio"] = audio
                except Exception:
                    pass

            if not video:
                results.append({"index": item.get("index", sequence), "name": name, "final": "FFmpeg failed: no source URL"})
                continue

            safe = sanitize_filename(name).lower()
            channel_key = f"{safe}_{sequence}"
            channel_dir = os.path.join(self.output_dir, "streams", channel_key)
            referer = None
            if "dailymotion.com" in page_url.lower() or "dmcdn.net" in page_url.lower():
                referer = "https://www.dailymotion.com/"

            # Stop a previous local test run for the same key before replacing its files.
            old_proc = self.ffmpeg_processes.get(channel_key)
            if old_proc and old_proc.poll() is None:
                try:
                    old_proc.terminate()
                    old_proc.wait(timeout=3)
                except Exception:
                    try:
                        old_proc.kill()
                    except Exception:
                        pass

            try:
                proc = start_ffmpeg_hls(video, audio, channel_dir, referer=referer, startup_timeout=30)
                self.ffmpeg_processes[channel_key] = proc
                write_channel_master(channel_dir, name)
                final_link = f"output/streams/{channel_key}/master.m3u8"
                results.append({"index": item.get("index", sequence), "name": name, "final": final_link})
                started_count += 1
            except Exception as exc:
                results.append({"index": item.get("index", sequence), "name": name,
                                "final": f"FFmpeg ERROR: {str(exc)[:220]}"})

            self.root.after(0, lambda n=name: self.set_status(f"FFmpeg started: {n}"))

        self.final_results = results
        self.save_final_file()
        self.root.after(0, self.refresh_final_ui)
        self.root.after(0, lambda: self.set_status(
            f"FFmpeg running for {started_count}/{len(items_to_convert)} channels. Local streams stop when this app closes."))

    def refresh_final_ui(self):
        for w in self.final_inner.winfo_children():
            w.destroy()
        self.final_row_widgets = []
        for item in sorted(self.final_results, key=lambda x: x["index"]):
            row = tk.Frame(self.final_inner, bg=BG_WHITE)
            row.pack(fill="x", pady=2, padx=2)
            bg = BG_WHITE if item["index"] % 2 == 0 else LIGHT_BEIGE
            row.configure(bg=bg)
            tk.Label(row, text=item["name"], bg=bg, fg=TEXT_DARK, font=("Arial", 9, "bold"), width=26, anchor="w").pack(side="left", padx=2)
            f_entry = tk.Entry(row, width=78, font=("Arial", 9), bg=BG_WHITE, fg=TEXT_DARK)
            f_entry.insert(0, item["final"])
            f_entry.pack(side="left", padx=2)
            # Dynamic Copy Button - one per channel, appears automatically
            btn = tk.Button(row, text="Copy", command=lambda t=item["final"]: self.copy_to_clipboard(t),
                            bg=DARK_BROWN, fg=TEXT_WHITE, font=("Arial", 9, "bold"), relief="flat", padx=10, pady=2, cursor="hand2")
            btn.pack(side="left", padx=2)
            self.final_row_widgets.append(row)

    def copy_all_final(self):
        if not self.final_results:
            messagebox.showinfo("No Data", "No final links yet. Convert first.")
            return
        text = "\n".join([f"{r['name']} - {r['final']}" for r in sorted(self.final_results, key=lambda x: x["index"])])
        self.copy_to_clipboard(text)

    # ---------- PERSISTENT FILE ----------
    def save_final_file(self):
        """Write a normal IPTV M3U list that points to each local FFmpeg master playlist."""
        try:
            lines = ["#EXTM3U"]
            for item in sorted(self.final_results, key=lambda x: x["index"]):
                final_entry = item["final"]
                if final_entry.startswith("FFmpeg ERROR:"):
                    continue
                lines.append(f'#EXTINF:-1,{item["name"]}')
                lines.append(final_entry)
            content = "\n".join(lines) + "\n"
            with open(self.final_path, "w", encoding="utf-8") as f:
                f.write(content)
        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("Save Error", f"Could not save {FINAL_FILE}: {e}"))

    def load_existing_final(self):
        # On startup, if final.m3u8 already exists, load it to continue on SAME file
        if not os.path.exists(self.final_path):
            return
        try:
            with open(self.final_path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            temp = []
            idx = 0
            for i, line in enumerate(lines):
                if line.startswith("#EXTINF"):
                    name = line.split(",", 1)[1] if "," in line else f"Channel {idx+1}"
                    if i + 1 < len(lines):
                        link = lines[i + 1].strip()
                        if link and not link.startswith("#"):
                            temp.append({"index": idx, "name": name, "final": link})
                            idx += 1
            if temp:
                self.final_results = temp
                self.refresh_final_ui()
                self.set_status(f"Loaded existing {FINAL_FILE} - Continuing on same file")
        except Exception:
            pass

    def open_final_file(self):
        if os.path.exists(self.final_path):
            try:
                if os.name == "nt":
                    os.startfile(self.final_path)
                else:
                    subprocess.Popen(["xdg-open", self.final_path])
            except Exception as e:
                messagebox.showinfo("Final File", f"File location: {self.final_path}\n{e}")
        else:
            messagebox.showinfo("Final File", f"No {FINAL_FILE} yet. Check + Convert first.\nIt will be created in: {self.final_path}")

    def clear_all(self):
        if not messagebox.askyesno("Clear", "Clear all inputs and results? Final file will stay as is."):
            return
        for r in self.input_rows:
            r["name_entry"].delete(0, tk.END)
            r["link_entry"].delete(0, tk.END)
            r["status"].config(text="Empty", fg=GRAY)
        self.intermediate_results = []
        for row in self.fixed_channel_rows:
            for key in ("name_entry", "video_entry", "audio_entry"):
                row[key].delete(0, tk.END)
        self.final_results = []
        self.stop_local_ffmpeg_processes()
        self.refresh_intermediate_ui_empty()
        for w in self.final_inner.winfo_children():
            w.destroy()
        self.set_status("Cleared - Ready")
        self.save_channels_auto()
        try:
            if os.path.exists(self.manual_path):
                os.remove(self.manual_path)
        except Exception:
            pass


def main():
    root = tk.Tk()
    app = LiveCheckerApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
