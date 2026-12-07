import yt_dlp
import os
import re
import traceback
import urllib.parse

# No PO token provider is bundled. The import used to sit here behind a
# try/except, which meant this machine could have one and a CI build never
# would: the same source producing quietly different binaries. If YouTube starts
# demanding PO tokens, the answer is the in-app sign-in window, not a plugin that
# drags in a JavaScript runtime.

QUALITY_MAP = {
    "Best":  (None, None),
    "2160p": (2160, None),
    "1440p": (1440, None),
    "1080p": (1080, None),
    "720p":  (720,  None),
    "480p":  (480,  None),
    "360p":  (360,  None),
}

QUALITY_MAP_WEBM = {
    "Best":  "bestvideo[ext=webm]+bestaudio[ext=webm]/bestvideo[ext=webm]+bestaudio/bestvideo+bestaudio/best",
    "2160p": "bestvideo[height<=2160][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=2160]+bestaudio/best",
    "1440p": "bestvideo[height<=1440][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=1440]+bestaudio/best",
    "1080p": "bestvideo[height<=1080][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=1080]+bestaudio/best",
    "720p":  "bestvideo[height<=720][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=720]+bestaudio/best",
    "480p":  "bestvideo[height<=480][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=480]+bestaudio/best",
    "360p":  "bestvideo[height<=360][ext=webm]+bestaudio[ext=webm]/bestvideo[height<=360]+bestaudio/best",
}

# Audio format: m4a DASH preferred, fallback to any audio, last resort muxed 360p (format 18 = no DASH/no PO token)
# "best" alone means "best format with video AND audio muxed", which YouTube
# barely serves any more, so it is a fallback that almost never fires. best*
# accepts a format with either, and the acodec filter keeps us from happily
# downloading a silent video stream to transcribe.
#
# HLS before plain https among the muxed fallbacks: without a PO token YouTube
# serves format 18 (https, 360p) as a ~600 KB stub of the real file, on every
# client measured, while web_safari's HLS renditions come through whole.
AUDIO_FORMAT = ("bestaudio/best*[acodec!=none][protocol^=m3u8]"
                "/best*[acodec!=none]/best")

# One client per rung, never a pair. yt-dlp merges the formats of every client
# in a rung, so pairing a working client with a blocked one poisons the list:
# android_vr + mweb analyzed fine and then failed the actual fetch with HTTP 403,
# because the selected format came from the blocked half.
#
# Measured 2026-12-06 on D968qfUZMUE, the video that failed on yt-dlp 2026.7.4
# with `android_vr` 403 and SABR-only Android/web formats. On 2026.12.6 with no
# cookies: visionos 48 formats and the audio in 1.9s, tv_samsung 48 and 9.6s,
# tv "The page needs to be reloaded", web raised an internal unbound-variable
# error, android_vr still 403. The new default pair is (tv_samsung, visionos);
# these two rungs are the same clients, one per rung so an error names the one
# that failed. The JS challenge is solved through the bundled deno.
#
# Player clients tried in order, for both analyze and download. Every name here
# must exist in the installed yt-dlp: it drops unknown ones with a warning and
# silently falls back to its defaults, so a dead rung is not an error, it is a
# wasted extraction attempt. tests/test_downloader.py checks them against the
# installed version, because yt-dlp removes clients between releases and
# tv_embedded had already gone that way unnoticed.
PLAYER_CLIENTS = (['visionos'], ['tv_samsung'])

# The ladder for a signed-in session. visionos refuses cookies, so it stays in
# the anonymous half. tv_downgraded is what 2026.12.6 uses for authed requests;
# web_safari is the cookie-capable fallback. `web` is deliberately absent: on
# 2026.12.6 it raises `cannot access local variable 'new_player_ytcfg'`, and an
# unexpected error aborts the ladder instead of moving to the next rung.
# The anonymous ladder runs after these, without the cookies, so an expired
# session costs time rather than the download.
AUTHED_CLIENTS = (['tv_downgraded'], ['web_safari'])

# Signed-in web_safari offers no audio-only stream, only HLS with video, and
# plain "best" then means a 780 MB 1080p file to get 24 minutes of speech. The
# 360p HLS rendition carries the same 128k audio. Sorting by resolution only
# breaks ties among audio-only formats, which have none, so it does not
# degrade the anonymous path.
AUDIO_SORT = ['res:360']


class DownloadError(Exception):
    pass


class AuthRequired(DownloadError):
    """YouTube wants a signed-in session. Loading cookies is the whole fix.

    Kept separate from DownloadError so the UI can offer the one action that
    actually helps instead of showing a wall of yt-dlp text that ends in
    "use --cookies-from-browser", which means nothing to someone who just wants
    a video.
    """


class StreamsUnavailable(DownloadError):
    """YouTube answered, but with nothing usable in it.

    In practice this is the same problem as AuthRequired wearing a different
    hat: when YouTube throttles anonymous requests it returns a stripped format
    list, and yt-dlp then reports "Requested format is not available", which
    sounds like a bug in the app and is not. A browser session fixes it.
    """


