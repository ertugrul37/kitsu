"""Voice engine (port of src/voice_engine.rs): sounddevice mic + VAD, local
Whisper STT, local Piper TTS.

VoiceEvent: object with ``kind`` and ``payload`` tuple. Kinds:
  Status(str)      -> kind="Status",     payload=(text,)
  Transcript(str)  -> kind="Transcript", payload=(text,)
  SpeakingDone     -> kind="SpeakingDone", payload=()
Events are put on a queue.Queue.
"""
from __future__ import annotations

import collections
import os
import queue as _queue
import re
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

CREATE_NO_WINDOW = 0x08000000


class VoiceEvent:
    __slots__ = ("kind", "payload")

    def __init__(self, kind: str, *payload):
        self.kind = kind
        self.payload = tuple(payload)

    @staticmethod
    def Status(s: str) -> "VoiceEvent":
        return VoiceEvent("Status", s)

    @staticmethod
    def Transcript(s: str) -> "VoiceEvent":
        return VoiceEvent("Transcript", s)

    @staticmethod
    def SpeakingDone() -> "VoiceEvent":
        return VoiceEvent("SpeakingDone")

    def __iter__(self):
        yield self.kind
        yield from self.payload

    def __repr__(self) -> str:
        return f"VoiceEvent({self.kind}, {self.payload!r})"


def _config_dir() -> Path:
    try:
        from kitsu import config
        return Path(config.config_dir())
    except Exception:
        return Path.home() / ".kitsu"


def list_input_microphones() -> list:
    out = ["Windows Varsayilan Mikrofon"]
    try:
        import sounddevice as sd
        for d in sd.query_devices():
            if d.get("max_input_channels", 0) > 0:
                name = d["name"]
                if name not in out:
                    out.append(name)
    except Exception:
        pass
    return out


def clean_for_speech(text: str) -> str:
    s = re.sub(r"```.*?```", " ", text, flags=re.S)
    s = "".join(c for c in s if ord(c) < 0x2600 and c not in "*_#`~>|")
    s = " ".join(s.split())
    return s[:260]


def synthesize_wav(text: str, voice_gender: str, out_wav=None) -> bytes:
    """Local Piper TTS. Returns WAV bytes; raises RuntimeError on failure."""
    pdir = _config_dir() / "piper"
    exe = next((p for p in (pdir / "piper" / "piper.exe", pdir / "piper.exe") if p.exists()), None)
    if exe is None:
        raise RuntimeError("piper.exe bulunamadi")
    preferred = "tr_TR-fettah-medium.onnx" if voice_gender == "male" else "tr_TR-dfki-medium.onnx"
    model = next((p for p in (pdir / preferred, pdir / "tr_TR-dfki-medium.onnx",
                              pdir / "tr_TR-fettah-medium.onnx") if p.exists()), None)
    if model is None:
        raise RuntimeError("Piper Turkce ses modeli bulunamadi")
    out = Path(out_wav) if out_wav else Path(tempfile.gettempdir()) / f"kitsu_tts_{voice_gender}.wav"
    try:
        r = subprocess.run(
            [str(exe), "--model", str(model), "--output_file", str(out), "--length_scale", "0.92"],
            input=(text + "\n").encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW, cwd=str(exe.parent), timeout=60)
    except Exception as e:
        raise RuntimeError(f"Piper baslatilamadi: {e}")
    if r.returncode != 0:
        raise RuntimeError("Piper sentez hatasi")
    data = out.read_bytes()
    if len(data) < 128:
        raise RuntimeError("Bos WAV verisi")
    return data


