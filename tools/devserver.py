"""Serve the UI for development and screenshots, without touching real user data.

    python tools/devserver.py                 # http://127.0.0.1:8799
    http://127.0.0.1:8799/                    # the app, sandboxed
    http://127.0.0.1:8799/shot/pastel/full    # a forced theme and a faked state

The app normally writes to %APPDATA%/Y2obi and ~/Downloads/Y2obi. This points
both at a throwaway directory first, so a dev session can never overwrite the
real config, delete the real models, or drop files in the user's Downloads.

/shot/<theme>[/<state>] renders the page with `data-theme` rewritten and the
DOM driven into a state that would otherwise need a real download, which is what
makes headless screenshots reproducible. States: empty, full, done, txt, file,
fileaudio, analyzing, downloading, converting, transcribing, settings,
settings-update, focus, update, update-progress, update-badge.

Two traps this file works around, both of which produced convincing wrong
answers before:

  * CSS transitions do not advance under Chromium's --virtual-time-budget, so a
    state reached by .click() screenshots with its *previous* colours. Hence the
    injected `transition: none`.
  * pywebview injects window.pywebview only after the document loads. Stubbing
    it synchronously here is a lie the real app does not tell, so anything about
    that timing has to be verified in the built exe, never here.
"""
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SANDBOX = os.path.join(tempfile.gettempdir(), "y2obi_devserver")
os.environ.setdefault("Y2OBI_HOME", os.path.join(SANDBOX, "home"))
os.environ.setdefault("Y2OBI_OUTPUT", os.path.join(SANDBOX, "downloads"))

import app.server as server  # noqa: E402  (must follow the env setup)
from flask import Response  # noqa: E402

server._static_dir = os.path.join(ROOT, "desktop")
# The real app resolves ffmpeg before starting the server; without this every
# merge or mp3 conversion here fails with "ffprobe and ffmpeg not found".
from app.binaries import _get_bundled_ffmpeg  # noqa: E402
server._ffmpeg_path = _get_bundled_ffmpeg() or "ffmpeg"

# Mark the sandbox as already onboarded, otherwise the welcome modal covers
# every state you are trying to look at. /shot/<theme>/onboarding shows it.
os.makedirs(os.path.dirname(server.CONFIG_PATH), exist_ok=True)
if not os.path.exists(server.CONFIG_PATH):
    import json as _json
    with open(server.CONFIG_PATH, "w", encoding="utf-8") as _f:
        _json.dump({"onboarded": True}, _f)

STUB = """
<style id="dev-freeze">*, *::before, *::after { transition: none !important; animation: none !important; }</style>
<script>
// Screenshots want a frozen frame; a motion preview wants the real thing.
// Append ?motion=1 to any /shot URL to let the scene run.
if (new URLSearchParams(location.search).has('motion')) {
  const freeze = document.getElementById('dev-freeze');
  if (freeze) freeze.remove();
}
window.pywebview = { api: { pick_file: () => Promise.resolve(null) } };
</script>
<script>
// A real runtime error in the page leaves a visible marker the screenshot and
// --dump-dom checks can see; without it a broken screenshot looks like a design
// choice. Development harness only.
window.addEventListener('error', e => {
  const d = document.createElement('div');
  d.id = 'jserr';
  d.style.cssText = 'position:fixed;left:8px;bottom:8px;z-index:99999;background:#b02020;color:#fff;padding:6px 10px;border-radius:6px;font:12px monospace';
  d.textContent = e.message;
  document.body.appendChild(d);
});
</script>
"""

