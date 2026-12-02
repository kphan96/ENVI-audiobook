# EN-VI Audiobook

Web tool that turns a PDF, Word (`.docx`), or TXT ebook into spoken audio using the **free** Microsoft Edge neural text-to-speech service (`edge-tts`). Supports **English** and **Vietnamese**, voice/speed controls, punctuation-aware reading, and resume from the last position after stop or restart.

## Features

- Upload PDF / Word (.docx) / TXT and extract text
- Free cloud TTS (no API key): Edge neural voices
- English + Vietnamese voice catalog
- Speed presets from 0.75× to 1.5×
- Chunks end on punctuation (`, . ? ! …` and quotes) so pauses and intonation stay natural
- SQLite library stores last chunk + time offset for **Continue last reading**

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
- Library / progress live in `data/library.db`
- Uploaded files are stored in `data/uploads/`