class PlaylistError(DownloadError):
    pass


_CHROMIUM_COOKIE_DB = {
    "edge":   os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Network\Cookies"),
    "brave":  os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\Default\Network\Cookies"),
    "chrome": os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Network\Cookies"),
}


def _is_browser_running(browser):
    if os.name != "nt":
        return False  # Linux/Render: no desktop browsers
    import subprocess
    proc_names = {"edge": "msedge.exe", "brave": "brave.exe", "chrome": "chrome.exe", "chromium": "chromium.exe"}
    name = proc_names.get(browser)
    if not name:
        return False
    try:
        # CREATE_NO_WINDOW: this runs whenever the browser list is built, and
        # without it every check flashes a console over the app.
        result = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"],
                                capture_output=True, text=True, timeout=5,
                                stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return name.lower() in result.stdout.lower()
    except FileNotFoundError:
        return False


def export_cookies_from_browser(browser, dest_path):
    """Export cookies to Netscape cookies.txt. Chromium browsers must be closed."""
    import http.cookiejar
    if browser in _CHROMIUM_COOKIE_DB and _is_browser_running(browser):
        raise DownloadError(
            f"{browser.capitalize()} is running. Close it completely, then try again."
        )
    try:
        cj = yt_dlp.cookies.extract_cookies_from_browser(browser)
        moz = http.cookiejar.MozillaCookieJar(dest_path)
        for cookie in cj:
            moz.set_cookie(cookie)
        moz.save(ignore_discard=True, ignore_expires=True)
        return True
    except DownloadError:
        raise
    except Exception as e:
        raise DownloadError(f"Cookie export failed: {e}") from e


# Phrases yt-dlp surfaces when the only fix is a signed-in session. Matched
# loosely because the wording drifts between yt-dlp releases.
_AUTH_MARKERS = (
    "not a bot",
    "sign in to confirm",
    "confirm your age",
    "cookies-from-browser",
    "--cookies",
    "login required",
    "requires authentication",
    "video is private",
    "private video",
    "members-only",
    "age-restricted",
)


def looks_like_auth_error(text):
    low = str(text).lower()
    return any(m in low for m in _AUTH_MARKERS)


# yt-dlp's wording when the format list came back with nothing we can use.
_EMPTY_MARKERS = (
    "requested format is not available",
    "no video formats found",
    "unable to extract player response",
    "stream was cut short",
)

# Raised from _hook when YouTube hands over a stub of the stream. Worded so
# looks_like_no_streams() matches it: it is the same throttling, seen later.
TRUNCATED_MSG = "YouTube stream was cut short"

# Below this fraction of the advertised size a file is a stub, not a download.
# filesize_approx can be off, but not by half.
_TRUNCATED_RATIO = 0.5


def looks_like_html_error(text):
    """True when the "error" is a web page rather than a yt-dlp message.

    A throttled anonymous request sometimes gets YouTube's HTML "Oops" page
    back instead of JSON, and yt-dlp forwards the body verbatim. Measured
    2026-12-01 on nmnjL26OBcY: android_vr returned that page for a few minutes
    and then served 31 formats again, so this is the same throttling as
    "Requested format is not available" arriving one step earlier -- not a
    broken extractor, and not something a retry can fix on its own.

    Classifying it matters: unclassified it reached the user as a couple of
    kilobytes of markup under the label "YouTube error", and neither the page
    nor the CLI ever offered the one thing that helps, which is a session.
    """
    head = str(text).lstrip()[:200].lower()
    return head.startswith("<") or "<html" in head or "<!doctype" in head


def looks_like_no_streams(text):
    if looks_like_html_error(text):
        return True
    low = str(text).lower()
    return any(m in low for m in _EMPTY_MARKERS)


class _LogOnlyLogger:
    """yt-dlp's own messages, routed to the app log instead of the console.

    `quiet: True` does not stop yt-dlp printing: a failed player client still
    emits "ERROR: unable to download video data: HTTP Error 403", and the
    progress line redraws whatever `noprogress` says. Inside the windowed app
    that went nowhere; on a terminal it lands on top of the progress bar and
    buries the one line the user needs.

    Nothing is lost: the exception carries the reason, and everything else is
    appended to the log. `[debug]` lines are dropped -- they are dumps, not
    messages.
    """

    def debug(self, msg):
        if not str(msg).startswith("[debug] "):
            _log_line(msg)

    def info(self, msg):
        _log_line(msg)

    def warning(self, msg):
        _log_line(msg)

    def error(self, msg):
        _log_line(msg)


def _log_line(msg):
    # Imported here: app.diagnostics is a leaf module, but downloader is
    # imported by it in some test paths and a cycle would be silent until the
    # first download.
    from app import diagnostics
    diagnostics.write(msg)


_QUIET_LOGGER = _LogOnlyLogger()