FAKE = """
<script>
window.addEventListener('load', () => setTimeout(() => {
  const $ = id => document.getElementById(id);
  const STATE = 'S_TATE';
  // Setting .value does not fire `input`, so the clear button would stay hidden
  // in every screenshot and look broken. A real paste goes through the event.
  const setUrl = v => { $('urlInput').value = v;
    $('urlInput').dispatchEvent(new Event('input')); };
  if (STATE === 'settings') { $('settingsBtn').click(); return; }
  if (STATE === 'settings-update' || STATE === 'settings-skipped') {
    const skipped = STATE === 'settings-skipped';
    window._y2obiUpdate.set({checked: true, available: !skipped, newer: true,
      latest: '1.8.0', current: '1.7.0', skipped: skipped ? '1.8.0' : null,
      url: 'https://github.com/DesvoSoft/Y2obi/releases/tag/v1.8.0',
      notes: '', asset: {size: 123456789}, phase: 'idle', percent: 0,
      got: 0, total: 123456789, _fake: true});
    $('settingsBtn').click();
    return;
  }
  if (STATE === 'onboarding') { return; }
  if (STATE === 'focus') { document.querySelectorAll('#qualityChips .q-chip')[2].focus(); return; }
  if (STATE === 'update' || STATE === 'update-progress' || STATE === 'update-badge') {
    const base = {checked: true, available: true, newer: true, latest: '1.8.0',
      current: '1.7.0', url: 'https://github.com/DesvoSoft/Y2obi/releases/tag/v1.8.0',
      notes: '* Whole playlists, with per-video progress.\\n* A terminal and an MCP server.\\n* Search in the window.',
      asset: {size: 123456789}, phase: 'idle', percent: 0, got: 0, total: 123456789,
      _fake: true};
    window._y2obiUpdate.set(base);
    if (STATE === 'update-badge') return;
    window._y2obiUpdate.set(STATE === 'update-progress'
      ? Object.assign(base, {phase: 'downloading', percent: 42, got: 51840000})
      : base);
    window._y2obiUpdate.open();
    return;
  }
  if (STATE === 'botfix') {
    setUrl('https://www.youtube.com/watch?v=BOTCHECK');
    $('analyzeBtn').click();
    return;
  }
  if (STATE === 'search') {
    setUrl('lofi beats');
    $('analyzeBtn').click();
    return;
  }
  if (STATE === 'file' || STATE === 'fileaudio') {
    document.querySelector('.src-tab[data-src="file"]').click();
    const audio = STATE === 'fileaudio';
    $('fileName').textContent = audio ? 'lecture recording.m4a' : 'holiday montage 2026.mp4';
    $('fileName').classList.remove('empty');
    $('titleText').textContent = $('fileName').textContent;
    $('channelText').textContent = 'Local file';
    $('metaText').textContent = audio ? '48m 12s  ·  44 MB  ·  aac'
                                      : '12m 04s  ·  1920x1080  ·  842 MB  ·  h264';
    const icon = audio
      ? '<path d="M9 18V6l10-2v12M9 18a3 3 0 11-3-3 3 3 0 013 3zm10-2a3 3 0 11-3-3 3 3 0 013 3z"/>'
      : '<path d="M15 10l4.5-2.6v9.2L15 14M4 6h11v12H4z"/>';
    $('thumbPlaceholder').innerHTML =
      '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' + icon + '</svg>'
      + '<span class="thumb-ext">' + (audio ? 'M4A' : 'MP4') + '</span>';
    $('infoCard').classList.add('visible');
    document.querySelectorAll('.fmt-chip').forEach(c => c.disabled = false);
    $('fmtWebm').disabled = true;
    if (audio) { $('fmtMp4').disabled = true;
      document.querySelectorAll('.fmt-chip').forEach(c => c.classList.remove('active'));
      $('fmtMp3').classList.add('active'); }
    $('downloadBtn').disabled = false;
    $('downloadBtn').textContent = 'Convert';
    $('qualityRow').classList.toggle('hidden', audio);
    $('qualityRow').querySelector('.opt-label').textContent = 'Resolution';
    $('qualityChips').innerHTML = ['Original','1080p','720p','480p','360p']
      .map((q,i) => `<span class="q-chip${i===0?' active':''}">${q}</span>`).join('');
    return;
  }
  setUrl('https://www.youtube.com/watch?v=dQw4w9WgXcQ');
  $('titleText').textContent = 'Rick Astley - Never Gonna Give You Up (Official Music Video)';
  $('channelText').textContent = 'Rick Astley';
  $('metaText').textContent = '3m 33s  ·  1.6B views  ·  18M likes';
  $('infoCard').classList.add('visible');
  $('thumbImg').src = 'data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMjAgMTgwIj48ZGVmcz48bGluZWFyR3JhZGllbnQgaWQ9ImciIHgxPSIwIiB5MT0iMCIgeDI9IjEiIHkyPSIxIj48c3RvcCBzdG9wLWNvbG9yPSIjMGEzYjJkIi8+PHN0b3Agb2Zmc2V0PSIuNTUiIHN0b3AtY29sb3I9IiMxMjdhNTgiLz48c3RvcCBvZmZzZXQ9IjEiIHN0b3AtY29sb3I9IiMwYTJmM2IiLz48L2xpbmVhckdyYWRpZW50PjwvZGVmcz48cmVjdCB3aWR0aD0iMzIwIiBoZWlnaHQ9IjE4MCIgZmlsbD0idXJsKCNnKSIvPjxjaXJjbGUgY3g9IjE2MCIgY3k9Ijg2IiByPSIzNCIgZmlsbD0icmdiYSgyNTUsMjU1LDI1NSwuMTQpIi8+PHBvbHlnb24gcG9pbnRzPSIxNDksNjggMTQ5LDEwNCAxODIsODYiIGZpbGw9IiNjOGZmZTgiLz48dGV4dCB4PSIyMCIgeT0iMTYwIiBmaWxsPSJyZ2JhKDI1NSwyNTUsMjU1LC42MikiIGZvbnQtZmFtaWx5PSJTZWdvZSBVSSwgc2Fucy1zZXJpZiIgZm9udC1zaXplPSIxNCI+WTJvYmkgZGVtbzwvdGV4dD48L3N2Zz4=';
  $('thumbImg').style.display = 'block';
  $('thumbPlaceholder').style.display = 'none';
  $('qualityChips').innerHTML = ['Best','2160p','1440p','1080p','720p','480p','360p']
    .map((q,i) => `<span class="q-chip${i===3?' active':''}">${q}</span>`).join('');
  document.querySelectorAll('.fmt-chip').forEach(c => c.disabled = false);
  $('downloadBtn').disabled = false;
  $('progressCard').classList.add('visible');
  if (STATE === 'done') {
    window._y2obiBar.done();
    $('barFill').style.width = '100%'; $('pctText').textContent = '100%';
    $('jobTitle').textContent = 'Rick Astley - Never Gonna Give You Up';
    $('statusText').textContent = 'Saved to ~/Downloads/Y2obi/';
    $('speedText').textContent = 'Done';
    $('resultRow').classList.add('visible');
    document.body.dataset.state = 'success';
    document.body.dataset.running = '0';
    document.body.style.setProperty('--p', '1');
  } else {
    $('actionsRow').classList.add('busy');
    window._y2obiBar.running();
    $('barFill').style.width = '64%'; $('pctText').textContent = '64%';
    $('statusText').textContent = 'Downloading...';
    $('speedText').textContent = '4.2 MB/s  1m 12s';
    document.body.style.setProperty('--p', '0.64');
  }
  if (STATE === 'downloading' || STATE === 'transcribing'
      || STATE === 'analyzing' || STATE === 'converting') {
    document.body.dataset.state = STATE;
    document.body.dataset.running = '1';
  }
  if (STATE === 'downloading') {
    $('jobTitle').textContent = 'Rick Astley - Never Gonna Give You Up';
    $('downloadBtn').disabled = true;
    document.querySelectorAll('.fmt-chip').forEach(c => c.disabled = true);
    $('qualityChips').classList.add('locked');
    $('alsoTxt').disabled = true;
    $('mp3Tags').disabled = true;
    $('jobLine').style.transform = 'scaleX(.64)';
  }
  if (STATE === 'converting') {
    $('jobTitle').textContent = 'Holiday clip.mp4';
    $('downloadBtn').disabled = true;
    $('statusText').textContent = 'Converting to MP4...';
    $('speedText').textContent = '12.3x  0m 42s';
    $('barFill').style.width = '48%'; $('pctText').textContent = '48%';
    $('jobLine').style.transform = 'scaleX(.48)';
    document.body.style.setProperty('--p', '0.48');
  }
  if (STATE === 'analyzing') {
    $('progressCard').classList.remove('visible');
    $('infoCard').classList.remove('visible');
    $('analyzeBtn').innerHTML = '<span class="btn-spinner"></span>Analyzing 3s';
    $('analyzeBtn').disabled = true;
    document.querySelectorAll('.fmt-chip').forEach(c => c.disabled = true);
    $('downloadBtn').disabled = true;
    $('statusText').textContent = 'Fetching video info...';
    document.body.style.setProperty('--p', '0');
  }
  TXT_BLOCK
  TRANS_BLOCK
}, 500));
</script></body>"""

