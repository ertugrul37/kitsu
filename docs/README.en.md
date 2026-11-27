<div align="center">

<img src="images/kitsu-logo.png" alt="Kitsu Logo" width="112" height="112" />

# Kitsu

**Local, Voice-First Autonomous Fox AI Companion for Windows**

[Turkce](../README.md) | **[English](README.en.md)** | [Deutsch](README.de.md) | [Espanol](README.es.md) | [Francais](README.fr.md) | [Russkiy](README.ru.md) | [Nihongo](README.ja.md)

[![Python](https://img.shields.io/badge/Python-3.11%2B-FF8838?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt6)-1A1412?style=for-the-badge&logo=qt&logoColor=FF8838)](https://doc.qt.io/qtforpython-6/)
[![LM Studio](https://img.shields.io/badge/LLM-LM%20Studio%20Local-E05820?style=for-the-badge)](https://lmstudio.ai/)
[![Windows](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0D0A09?style=for-the-badge&logo=windows&logoColor=white)](#installation)
[![License: MIT](https://img.shields.io/badge/License-MIT-34D399?style=for-the-badge)](../LICENSE)

<br />

[![Download Kitsu.exe](https://img.shields.io/badge/Download-Kitsu.exe%20(Windows%2064--bit)-FF6B1A?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/ertugrul37/kitsu/releases/latest/download/Kitsu.exe)
[![GitHub Releases](https://img.shields.io/badge/GitHub-Releases-1F1613?style=for-the-badge&logo=github&logoColor=FF8838)](https://github.com/ertugrul37/kitsu/releases)

> **Quick Download:** Grab the standalone **[Kitsu.exe (Windows 64-bit)](https://github.com/ertugrul37/kitsu/releases/latest/download/Kitsu.exe)** — no Python installation required (direct fallback: [dist/Kitsu.exe](https://github.com/ertugrul37/kitsu/raw/main/dist/Kitsu.exe)).

*An animated fox desktop companion living along the top edge of your Windows screen — powered by local LLMs in LM Studio, always-on multi-language voice chat, instant app/file launching, and mouse/scroll macro automation.*

</div>

---

## Interface Gallery

<p align="center">
  <img src="images/kitsu-notch-home.png" alt="Kitsu Home Stage" width="620" />
</p>
<p align="center">
  <img src="images/kitsu-notch-collapsed.png" alt="Kitsu Compact Notch" width="290" />
</p>
<p align="center">
  <img src="images/kitsu-split-panel.png" alt="Kitsu Split Panel" width="620" />
</p>
<p align="center">
  <img src="images/kitsu-bento-widgets.png" alt="Kitsu Bento Widgets" width="620" />
</p>
<p align="center">
  <img src="images/kitsu-settings-hub.png" alt="Kitsu Settings Hub" width="760" />
</p>

---

## Key Features

- **Draggable Fiery Dynamic Notch:** Smooth hover-to-expand and auto-collapse top bar with a living flame border, fox-silhouette listening ripple, 3-color live mic indicator (Green / Yellow / Red), and Windows System Tray support.
- **Multi-Language Voice & UI (7 Languages):** Built-in support for Turkish, English, German, Spanish, French, Russian, and Japanese across UI, speech recognition (STT), Kitsu's signature Fox voice (TTS), and AI replies.
- **Full Windows Control:** Win32 `SendInput` mouse/keyboard automation, window & process manager, safe Recycle Bin file deletion, system/GPU telemetry (`nvidia-smi`), YouTube playback, and Discord Desktop automation.
- **Instant App & File Launcher:** Indexes installed apps across all drives into SQLite (`~/.kitsu/kitsu_memory.db`) and searches Desktop, Downloads, and Documents by filename directly without LLM latency.
- **Mini Macro & Auto-Scroll Engine:** Record mouse clicks and scroll-wheel actions under `+ -> Makro`, or trigger universal auto-scrolling on any open app (TikTok, Reels, Shorts) with `ESC` instant stop.
- **Privacy-First & Fast:** Invisible in its own screenshots (`WDA_EXCLUDEFROMCAPTURE`), zero keylogging, ~62 ms startup time, and near-0% idle CPU when minimized to tray.

---

## Installation

1. Install **Python 3.11+** and launch **LM Studio** with Local Server enabled (`http://localhost:1234/v1`).
2. Double-click **`run_kitsu_admin.bat`** (recommended for full Windows control) or **`run_kitsu.bat`**.
3. Switch languages anytime under **Settings -> General -> App & Voice Language**.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\pythonw -m kitsu
```
