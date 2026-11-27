<div align="center">

<img src="images/kitsu-logo.png" alt="Kitsu Logo" width="112" height="112" />

# Kitsu

**Windows向け ローカル音声AIキツネアシスタント**

[Turkce](../README.md) | [English](README.en.md) | [Deutsch](README.de.md) | [Espanol](README.es.md) | [Francais](README.fr.md) | [Russkiy](README.ru.md) | **[Nihongo](README.ja.md)**

</div>

---

## スクリーンショット

<p align="center">
  <img src="images/kitsu-notch-home.png" alt="Kitsu ホーム" width="620" />
</p>
<p align="center">
  <img src="images/kitsu-bento-widgets.png" alt="Kitsu Bento ウィジェット" width="620" />
</p>
<p align="center">
  <img src="images/kitsu-settings-hub.png" alt="Kitsu 設定" width="760" />
</p>

---

## 主な機能

- **ドラッグ可能なダイナミックノッチ:** 炎のように揺らぐフレーム、聞き取り時のキツネ型リップル、3色マイクインジケーター（緑 / 黄 / 赤）、Windowsタスクトレイ常駐対応。
- **7言語対応（UI・音声認識・音声合成・AI応答）:** トルコ語、英語、ドイツ語、スペイン語、フランス語、ロシア語、日本語を設定画面から即座に切り替え可能。
- **Windows完全操作:** Win32 `SendInput` によるマウス・キーボード操作、ウィンドウ/プロセス管理、Discord・YouTube操作、SQLite永続メモリ（`~/.kitsu/kitsu_memory.db`）。
- **ミニマクロ＆自動スクロール:** クリックとホイールスクロールを記録・ループ再生でき、`ESC` キーで即座に停止可能（キーロガー不使用）。

## 起動方法

1. **LM Studio** のローカルサーバー（`http://localhost:1234/v1`）を起動します。
2. **`run_kitsu_admin.bat`** または **`run_kitsu.bat`** を実行します。
