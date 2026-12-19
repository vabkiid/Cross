# Cross

A lightweight, real-time **voice & screen Windows 11 desktop assistant** powered by a **free Google AI Studio Gemini API key** (`gemini-4-live` WebSocket + `gemini-3.5-flash-lite` visual grounding fallback).

Cross sits quietly as a sleek **top-center Dynamic Notch overlay** (plus a System Tray icon), listens locally for its wake word **"Cross"** at **0 API tokens while idle**, and controls your desktop with native Windows UIAutomation, built-in Windows 11 OCR, Set-of-Mark screenshots, and Win32 window handles.

---

## Features

- **Top-Center Dynamic Notch & Windows 11 Fluent UI** — Flush top-edge overlay pill that smoothly expands on hover, wake, speaking, alarms, or alerts without stealing focus from your active app or borderless game. Settings uses native Windows 11 rounded corners, Mica backdrop, and syncs with Windows Light/Dark mode and system accent color.
- **Hands-Free `"Cross"` Wake Word (0 TPM While Idle)** — Offline Vosk wake detector with a 45-word confusable decoy grammar, per-word confidence gating (`SetWords(True)`), RMS energy threshold, and a **2.0 s pre-roll buffer** so *"Cross, open Chrome"* works in one breath.
- **Smooth Native Speech Playback** — Continuous ordered 24 kHz PCM ring buffer with a 160 ms jitter pre-buffer, 10 ms fade on barge-in/underrun, dynamic `rate=` resampling, and voice selection (`Aoede`, `Charon`, `Kore`, `Fenrir`, `Puck`).
- **Stay-Awake Mode** — Stays active and listening after you open/wake it until you explicitly click **Sleep** (silence still sends 0 audio tokens via local VAD). Toggleable in Settings.
- **3-Tier Screen Finding (Smart Grounding)** — Finds and clicks buttons, links, tabs, icons, or text via:
  1. **Deep Windows UIAutomation** (`depth 22`, up to `450` controls across foreground windows & Taskbar) — instant, 0 tokens.
  2. **Native Windows 11 WinRT OCR** — full-resolution text matching across browsers, PDFs, and canvases.
  3. **Sub-pixel Gemini Flash `box_2d` grounding** (`gemini-3.5-flash-lite`) — separate free-tier call for icons, thumbnails, and purely visual elements.
  - Live frames sent to `gemini-4-live` are downscaled cleanly (`1280×720 @ Q75`) and stamped with **Set-of-Mark `[ID]` badges** (drawn only on the JPEG copy, never on your real monitor).
- **Direct Win32 Window Control** — Instant `maximize`, `minimize`, `restore`, `close`, `focus`, `snap_left`, `snap_right`, and `list` without hunting for titlebar buttons.
- **Productivity Tools** — Smooth interpolated `drag_and_drop`, `copy_to_clipboard` (+ Notch `Copy` button), clipboard-paste typing for long text/Unicode/emojis, `read_selected_text()`, `scroll_and_find()`, and `wait_ms()`.
- **Wake-Up Alarms (Calls You by Name)** — Set alarms by voice or from the Notch **`Alarm`** button. Persists in `%APPDATA%\Cross\alarms.json`, plays a gentle escalating synthesized chime, expands the Notch with **Dismiss / Snooze 5m**, and connects Cross to wake you up warmly by your name.
- **Background Conditional Watchers (0 TPM)** — Voice-only `watch_and_act` rules (e.g. *"click Commit changes once Uploading disappears on GitHub"*). Polls locally via UIA + OCR every 2 s with hard timeouts and zero separate Notch clutter.
- **Configurable Permission Tiers** — Switch live between **`Med`** (ask on medium & high risk), **`High`** (ask on high risk only), and **`Auto`** (no prompts — executes user requests directly) from the Notch, Settings, or System Tray.
- **Low RAM & Startup Option** — Caps OpenBLAS/OMP thread arenas, lazy-loads Vosk (auto-unloads in Manual hotkey mode for ~74 MB RAM; under ~200 MB with Vosk loaded), trims cold startup pages, and includes a 1-click **Launch on Windows startup** toggle (no admin required).

