"""Shared stream extraction helpers. No GUI dependencies."""
import os
import re
from urllib.parse import urljoin

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False
    import urllib.request
    import urllib.error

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
            
            launch_options = {"headless": True}
            chromium_path = os.environ.get("CHROMIUM_PATH")
            if chromium_path:
                launch_options["executable_path"] = chromium_path
                launch_options["args"] = ["--no-sandbox", "--disable-dev-shm-usage"]
            browser = p.chromium.launch(**launch_options)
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


