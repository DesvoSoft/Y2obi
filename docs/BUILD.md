# Build, test and release

Y2obi is a Python 3.10+ Windows app, shipped as a single PyInstaller `.exe`.
This page is for building it, testing the frozen artifact and rehearsing a
release. For using it, see the [README](../README.md).

## Run from source

The quickest route on Windows is `run.bat`: it creates `.venv`, installs
`requirements.txt` whenever the file changes, and launches `main.py`.

Manual route:

```powershell
py -3.10 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py
```

FFmpeg is fetched once on the first source run. `python main.py doctor` prints
which ffmpeg, whisper and deno resolved, where config/logs live, and whether a
YouTube session is connected.

The CLI and MCP faces do not need Tk or WebView2:

```powershell
python main.py download "https://youtu.be/..." -f mp3
python main.py mcp
```

Requirements floor is deliberate: `yt-dlp>=2026.12.6,<2027`. That release is
what made anonymous downloads work again through the `visionos` / `tv_samsung`
clients; an older extractor silently fails on the current YouTube client set.

## Build the exe

```powershell
pip install pyinstaller
pyinstaller build.spec
# dist/Y2obi.exe
```

The spec refuses to build without the bundled binaries:

| Path | What |
|---|---|
| `core/ffmpeg.exe` | about 100 MB; downloaded automatically by a source run if missing |
| `core/whisper/` | whisper-cli + ggml DLLs, pinned by `MANIFEST.json` |
| `core/deno/deno.exe` | YouTube JS challenge runtime, pinned by sha256 |

`core/whisper/MANIFEST.json` is tracked in git; the binaries themselves are not.
The build fails if a hash drifts, because the whisper set mixes whisper.cpp
v1.9.2 with a llama.cpp Vulkan DLL and an ABI mismatch would corrupt transcripts
silently rather than crash. Verify or re-pin with:

```powershell
python tools/verify_whisper.py
python tools/verify_whisper.py --pin
```

`build.spec` bundles only the CPU variants worth shipping (haswell and x64); the
other `ggml-cpu-*.dll` variants stay out. It also drops a duplicate `whisper.dll`
that PyInstaller hoists to the payload root.

## Tests and gates

```powershell
python -m unittest discover tests     # 455 tests, stdlib only
python tools/qa_exe.py                # 43 checks against dist/Y2obi.exe
python tools/qa_update.py             # 16 checks: update survives restart, swaps exe
python tools/vtscan.py dist/Y2obi.exe # VirusTotal, needs VT_API_KEY
python tools/measure_startup.py dist/Y2obi.exe 5
```

The unit suite covers the pure functions and the Flask routes. `qa_exe.py`
launches the real exe in a throwaway profile and checks the token gate, config,
bundled binaries, a real conversion, a 409, history, the log, `Y2obi doctor`
over a pipe and MCP over real pipes. Those last two only exist in the frozen
build.

`qa_update.py` copies `dist/Y2obi.exe` to a throwaway name, proves the update
check survives a restart, stages a verified copy, calls
`/api/update/install`, and waits for the downloaded exe to replace and relaunch
the copy. It needs network and no other Y2obi instance running.

## Release

Releases are built by [GitHub Actions](../.github/workflows/release.yml) on
every `v*` tag. The workflow:

1. installs from `requirements.txt` on Windows;
2. downloads the pinned whisper/deno releases and re-checks every hash;
3. runs the unit suite;
4. builds `dist/Y2obi.exe`;
5. writes `build-info.txt`, `Y2obi.exe.sha256` and `checksum.txt`;
6. checks that `RELEASE_NOTES.md` names the tag being released;
7. uploads the raw exe, the sha256, the zip and the checksums to the release,
   with `RELEASE_NOTES.md` as the release body.

`RELEASE_NOTES.md` is both the GitHub release description and the text the
in-app updater shows, so it is written in the same commit as the code and
checked against the tag: a stale file fails the release instead of shipping last
version's news.

`workflow_dispatch` runs the same pipeline without cutting a tag and uploads the
exe as an artifact, which is the rehearsal path. Rehearse before tagging.

## Exe size

The current onefile payload is about 122.6 MB. FFmpeg is roughly half of it;
the Python runtime, PYZ, whisper/ggml and pywebview are the rest. FFmpeg stays
bundled on purpose: a "lite" build that fetches it on first run would be ~32 MB
but reintroduces a runtime download. `pycryptodome` and Pillow are excluded;
yt-dlp's pure-Python AES fallback works without them.

## Layout

```
app/            API, downloader, transcriber, converter, history, CLI, MCP, updates
desktop/        the one-page UI and Vitra assets
core/           bundled ffmpeg, deno and whisper (gitignored)
tools/          devserver, screenshot generator, QA gates, startup measurement, VirusTotal
tests/          unittest suite
main.py         splash, WebView2 check, Flask boot, pywebview window
build.spec      PyInstaller spec
```

Deep implementation notes are kept in the repository's local handover, not in
this public page.