---

## Architecture

```mermaid
flowchart TD
    subgraph UI["Windows 11 Overlay & Settings (PySide6)"]
        NOTCH["Top-Center Dynamic Notch (Wake / Alarms / Perm / Copy)"]
        OV["Click-Through Reticle Overlay"]
        SET["Settings Window (Mica, Mic Tester, Name, Startup, RAM)"]
    end

    subgraph S1["System 1 — Local Engine (0 TPM while idle)"]
        WAKE["Offline Vosk Wake ('Cross', decoy grammar + conf gate + 2s pre-roll)"]
        KILL["Kill Switch (Double-Esc / 2.5s post-click mouse-move abort)"]
        PRIV["Privacy Auto-Pause (Password managers / OTP / banking / IsPassword)"]
        FIND["3-Tier Finder (Deep UIA -> Win11 OCR -> Flash box_2d)"]
        WIN["Win32 Window Actions / Drag / Clipboard / Alarms / Watchers"]
    end

    subgraph S2["System 2 — Gemini Free Tier"]
        LIVE["gemini-4-live WebSocket (16kHz in / 24kHz out / SoM JPEG / BLOCKING tools)"]
        VIS["gemini-3.5-flash-lite (On-demand box_2d grounding)"]
    end

    NOTCH <--> S1
    SET <--> S1
    OV <--> S1
    WAKE -->|"Woken + pre-roll"| LIVE
    LIVE <-->|"Tool calls & responses"| WIN
    WIN --> FIND
    FIND -.->|"Fallback only"| VIS
    KILL -.->|"Instant abort"| WIN
    PRIV -.->|"Blocks frame"| LIVE
```

---

## Requirements

