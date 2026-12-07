# Y2obi 1.8.0 — it updates itself now

The updater is the headline: from this version on, Y2obi keeps itself current.
Around it, this release adds everything a download needs once it exists — a
queue to line them up, a history to find them later, a transcript made from the
file you already downloaded, and MP3s that arrive with their tags and cover.

## What's new

### It updates itself

Once a day Y2obi asks GitHub whether a newer release exists. When one does, a
badge appears in the header and a dialog shows the version, the notes and the
download size, with three honest choices: **Download**, **Later** and **Skip
this version**.

The download resumes if it drops, the file is checked against the release's
SHA-256 before anything else happens, and the new exe installs itself on the
next restart. A release without a checksum is announced but never installed.

Settings → Updates shows the current version, the last check and a **Check now**
button, and the automatic check can be switched off.

### A queue for your links

Paste one link per line and they run one at a time, so two jobs never fight for
the same machine. If the window is busy with something else, a queued link
waits instead of being marked as failed. Pause the queue, retry a failure,
remove a row, clear the finished ones; the header badge counts what is left.

### History that outlives the job

A finished job stays in the task list for 15 minutes. History keeps the last
100 files: open one, show it in Explorer, open its transcript, download it
again, or remove the entry. There is now an **Open folder** button at the top of
the panel. Removing an entry never touches the file, and clearing history never
deletes anything — it is one small JSON file in `%APPDATA%\Y2obi`, and it never
leaves your machine.

### One job, download and transcript

Tick **Also save a transcript** and the video is fetched once: whisper runs on
the file that was just downloaded, instead of fetching the audio a second time.
You get the video plus its `.txt` and `.srt` from a single job, with a single
progress bar.

### MP3s with their tags

MP3 downloads carry the title, artist, genre and date, and the YouTube cover as
embedded artwork. On by default, switchable in Settings.

### More connections, when they help

Settings → Downloads chooses 1, 4 or 8 parallel fragment downloads. Four is the
default and the sensible choice: more can be faster on a good link, and slower
on a throttled one.

### The window

The interface was rebuilt around the job. The whole width is one column now —
the video card and the progress card share the same stage, the options run the
full width, and Download stretches across the bottom. With the default settings
nothing scrolls, not even at the 700×620 minimum window size.

Behind the glass there is a scene that follows the work: flowing currents while
downloading, a radar sweep and rings while analyzing, a dashed encoder ring
while converting, wide voice bars while transcribing, and one clear gesture when
a job succeeds or fails. Downloading is green, transcribing is blue, a failure
is red, and the palette slides between them instead of switching. Motion yields
to the CPU while whisper is busy, and `prefers-reduced-motion` turns the moving
parts off entirely.

Also new: search from the URL bar (a link is analyzed, anything else is
searched), a footer that is just the DesvoSoft mark and the YouTube status, and
an icon that is a Y whose stem ends in a download arrow.

### A terminal and an agent face

Y2obi is no longer only a window:

```
Y2obi download "https://youtu.be/..." -f mp3 --json
Y2obi transcribe "https://youtu.be/..." -m small
Y2obi convert "C:\video.mkv" -f mp3
Y2obi serve
```

`analyze`, `download`, `transcribe`, `convert`, `playlist`, `status`, `cancel`,
`models`, `config`, `serve`, `mcp` and `doctor` are all callers of the same API
the window uses, so the one-job rule and the task list hold everywhere. Results
go to stdout, progress to stderr, and the exit codes are a contract: 0 ok,
1 error, 2 usage, 3 busy, 4 needs sign-in, 130 cancelled. Ctrl+C cancels the
job instead of abandoning it.

`Y2obi mcp` speaks MCP over stdio with ten tools. Jobs return a task id and
`y2obi_wait` follows them, so an agent never blocks a tool call for minutes.
The repository ships `SKILL.md` for an agent that has nothing but the link.

## Fixes worth naming

- **Anonymous downloads work again.** yt-dlp 2026.12.6 with the `visionos` and
  `tv_samsung` clients fetches the videos the previous extractor could not,
  without cookies and without a PO token.
- **A finished download is not always whole.** A 623 KB file with a 128 MB
  Content-Length used to be reported as success. Anything under half the
  advertised size is now refused, deleted and explained.
- **Only a real session is used.** A cookie jar holding visitor IDs but no
  sign-in is refused and deleted, because sending one makes YouTube's
  throttling stick rather than lift.
- **The local API needs a token.** Every `/api/` route requires the token the
  window was opened with, so another process on the machine cannot drive it.
- **The startup freeze is gone.** The JS bridge no longer walks the whole native
  window, and the webview no longer starts nested inside Tk's main loop. The
  worst run used to stop answering Windows for 73 seconds; ten runs after the
  fix had none.

## Upgrading

On 1.7.0 or older, install 1.8.0 by hand once — those versions do not know how
to update themselves. From 1.8.0 on, the badge in the header is enough.

Nothing needs migrating. Settings, history, cookies and models stay in
`%APPDATA%\Y2obi`, and downloads stay in `%USERPROFILE%\Downloads\Y2obi`.

## Verified

- 455 unit tests, the 43-check frozen-exe gate and the 16-check updater gate,
  all run against the artefact in this release and not against the source.
- One file, 122.6 MB, no installer, no admin rights, no runtime downloads:
  FFmpeg, whisper.cpp and deno are bundled.
- Windows 10 and 11, 64-bit.

`Y2obi.exe.sha256` and `checksum.txt` let you verify the download byte for byte.
`build-info.txt` records the Python, PyInstaller, yt-dlp and Flask versions and
the hash of every bundled binary, so the next release can be compared with this
one instead of guessed at.

> **Windows blocked the download or shows a SmartScreen warning?**
> That's expected for an unsigned app, not a sign of malware.
>
> Y2obi is built by an independent developer, and a Windows code-signing
> certificate is a recurring cost this project doesn't justify yet. Without one,
> Windows has no publisher to vouch for, and it warns about any new executable
> until enough people have run it.
>
> If that leaves you uneasy, don't take my word for it: the whole source is here
> to read, this release was built by a public GitHub Actions workflow you can
> inspect, and `checksum.txt` lets you verify the download is byte for byte what
> CI produced. You can also skip the exe entirely and run it from source.
