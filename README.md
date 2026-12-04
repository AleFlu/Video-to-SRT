# Video → SRT

A desktop app that turns video and audio into **Italian subtitles**, with an editor to review
them line by line. It transcribes Italian speech and **translates** videos in English, Spanish,
French or German into Italian. Then it exports an `.srt` file or an **MP4 with the subtitles
burned in**, ready for reels.

Everything runs **on your computer**: no file is uploaded anywhere, there is no account, and after
the first setup the app works offline.

![Video → SRT: from file to transcription, editor and export](docs/media/demo.gif)

<sub>Demo recorded with a synthetic voice; the transcription progress is sped up, everything else is the real app. The interface is in Italian.</sub>

**Platforms:** macOS Apple Silicon · macOS Intel · Windows 10/11 ·
**How it works, in detail (Italian):** [docs/COME-FUNZIONA.md](docs/COME-FUNZIONA.md)

---

## What it does

**Transcribe**
- Whisper (`large-v3` and lighter models) through [faster-whisper](https://github.com/SYSTRAN/faster-whisper), with the time of every word
- The language is detected from the speech, not from the intro music; videos that mix languages work too
- Noise reduction and a voice filter that skips silence, so Whisper invents fewer sentences; speech the filter skipped by mistake is recovered
- **Glossary** for names, brands and English terms (`iPhone`, `deploy`, `social media`…)

**Translate into Italian** *(optional, Apple Silicon out of the box)*
- English, Spanish, French or German video → Italian subtitles, with Google's **Gemma 4** running locally through llama.cpp
- Same timing as the original; in reels the whole sentence is translated, then split again to fit
- In films a sentence split across two subtitles is translated as a whole, then put back in the same two subtitles
- Lines that would be too fast to read are shortened
- Interrupted? The part already translated is kept and reused the next time
- The editor can show the original next to the translation, and you can export Italian, the original, or both

**Who is speaking** *(optional)*
- Recognises the different voices, starts a new subtitle when the speaker changes and writes two short lines as a dialogue (`- …` / `- …`)
- Give each voice a name in the editor

**Film or reel**
- **Film**: up to 2 lines of 42 characters, full punctuation
- **Reel**: one short line, no full stop at the end; **Dynamic**: 2–3 words at a time
- Professional reading rules: characters per second, minimum and maximum time on screen, no article or preposition left at the end of a line

**Edit**
- Table and Inspector with millisecond timing; unlimited undo
- Split, merge, delete, find and replace
- Live checks: overlaps, subtitles too fast, too short or too long
- Words Whisper was unsure about are highlighted, and an Italian spell checker underlines typos
- Video preview with the subtitles on top, and a waveform you can zoom, scroll and scrub
- Timing like in a video editor: drag the edges of a subtitle, move it into a pause, swap two texts, draw a new one in an empty gap, or press I / O at the playhead

**Export**
- SRT, WebVTT, TXT, ASS, and the `.v2srt` project (reopen it and keep editing)
- **MP4 with burned-in subtitles**, in four styles (classic box, big, outlined, word-by-word highlight for reels); HDR videos stay HDR; hardware encoding on Mac
- One-click copy for YouTube Studio, Vimeo, Premiere Pro / DaVinci Resolve

**Also:** several projects in tabs, light and dark theme, autosave and crash recovery, parameter profiles (`.vsrtconfig`) to save and share your settings.

---

## Getting started

There are no ready-made downloads yet: you set the app up from this repository. The scripts do
the work: they install FFmpeg and Python packages, then start the app.

1. **Download the code:** green **Code** button → **Download ZIP** (and unzip it), or
   `git clone https://github.com/AleFlu/Video-to-SRT.git`.
2. **Run the setup** from the project folder:

   | Computer | Command |
   |---|---|
   | **Mac** (Apple Silicon or Intel) | `packaging/macos/install.sh --run` in Terminal |
   | **Windows 10/11** | `packaging\windows\setup_windows.bat --run` — first install [Python 3.11](https://www.python.org/downloads/) (tick *Add Python to PATH*) and FFmpeg ([how](packaging/windows/README.md)) |

3. **Drop a video** on the Home screen, choose the language of the video and *Film* or *Reel*,
   and press **Avvia**. The first time, the app asks before downloading the speech model it
   recommends for your computer (and the translation model, if you asked for a translation).

Later runs: `source .venv/bin/activate && python app/main.py` (Windows:
`.venv\Scripts\activate` then `python app\main.py`).

**Optional extras**
- **Who is speaking** — download the two voice models (~40 MB) once:
  `python tools/scarica_modelli_voci.py`
- **Translation on Windows or Intel Mac** — install `llama-cpp-python` by hand
  ([instructions](https://github.com/abetlen/llama-cpp-python#installation)). Without it the app
  transcribes and tells you that translation is not available.

**Build a standalone app** (`.app` / `.dmg` / `.exe`): see [`packaging/`](packaging/README.md).
The project is free, so the app is **not signed** with a paid certificate. An app you build
yourself opens normally; a copy built elsewhere is blocked the first time (macOS: right-click →
**Open**; Windows SmartScreen: **More info** → **Run anyway**).

---

## Requirements and models

- **RAM:** 8 GB (16 GB recommended for the best speech model and for translation)
- **Disk:** 2–5 GB for the app and the speech model; 5 GB more for translation
- **Internet:** only to download the models, once

The app reads your RAM and GPU and recommends the right models. You can switch at any time;
an interrupted download resumes where it stopped.

**Speech (Whisper)**

| Model | RAM | Download | Italian quality | Recommended on |
|---|---|---|---|---|
| `tiny` · `base` | ~1 GB | 80 · 150 MB | ★☆☆☆☆ · ★★☆☆☆ | `base`: under 4 GB of RAM |
| `small` | ~2 GB | 480 MB | ★★★☆☆ | 4–7 GB of RAM |
| `medium` | ~5 GB | 1.5 GB | ★★★★☆ | — |
| `large-v3-turbo` | ~4 GB | 1.6 GB | ★★★★½ | 8–15 GB of RAM, faster |
| `large-v3` | ~6 GB | 3.1 GB | ★★★★★ | 16 GB of RAM or more, or an NVIDIA GPU |

**Translation (Gemma 4, Apache 2.0)**

| Model | Download | Recommended on |
|---|---|---|
| Gemma 4 E4B Q4_0 | 4.6 GB | under 16 GB of RAM |
| Gemma 4 E4B Q8_0 | 8 GB | 16 GB of RAM |
| Gemma 4 26B-A4B Q4_0 | 14.6 GB | 24 GB of RAM or more |

On an 8 GB Mac, translation takes about 2–4 seconds per subtitle: close heavy apps (browsers
with many tabs) during long translations, or the model has to be re-read from disk.

**Input formats:** MP4, MOV, MKV, AVI, WebM, M4V · MP3, WAV, M4A, FLAC, OGG, AAC, WMA · SRT and
`.v2srt` to reopen a job.

---

## Keyboard shortcuts

⌘ on macOS, Ctrl on Windows and Linux.

| Keys | Action |
|---|---|
| ⌘O · ⌘N | Open file · new transcription |
| Space · J / K / L | Play/pause · back 2 s / pause / play |
| ← / → · ⇧← / ⇧→ | ±1 s · previous / next subtitle |
| I / O | Start / end of the subtitle at the playhead |
| ⌘K · ⌘M · ⌘⇧K | Split · merge with next · delete |
| ⌘Z · ⌘⇧Z | Undo · redo |
| ⌘F · ⌘⌥F | Search · find and replace |
| ⌘I · ⌘⇧E | Show/hide the Inspector · big timeline |
| ⌘S · ⌘⇧S · ⌘E | Export SRT · save project · Export tab |
| ⌘⇧T · ⌘W · ⌃Tab | New tab · close tab · next tab |
| ⌘⇧L | Light/dark theme |

---

## Troubleshooting

- **Translation is not offered:** on Windows and Intel Macs install `llama-cpp-python` (see
  *Optional extras*); the result screen says why a translation was not done.
- **"Who is speaking" is greyed out:** download the voice models with
  `python tools/scarica_modelli_voci.py`; the Home screen says what is missing.
- **Something went wrong:** the log is `videosrt.log` in `~/Library/Caches/VideoSRT` (Mac),
  `%LOCALAPPDATA%\VideoSRT` (Windows) or `~/.cache/VideoSRT` (Linux). Autosaves are there too.
- **Check a built app:** `Video-to-SRT.app/Contents/MacOS/Video-to-SRT --self-test` (exit code 0 = everything works).

---

## How it works

```
video / audio ──► FFmpeg (16 kHz audio, noise reduction) ──► voice filter (Silero VAD)
      │
      ▼
Whisper (faster-whisper) ──► words with timing ──► subtitles laid out for reading
      │                                              │
      │                      who is speaking (sherpa-onnx, optional)
      ▼
foreign language? ──► Gemma 4 (llama.cpp) translates into Italian, same timing
      │
      ▼
editor ──► SRT / VTT / TXT / ASS / .v2srt / MP4 with subtitles (FFmpeg)
```

The full tour — screens, pipeline, translation, editor, files and folders, where things are
saved — is in **[docs/COME-FUNZIONA.md](docs/COME-FUNZIONA.md)** (Italian).

| Part | Technology |
|---|---|
| Interface | PySide6 (Qt 6) |
| Speech recognition | faster-whisper (CTranslate2), Silero VAD |
| Translation | Gemma 4 GGUF through llama-cpp-python |
| Who is speaking | sherpa-onnx (pyannote segmentation, 3D-Speaker) |
| Audio and video | FFmpeg, Qt Multimedia |
| Packaging | PyInstaller (`.app` / `.dmg`, `.exe`) |

---

## Development

```
app/                      the application (one codebase for every platform)
├── main.py               entry point
├── engine.py             transcription pipeline
├── platform_support.py   everything OS-specific
├── core/                 subtitles, layout, translation, export, player (no UI)
├── ui/                   PySide6 interface
└── tests/                pytest suite (offscreen UI)
packaging/                setup and build scripts for macOS and Windows
tools/                    benchmarks and test clips (speech, translation, voices)
docs/                     how it works, design notes, plans, README media
```

```bash
pip install -r app/requirements.txt -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen python -m pytest -q    # Windows (cmd): set QT_QPA_PLATFORM=offscreen
ruff check app
```

GitHub Actions runs lint and tests on macOS, Windows and Linux. Architecture rules and known
pitfalls (in Italian) are in [`CLAUDE.md`](CLAUDE.md); design notes and plans are listed in
[`docs/`](docs/README.md).

---

## License

**MIT**: you may use, modify, redistribute and sell the software, including in proprietary
products, as long as you keep the copyright notice. Full text in [LICENSE](LICENSE). The
software comes with no warranty.

### Third-party components

| Component | License |
|---|---|
| [PySide6 / Qt](https://www.qt.io/qt-for-python) | LGPLv3 (or commercial) |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) / CTranslate2 | MIT |
| [Whisper](https://github.com/openai/whisper) (model) | MIT |
| [Silero VAD](https://github.com/snakers4/silero-vad) | MIT |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | MIT |
| [llama-cpp-python](https://github.com/abetlen/llama-cpp-python) / llama.cpp | MIT |
| [Gemma 4](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF) (model) | Apache 2.0 |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | Apache 2.0 |
| pyannote segmentation 3.0 · 3D-Speaker CAM++ (voice models) | MIT · Apache 2.0 |
| [pyspellchecker](https://github.com/barrust/pyspellchecker) | MIT |
| [NumPy](https://numpy.org/) · [soundfile](https://github.com/bastibe/python-soundfile) | BSD-3-Clause |
| [IBM Plex](https://github.com/IBM/plex) (fonts) | SIL Open Font License 1.1 |
| [FFmpeg](https://ffmpeg.org/) | LGPLv2.1+ / GPLv2+ depending on the build |
| [PyInstaller](https://pyinstaller.org/) | GPLv2+ with a bootloader exception |

FFmpeg runs as a separate process and is not linked into the program, so its license does not
extend to this project's code, which stays MIT.

**If you redistribute the binaries** (`.app` / `.dmg` / `.exe`), the package contains copyleft
components:

- **Qt/PySide6** — LGPLv3 requires that users can replace the Qt libraries with their own
  version; publishing the full source and build scripts, as this repository does, supports that.
- **FFmpeg** — builds configured with `--enable-gpl` are GPL. If you ship a package that
  includes an FFmpeg binary, you must also provide its source code or a written offer for it
  (GPL section 6). The source is at [ffmpeg.org](https://ffmpeg.org/download.html).

The setup scripts install FFmpeg through the system package manager (Homebrew on macOS); in that
case this project does not redistribute the binary and the obligation does not apply.