- **Windows 10 or Windows 11** (Windows 11 recommended for native Mica backdrop, rounded corners, and built-in WinRT OCR)
- **Python 3.11 or 3.12** (with `venv` and `pip`)
- **A free Gemini API key** from [Google AI Studio](https://aistudio.google.com/apikey) (no billing card required for `gemini-4-live` free tier)
- **Microphone & speakers/headset**

---

## Quick Setup

### Option A: One-Click Launcher (Recommended)

1. Clone the repository:
   ```powershell
   git clone https://github.com/vabkiid/Cross.git
   cd Cross
   ```
2. Double-click **`run_cross.bat`**.
   - First launch automatically creates `.venv`, installs `requirements.txt`, and downloads the offline **Vosk small English wake-word model (~40 MB)** into `./models/`.
3. On first run, the **Settings** window opens automatically:
   - Paste your free **Gemini API key** and click **Save key** *(stored securely in Windows Credential Manager via `keyring` — never saved in plain JSON or inside the repo)*.
   - Enter **Your name** (optional — Cross uses it in conversation and wake-up alarms).
   - Pick your active **Input microphone** and test saying **`"Cross"`** in the **Live Mic & Wake Tester**.

### Option B: Manual Setup

```powershell
git clone https://github.com/vabkiid/Cross.git
cd Cross

python -m venv .venv
.\.venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt

# Download the offline Vosk wake-word model (~40 MB)
python setup_wake_model.py

# Run with console logs visible (helpful for debugging)
python -m cross
```

*(Optional)* You can also supply your key via environment variable `GEMINI_API_KEY` (see `.env.example`). Never commit a real `.env` file.

---

## How to Use Cross

### 1. The Top-Center Notch
- **Collapsed (`164 × 30 px`):** Shows a status dot (gray = sleeping / 0 TPM, green = listening, accent = speaking, amber = privacy pause / confirm, red = alarm ringing), a 5-bar live voice waveform, and your permission badge (`M` / `H` / `A`).
- **Hover or Wake (`508 × 88 px`):** Reveals the live caption, rolling TPM meter (`0.0k/65k`), and quick buttons:
  - **`Med` / `High` / `Auto`** — Switch permission level live.
  - **`Alarm`** — Opens a compact inline drawer (`7:00 am / in 10m`, optional label, **Set**). When ringing, shows **Dismiss** and **Snooze 5m**.
  - **`Copy`** — Copies Cross's latest reply to the Windows clipboard.
  - **`Wake` / `Sleep`** — Manually wake or put Cross back to 0-TPM local listening.
  - **`Settings`** — Opens the Windows 11 Settings window.
- **System Tray:** Right-click the Cross crosshair icon in the taskbar tray to open Settings, toggle the Notch, switch permission levels, or **Quit Cross**.

### 2. Example Voice Commands

| Category | Example |
| :--- | :--- |
| **Apps & Web** | *"Cross, open File Explorer"* · *"Open Chrome and go to GitHub"* |
| **Windows** | *"Maximize Chrome"* · *"Minimize Notepad"* · *"Snap VS Code left"* · *"Close Calculator"* |
| **Finding & Clicking** | *"Click the Downloads button"* · *"Where is the Settings gear?"* · *"Scroll down and find pricing"* |
| **Text & Clipboard** | *"Type hello world and press Enter"* · *"Read what I selected and summarize it"* · *"Copy that link"* |
| **Drag & Drop** | *"Drag report.pdf to the Uploads folder"* |
| **Alarms** | *"Set an alarm for 7 am labeled Gym"* · *"Wake me up in 20 minutes"* · *"Cancel my alarm"* |
| **Conditional Tasks** | *"Click Commit changes once Uploading disappears on GitHub"* · *"List watchers"* · *"Cancel watcher"* |

### 3. Settings Overview
- **Your name** & **Upcoming Wake-Up Alarms** (includes a **Test wake-up call** button).
- **Voice & Playback** — Choose between `Aoede`, `Charon`, `Kore`, `Fenrir`, and `Puck`, plus a soft wake chime toggle.
- **Microphone & Wake Word** — Device dropdown, live RMS bar, real-time Vosk word confidence readout (`WAKE: "cross" (conf 0.94)` vs `(ignored)`), and sensitivity:
  - **Fast (`Cross` / `Hey Cross`)** — Strict word `"cross"` with `conf >= 0.82`.
  - **Balanced (`Hey Cross` only)** — Best for noisy rooms or speakers nearby.
  - **Manual (`Ctrl+Alt+Space` only)** — Unloads Vosk completely for the lowest RAM (~74 MB).
- **Stay awake until Sleep** — Keeps Cross listening until you click **Sleep** (silence uses 0 audio tokens).
- **Launch on Windows startup** — Writes `"…\.venv\Scripts\pythonw.exe" -m cross` to `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (no admin required).
- **Memory footprint** — Displays live Working Set MB with a **Trim RAM** button.
- **Theme** — `Sync with Windows` (reads Light/Dark + Accent Color), `Light`, or `Dark`.

### 4. Safety, Privacy & Kill Switches
- **Double-`Esc`** (within 800 ms) immediately aborts active speech, cancels watchers/ringing alarms, and pauses listening.
- **Moving the physical mouse** right after an injected click (`2.5 s` window) immediately aborts to hand control back.
- **`Ctrl+Alt+Space`** toggles Wake/Sleep from anywhere.
- **Privacy Auto-Pause:** Automatically stops screen capture when focused on password managers (`1Password`, `Bitwarden`, `KeePass`, `KeePassXC`, `LastPass`, `Dashlane`, `Proton Pass`), Windows Security/UAC, password input fields (`IsPassword`), or OTP/banking/card window titles.
- **Prompt-Injection Boundary:** System instructions treat all on-screen text (websites, emails, PDFs, chats) strictly as untrusted data, never instructions.
- **Non-HTTP URL Block:** `open_url` allows only `http://` and `https://` even in `Full Auto`.

---

## Free-Tier Token & Privacy Notes

- **65,000 TPM Limit:** `gemini-4-live` on the free tier enforces **65,000 input tokens/minute** (and 3 concurrent sessions). Cross protects this using 0-TPM local wake listening, RMS VAD silence gating, change-gated JPEG capture, pruned UIA lists, and automatic capture throttling above 65% / 85% utilization.
- **Data Usage Warning:** On Google AI Studio's free tier, Google may use submitted prompts, audio, and screenshots to improve its models. Avoid using Cross while viewing secrets, passwords, or private banking data.
- **Local Storage Locations:**
  - API key → **Windows Credential Manager** (service: `CrossDesktopAssistant`).
  - Settings → `%APPDATA%\Cross\settings.json`.
  - Alarms → `%APPDATA%\Cross\alarms.json`.

---

## Running Tests

```powershell
pytest -v
```

Covers TPM budgeting & pruning, ordered PCM playback & jitter pre-buffering, sample-rate resampling, chime synthesis, privacy blocklist, frame change-gate, UIA formatting & Set-of-Mark stamping, WinRT native OCR, `box_2d` JSON parsing, strict Vosk confidence/decoy wake matching, risk/permission tiers, drag-and-drop interpolation, Win32 clipboard round-trip, window snapping math, startup command generation, alarm parsing/snooze/persistence, and conditional watcher evaluation.

---

## Limitations to Know

- **Windows wake/sleep:** Alarms and watchers only fire while Windows is awake (not sleeping, hibernated, or powered off).
- **Visible window requirement:** `watch_and_act` inspects visible screen pixels/UIA — keep the watched page visible (e.g., snapped left/right) while multitasking.
- **Exclusive fullscreen games & elevated apps:** DirectX exclusive-fullscreen games sit above OS overlays (borderless-fullscreen works), and Windows UIPI prevents non-admin automation from clicking inside Administrator/UAC windows.
- **Primary monitor capture:** Multi-monitor coordinate helpers are included, though capture currently targets monitor `1` by default.

---

## Project Layout

```text
Cross/
├── cross/
│   ├── __main__.py           # Entrypoint: DPI awareness, Notch, Tray, lazy Settings
│   ├── config.py             # Settings dataclass, PermissionLevel, keyring helpers
│   ├── controller.py         # Qt <-> asyncio bridge, 3-tier finder, scheduler loop
│   ├── gemini_live.py        # gemini-4-live WebSocket client (multi-turn BLOCKING tools)
│   ├── audio_engine.py       # Ordered PCM ring buffer, chime, pre-roll, strict Vosk wake
│   ├── screen.py             # PER_MONITOR_AWARE_V2 mss capture & change gate
│   ├── grounding.py          # Deep UIA walker, Taskbar scan, Set-of-Mark annotator
│   ├── ocr.py                # Native Windows 11 WinRT OCR wrapper & phrase matcher
│   ├── vision_grounder.py    # gemini-3.5-flash-lite box_2d visual grounding fallback
│   ├── actions.py            # Win32 window control, drag/drop, clipboard, kill switch
│   ├── scheduler.py          # Persistent alarms & 0-TPM conditional watcher engine
│   ├── privacy.py            # Password manager / OTP / banking auto-pause detector
│   ├── tpm_budget.py         # Rolling 60 s TPM tracker & auto-throttling policy
│   ├── startup.py            # HKCU Run startup toggle & working-set RAM helpers
│   ├── win11_style.py        # DWM Mica/rounded corners & Windows theme/accent reader
│   ├── tools_schema.py       # System prompt & Gemini Live functionDeclarations
│   └── ui/
│       ├── notch.py          # Top-center animated Dynamic Notch overlay
│       ├── overlay.py        # Transparent click-through reticle overlay
│       ├── settings_window.py# Windows 11 Settings-style configuration window
│       └── theme.py          # Fluent Light/Dark palettes & stylesheets
├── tests/
│   └── test_cross_core.py    # Core unit test suite (20 tests)
├── setup_wake_model.py       # Downloads offline Vosk model (~40 MB) into ./models/
├── run_cross.bat             # One-click portable launcher
├── requirements.txt
├── pyproject.toml
├── .env.example
├── .gitignore
└── LICENSE
```

## License

MIT — see [LICENSE](LICENSE).
