# EN-VI Audiobook

Web tool that turns a PDF, Word (`.docx`), or TXT ebook into spoken audio using the **free** Microsoft Edge neural text-to-speech service (`edge-tts`). Supports **English** and **Vietnamese**, voice/speed controls, punctuation-aware reading, and resume from the last position after stop or restart.

## Features

- Upload PDF / Word (.docx) / TXT and extract text
- Free cloud TTS (no API key): Edge neural voices
- English + Vietnamese voice catalog
- Speed presets from 0.75× to 1.5×
- Chunks end on punctuation (`, . ? ! …` and quotes) so pauses and intonation stay natural
- SQLite library stores last chunk + time offset for **Continue last reading**
- Generated audio is saved in the browser with the book, so later plays use the local clips
- While a clip is playing, the next clips are generated and kept ready so playback can continue without a prepare pause

## Requirements

- Python 3.10+
- Internet access (Edge TTS)

## Setup

```powershell
cd tools\audiobook-converter
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8765
```

Open http://127.0.0.1:8765/

Or use:

```powershell
.\run.ps1
```

## Usage

1. Choose language (or Auto-detect), voice, and speed
2. Upload a PDF, Word (.docx), or TXT ebook
3. Press **Continue last reading** or **Play from start**
4. Pause anytime — position is saved; after restart, open the book and continue

## Notes

- Audio is generated per text chunk on demand and cached under `data/audio/`
- After a clip is generated, the browser also saves it with the book in IndexedDB and plays from that local copy
- Play waits until the next clips are saved, then keeps generating ahead so listening does not stop to prepare
- Library / progress live in `data/library.db`
- Uploaded files are stored in `data/uploads/`

## Deploy (Render)

**Production:** https://envi-audiobook.onrender.com/

Each push to `main` should deploy automatically when the Render web service is linked to this GitHub repository (`kphan96/ENVI-audiobook`), branch `main`, with auto-deploy enabled. Infrastructure is declared in [`render.yaml`](render.yaml) (`autoDeployTrigger: commit`).

1. In [Render Dashboard](https://dashboard.render.com/) → **envi-audiobook** → **Settings**, confirm **Repository** points at this repo and **Auto-Deploy** is **Yes** for `main`.
2. Optional redundant trigger: **Settings** → **Deploy Hook** → copy the URL → GitHub **Settings** → **Secrets** → `RENDER_DEPLOY_HOOK`. The workflow [`.github/workflows/deploy-render.yml`](.github/workflows/deploy-render.yml) POSTs it on each `main` push and curls `/api/health` afterward.

Manual deploy: Render → **Manual Deploy** → **Deploy latest commit**.
