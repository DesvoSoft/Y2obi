# Troubleshooting

## Windows protected your PC

Y2obi is not code-signed. SmartScreen and Safe Browsing score a download by hash
and publisher, so a new release starts at zero reputation and can be flagged even
though the bytes are clean. The same build ages into acceptance after enough
downloads; the next release starts over.

What to do:

1. In the SmartScreen dialog choose **More info → Run anyway**.
2. Verify the file instead of trusting the dialog:
   ```powershell
   Get-FileHash .\Y2obi.exe -Algorithm SHA256
   ```
   Compare it with `Y2obi.exe.sha256` from the same release. The release is built
   by the public GitHub Actions workflow, and that hash covers the exact exe.
3. Prefer to skip the exe? [Run from source](BUILD.md#run-from-source).

A code-signing certificate is the only real fix. It is a recurring yearly cost
for a free project, so the source, the public build and the checksum are the
current answer.

## YouTube asks you to sign in

Most videos need nothing. Age-restricted, private, or throttled videos can ask
for a session. Y2obi shows the fix inside the error box:

- **Sign in to YouTube** opens a window of Y2obi's own; sign in, close it, and
  the original action retries.
- **Connect Firefox** reads a Firefox profile directly.
- **Connect Edge / Chrome / Brave** tries the browser profile. Recent Chromium
  versions encrypt cookies with App-Bound Encryption, so closing the browser is
  often not enough; the built-in sign-in window is the reliable route.
- **Use a cookies.txt file** is the manual escape hatch.

Once connected, Y2obi remembers how and re-reads the session when it expires.
The footer shows `YouTube: connected` or `YouTube: not connected`.

If YouTube changes its client set and even an anonymous video fails, update to
the latest release first: the extractor is the part that ages fastest.

## What it leaves on disk

| Path | What | Removing it |
|---|---|---|
| `%USERPROFILE%\Downloads\Y2obi\` | downloads and transcripts | delete the files; they are yours |
| `%APPDATA%\Y2obi\config.json` | preferences | delete the file or use `--reset` |
| `%APPDATA%\Y2obi\history.json` | last 100 produced files | History → Clear all |
| `%APPDATA%\Y2obi\cookies.txt` | YouTube session, if connected | Settings → YouTube sign-in → Disconnect |
| `%APPDATA%\Y2obi\models\*.bin` | speech models | Settings → Speech models → Delete |
| `%LOCALAPPDATA%\Y2obi\webview\` | window profile | delete it while Y2obi is closed |
| `%LOCALAPPDATA%\Y2obi\logs\` | diagnostic log | delete it; it is a few MB |
| `%TEMP%\y2obi_*`, `%TEMP%\_MEI*` | temporary working files | removed on exit, swept on the next launch |

Deleting the `%APPDATA%`, `%LOCALAPPDATA%` and `Downloads\Y2obi` folders removes
Y2obi and its output completely. There are no registry keys or services.

## Something failed

Settings → Storage → Diagnostic log → **Copy** puts the version, the bundled
binaries and the last 120 log lines on the clipboard, with the session token
scrubbed. Paste that into the report; "it does not work" is not enough to act on.

From a terminal, `Y2obi.exe --debug` writes to `%TEMP%\y2obi-debug.log` and
enables right-click Inspect in the window. Useful flags:

| Flag | What it does |
|---|---|
| `--debug` | log to `%TEMP%\y2obi-debug.log`, enable Inspect |
| `--log FILE` | write the log somewhere specific |
| `--reset` | delete settings, show the first-run screen again |
| `--cpu` | force CPU transcription for one run, without changing the setting |

## The window takes a moment on first launch

The onefile exe extracts its payload to `%TEMP%` before Python starts; on a cold
disk that is a few seconds. The next launch reuses what Windows cached. If the
window ever stops responding for more than 20 seconds, Y2obi writes a stall dump
to `%TEMP%\y2obi-stall.log`; include it in a report.

## Known limits

- **Windows only.** There is no macOS/Linux build and no hosted version.
- **The exe is unsigned.** See the first section.
- **Cancel during YouTube postprocessing** stops the next step, not an ffmpeg
  merge/encode already in flight. Local conversions and whisper do stop
  immediately.
- **Anonymous downloads can break when YouTube changes clients.** The app ships
  a current yt-dlp and headless client set; a new release is the fix, and
  signing in is the fallback.
- **First launch may install WebView2** if Windows is missing it. FFmpeg,
  whisper and deno are bundled and never downloaded at runtime.