# Where each browser keeps its profile, used to offer only browsers that are
# actually installed rather than a list of four that mostly fail.
_BROWSER_PROFILES = {
    "firefox": ("APPDATA", os.path.join("Mozilla", "Firefox", "Profiles")),
    "edge": ("LOCALAPPDATA", os.path.join("Microsoft", "Edge", "User Data")),
    "chrome": ("LOCALAPPDATA", os.path.join("Google", "Chrome", "User Data")),
    "brave": ("LOCALAPPDATA", os.path.join("BraveSoftware", "Brave-Browser", "User Data")),
}

BROWSER_LABELS = {"firefox": "Firefox", "edge": "Edge", "chrome": "Chrome",
                  "brave": "Brave"}


def installed_browsers():
    """Browsers present on this machine, with whether they are running.

    Firefox first: it is the only one whose cookie store yt-dlp can read while
    the browser is open. The Chromium ones hold a lock on theirs.
    """
    found = []
    for name in ("firefox", "edge", "chrome", "brave"):
        env, rel = _BROWSER_PROFILES[name]
        root = os.environ.get(env)
        if not root or not os.path.isdir(os.path.join(root, rel)):
            continue
        found.append({
            "name": name,
            "label": BROWSER_LABELS[name],
            "running": _is_browser_running(name),
            "needs_close": name in _CHROMIUM_COOKIE_DB,
        })
    return found


# Cookie names YouTube only sets for a signed-in account. Everything else it
# hands out on a first visit.
SESSION_COOKIES = frozenset({
    "SID", "HSID", "SSID", "APISID", "SAPISID", "LOGIN_INFO",
    "__Secure-1PSID", "__Secure-3PSID", "__Secure-1PSIDTS", "__Secure-3PSIDTS",
})


def has_session_cookies(path):
    """True if this jar actually proves a signed-in YouTube account.

    A jar of VISITOR_INFO1_LIVE, YSC and NID is not a session: those come from
    merely loading the page. Sending them is worse than sending nothing, because
    a visitor id that has already been throttled gets throttled again on sight,
    which turns a fixable block into a permanent one.
    """
    if not path or not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.split("	")
                if len(parts) >= 7 and parts[5] in SESSION_COOKIES:
                    return True
    except OSError:
        return False
    return False


def _parse_formats(info):
    """Return available video qualities and whether any stream carries audio.

    Muxed counts: AUDIO_FORMAT falls back to video-with-audio, and a signed-in
    web_safari session offers nothing else. Counting audio-only streams alone
    made the page refuse MP3 and transcripts that would have downloaded fine.
    """
    fmts = info.get("formats") or []
    heights = set()
    has_audio = False
    for f in fmts:
        h = f.get("height")
        if h and f.get("vcodec") not in (None, "none"):
            heights.add(h)
        if f.get("acodec") not in (None, "none"):
            has_audio = True
    # Map heights to quality labels
    label_map = {2160: "2160p", 1440: "1440p", 1080: "1080p", 720: "720p", 480: "480p", 360: "360p", 240: "240p", 144: "144p"}
    quality_labels = []
    for h in sorted(heights, reverse=True):
        lbl = label_map.get(h, f"{h}p")
        if lbl not in quality_labels:
            quality_labels.append(lbl)
    if not quality_labels:
        quality_labels = ["Best"]
    return quality_labels, has_audio


class ClipError(ValueError):
    """The requested section makes no sense. Carries a message for the user."""


def parse_timecode(text):
    """Seconds from "90", "1:30", "01:30" or "1:02:03". None for blank.

    Accepts what people actually type when copying a timestamp out of a YouTube
    comment, which is anything from a bare number of seconds to h:mm:ss. Raises
    ClipError rather than guessing, because guessing here silently downloads the
    wrong part of a three-hour video.
    """
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) > 3:
        raise ClipError(f"'{text}' is not a time. Use m:ss, h:mm:ss, or seconds.")
    total = 0
    for part in parts:
        part = part.strip()
        if not part.isdigit():
            raise ClipError(f"'{text}' is not a time. Use m:ss, h:mm:ss, or seconds.")
        total = total * 60 + int(part)
    # Only the leading field may exceed 59: "1:75" is a typo, not 2m15s, and
    # treating it as one would quietly shift the whole clip.
    if len(parts) > 1 and any(int(p) > 59 for p in parts[1:]):
        raise ClipError(f"'{text}' has a minutes or seconds field over 59.")
    return total


def parse_clip(start_text, end_text):
    """(start, end) in seconds, or None when neither was given."""
    start = parse_timecode(start_text)
    end = parse_timecode(end_text)
    if start is None and end is None:
        return None
    start = start or 0
    # No end means "to the end of the video". yt-dlp wants a number, and any
    # value past the real duration is clamped by the extractor.
    if end is None:
        end = float("inf")
    if end <= start:
        raise ClipError("The end of the clip has to come after its start.")
    return (start, end)


def _stamp(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


def clip_label(clip):
    """A filename fragment for a clip, so it cannot overwrite the full download.

    Colons are not legal in Windows filenames, hence 12m30s rather than 12:30.
    """
    if not clip:
        return ""
    start, end = clip
    tail = "end" if end == float("inf") else _stamp(end)
    return f" [{_stamp(start)}-{tail}]"


_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_LIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,64}$")