TRANS_BLOCK = """
  document.querySelectorAll('.fmt-chip').forEach(c => c.classList.remove('active'));
  $('fmtTxt').classList.add('active');
  $('qualityRow').classList.add('hidden');
  $('modelRow').classList.remove('hidden');
  $('langRow').classList.remove('hidden');
  $('outRow').classList.remove('hidden');
  $('tsRow').classList.remove('hidden');
  $('downloadBtn').textContent = 'Transcribe';
  $('downloadBtn').disabled = true;
  document.querySelectorAll('.fmt-chip').forEach(c => c.disabled = true);
  $('qualityChips').classList.add('locked');
  $('modelChips').classList.add('locked');
  $('langChips').classList.add('locked');
  $('outChips').classList.add('locked');
  $('tsChips').classList.add('locked');
  $('tsRange').disabled = true;
  $('alsoTxt').disabled = true;
  $('mp3Tags').disabled = true;
  $('jobTitle').textContent = 'Rick Astley - Never Gonna Give You Up';
  $('statusText').textContent = 'Transcribing part 2/4...';
  $('speedText').textContent = '12m 30s';
  window._y2obiBar.running();
  $('barFill').style.width = '72%'; $('pctText').textContent = '72%';
  $('jobLine').style.transform = 'scaleX(.72)';
  document.body.dataset.state = 'transcribing';
  document.body.dataset.running = '1';
  document.body.style.setProperty('--p', '0.72');
  setTimeout(() => window._y2obiRevealProgress && window._y2obiRevealProgress(), 120);
"""

