LIVE CHECKER + RENDER HLS SERVICE
=================================

WHAT IS INCLUDED
----------------
- Live-Checker.py: Windows desktop program. Keeps the current Tkinter interface,
  and keeps the first two BOX 4 rows for fixed Video/Audio M3U8 links.
- CONVERT: starts FFmpeg with stream copy (-c copy), creates a muxed HLS output
  per checked channel, and writes final.m3u8. Local FFmpeg processes remain on
  while the desktop app is open; closing the app stops those local test streams.
- EXPORT FOR RENDER: exports render_config.json containing the two fixed rows
  and the normal source-page links from BOX 2.
- render_service.py: headless Render web service, automatic extraction refresh
  every 4 hours, FFmpeg HLS output, stable channel URLs, /playlist.m3u and /health.
- Dockerfile: installs FFmpeg and Chromium for the optional Playwright fallback.

WINDOWS DESKTOP SETUP
---------------------
1. Install Python 3.10+.
2. Install FFmpeg and make sure ffmpeg.exe is available in PATH.
3. In this folder run:
      py -m pip install -r requirements-desktop.txt
   If a source requires browser-based extraction, also run:
      py -m playwright install chromium
4. Run:
      py Live-Checker.py
5. Enter the 8 normal page URLs in BOX 2.
6. Enter the two fixed channels' names, video M3U8 and audio M3U8 in the first
   two FIXED rows in BOX 4.
7. For local FFmpeg testing, press CHECK ALL for normal channels, then CONVERT.
8. Press EXPORT FOR RENDER. This writes render_config.json in this folder.

RENDER DEPLOYMENT
-----------------
1. Export render_config.json from the desktop app after entering your channels.
2. Put the project folder (without render_config.json) in a Git repository.
   The config file contains source links, so keep it out of public source control.
3. In Render choose New -> Blueprint and connect that repository; Render reads
   render.yaml. Or create a Docker Web Service using the Dockerfile.
4. In the Render service, open Environment -> Secret Files and add a file named
   render_config.json. Paste the full contents of the exported local file, then
   save and deploy. The service reads it from /etc/secrets/render_config.json.
5. Keep plan=free only for initial testing. Set an ADMIN_TOKEN environment secret
   in Render if you want to enable the manual POST /admin/refresh endpoint.
6. After deployment, check:
      https://YOUR-SERVICE.onrender.com/health
      https://YOUR-SERVICE.onrender.com/playlist.m3u

STABLE LINKS
------------
Each channel's stable IPTV URL follows this form:
      https://YOUR-SERVICE.onrender.com/channels/CHANNEL_SLUG/master.m3u8
The master URL stays fixed. Its inner media URL and FFmpeg input URLs can be
refreshed. The service also publishes one aggregate playlist at /playlist.m3u.

IMPORTANT LIMITATIONS
---------------------
- No real channel URLs are included. Actual extraction and FFmpeg playback must
  be tested using the user's sources; some sites can require cookies, browser
  state, or headers not exposed by the current extractor.
- FFmpeg uses -c copy; it does not re-encode. The source codecs/containers must
  be compatible with HLS and with the user's IPTV player.
- A refresh of a normal channel starts a replacement FFmpeg generation. Existing
  viewers may need to reconnect when a source refresh occurs; the channel's
  top-level IPTV URL does not change.
- Fixed rows are not re-extracted every 4 hours. Their FFmpeg process is kept
  running and is restarted from the same fixed inputs only if it exits.
- The service writes live HLS segments to Render's ephemeral filesystem. It
  rebuilds them after a service restart; they are not an archive.
- Render Free web services can sleep after 15 minutes without inbound traffic,
  can restart, have 750 instance-hours per workspace/month, and have limited
  CPU/RAM/bandwidth. The service includes a best-effort 5-minute public health
  self-request, but Render does not promise uninterrupted 24/7 operation on the
  Free plan. Ten concurrent FFmpeg inputs may exceed free resources depending
  on bitrate/source behavior. Load-test before relying on it.
- If the service sleeps/restarts, live FFmpeg processes stop; the next startup
  initiates a refresh and creates fresh HLS outputs.
- Future channel additions: add/edit them in the desktop app, press EXPORT FOR
  RENDER, replace the contents of the Render Secret File named render_config.json,
  and save/deploy. No source-code change is needed just to add a channel.

TROUBLESHOOTING
---------------
- If CONVERT says FFmpeg missing, install FFmpeg and add its bin folder to PATH.
- See output/streams/<channel>/ffmpeg.log for local FFmpeg errors.
- On Render, check service Logs and /health -> last_refresh_results.
- If a channel fails to extract on Render, test whether its source page can be
  reached without a login/cookie or other browser-specific session.
