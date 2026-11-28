@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
".venv\Scripts\python.exe" -m pip install -q pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name Kitsu ^
    --icon "kitsu\assets\kitsu.ico" ^
    --add-data "kitsu\assets;kitsu\assets" ^
    --hidden-import "PIL.Image" ^
    --hidden-import "PIL.ImageDraw" ^
    --hidden-import "PIL.ImageFont" ^
    --hidden-import "PIL.ImageGrab" ^
    --hidden-import "kitsu.ui_tars_operator" ^
    --hidden-import "kitsu.gui_agent" ^
    --hidden-import "kitsu.som_engine" ^
    --hidden-import "kitsu.operators" ^
    --hidden-import "kitsu.mcp_client" ^
    --hidden-import "kitsu.mcp_server" ^
    --hidden-import "kitsu.workforce" ^
    --hidden-import "kitsu.workspace_tools" ^
    --hidden-import "sounddevice" ^
    --hidden-import "speech_recognition" ^
    --hidden-import "edge_tts" ^
    --hidden-import "psutil" ^
    --hidden-import "pyperclip" ^
    --exclude-module "PySide6.QtWebEngineCore" ^
    --exclude-module "PySide6.QtWebEngineWidgets" ^
    --exclude-module "PySide6.QtPdf" ^
    --exclude-module "PySide6.Qt3DCore" ^
    --exclude-module "PySide6.QtQuick" ^
    --exclude-module "PySide6.QtQml" ^
    --exclude-module "PySide6.QtMultimedia" ^
    --exclude-module "PySide6.QtNetwork" ^
    --exclude-module "PySide6.QtSql" ^
    --exclude-module "PySide6.QtSvg" ^
    --exclude-module "PySide6.QtOpenGL" ^
    --exclude-module "PySide6.QtDesigner" ^
    --exclude-module "PySide6.QtCharts" ^
    --exclude-module "PySide6.QtTest" ^
    --exclude-module "PySide6.QtXml" ^
    --exclude-module "PySide6.QtBluetooth" ^
    --exclude-module "PySide6.QtPositioning" ^
    --exclude-module "PySide6.QtLocation" ^
    --exclude-module "PySide6.QtSensors" ^
    --exclude-module "PySide6.QtSerialPort" ^
    --exclude-module "PySide6.QtWebSockets" ^
    --exclude-module "PySide6.QtPrintSupport" ^
    --exclude-module "PySide6.QtHelp" ^
    --exclude-module "PySide6.QtStateMachine" ^
    --exclude-module "setuptools" ^
    --exclude-module "pkg_resources" ^
    --exclude-module "distutils" ^
    --exclude-module "tkinter" ^
    --exclude-module "unittest" ^
    --exclude-module "pydoc" ^
    kitsu\__main__.py
echo [Kitsu] Build tamamlandi: dist\Kitsu.exe