# What YouTube puts in a playlist where a video used to be. They still take a
# slot, and with it a number, so they are listed rather than dropped -- but
# there is nothing to fetch behind them.
_GONE_TITLES = ("[private video]", "[deleted video]", "[unavailable video]")


def is_video_id(text):
    return bool(_VIDEO_ID_RE.match(str(text or "")))


def playlist_ref(url):
    """(list_id, has_video) for a YouTube URL, or (None, has_video).

    has_video says whether the URL also names a single video, which decides
    the default: a /playlist link means the list, a watch link that happens to
    carry &list= means that one video, with the list offered as an option.
    """
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return None, False
    query = urllib.parse.parse_qs(parts.query)
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    has_video = (bool(query.get("v"))
                 or (host.endswith("youtu.be") and len(path) > 1)
                 or path.startswith(("/shorts/", "/live/", "/embed/")))
    list_id = (query.get("list") or [None])[0]
    if list_id and not _LIST_ID_RE.match(list_id):
        list_id = None
    return list_id, has_video


def is_channel(url):
    """A channel page (@handle, /channel/, /c/, /user/), which is a list of
    videos, never one. Asking get_info about it first walked every player
    client before giving up: 225 s measured on @YouTube/videos, against 3 s for
    the flat listing."""
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not (host == "youtube.com" or host.endswith(".youtube.com")):
        return False
    return (parts.path or "").startswith(("/@", "/channel/", "/c/", "/user/"))


def channel_videos_url(url):
    """The Videos tab of a channel URL that names no tab. The bare channel page
    lists its tabs (Videos, Shorts, Live) rather than videos, which
    playlist_entries rightly skips -- leaving "no videos" for a busy channel."""
    parts = urllib.parse.urlsplit(str(url).strip())
    segs = [s for s in parts.path.split("/") if s]
    named = 1 if segs and segs[0].startswith("@") else 2
    if len(segs) != named:
        return url
    return urllib.parse.urlunsplit(
        (parts.scheme or "https", parts.netloc, "/" + "/".join(segs) + "/videos", "", ""))


def is_mix(list_id):
    """Mixes (RD...) are generated per viewer and have no fixed end, so they
    are not offered as something to work through."""
    return str(list_id or "").startswith("RD")


def playlist_entries(info):
    """The videos of a flat playlist extraction, numbered in playlist order.

    Anything that is not a single video (a channel's tabs, a nested playlist)
    is skipped: there is no one thing to transcribe behind it.
    """
    out = []
    for e in info.get("entries") or []:
        if not e or not is_video_id(e.get("id")):
            continue
        if e.get("ie_key") not in (None, "Youtube"):
            continue
        title = str(e.get("title") or e["id"])
        out.append({
            "index": len(out) + 1,
            "id": e["id"],
            "title": title,
            "duration": int(e["duration"]) if e.get("duration") else None,
            "channel": e.get("channel") or e.get("uploader") or "",
            "available": title.lower() not in _GONE_TITLES,
        })
    return out


_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"] + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)])


def safe_filename(text, fallback, limit=120):
    """A Windows-safe file or folder name made from a YouTube title.

    The same sanitiser yt-dlp applies to its own output names, then the two
    things it leaves to the filesystem: trailing dots and spaces, which
    Windows silently strips (so the file we check for is not the file we
    wrote), and device names like CON, which it refuses outright.
    """
    name = yt_dlp.utils.sanitize_filename(str(text or ""))
    name = name.strip()[:limit].rstrip(". ")
    if not name or name in (".", ".."):
        return fallback
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = "_" + name
    return name


def _name_tmpl(name):
    """The output-template stem: the video's title, or a fixed name. A fixed
    name is literal text, so a "%" in a title must not read as a field."""
    return name.replace("%", "%%") if name else "%(title)s"