TXT_BLOCK = """
  document.querySelectorAll('.fmt-chip').forEach(c => c.classList.remove('active'));
  $('fmtTxt').classList.add('active');
  $('qualityRow').classList.add('hidden');
  // syncOptionRows() hides "Also save a transcript" for TXT (a transcript is
  // the job). The fixture must do the same, or a devserver shot claims a row
  // the real page never paints and measures 19px taller than the app.
  $('alsoRow').classList.add('hidden');
  $('modelRow').classList.remove('hidden');
  $('langRow').classList.remove('hidden');
  $('tsRow').classList.remove('hidden');
  $('downloadBtn').textContent = 'Transcribe';
  $('transcriptHint').textContent = 'First run downloads the best model (~1620 MB), once.';
  $('statusText').textContent = 'Transcribing part 2/4...';
  $('speedText').textContent = '12m 30s';
"""


_real_analyze = server.app.view_functions["analyze"]


def analyze_or_fake():
    """Answer the way YouTube does when its bot check trips, for one magic URL.

    Reaching that state for real means getting rate-limited by YouTube, which is
    not something to depend on while working on the recovery UI. Any other URL
    goes to the real extractor untouched.
    """
    from flask import jsonify, request
    from app.downloader import installed_browsers
    if "BOTCHECK" in ((request.json or {}).get("url") or ""):
        return jsonify({
            "error": "YouTube wants to confirm you are signed in before it hands "
                     "this video over.",
            "needs_cookies": True,
            "browsers": installed_browsers(),
        }), 400
    return _real_analyze()


server.app.view_functions["analyze"] = analyze_or_fake


_real_search = server.app.view_functions["search"]


def search_or_fake():
    """Canned search results for one magic query.

    The window's search path needs a screenshot too, and it makes a real network
    call otherwise. Anything else goes to the real extractor untouched.
    """
    from flask import jsonify, request
    query = str((request.json or {}).get("query") or "")
    if not query.startswith("lofi"):
        return _real_search()
    rows = [
        ("lofi hip hop radio - beats to relax/study to", "Lofi Girl", 8 * 3600),
        ("lofi hip hop radio - beats to sleep/chill to", "Lofi Girl", 6 * 3600),
        ("1 A.M Study Session - lofi hip hop mix", "Lofi Girl", 3600),
        ("rainy day lofi - 30 minutes of calm beats", "Chillhop Music", 1800),
        ("lofi beats to code to (no vocals)", "Ambition", 2400),
        ("the best lofi mix for a long drive", "Nujabes Archive", 4200),
    ]
    return jsonify({"query": query, "results": [
        {"id": f"FAKE{i:07d}", "url": f"https://www.youtube.com/watch?v=FAKE{i:07d}",
         "title": title, "channel": channel, "duration": dur, "views": 1000000,
         "live": i < 2}
        for i, (title, channel, dur) in enumerate(rows, 1)
    ]})


server.app.view_functions["search"] = search_or_fake


@server.app.route("/shot/<theme>")
@server.app.route("/shot/<theme>/<state>")
def shot(theme, state="empty"):
    """`theme` is a mode, optionally with an accent: dark, light, light-purple.

    Appearance is two attributes now (see "Appearance" in index.html), so a shot
    URL that only rewrote data-theme would silently screenshot every accent as
    the default one and prove nothing about the other two.
    """
    mode, _, accent = theme.partition("-")
    accent = accent or "green"
    page = open(os.path.join(server._static_dir, "index.html"), encoding="utf-8").read()
    html = page.replace('data-theme="dark" data-accent="green"',
                        f'data-theme="{mode}" data-accent="{accent}"', 1)
    html = html.replace("defaultTheme: 'dark'", f"defaultTheme: '{mode}'")
    # initAppearance would put the stored accent back over the one asked for.
    html = html.replace("(function initAppearance() {",
                        "(function initAppearance() { if (1) return;")
    # Anchor on the opening tag, not the literal string "<body>": that string
    # also appears in a JS comment, and injecting the stub there broke the app
    # script. The body tag now carries data-state/data-running attributes.
    html = re.sub(r"<body\b[^>]*>", lambda m: m.group(0) + STUB, html, count=1)
    if state != "empty":
        html = html.replace("</body>", FAKE.replace("S_TATE", state).replace(
            "TXT_BLOCK", TXT_BLOCK if state == "txt" else "").replace(
            "TRANS_BLOCK", TRANS_BLOCK if state == "transcribing" else ""))
    return Response(html, mimetype="text/html")


if __name__ == "__main__":
    print(f"sandbox: {SANDBOX}")
    print("serving http://127.0.0.1:8799  (Ctrl+C to stop)")
    server.app.run(host="127.0.0.1", port=8799, debug=False, use_reloader=False,
                   threaded=True)