def synthesize_edge_mp3(text: str, voice_gender: str, out_mp3=None, lang: str = "tr") -> bytes:
    """High-quality multi-language neural TTS via edge-tts CLI (isolated from PySide6/shiboken6 import hooks)."""
    import sys
    from kitsu.i18n import get_lang

    ld = get_lang(lang)
    voice, pitch, rate = ld["tts_female"], "+14Hz", "+10%"
    out = Path(out_mp3) if out_mp3 else Path(tempfile.gettempdir()) / f"kitsu_edge_{lang}_fox_{os.getpid()}.mp3"
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        cand = Path(py).with_name("python.exe")
        if cand.exists():
            py = str(cand)

    r = subprocess.run(
        [
            py, "-m", "edge_tts",
            "--voice", voice,
            f"--pitch={pitch}",
            f"--rate={rate}",
            "--text", text,
            "--write-media", str(out),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    if r.returncode != 0 or not out.exists():
        err = (r.stderr or b"").decode("utf-8", errors="ignore").strip()[:160]
        raise RuntimeError(f"edge_tts hatasi: {err or r.returncode}")
    data = out.read_bytes()
    if len(data) < 128:
        raise RuntimeError("Bos MP3 verisi")
    return data


def _play_mp3_winmm(mp3_path: Path) -> None:
    """Play MP3 cleanly on Windows via native winmm.dll MCI (zero window flash)."""
    import ctypes
    winmm = ctypes.windll.winmm
    alias = f"kitsu_snd_{threading.get_ident()}"
    p = str(mp3_path).replace('"', "")
    winmm.mciSendStringW(f"close {alias}", None, 0, None)
    err = winmm.mciSendStringW(f'open "{p}" type mpegvideo alias {alias}', None, 0, None)
    if err != 0:
        raise RuntimeError(f"MCI open hatasi ({err})")
    try:
        winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
    finally:
        winmm.mciSendStringW(f"close {alias}", None, 0, None)


def _play_wav(wav: bytes) -> None:
    import winsound
    winsound.PlaySound(wav, winsound.SND_MEMORY)


def speak_async(text: str, voice_gender: str, tx, lang: str = "tr") -> None:
    clean = clean_for_speech(text)
    if not clean:
        tx.put(VoiceEvent.SpeakingDone())
        return

    def work():
        # 1. Primary: Multi-language Neural Edge TTS (Fox / Female / Male)
        try:
            mp3_file = Path(tempfile.gettempdir()) / f"kitsu_say_{threading.get_ident()}.mp3"
            synthesize_edge_mp3(clean, voice_gender, out_mp3=mp3_file, lang=lang)
            _play_mp3_winmm(mp3_file)
            try:
                mp3_file.unlink(missing_ok=True)
            except OSError:
                pass
            tx.put(VoiceEvent.SpeakingDone())
            return
        except Exception:
            pass

        # 2. Offline Fallback: Local Piper Turkish WAV
        try:
            _play_wav(synthesize_wav(clean, voice_gender))
            tx.put(VoiceEvent.SpeakingDone())
            return
        except Exception:
            pass

        # 3. Last-resort SAPI
        safe = clean.replace("'", " ")
        gender = "Male" if voice_gender == "male" else "Female"
        ps = ("Add-Type -AssemblyName System.Speech; "
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.Rate = 2; $s.SelectVoiceByHints('{gender}'); $s.Speak('{safe}');")
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60)
        except Exception:
            pass
        tx.put(VoiceEvent.SpeakingDone())

    threading.Thread(target=work, daemon=True).start()


def _vlog(msg: str) -> None:
    try:
        p = _config_dir() / "voice_debug.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%H:%M:%S")
        with p.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


class ContinuousMicHandle:
    def __init__(self):
        self._stop = threading.Event()
        self._paused = threading.Event()

    @classmethod
    def start(cls, device_name: str, tx, lang: str = "tr") -> "ContinuousMicHandle":
        h = cls()
        threading.Thread(target=h._run, args=(device_name, tx, lang), daemon=True).start()
        return h

    def set_paused(self, paused: bool) -> None:
        (self._paused.set if paused else self._paused.clear)()

    def stop(self) -> None:
        self._stop.set()

    def _run(self, device_name: str, tx, lang: str = "tr") -> None:
        import sounddevice as sd
        dev = None
        if device_name and device_name != "Windows Varsayilan Mikrofon":
            for i, d in enumerate(sd.query_devices()):
                if d["name"] == device_name and d["max_input_channels"] > 0:
                    dev = i
                    break
        try:
            info = sd.query_devices(dev, "input")
        except Exception as ex:
            _vlog(f"mic_not_found: {ex}")
            tx.put(VoiceEvent.Status("Mikrofon bulunamadi"))
            return
        sr = int(info["default_samplerate"])
        channels = max(1, min(int(info["max_input_channels"]), 2))
        q: _queue.Queue = _queue.Queue(maxsize=400)
        paused = self._paused

        def cb(indata, frames, t, status):
            if paused.is_set():
                return
            mono = indata.mean(axis=1) if indata.ndim > 1 else indata
            try:
                q.put_nowait(np.array(mono, dtype=np.float32))
            except _queue.Full:
                pass

        try:
            stream = sd.InputStream(device=dev, channels=channels, samplerate=sr,
                                    dtype="float32", blocksize=int(sr * 0.05), callback=cb)
            stream.start()
        except Exception as ex:
            _vlog(f"stream_open_err: {ex}")
            tx.put(VoiceEvent.Status("Mikrofon akisi acilamadi"))
            return
        _vlog(f"mic_started: name={info.get('name')} sr={sr} ch={channels}")
        tx.put(VoiceEvent.Status("Dinliyor..."))

        pre_roll = collections.deque(maxlen=12)
        speech_buf: list = []
        in_speech = False
        speech_start = last_voice = time.monotonic()
        noise_floor = 0.0001
        cal = 0
        try:
            while not self._stop.is_set():
                if paused.is_set():
                    in_speech = False
                    speech_buf.clear()
                    pre_roll.clear()
                    while not q.empty():
                        try:
                            q.get_nowait()
                        except _queue.Empty:
                            break
                    time.sleep(0.04)
                    continue
                try:
                    samples = q.get(timeout=0.02)
                except _queue.Empty:
                    continue
                if samples.size == 0:
                    continue
                rms = float(np.sqrt(np.mean(samples * samples)))
                if cal < 8:
                    noise_floor = rms if cal == 0 else noise_floor * 0.7 + rms * 0.3
                    cal += 1
                    pre_roll.append(samples)
                    continue
                trigger = min(0.025, max(0.0014, noise_floor * 3.0 + 0.0008))
                keep = trigger * 0.55
                now = time.monotonic()
                if not in_speech:
                    pre_roll.append(samples)
                    if rms >= trigger:
                        in_speech = True
                        speech_start = last_voice = now
                        speech_buf = list(pre_roll)
                        _vlog(f"speech_start rms={rms:.6f} trig={trigger:.6f}")
                        tx.put(VoiceEvent.Status("Konusma algilandi..."))
                    else:
                        noise_floor = noise_floor * 0.96 + rms * 0.04
                else:
                    speech_buf.append(samples)
                    if rms >= keep:
                        last_voice = now
                    if now - last_voice >= 0.70 or now - speech_start >= 12:
                        if now - speech_start >= 0.28 and speech_buf:
                            tx.put(VoiceEvent.Status("Anlasiliyor..."))
                            txt = transcribe_whisper_tr(np.concatenate(speech_buf), sr, lang=lang)
                            _vlog(f"stt_result[{lang}]={txt!r}")
                            if txt:
                                paused.set()
                                tx.put(VoiceEvent.Transcript(txt))
                            else:
                                tx.put(VoiceEvent.Status("Dinliyor..."))
                        in_speech = False
                        speech_buf = []
                        pre_roll.clear()
        finally:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


def transcribe_whisper_tr(samples, src_sr: int, lang: str = "tr"):
    """Resample cleanly to 16 kHz mono PCM16 with auto-gain; primary Google STT (multi-lang), offline Whisper fallback."""
    from kitsu.i18n import get_lang
    ld = get_lang(lang)
    samples = np.asarray(samples, dtype=np.float32)
    if samples.size == 0:
        return None
    peak = float(np.max(np.abs(samples)))
    if peak < 0.0008:
        return None
    gain = min(80.0, 0.85 / max(peak, 1e-6))
    out_len = max(1, int(round(samples.size * (16000.0 / max(src_sr, 1)))))
    if out_len != samples.size:
        x_old = np.linspace(0.0, 1.0, samples.size, dtype=np.float32)
        x_new = np.linspace(0.0, 1.0, out_len, dtype=np.float32)
        resampled = np.interp(x_new, x_old, samples).astype(np.float32)
    else:
        resampled = samples
    pcm = (np.clip(resampled * gain, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    n = len(pcm)
    wav = (b"RIFF" + struct.pack("<I", 36 + n) + b"WAVEfmt " +
           struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) +
           b"data" + struct.pack("<I", n) + pcm)

    # 1. Primary: Google Web Speech (multi-language)
    try:
        import io
        import speech_recognition as sr_lib
        rec = sr_lib.Recognizer()
        with sr_lib.AudioFile(io.BytesIO(wav)) as src:
            audio = rec.record(src)
        txt = rec.recognize_google(audio, language=ld["stt_google"]).strip()
        if len(txt.encode("utf-8")) >= 2:
            return txt
    except Exception as ex:
        _vlog(f"google_stt_fallback: {type(ex).__name__}")

    # 2. Offline Fallback: local whisper-cli.exe
    tmp = Path(tempfile.gettempdir()) / "kitsu_voice_in.wav"
    try:
        tmp.write_bytes(wav)
    except Exception:
        return None
    wdir = _config_dir() / "whisper"
    exe = next((wdir / f for f in ("whisper-cli.exe", "main.exe", "Release/whisper-cli.exe",
                                    "Release/main.exe") if (wdir / f).exists()), None)
    mdl = next((wdir / f for f in ("ggml-small.bin", "ggml-base.bin", "ggml-tiny.bin")
                if (wdir / f).exists()), None)
    if exe is None or mdl is None:
        return None
    try:
        r = subprocess.run(
            [
                str(exe), "-m", str(mdl), "-l", ld["stt_whisper"], "-nt", "-np", "-bs", "1", "--no-fallback",
                "-t", "6", "-f", str(tmp),
            ],
            capture_output=True, creationflags=CREATE_NO_WINDOW, cwd=str(exe.parent), timeout=60,
        )
    except Exception:
        return None
    lines = []
    for l in r.stdout.decode("utf-8", "replace").splitlines():
        l = l.strip()
        if l and not l.startswith("[") and not l.startswith("(") and l.lower() != "blank_audio":
            lines.append(l)
    cleaned = " ".join(lines).strip()
    return cleaned if len(cleaned.encode("utf-8")) >= 2 else None
