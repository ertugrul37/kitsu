<div align="center">

<img src="docs/images/kitsu-logo.png" alt="Kitsu Logo" width="112" height="112" />

# Kitsu

**Windows icin Yerel, Sesli ve Otonom Tilki Yapay Zeka Asistani**

**[Turkce](README.md)** | [English](docs/README.en.md) | [Deutsch](docs/README.de.md) | [Espanol](docs/README.es.md) | [Francais](docs/README.fr.md) | [Russkiy](docs/README.ru.md) | [Nihongo](docs/README.ja.md)

[![Python](https://img.shields.io/badge/Python-3.11%2B-FF8838?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt6)-1A1412?style=for-the-badge&logo=qt&logoColor=FF8838)](https://doc.qt.io/qtforpython-6/)
[![LM Studio](https://img.shields.io/badge/LLM-LM%20Studio%20Local-E05820?style=for-the-badge)](https://lmstudio.ai/)
[![Windows](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0D0A09?style=for-the-badge&logo=windows&logoColor=white)](#kurulum)
[![License: MIT](https://img.shields.io/badge/License-MIT-34D399?style=for-the-badge)](LICENSE)

<br />

[![Kitsu.exe Indir](https://img.shields.io/badge/Indir-Kitsu.exe%20(Windows%2064--bit)-FF6B1A?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/ertugrul37/kitsu/releases/latest/download/Kitsu.exe)
[![Tum Surumler](https://img.shields.io/badge/GitHub-Releases-1F1613?style=for-the-badge&logo=github&logoColor=FF8838)](https://github.com/ertugrul37/kitsu/releases)

> **Hizli Indirme:** Python kurmadan dogrudan calistirmak icin **[Kitsu.exe (Windows 64-bit)](https://github.com/ertugrul37/kitsu/releases/latest/download/Kitsu.exe)** dosyasini indirip cift tiklaman yeterli (alternatif dogrudan baglanti: [dist/Kitsu.exe](https://github.com/ertugrul37/kitsu/raw/main/dist/Kitsu.exe)).

*Ekranin ust kenarinda yasayan, sesini surekli dinleyen, yerel dil modelleriyle bilgisayarini kontrol eden, makrolari oynatan ve tamamen senin makinenin uzerinde calisan tilki masaustu asistani.*

</div>

---

## Arayuz Galerisi

### Dinamik Alevli Centik & Tilki Sahnesi
Ust kenarda suruklenebilir, fare gelince yumusak acilan ve uzaklasinca kuculen alevli cerceveli dinamik centik. Dinlerken tilki silueti seklinde disari yayilan ses halkasi ve 3 renkli (Yesil / Sari / Kirmizi) canli mikrofon gostergesi sunar.

<p align="center">
  <img src="docs/images/kitsu-notch-home.png" alt="Kitsu Ana Sahne" width="620" />
</p>

<p align="center">
  <img src="docs/images/kitsu-notch-collapsed.png" alt="Kitsu Kuculmus Centik" width="290" />
</p>

### Hizli Baslatma Paneli & Bento Widget Ekrani
Tek tikla 2 kartli hizli erisim paneline (`VS Code`, `YouTube`, `Discord`, `Spotify`) veya Bento widget + Makro + Canli Izleme gorunumune gecebilirsin.

<p align="center">
  <img src="docs/images/kitsu-split-panel.png" alt="Kitsu Hizli Panel" width="620" />
</p>

<p align="center">
  <img src="docs/images/kitsu-bento-widgets.png" alt="Kitsu Bento Widgetlar" width="620" />
</p>

### Yildizli Ayarlar Merkezi
LM Studio baglantisi, model secimi, ses profili (`Tilki` / `Kadin` / `Erkek`), mikrofon secimi ve SQLite hafiza yonetimi tek pencerede toplanmistir.

<p align="center">
  <img src="docs/images/kitsu-settings-hub.png" alt="Kitsu Ayarlar Merkezi" width="760" />
</p>

---

## Temel Ozellikler

| Kategori | Yetenekler |
| :--- | :--- |
| **Dinamik Arayuz** | Suruklenebilir ve konumu hatirlanan ust centik, alevsi dalgalanan cerceve, kuculme/genisleme animasyonu, Windows Sistem Tepsisi ("Gizli Simgeleri Goster") destegi ve ozel Tilki `.ico` logosu. |
| **Surekli Sesli Asistan** | Acilista otomatik aktif olan dusuk gecikmeli mikrofon dinleme, 7 dilde yuksek dogruluklu STT + cevrimdisi yerel Whisper yedegi; **Kitsu Tilki karakter sesi** + yerel Piper cevrimdisi yedek. |
| **Tam Windows Kontrolu** | Win32 `SendInput` (Turkce Unicode destekli), pencere/surec yonetimi, Geri Donusum Kutusu guvenli dosya silme, sistem/GPU bilgisi (`nvidia-smi`), YouTube dogrudan oynatma ve Discord Masaustu otomasyonu. |
| **Anlik Uygulama & Dosya Acma** | Tum disklerdeki kurulu uygulama ve `.exe` dosyalarini SQLite'a indeksler. `"Discord ac"` veya `"rapor ac"` dediginde yapay zekayi beklemeden Masaustu / Indirilenler / Belgeler icinden aninda acar. |
| **Mini Makro & Otomatik Kaydirma** | `+ -> Makro` sekmesinde fare tiklama ve scroll tekerlegi kaydi; herhangi bir uygulama uzerinde sesle `"reels kaydir yap"`, `"her 3 saniyede reels kaydir"` ve `"durdur"` (veya `ESC`) ile aninda kontrol. |
| **Canli Izleme & Gizlilik** | `WDA_EXCLUDEFROMCAPTURE` ile kendi ekran goruntulerinde gorunmez; canli izleme notlarini ekrana popup cikarmadan dogrudan Sohbet sekmesine `[Canli]` etiketiyle yazar. Klavye dinleyici (keylogger) icermez. |
| **Gorsel Ajan (UI-TARS & SoM)** | Cok adimli gorsel `GUIAgent` dongusu, Set-of-Mark (`[1],[2],[3]`) numarali ekran etiketleme, yerel Windows OCR + UIA tarama, canli tiklama halkasi, Duraklat/Durdur (`ESC`) cubugu ve kritik islemlerde **Onayla / Reddet** guvenlik kapisi. |
| **Zero-LLM Onbellek & Arka Plan UIA** | Tekrarlanan uygulama aksiyonlarini SQLite'ta onbellege alip LLM beklemeden uygular; Windows UIA `InvokePattern`/`ValuePattern` ile fare imlecini calismadan arka planda tiklama ve yazma yapar. |
| **Belge, Kod, Tarayici, ADB & MCP** | Office acmadan `.docx`/`.xlsx`/`.csv`/`.pdf` okuma & olusturma, geri alinabilir `str_replace_editor`, tarayici DOM/UIA kontrolu, arka plan terminal ajan modu, Android ADB telefon kontrolu, yerel zamanlayici, `~/.kitsu/skills/` `SKILL.md` yukleyici ve cift yonlu **MCP Istemci + MCP Sunucu** (`python -m kitsu.mcp_server`). |
| **Hafif & Hizli** | ~62 ms acilis suresi, tepsideyken neredeyse %0 CPU kullanan uyarlanabilir zamanlayici ve kod degisikliklerinde otomatik yeniden baslatma. |

---

## Ornek Sesli ve Yazili Komutlar

- **Uygulama & Dosya:** `"Discord ac"`, `"Spotify ac"`, `"win-bot-ai ac"`, `"masaustundeki rapor dosyasini ac"`
- **Medya & Web:** `"YouTube'da lofi muzik cal"`, `"Google'da hava durumu ara"`
- **Discord Otomasyonu:** `"Discord'da genel sesli kanalina katil"`, `"Discord'da mikrofonu kapat"`
- **Otomatik Kaydirma & Makro:** `"reels kaydir yap"`, `"her 4 saniyede tiktok kaydir"`, `"durdur"` (veya `ESC`)
- **Sistem & Ekran:** `"ekran goruntusu al"`, `"en cok RAM kullanan uygulamalari listele"`

---

## Proje Mimarisi

```text
win-bot-ai/
├── kitsu/
│   ├── __main__.py          # Uygulama giris noktasi (python -m kitsu)
│   ├── main_ui.py           # PySide6 (Qt6) dinamik centik, Tilki karakteri, Bento, Ayarlar & Tepsi
│   ├── lm_client.py         # LM Studio istemcisi, ajan dongusu ve hizli yerel kisayollar
│   ├── voice_engine.py      # Surekli VAD mikrofon, Turkce STT (Google + Whisper) ve TTS (Edge + Piper)
│   ├── win_tools.py         # Win32 SendInput, pencere/dosya/surec/Discord/YouTube araclari
│   ├── macro_recorder.py    # Kullanici kontrollu fare tiklama + scroll makro kaydedici
│   ├── live_watcher.py      # Arka plan canli ekran ve aktif pencere izleyicisi
│   ├── app_indexer.py       # Coklu disk uygulama ve .exe indeksleyici
│   ├── memory_db.py         # SQLite (WAL) kalici hafiza, makrolar ve beceriler
│   ├── config.py            # Yapilandirma yonetimi (~/.kitsu/config.json)
│   └── assets/
│       ├── kitsu.ico        # Cok cozunurluklu Windows Tilki ikonu (Gorev Yoneticisi & Tepsi)
│       └── kitsu.png        # Yuksek cozunurluklu Tilki logosu
├── docs/
│   └── images/              # Dokumantasyon ekran goruntuleri
├── Kitsu.lnk                # Tilki ikonlu Windows kisayolu
├── run_kitsu.bat            # Standart baslatici
├── run_kitsu_admin.bat      # Yonetici yetkili baslatici (tam sistem kontrolu icin onerilir)
└── requirements.txt         # Python bagimliliklari
```

---

## Kurulum ve Calistirma

### Gereksinimler
- **Windows 10 / 11** (64-bit)
- **Python 3.11+**
- **LM Studio** (Yerel sunucu `http://localhost:1234/v1` uzerinde acik, or. `qwen2.5-vl-7b-instruct` veya `google/gemma-4-e4b`)

### Hizli Baslatma
1. Depoyu bilgisayariniza indirin.
2. **LM Studio**'yu acip bir model yukleyin ve **Local Server**'i baslatin.
3. Projedeki **`run_kitsu_admin.bat`** (onerilen) veya **`run_kitsu.bat`** dosyasina cift tiklayin. Ilk acilista `.venv` sanal ortami ve `requirements.txt` paketleri otomatik kurulur.
4. Kurulum sonrasi dogrudan Tilki ikonlu **`Kitsu.lnk`** kisayolu ile de baslatabilirsiniz.

### Manuel Kurulum
```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\pythonw -m kitsu
```

---

## Veri ve Hafiza Konumlari

Kitsu tum kullanici verilerini yerel olarak `%USERPROFILE%\.kitsu\` dizininde saklar:

- **SQLite Veritabani:** `C:\Users\<KULLANICI>\.kitsu\kitsu_memory.db`
- **Ayarlar Dosyasi:** `C:\Users\<KULLANICI>\.kitsu\config.json`
- **Cevrimdisi Ses Modelleri (Opsiyonel Yedek):** `~/.kitsu/whisper/` ve `~/.kitsu/piper/`
- **Ses Tani Gunlugu:** `~/.kitsu/voice_debug.log`
