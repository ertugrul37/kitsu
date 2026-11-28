"""Kitsu configuration (port of src/config.rs)."""
import ctypes
import json
import os
from dataclasses import dataclass, fields, asdict
from pathlib import Path
from ctypes import wintypes


def home_dir() -> Path:
    try:
        return Path.home()
    except Exception:
        return Path(".")


def _known_folder(guid_str: str, fallback: str) -> Path:
    try:
        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort),
                        ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
        import uuid
        u = uuid.UUID(guid_str)
        g = GUID(u.time_low, u.time_mid, u.time_hi_version,
                 (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        p = ctypes.c_wchar_p()
        fn = ctypes.windll.shell32.SHGetKnownFolderPath
        fn.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                       ctypes.POINTER(ctypes.c_wchar_p)]
        if fn(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0 and p.value:
            val = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            return Path(val)
    except Exception:
        pass
    return home_dir() / fallback


def desktop_dir() -> Path:
    return _known_folder("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Desktop")


def download_dir() -> Path:
    return _known_folder("374DE290-123F-4565-9164-39C4925E467B", "Downloads")


@dataclass
class KitsuConfig:
    lm_studio_url: str = "http://localhost:1234/v1"
    api_key: str = "lm-studio"
    model: str = ""
    permission_mode: str = "autonomous"  # autonomous | safe_auto | ask
    vision_enabled: bool = True
    grid_overlay: bool = True
    live_watch_interval_sec: float = 3.0
    live_watch_goal: str = ""
    voice_gender: str = "fox"
    voice_auto_speak: bool = True
    mic_device_name: str = ""
    max_agent_steps: int = 12
    notch_cx: float = 0.5
    language: str = "tr"
    temperature: float = 0.2

    @classmethod
    def load(cls) -> "KitsuConfig":
        try:
            data = json.loads(config_path().read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return cls()
            cfg = cls()
            for f in fields(cls):
                if f.name not in data:
                    continue
                v = data[f.name]
                d = getattr(cfg, f.name)
                if isinstance(d, bool):
                    if not isinstance(v, bool):
                        return cls()
                elif isinstance(d, int):
                    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                        return cls()
                elif isinstance(d, float):
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        return cls()
                    v = float(v)
                elif isinstance(d, str):
                    if not isinstance(v, str):
                        return cls()
                setattr(cfg, f.name, v)
            return cfg
        except Exception:
            return cls()

    def save(self) -> None:
        try:
            config_dir().mkdir(parents=True, exist_ok=True)
            config_path().write_text(json.dumps(asdict(self), indent=2),
                                     encoding="utf-8")
        except Exception:
            pass


def config_dir() -> Path:
    return home_dir() / ".kitsu"


def config_path() -> Path:
    return config_dir() / "config.json"


@dataclass(frozen=True)
class RecommendedModel:
    name: str
    query: str
    vram: str
    badge: str
    notes: str


RECOMMENDED_MODELS = [
    RecommendedModel(
        name="ByteDance UI-TARS 1.5 (7B)",
        query="UI-TARS-1.5-7B",
        vram="~5.8 GB (Q4_K_M + mmproj)",
        badge="GUI Kontrol Lideri (RTX 4060)",
        notes="Ekran goruntusunden dogrudan piksel bazli tiklama, yazma ve masaustu kontrolu icin ozel egitimli model.",
    ),
    RecommendedModel(
        name="Qwen2.5-VL-7B-Instruct (GGUF Q4_K_M)",
        query="Qwen2.5-VL-7B-Instruct",
        vram="~5.5 - 6.5 GB VRAM",
        badge="En Iyi (Vision + Tool)",
        notes="RTX 4060 8GB icin en dengeli Vision + fare/klavye modeli.",
    ),
    RecommendedModel(
        name="UI-TARS-1.5-7B (GGUF Q4_K_M)",
        query="UI-TARS-1.5-7B",
        vram="~5.5 - 6.5 GB VRAM",
        badge="GUI Uzmani",
        notes="Masaustu arayuzlerini taniyip tiklama icin egitilmis ajan modeli.",
    ),
    RecommendedModel(
        name="Qwen3-8B (GGUF Q4_K_M)",
        query="Qwen3-8B",
        vram="~5.5 GB VRAM",
        badge="Hizli Sistem + Komut",
        notes="Gorev yoneticisi, klasor/dosya, Discord ve PowerShell icin cok hizli.",
    ),
    RecommendedModel(
        name="Gemma-3-12B-it (GGUF Q4_K_M)",
        query="gemma-3-12b-it",
        vram="~7.5 GB VRAM + RAM",
        badge="Guclu Turkce + Vision",
        notes="64 GB RAM offload ile yuksek dogrulukta Turkce ve gorsel analiz.",
    ),
]