class Downloader:
    def __init__(self, ffmpeg_path="ffmpeg", cookies=None, deno=None, connections=4):
        self.ffmpeg_path = ffmpeg_path
        self.cookies = cookies
        self.deno = deno
        try:
            connections = int(connections)
        except (TypeError, ValueError):
            connections = 4
        # Four fragmented ranges is the sweet spot measured on YouTube: more
        # than that starts to look like scraping and gets throttled, one leaves
        # most of the link idle. Callers can still ask for 1 or 8.
        self.connections = max(1, min(connections, 8))
        self._progress_cb = None
        self._status_cb = None
        self._cancel = False
        self._partials = set()  # files the current rung has written, see _discard_partials
        self.downgrade = None   # {"wanted", "got"} heights when a fallback served less

    def set_callbacks(self, progress=None, status=None):
        self._progress_cb = progress
        self._status_cb = status

    def cancel(self):
        self._cancel = True

    def _apply_cookies_file_only(self, opts):
        """Apply only an explicit cookies.txt — never auto-browser (may fail on Windows DPAPI)."""
        if self.cookies and os.path.exists(self.cookies):
            opts["cookiefile"] = self.cookies

    def _ladder(self):
        """(clients, use_cookies) rungs: the session's first, then anonymous."""
        anon = [(c, False) for c in PLAYER_CLIENTS]
        if self.cookies and os.path.exists(self.cookies):
            return [(c, True) for c in AUTHED_CLIENTS] + anon
        return anon

    def _rung_opts(self, opts, clients, use_cookies):
        opts['extractor_args'] = {'youtube': {'player_client': list(clients)}}
        opts.pop('cookiefile', None)
        if use_cookies:
            self._apply_cookies_file_only(opts)
        if self.deno:
            opts['js_runtimes'] = {'deno': {'path': self.deno}}
        # `quiet` alone does not silence yt-dlp: a failed rung still prints its
        # "ERROR: ..." line and the progress line keeps redrawing. In the
        # windowed app that went nowhere; on a terminal it lands on top of the
        # progress bar the CLI draws and buries the one line that matters. The
        # text is not lost -- the exception carries it, and the logger puts
        # whatever else there is in the log file.
        opts['noprogress'] = True
        opts['logger'] = _QUIET_LOGGER
        return opts

    def get_info(self, url):
        opts = {
            'quiet': True,
            'no_warnings': True,
            # Bounded on purpose. Analyze is synchronous and the window shows
            # "Analyzing..." the whole time, so a long retry storm behind a bot
            # check is indistinguishable from a frozen app. Three player clients
            # at 15 s and one retry each fails in under two minutes worst case,
            # and then the UI can offer the fix.
            'socket_timeout': 15,
            'retries': 1,
            'extractor_retries': 1,
            'extract_flat': False,
            'noplaylist': True,
        }
        info = None
        last_err = None
        for clients, use_cookies in self._ladder():
            self._rung_opts(opts, clients, use_cookies)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                break
            except yt_dlp.utils.DownloadError as e:
                # Keep the first failure, not the last. The ladder ends on the
                # weakest client, so overwriting meant a precise "HTTP 403" from
                # the good client was replaced by a vague "format is not
                # available" from a client that never had a chance.
                last_err = last_err or e
                continue
            except Exception as e:
                raise DownloadError(f"Unexpected error: {e}\n\n{traceback.format_exc()}") from e
        if info is None:
            # Every player client failed. If the reason is a signed-in session,
            # say so in one line instead of forwarding yt-dlp's wall of text:
            # the user cannot act on "use --cookies-from-browser", but they can
            # act on a button that loads their browser's cookies.
            if looks_like_auth_error(last_err):
                raise AuthRequired(
                    "YouTube wants to confirm you are signed in before it hands "
                    "this video over."
                ) from last_err
            if looks_like_no_streams(last_err):
                raise StreamsUnavailable(
                    "YouTube did not offer a usable stream for this video. That "
                    "usually means it is throttling requests that are not signed in."
                ) from last_err
            raise DownloadError(f"YouTube error: {last_err}") from last_err

        if info and info.get('_type') == 'playlist':
            title = info.get('title', 'Untitled')
            count = len(info.get('entries', []))
            raise PlaylistError(
                f"Playlist detected: \"{title}\" ({count} videos)\n\n"
                "Y2obi does not support playlists.\n"
                "Paste a single video URL instead."
            )

        if info and 'entries' in info:
            entries = info['entries']
            if entries:
                info = entries[0]
                if info is None:
                    raise DownloadError("Could not extract video from playlist entry.")
                return info
            raise PlaylistError("Empty playlist.")

        return info

    def get_playlist(self, url):
        """Title and videos of a playlist, without resolving any video.

        A flat extraction reads only the playlist pages, so a 200-video list
        comes back in a couple of seconds instead of 200 player requests. The
        session goes first when there is one, because a private or unlisted
        playlist only exists for its owner; then anonymously, so an expired
        session costs a retry rather than the list.
        """
        opts = {
            'quiet': True,
            'no_warnings': True,
            'socket_timeout': 15,
            'retries': 1,
            'extractor_retries': 1,
            'extract_flat': 'in_playlist',
            'noplaylist': False,
        }
        rungs = [False]
        if self.cookies and os.path.exists(self.cookies):
            rungs.insert(0, True)
        info = last_err = None
        for use_cookies in rungs:
            opts.pop('cookiefile', None)
            if use_cookies:
                self._apply_cookies_file_only(opts)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                break
            except yt_dlp.utils.DownloadError as e:
                last_err = last_err or e
            except Exception as e:
                raise DownloadError(f"Unexpected error: {e}\n\n{traceback.format_exc()}") from e
        if info is None:
            if looks_like_auth_error(last_err):
                raise AuthRequired(
                    "YouTube wants to confirm you are signed in before it shows "
                    "this playlist."
                ) from last_err
            raise DownloadError(f"YouTube error: {last_err}") from last_err

        entries = playlist_entries(info)
        if not entries:
            raise PlaylistError("That playlist has no videos Y2obi can open.")
        return {
            "id": info.get("id") or "",
            "title": info.get("title") or "Playlist",
            "channel": info.get("channel") or info.get("uploader") or "",
            "entries": entries,
        }

    def search(self, query, limit=10):
        """YouTube search: video ids and titles, no player requests.

        `ytsearchN:` is a flat extraction, so ten results cost one page load
        instead of ten player fetches. It is what makes "find videos about X and
        transcribe the top five" a single command rather than a manual hunt.

        Search results do not go through the player-client ladder: there is no
        player response involved, only the results page. A block here is still
        the same block, so it is classified the same way.
        """
        limit = max(1, min(int(limit or 10), 50))
        opts = {
            'quiet': True,
            'no_warnings': True,
            'socket_timeout': 15,
            'retries': 1,
            'extractor_retries': 1,
            'extract_flat': True,
            'noplaylist': True,
            'noprogress': True,
            'logger': _QUIET_LOGGER,
        }
        self._apply_cookies_file_only(opts)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        except yt_dlp.utils.DownloadError as e:
            if looks_like_auth_error(e):
                raise AuthRequired(
                    "YouTube wants to confirm you are signed in before it will "
                    "search."
                ) from e
            if looks_like_no_streams(e):
                raise StreamsUnavailable(
                    "YouTube did not return search results. That usually means it "
                    "is throttling requests that are not signed in."
                ) from e
            raise DownloadError(f"Search failed: {e}") from e
        except Exception as e:
            raise DownloadError(f"Unexpected error: {e}\n\n{traceback.format_exc()}") from e

        results = []
        for entry in (info or {}).get("entries") or []:
            if not entry or not is_video_id(entry.get("id")):
                continue
            results.append({
                "id": entry["id"],
                "url": f"https://www.youtube.com/watch?v={entry['id']}",
                "title": str(entry.get("title") or entry["id"]),
                "channel": entry.get("channel") or entry.get("uploader") or "",
                "duration": int(entry["duration"]) if entry.get("duration") else None,
                "views": entry.get("view_count"),
                "live": bool(entry.get("is_live")),
            })
        return results

    def _ffmpeg_dir(self):
        loc = self.ffmpeg_path
        if loc and os.path.isfile(loc):
            return os.path.dirname(loc)
        return loc

    def _base_opts(self, template):
        opts = {
            'outtmpl': template,
            'ffmpeg_location': self._ffmpeg_dir(),
            'quiet': True,
            'no_warnings': True,
            'nooverwrites': True,
            'socket_timeout': 30,
            'noplaylist': True,
            'concurrent_fragment_downloads': self.connections,
            'progress_hooks': [self._hook],
            'postprocessor_hooks': [self._pp_hook],
        }
        self._apply_cookies_file_only(opts)
        return opts

    def _resolve_path(self, info, ydl, template):
        if not info:
            return None
        rds = info.get('requested_downloads')
        if rds:
            p = rds[0].get('filepath')
            if p and os.path.exists(p):
                return p
        p = info.get('filepath')
        if p and os.path.exists(p):
            return p
        try:
            p = ydl.prepare_filename(info)
            if p and os.path.exists(p):
                return p
            base = os.path.splitext(p)[0]
            for ext in ('mp4', 'mkv', 'webm', 'mp3', 'm4a', 'opus'):
                candidate = f"{base}.{ext}"
                if os.path.exists(candidate):
                    return candidate
        except Exception:
            pass
        return None

    def _clip_opts(self, clip):
        """yt-dlp options for a partial download, or {} for the whole thing.

        force_keyframes_at_cuts costs a re-encode of the clip and is worth it:
        without it the cut lands on the nearest preceding keyframe, which on
        YouTube can be seconds early and looks to the user like the times were
        ignored.
        """
        if not clip:
            return {}
        start, end = clip
        return {
            'download_ranges': yt_dlp.utils.download_range_func(None, [(start, end)]),
            'force_keyframes_at_cuts': True,
        }

    def _run_download(self, url, template, fmt_opts, what="download",
                      wanted_height=None):
        """Download `url` into `template`, walking PLAYER_CLIENTS on failure.

        Every format goes through here: the four callers only differ in the
        format selector and the postprocessors they add.

        `wanted_height` is the cap the caller asked for, when it asked for one.
        It is what lets a 720p request that came back 360p be reported as such:
        the ladder alone cannot see it, because no rung ever tried anything
        taller.
        """
        self._cancel = False
        self._clipping = 'download_ranges' in fmt_opts
        self.downgrade = None
        attempted = 0  # tallest stream a failed rung was already fetching
        last_err = None
        # The first error's text is the precise one, but a block reported by a
        # later rung is still a block: one client answering 403 and the next
        # serving a truncated stub must reach the user as "sign in", not as 403.
        blocked = auth = False
        for clients, use_cookies in self._ladder():
            opts = self._base_opts(template)
            opts.update(fmt_opts)
            self._rung_opts(opts, clients, use_cookies)
            ydl = yt_dlp.YoutubeDL(opts)
            self._partials = set()
            self._rung_height = 0
            try:
                info = ydl.extract_info(url, download=True)
            except yt_dlp.utils.DownloadError as e:
                ydl.close()  # releases the handle on the .part before deleting it
                self._discard_partials()
                if "Cancelled" in str(e):
                    raise
                attempted = max(attempted, self._rung_height)
                last_err = last_err or e
                auth = auth or looks_like_auth_error(e)
                blocked = blocked or looks_like_no_streams(e)
                continue
            except Exception as e:
                raise DownloadError(f"Unexpected error: {e}\n\n{traceback.format_exc()}") from e
            finally:
                ydl.close()

            path = self._resolve_path(info, ydl, template)
            if path and os.path.exists(path):
                # A client that 403s halfway through a 4K stream sends the
                # ladder on to one that may only serve 360p. That is still a
                # download, but not the one asked for, and saying nothing made
                # it look like "Best" meant 360p.
                got = (info or {}).get('height') or 0
                wanted = max(attempted, wanted_height or 0)
                if wanted and got and got < wanted:
                    self.downgrade = {
                        "wanted": wanted, "got": got,
                        # Rename only when a taller rung was actually in flight.
                        # A video whose maximum really is 360p would otherwise be
                        # renamed on every run, and would never count as already
                        # downloaded -- a playlist batch would fetch it again
                        # every time.
                        "rename": bool(attempted and got < attempted),
                    }
                return path
            # Extraction worked, so another client will not help.
            raise DownloadError(f"No file — {what} did not produce output")

        if auth:
            raise AuthRequired(
                "YouTube wants to confirm you are signed in before it hands "
                "this video over."
            ) from last_err
        if blocked:
            raise StreamsUnavailable(
                "YouTube did not offer a usable stream for this video. That "
                "usually means it is throttling requests that are not signed in."
            ) from last_err
        raise DownloadError(f"YouTube download error: {last_err}") from last_err

    def _label_downgrade(self, path, qlabel):
        """Name a fallback download after the quality it really has.

        "Title.mp4" holding 360p would pass for the Best that was asked for,
        and every later run would skip it as already done. "Title [360p].mp4"
        says what it is, and leaves the asked-for name free so the next
        attempt (or a playlist rerun) fetches the real thing.
        """
        if not self.downgrade or not self.downgrade.get("rename", True):
            return path
        tag = f" [{self.downgrade['got']}p]"
        folder, name = os.path.split(path)
        base, ext = os.path.splitext(name)
        cut = base.rfind(qlabel) if qlabel else -1
        base = base[:cut] + tag + base[cut + len(qlabel):] if cut >= 0 else base + tag
        new = os.path.join(folder, base + ext)
        try:
            os.replace(path, new)
        except OSError:
            return path
        return new

    def download_mp4(self, url, output_dir, quality="Best", clip=None, name=None):
        qlabel = f" [{quality}]" if quality != "Best" else ""
        template = os.path.join(output_dir, f"{_name_tmpl(name)}{qlabel}{clip_label(clip)}.%(ext)s")
        max_h, _ = QUALITY_MAP.get(quality, (None, None))
        fmt_sort = [f"height:{max_h}", "ext", "vcodec", "acodec"] if max_h else ["res", "ext", "vcodec", "acodec"]
        return self._label_downgrade(self._run_download(url, template, {
            'format': f"bestvideo[height<={max_h}]+bestaudio/best[height<={max_h}]" if max_h else "bestvideo+bestaudio/best",
            'format_sort': fmt_sort,
            'merge_output_format': 'mp4',
            **self._clip_opts(clip),
        }, wanted_height=max_h), qlabel)

    def download_webm(self, url, output_dir, quality="Best", clip=None, name=None):
        qlabel = f" [{quality}]" if quality != "Best" else ""
        template = os.path.join(output_dir, f"{_name_tmpl(name)}{qlabel}{clip_label(clip)}.%(ext)s")
        max_h, _ = QUALITY_MAP.get(quality, (None, None))
        return self._label_downgrade(self._run_download(url, template, {
            'format': QUALITY_MAP_WEBM.get(quality, QUALITY_MAP_WEBM["Best"]),
            'merge_output_format': 'webm',
            **self._clip_opts(clip),
        }, wanted_height=max_h), qlabel)

    def download_mp3(self, url, output_dir, clip=None, name=None, tags=True):
        template = os.path.join(output_dir, f"{_name_tmpl(name)}{clip_label(clip)}.%(ext)s")
        postprocessors = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '320',
        }]
        opts = {
            'format': AUDIO_FORMAT,
            'format_sort': AUDIO_SORT,
            **self._clip_opts(clip),
        }
        if tags:
            # Title/artist/album first, then the cover. EmbedThumbnail goes last
            # because it rewrites the file with ffmpeg's ID3 cover stream; doing
            # it before the metadata tags would only make the final copy lose
            # the tags. EMBEDTHUMBNAIL handles "no thumbnail" as a warning.
            postprocessors += [
                {'key': 'FFmpegMetadata', 'add_metadata': True},
                {'key': 'EmbedThumbnail', 'already_have_thumbnail': False},
            ]
            opts['writethumbnail'] = True
        opts['postprocessors'] = postprocessors
        before = self._image_snapshot(output_dir) if tags else set()
        try:
            return self._run_download(url, template, opts)
        finally:
            # yt-dlp writes the cover beside the MP3 before it embeds it. If
            # the download/cancel fails first, EmbedThumbnail never runs and
            # the .webp stays in Downloads forever; a real failed download did
            # exactly that. Delete only images this run created.
            if tags:
                self._discard_new_images(output_dir, before)

    def download_audio_raw(self, url, output_dir, clip=None):
        """bestaudio with no re-encode — input for transcription.

        Deliberately not download_mp3(): transcription decodes to 16 kHz mono
        WAV anyway, so encoding to 320 kbps mp3 in between is minutes of
        wasted ffmpeg time on a long video and loses quality twice.

        The range is in the name for the same reason download_mp3 puts it there:
        the transcript is named after this file, and without it transcribing
        0:05-0:25 of a video would overwrite the full transcript of the same
        video with a 20-second one.
        """
        template = os.path.join(output_dir, f"%(title)s{clip_label(clip)}.%(ext)s")
        return self._run_download(url, template,
                                  {'format': AUDIO_FORMAT, 'format_sort': AUDIO_SORT,
                                   **self._clip_opts(clip)},
                                  what="audio download")

    _THUMB_EXTS = ('.webp', '.jpg', '.jpeg', '.png')

    def _image_snapshot(self, folder):
        """Names of cover images already in `folder`, before a tagged MP3 run.

        yt-dlp writes the thumbnail beside the audio before EmbedThumbnail
        folds it into the file; a failed or cancelled job leaves it there. The
        snapshot is what lets the cleanup delete only images this run created.
        """
        try:
            return {
                entry.name for entry in os.scandir(folder)
                if entry.is_file()
                and os.path.splitext(entry.name)[1].lower() in self._THUMB_EXTS
            }
        except OSError:
            return set()

    def _discard_new_images(self, folder, before):
        for name in self._image_snapshot(folder) - before:
            try:
                os.unlink(os.path.join(folder, name))
            except OSError:
                pass

    def _discard_partials(self):
        """Delete what a failed rung left behind.

        A client that 403s halfway through a 4K stream leaves its .part (and
        any stream it did finish) beside the file the next client then writes,
        and in a playlist folder that is hundreds of MB of junk per video.
        Only files this rung's own hook reported are touched, never a file that
        was already there.
        """
        for p in getattr(self, '_partials', ()):
            for f in (p, p + '.part', p + '.ytdl'):
                try:
                    if os.path.isfile(f):
                        os.unlink(f)
                except OSError:
                    pass
        self._partials = set()

    def _hook(self, d):
        if d['status'] in ('downloading', 'finished'):
            for key in ('tmpfilename', 'filename'):
                if d.get(key):
                    self._partials.add(d[key])
            height = (d.get('info_dict') or {}).get('height') or 0
            self._rung_height = max(getattr(self, '_rung_height', 0), height)
        if self._cancel:
            raise yt_dlp.utils.DownloadError("Cancelled")
        if d['status'] == 'already_downloaded':
            if self._status_cb:
                self._status_cb("__already_exists__")
            return
        if d['status'] == 'downloading':
            total = d.get('total_bytes') or d.get('total_bytes_estimate')
            downloaded = d.get('downloaded_bytes', 0)
            if total:
                pct = min(downloaded / total * 100, 100)
                if self._progress_cb:
                    self._progress_cb(pct, d.get('speed', 0), d.get('eta', 0))
        elif d['status'] == 'finished':
            self._check_truncated(d)
            if self._status_cb:
                self._status_cb("Processing...")

    def _check_truncated(self, d):
        """Refuse a stub that yt-dlp considers complete.

        A throttled anonymous fetch can get the first few hundred KB with a
        Content-Length to match, so nothing in yt-dlp complains. Left alone it
        is merged/converted into a file with a full-length header and seconds
        of data, and fails much later as an unreadable-audio error. Raising
        here sends the ladder on to the next client instead.
        """
        if getattr(self, '_clipping', False):
            return
        info = d.get('info_dict') or {}
        expected = info.get('filesize') or info.get('filesize_approx')
        path = d.get('filename')
        if not expected or not path or not os.path.isfile(path):
            return
        got = os.path.getsize(path)
        if got >= expected * _TRUNCATED_RATIO:
            return
        try:
            os.unlink(path)
        except OSError:
            pass
        raise yt_dlp.utils.DownloadError(
            f"{TRUNCATED_MSG}: got {got} of {expected} bytes")

    def _pp_hook(self, d):
        # Postprocessing fires no download hooks, so without this a Cancel
        # pressed during "Converting..." was ignored and the file completed
        # anyway. yt-dlp emits 'started' before each postprocessor runs, so this
        # stops the next one — an ffmpeg run already in flight still finishes.
        if self._cancel:
            raise yt_dlp.utils.DownloadError("Cancelled")
        if d['status'] == 'started':
            if self._status_cb:
                self._status_cb(f"Converting...")
        elif d['status'] == 'finished':
            if self._status_cb:
                self._status_cb("Finalizing...")
