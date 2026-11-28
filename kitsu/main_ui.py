"""Kitsu UI (port of src/main.rs, egui -> PySide6 with custom QPainter painting)."""
from __future__ import annotations

import ctypes
import math
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QAction, QBrush, QColor, QConicalGradient, QCursor, QFont,
                           QFontMetricsF, QGuiApplication, QIcon, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPushButton, QScrollArea, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

from kitsu import app_indexer, i18n, lm_client, memory_db, voice_engine, win_tools
from kitsu.config import RECOMMENDED_MODELS, KitsuConfig
from kitsu.live_watcher import LiveWatcherHandle
from kitsu.macro_recorder import MouseMacroRecorder
from kitsu.memory_db import WorkflowStep
from kitsu.voice_engine import ContinuousMicHandle

WDA_EXCLUDEFROMCAPTURE = 0x00000011
COMPACT_W, COMPACT_H = 276.0, 38.0
NOTCH_W, NOTCH_HOME_H, NOTCH_PANEL_H = 620.0, 204.0, 456.0
CREATE_NO_WINDOW = 0x08000000

COLLAPSED, HOME, CHAT, LIVE = "collapsed", "home", "chat", "live"


def C(r, g, b, a=255):
    return QColor(r, g, b, a)


BG_PURE_BLACK = C(6, 4, 4)
BG_STAGE = C(17, 13, 12)
BG_HUB_SIDE = C(11, 8, 8)
BG_HUB_MAIN = C(16, 12, 11)
BG_ROW_CARD = C(25, 19, 17)
BG_PILL_ACTIVE = C(48, 29, 20)
BORDER_HAIRLINE = C(255, 168, 108, 26)
TEXT_WHITE = C(255, 246, 238)
TEXT_DIM = C(166, 144, 130)
ACCENT_FOX = C(255, 136, 56)
ACCENT_FOX_DEEP = C(224, 88, 32)
ACCENT_MINT = C(52, 211, 153)
ACCENT_YELLOW = C(250, 204, 21)
ACCENT_CRIMSON = C(244, 63, 94)
ACCENT_CYAN = C(56, 189, 248)
PEARL = C(255, 246, 236)
EYE_COL = C(18, 12, 10)

FONT_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"


def font_px(size, family=FONT_FAMILY):
    f = QFont(family)
    f.setPixelSize(max(1, int(round(size))))
    return f


def apply_affinity(widget) -> bool:
    try:
        hwnd = int(widget.winId())
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False


def ensure_kitsu_icon() -> tuple[QIcon, Path]:
    """Generate and cache multi-res Windows Fox .ico & .png logo in kitsu/assets/."""
    assets = Path(__file__).resolve().parent / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    ico_path = assets / "kitsu.ico"
    png_path = assets / "kitsu.png"

    if not ico_path.exists() or not png_path.exists():
        size = 256
        img = QImage(size, size, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        bg_r = QRectF(8, 8, size - 16, size - 16)
        clip = QPainterPath()
        clip.addRoundedRect(bg_r, 56.0, 56.0)
        p.save()
        p.setClipPath(clip)
        bg_g = QLinearGradient(bg_r.topLeft(), bg_r.bottomRight())
        bg_g.setColorAt(0.0, C(34, 18, 12))
        bg_g.setColorAt(0.55, C(16, 11, 10))
        bg_g.setColorAt(1.0, C(8, 5, 5))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(bg_g))
        p.drawRect(bg_r)
        _draw_radial_glow(p, QPointF(size * 0.5, size * 0.52), 118.0, 255, 136, 56, 95)
        paint_kitsu_character(p, QPointF(size * 0.5, size * 0.54), 2.55, 0.0, 0.0, 0.0, 0.0, "idle", False, False)
        p.restore()
        rrect(p, bg_r, 56.0, stroke=C(255, 158, 88, 95), width=4.0)
        p.end()
        img.save(str(png_path), "PNG")
        try:
            from PIL import Image as PilImage
            pil_img = PilImage.open(str(png_path)).convert("RGBA")
            pil_img.save(
                str(ico_path),
                format="ICO",
                sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
            )
        except Exception:
            pass

    icon = QIcon(str(ico_path)) if ico_path.exists() else QIcon(str(png_path))
    return icon, ico_path


def apply_win32_icon(widget, ico_path: Path):
    """Force Windows WM_SETICON (ICON_BIG & ICON_SMALL) so Taskbar & Task Manager display the Fox icon."""
    try:
        if not ico_path.exists():
            return
        hwnd = int(widget.winId())
        u32 = ctypes.windll.user32
        LR_LOADFROMFILE = 0x0010
        IMAGE_ICON = 1
        WM_SETICON = 0x0080
        h_big = u32.LoadImageW(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        h_small = u32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if h_big:
            u32.SendMessageW(ctypes.c_void_p(hwnd), WM_SETICON, 1, h_big)
        if h_small:
            u32.SendMessageW(ctypes.c_void_p(hwnd), WM_SETICON, 0, h_small)
    except Exception:
        pass


# ---------------------------------------------------------------- painting helpers
def draw_text(p, x, y, text, size, color, align="l"):
    p.setFont(font_px(size))
    p.setPen(color)
    flags = Qt.AlignVCenter | Qt.TextSingleLine
    if align == "l":
        r = QRectF(x, y - 40, 2000, 80)
        flags |= Qt.AlignLeft
    elif align == "c":
        r = QRectF(x - 1000, y - 40, 2000, 80)
        flags |= Qt.AlignHCenter
    else:
        r = QRectF(x - 2000, y - 40, 2000, 80)
        flags |= Qt.AlignRight
    p.drawText(r, flags, str(text))


def text_width(text, size):
    return QFontMetricsF(font_px(size)).horizontalAdvance(str(text))


def rrect(p, rect, r, fill=None, stroke=None, width=1.0):
    p.setBrush(QBrush(fill) if fill is not None else Qt.NoBrush)
    p.setPen(QPen(stroke, width) if stroke is not None else Qt.NoPen)
    p.drawRoundedRect(rect, r, r)


def circle(p, c, r, fill):
    p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawEllipse(c, r, r)


def smooth_blink(t):
    cycle = t % 4.6
    if cycle < 0.15:
        return math.sin(cycle / 0.15 * math.pi)
    if (t % 13.8) > 4.6 and 0.24 < cycle < 0.39:
        return math.sin((cycle - 0.24) / 0.15 * math.pi)
    return 0.0


def _happy_eyes(p, xs, ey, scale, k1, k2, w1, w2):
    pen = QPen(EYE_COL, max(2.6 * scale, 1.4))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    for ex in xs:
        pts = [QPointF(ex - w1 * scale, ey + 1.4 * scale), QPointF(ex - k1 * scale, ey - k2 * scale),
               QPointF(ex + k1 * scale, ey - k2 * scale), QPointF(ex + w2 * scale, ey + 1.4 * scale)]
        p.drawPolyline(QPolygonF(pts))


def _fox_head_path(c: QPointF, bw: float, bh: float, scale: float) -> QPainterPath:
    """Cute rounded fox head silhouette with soft fluffy side cheeks."""
    hw, hh = bw * 0.5, bh * 0.5
    p = QPainterPath()
    p.moveTo(c.x(), c.y() - hh)
    # Top-right forehead curving down to fluffy right cheek
    p.cubicTo(
        c.x() + hw * 0.65, c.y() - hh,
        c.x() + hw * 1.06, c.y() - hh * 0.32,
        c.x() + hw * 1.08, c.y() + hh * 0.16,
    )
    # Right cheek tapering softly to rounded fox chin
    p.cubicTo(
        c.x() + hw * 1.02, c.y() + hh * 0.72,
        c.x() + hw * 0.45, c.y() + hh * 1.04,
        c.x(), c.y() + hh * 1.04,
    )
    # Rounded fox chin up to fluffy left cheek
    p.cubicTo(
        c.x() - hw * 0.45, c.y() + hh * 1.04,
        c.x() - hw * 1.02, c.y() + hh * 0.72,
        c.x() - hw * 1.08, c.y() + hh * 0.16,
    )
    # Left cheek back up to forehead
    p.cubicTo(
        c.x() - hw * 1.06, c.y() - hh * 0.32,
        c.x() - hw * 0.65, c.y() - hh,
        c.x(), c.y() - hh,
    )
    p.closeSubpath()
    return p


def _fox_ear_path(base_in: QPointF, tip: QPointF, base_out: QPointF) -> QPainterPath:
    """Softly rounded pointed fox ear."""
    p = QPainterPath()
    p.moveTo(base_in)
    p.quadTo(
        QPointF((base_in.x() + tip.x()) * 0.5, (base_in.y() + tip.y()) * 0.5 - 2.0),
        tip,
    )
    p.quadTo(
        QPointF((base_out.x() + tip.x()) * 0.5, (base_out.y() + tip.y()) * 0.5 - 1.5),
        base_out,
    )
    p.closeSubpath()
    return p


def _draw_radial_glow(p: QPainter, c: QPointF, radius: float, r: int, g: int, b: int, peak_alpha: int):
    grad = QRadialGradient(c, radius)
    grad.setColorAt(0.0, C(r, g, b, peak_alpha))
    grad.setColorAt(0.35, C(r, g, b, int(peak_alpha * 0.55)))
    grad.setColorAt(0.70, C(r, g, b, int(peak_alpha * 0.16)))
    grad.setColorAt(1.0, C(r, g, b, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(grad))
    p.drawEllipse(c, radius, radius)


def paint_kitsu_character(p, center, scale, t, blink, eye_dx, eye_dy, mood, with_glow, wave_boost):
    float_y = math.sin(t * 1.5) * (2.6 * scale)
    if mood in ("thinking", "acting"):
        sway_x = math.sin(t * 2.2) * (2.2 * scale)
    else:
        sway_x = math.sin(t * 0.75) * (0.8 * scale)
    talk_bounce = -abs(math.sin(t * 6.5)) * (2.2 * scale) if mood == "speaking" else 0.0
    breathe = math.cos(t * 1.5) * (0.8 * scale)
    c = QPointF(center.x() + sway_x, center.y() + float_y + talk_bounce + 3.0 * scale)

    aura = {
        "listening": (244, 63, 94, 62),
        "speaking": (52, 211, 153, 58),
        "watching": (56, 189, 248, 54),
        "thinking": (250, 204, 21, 56),
        "acting": (250, 204, 21, 56),
    }.get(mood, (255, 136, 56, 54))

    p.save()
    if with_glow:
        pulse = 1.0 + math.sin(t * 1.5) * 0.05
        _draw_radial_glow(p, c, 90.0 * scale * pulse, aura[0], aura[1], aura[2], aura[3])
        if mood == "listening":
            ring_p = (t * 0.85) % 1.0
            rs = scale * (1.06 + ring_p * 0.62)
            ra = int((1.0 - ring_p) * 115.0)
            rbw, rbh = 56.0 * rs, 42.0 * rs
            rhw, rhh = rbw * 0.5, rbh * 0.5
            fox_ring = _fox_head_path(c, rbw, rbh, rs)
            rl_ear = _fox_ear_path(
                QPointF(c.x() - rhw * 0.16, c.y() - rhh * 0.78),
                QPointF(c.x() - rhw * 0.78, c.y() - rhh - 15.5 * rs),
                QPointF(c.x() - rhw * 0.92, c.y() - rhh * 0.08),
            )
            rr_ear = _fox_ear_path(
                QPointF(c.x() + rhw * 0.16, c.y() - rhh * 0.78),
                QPointF(c.x() + rhw * 0.78, c.y() - rhh - 15.5 * rs),
                QPointF(c.x() + rhw * 0.92, c.y() - rhh * 0.08),
            )
            fox_ring = fox_ring.united(rl_ear).united(rr_ear)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(C(255, 86, 62, ra), 1.7 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(fox_ring)

    bw = 56.0 * scale + breathe
    bh = 42.0 * scale - breathe * 0.5
    hw, hh = bw * 0.5, bh * 0.5

    # Warm fox fur gradient
    fur_grad = QLinearGradient(QPointF(c.x(), c.y() - hh - 16 * scale), QPointF(c.x(), c.y() + hh))
    fur_grad.setColorAt(0.0, C(255, 154, 66))
    fur_grad.setColorAt(0.55, C(244, 108, 36))
    fur_grad.setColorAt(1.0, C(214, 76, 24))
    fur_brush = QBrush(fur_grad)
    cream = C(255, 246, 236)
    ear_inner = C(255, 224, 198)
    ear_dark = C(46, 26, 20)

    # 1. Fluffy swishing fox tail peeking out on the left
    tail_swish = math.sin(t * 2.4) * 5.0 * scale
    t_root = QPointF(c.x() - hw * 0.72, c.y() + hh * 0.48)
    t_mid = QPointF(c.x() - hw * 1.38, c.y() + hh * 0.35 + tail_swish * 0.5)
    t_tip = QPointF(c.x() - hw * 1.52, c.y() - hh * 0.16 + tail_swish)
    tail_path = QPainterPath()
    tail_path.moveTo(t_root)
    tail_path.quadTo(QPointF(t_mid.x() - 4 * scale, t_mid.y() + 10 * scale), t_tip)
    tail_path.quadTo(QPointF(t_mid.x() + 11 * scale, t_mid.y() - 6 * scale), QPointF(t_root.x() + 4 * scale, t_root.y() - 8 * scale))
    tail_path.closeSubpath()
    p.setPen(Qt.NoPen)
    p.setBrush(fur_brush)
    p.drawPath(tail_path)

    # Bright cream white tail tip
    tip_path = QPainterPath()
    tip_path.addEllipse(QRectF(t_tip.x() - 5.2 * scale, t_tip.y() - 3.5 * scale, 11.5 * scale, 11.5 * scale))
    p.setBrush(cream)
    p.drawPath(tail_path.intersected(tip_path))

    # 2. Expressive fox ears (with subtle periodic right-ear twitch!)
    twitch_cyc = t % 6.2
    twitch = math.sin(twitch_cyc / 0.25 * math.pi) * 2.4 * scale if twitch_cyc < 0.25 else 0.0

    l_tip = QPointF(c.x() - hw * 0.78, c.y() - hh - 15.5 * scale)
    l_ear = _fox_ear_path(
        QPointF(c.x() - hw * 0.16, c.y() - hh * 0.78),
        l_tip,
        QPointF(c.x() - hw * 0.92, c.y() - hh * 0.08),
    )
    r_tip = QPointF(c.x() + hw * 0.78 + twitch * 0.6, c.y() - hh - 15.5 * scale + twitch)
    r_ear = _fox_ear_path(
        QPointF(c.x() + hw * 0.16, c.y() - hh * 0.78),
        r_tip,
        QPointF(c.x() + hw * 0.92, c.y() - hh * 0.08),
    )

    p.setBrush(fur_brush)
    p.drawPath(l_ear)
    p.drawPath(r_ear)

    # Dark espresso fox ear tips
    for ear_p, tip_pt in ((l_ear, l_tip), (r_ear, r_tip)):
        cap = QPainterPath()
        cap.addEllipse(tip_pt, 7.5 * scale, 7.5 * scale)
        p.setBrush(ear_dark)
        p.drawPath(ear_p.intersected(cap))

    # Soft peach/cream inner ears
    l_in = _fox_ear_path(
        QPointF(c.x() - hw * 0.28, c.y() - hh * 0.72),
        QPointF(l_tip.x() + 2.8 * scale, l_tip.y() + 6.5 * scale),
        QPointF(c.x() - hw * 0.76, c.y() - hh * 0.22),
    )
    r_in = _fox_ear_path(
        QPointF(c.x() + hw * 0.28, c.y() - hh * 0.72),
        QPointF(r_tip.x() - 2.8 * scale, r_tip.y() + 6.5 * scale),
        QPointF(c.x() + hw * 0.76, c.y() - hh * 0.22),
    )
    p.setBrush(ear_inner)
    p.drawPath(l_in)
    p.drawPath(r_in)

    # 3. Cute waving fox paw on the right
    wave_cycle = t % 5.0
    if wave_boost:
        wave_env = 1.0
    elif wave_cycle < 1.9:
        wave_env = math.sin(wave_cycle / 1.9 * math.pi)
    else:
        wave_env = 0.0
    wave_angle = math.sin(t * 5.8) * 5.2 * scale * wave_env
    paw_start = QPointF(c.x() + hw + 6.0 * scale, c.y() + 6.5 * scale)
    paw_end = QPointF(c.x() + hw + 15.5 * scale - wave_angle * 0.25, c.y() - 3.5 * scale + wave_angle)
    paw_pen = QPen(fur_brush, 9.0 * scale)
    paw_pen.setCapStyle(Qt.RoundCap)
    p.setPen(paw_pen)
    p.drawLine(paw_start, paw_end)
    circle(p, paw_end, 4.0 * scale, cream)

    # 4. Fox head + signature cream-white cheek fur
    head = _fox_head_path(c, bw, bh, scale)
    p.setPen(Qt.NoPen)
    p.setBrush(fur_brush)
    p.drawPath(head)

    cheeks = QPainterPath()
    cheeks.moveTo(c.x() - hw * 1.15, c.y() + hh * 0.08)
    cheeks.quadTo(c.x() - hw * 0.42, c.y() - hh * 0.05, c.x(), c.y() + hh * 0.26)
    cheeks.quadTo(c.x() + hw * 0.42, c.y() - hh * 0.05, c.x() + hw * 1.15, c.y() + hh * 0.08)
    cheeks.lineTo(c.x() + hw * 1.15, c.y() + hh * 1.2)
    cheeks.lineTo(c.x() - hw * 1.15, c.y() + hh * 1.2)
    cheeks.closeSubpath()
    p.setBrush(cream)
    p.drawPath(head.intersected(cheeks))

    # 5. Expressive glossy eyes with subtle catchlight
    eye_y = c.y() - 1.0 * scale + eye_dy * scale
    lx = c.x() - 10.5 * scale + eye_dx * scale
    rx = c.x() + 10.5 * scale + eye_dx * scale
    if mood == "speaking" or wave_boost:
        _happy_eyes(p, (lx, rx), eye_y, scale, 1.5, 1.8, 4.0, 4.0)
    else:
        ew = 5.4 * scale
        eh = max(8.8 * scale * (1.0 - blink * 0.88), 1.5 * scale)
        for ex in (lx, rx):
            rrect(p, QRectF(ex - ew / 2, eye_y - eh / 2, ew, eh), ew * 0.5, fill=EYE_COL)
            if blink < 0.4 and scale >= 0.5:
                circle(p, QPointF(ex - 1.2 * scale, eye_y - eh * 0.22), 1.2 * scale, C(255, 255, 255, 225))

    # 6. Cute tiny glossy fox nose
    nose_y = c.y() + hh * 0.44 + eye_dy * 0.25 * scale
    nose_x = c.x() + eye_dx * 0.25 * scale
    rrect(p, QRectF(nose_x - 3.2 * scale, nose_y - 2.1 * scale, 6.4 * scale, 4.2 * scale), 2.1 * scale, fill=EYE_COL)
    p.restore()


def paint_kitsu_colored(p, center, scale, body_col, happy_eyes, with_glow):
    """Colored mini-fox badge (for Split Panel, Quick-App Pills, and Bento Widgets)."""
    p.save()
    c = QPointF(center.x(), center.y() + 2.0 * scale)
    if with_glow:
        _draw_radial_glow(p, c, 64.0 * scale, body_col.red(), body_col.green(), body_col.blue(), 52)
    bw, bh = 50.0 * scale, 36.0 * scale
    hw, hh = bw * 0.5, bh * 0.5
    grad = QLinearGradient(QPointF(c.x(), c.y() - hh - 10 * scale), QPointF(c.x(), c.y() + hh))
    grad.setColorAt(0.0, body_col.lighter(110))
    grad.setColorAt(1.0, body_col.darker(108))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(grad))

    l_ear = _fox_ear_path(
        QPointF(c.x() - hw * 0.16, c.y() - hh * 0.72),
        QPointF(c.x() - hw * 0.76, c.y() - hh - 12.0 * scale),
        QPointF(c.x() - hw * 0.90, c.y() - hh * 0.05),
    )
    r_ear = _fox_ear_path(
        QPointF(c.x() + hw * 0.16, c.y() - hh * 0.72),
        QPointF(c.x() + hw * 0.76, c.y() - hh - 12.0 * scale),
        QPointF(c.x() + hw * 0.90, c.y() - hh * 0.05),
    )
    head = _fox_head_path(c, bw, bh, scale * 0.92)
    p.drawPath(l_ear)
    p.drawPath(r_ear)
    p.drawPath(head)

    # Subtle lighter cheek highlight
    cheeks = QPainterPath()
    cheeks.moveTo(c.x() - hw * 1.1, c.y() + hh * 0.12)
    cheeks.quadTo(c.x() - hw * 0.4, c.y(), c.x(), c.y() + hh * 0.28)
    cheeks.quadTo(c.x() + hw * 0.4, c.y(), c.x() + hw * 1.1, c.y() + hh * 0.12)
    cheeks.lineTo(c.x() + hw * 1.1, c.y() + hh * 1.2)
    cheeks.lineTo(c.x() - hw * 1.1, c.y() + hh * 1.2)
    cheeks.closeSubpath()
    p.setBrush(C(255, 255, 255, 52))
    p.drawPath(head.intersected(cheeks))

    lx, rx, ey = c.x() - 9.0 * scale, c.x() + 9.0 * scale, c.y() - 0.5 * scale
    if happy_eyes:
        _happy_eyes(p, (lx, rx), ey, scale, 1.6, 1.6, 4.0, 4.0)
    else:
        ew = max(4.6 * scale, 2.2)
        eh = max(7.0 * scale, 3.0)
        for ex in (lx, rx):
            rrect(p, QRectF(ex - ew / 2, ey - eh / 2, ew, eh), ew * 0.5, fill=EYE_COL)
    if scale >= 0.42:
        rrect(p, QRectF(c.x() - 2.6 * scale, c.y() + hh * 0.42 - 1.6 * scale, 5.2 * scale, 3.2 * scale), 1.6 * scale, fill=EYE_COL)
    p.restore()


def paint_icon(p, rect, kind, active, active_col, hovered):
    if active:
        rrect(p, rect, 13.0, fill=BG_PILL_ACTIVE)
    elif hovered:
        rrect(p, rect, 13.0, fill=C(20, 21, 26))
    col = active_col if active else (TEXT_WHITE if hovered else C(125, 129, 140))
    c = rect.center()
    cx, cy = c.x(), c.y()
    pen = QPen(col, 1.35)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.save()
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    P = QPointF
    if kind == "home":
        house = QPainterPath()
        house.moveTo(cx, cy - 5.8)
        house.lineTo(cx + 6.0, cy - 0.8)
        house.lineTo(cx + 4.4, cy - 0.8)
        house.lineTo(cx + 4.4, cy + 5.2)
        house.lineTo(cx + 1.4, cy + 5.2)
        house.lineTo(cx + 1.4, cy + 2.0)
        house.lineTo(cx - 1.4, cy + 2.0)
        house.lineTo(cx - 1.4, cy + 5.2)
        house.lineTo(cx - 4.4, cy + 5.2)
        house.lineTo(cx - 4.4, cy - 0.8)
        house.lineTo(cx - 6.0, cy - 0.8)
        house.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPath(house)
    elif kind == "chat":
        bub = QPainterPath()
        bub.addRoundedRect(QRectF(cx - 6.0, cy - 4.6, 12.0, 8.6), 2.8, 2.8)
        tail = QPainterPath()
        tail.moveTo(cx - 2.6, cy + 3.8)
        tail.lineTo(cx - 4.8, cy + 6.2)
        tail.lineTo(cx - 0.6, cy + 3.8)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPath(bub.united(tail))
    elif kind == "live":
        p.drawLine(P(cx - 5.0, cy), P(cx + 5.0, cy))
        p.drawLine(P(cx, cy - 5.0), P(cx, cy + 5.0))
    elif kind == "settings":
        p.drawEllipse(c, 3.6, 3.6)
        p.drawEllipse(c, 1.3, 1.3)
        for i in range(8):
            a = i * (math.tau / 8.0)
            p.drawLine(P(cx + math.cos(a) * 4.2, cy + math.sin(a) * 4.2),
                       P(cx + math.cos(a) * 6.0, cy + math.sin(a) * 6.0))
    elif kind == "voice":
        body = [P(cx - 5.2, cy - 1.8), P(cx - 2.4, cy - 1.8), P(cx + 0.8, cy - 4.8),
                P(cx + 0.8, cy + 4.8), P(cx - 2.4, cy + 1.8), P(cx - 5.2, cy + 1.8)]
        p.drawPolygon(QPolygonF(body))
        p.drawArc(QRectF(cx + 1.0, cy - 3.2, 4.4, 6.4), -55 * 16, 110 * 16)
        p.drawArc(QRectF(cx + 2.2, cy - 5.0, 6.4, 10.0), -55 * 16, 110 * 16)
    elif kind == "mic":
        # Crisp minimalist microphone vector icon
        p.drawRoundedRect(QRectF(cx - 2.6, cy - 5.6, 5.2, 7.6), 2.6, 2.6)
        p.drawArc(QRectF(cx - 5.0, cy - 3.0, 10.0, 7.6), 180 * 16, 180 * 16)
        p.drawLine(P(cx, cy + 4.6), P(cx, cy + 6.4))
        p.drawLine(P(cx - 2.6, cy + 6.4), P(cx + 2.6, cy + 6.4))
    elif kind == "collapse":
        p.drawPolyline(QPolygonF([P(cx - 4.2, cy + 1.8), P(cx, cy - 2.2), P(cx + 4.2, cy + 1.8)]))
    elif kind == "expand":
        p.drawPolyline(QPolygonF([P(cx - 4.2, cy - 1.8), P(cx, cy + 2.2), P(cx + 4.2, cy - 1.8)]))
    elif kind == "tray":
        p.drawLine(P(cx - 4.8, cy + 2.5), P(cx + 4.8, cy + 2.5))
    p.restore()


def snapshot_src_mtime(root: Path) -> int:
    total = 0
    try:
        for f in (root / "kitsu").glob("*.py"):
            try:
                total += int(f.stat().st_mtime)
            except OSError:
                pass
    except OSError:
        pass
    return total


def _rec_get(m, key):
    return m[key] if isinstance(m, dict) else getattr(m, key)


QSS_BASE = f"""
QWidget {{ font-family: '{FONT_FAMILY}'; color: rgb(255,246,238); }}
QLineEdit {{ background: rgb(25,19,17); border: 1px solid rgba(255,168,108,32); border-radius: 10px;
  padding: 4px 8px; color: rgb(255,246,238); selection-background-color: rgb(196,86,32); }}
QLineEdit:focus {{ border: 1px solid rgb(255,136,56); }}
QPushButton {{ background: rgb(32,23,19); border: 1px solid rgba(255,168,108,34); border-radius: 10px;
  padding: 5px 10px; color: rgb(255,246,238); }}
QPushButton:hover {{ background: rgb(52,33,23); border: 1px solid rgba(255,148,76,90); }}
QPushButton:pressed {{ background: rgb(224,88,32); }}
QComboBox {{ background: rgb(25,19,17); border: 1px solid rgba(255,168,108,32); border-radius: 10px;
  padding: 5px 10px; color: rgb(255,246,238); }}
QComboBox:hover {{ background: rgb(46,29,20); }}
QComboBox QAbstractItemView {{ background: rgb(25,19,17); color: rgb(255,246,238); border: 1px solid rgba(255,168,108,40);
  selection-background-color: rgb(196,86,32); outline: 0; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: rgb(74,46,32); border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
"""


# ---------------------------------------------------------------- Settings hub
class Toggle(QWidget):
    def __init__(self, value, on_change):
        super().__init__()
        self.value = bool(value)
        self.on_change = on_change
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)

    def set_value(self, v):
        self.value = bool(v)
        self.update()

    def mouseReleaseEvent(self, e):
        self.value = not self.value
        self.update()
        self.on_change(self.value)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.height() / 2.0
        rrect(p, QRectF(self.rect()), r, fill=ACCENT_FOX if self.value else C(48, 38, 34))
        cx = self.width() - r if self.value else r
        circle(p, QPointF(cx, r), r - 3.0, C(255, 248, 240) if self.value else C(172, 152, 140))


class CharWidget(QWidget):
    def __init__(self, app, scale, w, h, glow=False):
        super().__init__()
        self.app, self.scale, self.glow = app, scale, glow
        self.setFixedSize(w, h)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        a = self.app
        paint_kitsu_character(p, QPointF(self.width() / 2, self.height() / 2), self.scale, a.phase, a.blink_timer,
                             a.eye_x, a.eye_y, a.mood, self.glow, False)


class StatusDot(QWidget):
    def __init__(self, d, r):
        super().__init__()
        self.setFixedSize(d, d)
        self.r = r
        self.color = TEXT_DIM

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        circle(p, QPointF(self.width() / 2, self.height() / 2), self.r, self.color)


class Banner(QWidget):
    def __init__(self, app, hub):
        super().__init__()
        self.app, self.hub = app, hub
        self.setFixedHeight(124)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        a = self.app
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        rrect(p, r, 16.0, fill=C(16, 11, 10), stroke=BORDER_HAIRLINE)
        clip = QPainterPath()
        clip.addRoundedRect(r, 16.0, 16.0)
        p.save()
        p.setClipPath(clip)
        _draw_radial_glow(p, QPointF(r.right() - 80, r.bottom() - 32), 140.0, 255, 126, 48, 58)
        phase = a.phase
        for i in range(22):
            fx = ((i * 73 + 19) % 100) / 100.0
            fy = ((i * 41 + 11) % 100) / 100.0
            sx = r.left() + 18.0 + fx * (r.width() - 36.0)
            sy = r.top() + 14.0 + fy * (r.height() - 28.0)
            tw = 45.0 + 80.0 * abs(math.sin(phase * 0.9 + i))
            circle(p, QPointF(sx, sy), 1.4 if i % 4 == 0 else 0.9, C(255, 226, 196, int(tw)))
        lang = getattr(a.cfg, "language", "tr")
        title = {
            "general": i18n.t(lang, "settings_title"),
            "lm": "LM Studio",
            "voice": i18n.t(lang, "sec_voice"),
            "memory": i18n.t(lang, "sec_memory"),
        }[self.hub.section]
        draw_text(p, r.left() + 24, r.top() + 34, title, 24, TEXT_WHITE)
        draw_text(p, r.left() + 24, r.top() + 62, i18n.t(lang, "subtitle"), 12, TEXT_DIM)
        paint_kitsu_character(p, QPointF(r.right() - 78, r.bottom() - 34), 0.55, phase, a.blink_timer, a.eye_x, a.eye_y,
                             a.mood, True, False)
        p.restore()


class SettingsHub(QWidget):
    SECTIONS = [("general", "Genel"), ("lm", "LM Studio & Modeller"), ("voice", "Ses & Mikrofon"), ("memory", "Hafiza (SQLite)")]

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.section = "general"
        self.setWindowTitle("Kitsu - Ayarlar")
        self.resize(840, 580)
        self.setMinimumSize(720, 480)
        self.setStyleSheet(QSS_BASE)
        self.affinity_done = False

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        side = QWidget()
        side.setFixedWidth(196)
        side.setStyleSheet("background: rgb(11,8,8);")
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 14, 14, 14)
        sl.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(4)
        self.char = CharWidget(app, 0.36, 28, 24)
        head.addWidget(self.char)
        t = QLabel("Kitsu")
        t.setFont(font_px(15))
        head.addWidget(t)
        head.addStretch(1)
        sl.addLayout(head)
        sl.addSpacing(18)
        cap = QLabel("AYARLAR")
        cap.setFont(font_px(10))
        cap.setStyleSheet("color: rgb(166,144,130);")
        sl.addWidget(cap)
        sl.addSpacing(6)
        self.nav = {}
        for key, label in self.SECTIONS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setFixedSize(168, 30)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet("QPushButton{background:transparent;border:none;border-radius:10px;text-align:left;padding-left:10px;"
                            "color:rgb(166,144,130);font-size:12.5px;}QPushButton:hover{background:rgb(28,20,17);}"
                            "QPushButton:checked{background:rgb(48,29,20);color:rgb(255,156,84);}")
            b.clicked.connect(lambda _=False, k=key: self.set_section(k))
            sl.addWidget(b)
            self.nav[key] = b
        sl.addStretch(1)
        card = QFrame()
        card.setStyleSheet("QFrame{background:rgb(25,19,17);border:1px solid rgba(255,168,108,28);border-radius:10px;}QLabel{border:none;background:transparent;}")
        cl = QHBoxLayout(card)
        cl.setContentsMargins(10, 7, 10, 7)
        self.dot = StatusDot(8, 3.5)
        cl.addWidget(self.dot)
        self.status_lbl = QLabel("")
        self.status_lbl.setFont(font_px(11))
        self.status_lbl.setStyleSheet("color: rgb(166,144,130);")
        cl.addWidget(self.status_lbl, 1)
        sl.addWidget(card)
        root.addWidget(side)

        main = QWidget()
        main.setStyleSheet("background: rgb(16,12,11);")
        ml = QVBoxLayout(main)
        ml.setContentsMargins(18, 18, 18, 18)
        ml.setSpacing(14)
        self.banner = Banner(app, self)
        ml.addWidget(self.banner)
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background: transparent;")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.stack)
        ml.addWidget(scroll, 1)
        root.addWidget(main, 1)

        self.pages = {}
        self._build_general()
        self._build_lm()
        self._build_voice()
        self._build_memory()
        for k in ("general", "lm", "voice", "memory"):
            self.stack.addWidget(self.pages[k])
        self.set_section("general")

    # helpers
    def _page(self):
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        return w, v

    @staticmethod
    def _cap(text):
        l = QLabel(text)
        l.setFont(font_px(10.5))
        l.setStyleSheet("color: rgb(255,156,84); background: transparent;")
        return l

    @staticmethod
    def _card():
        f = QFrame()
        f.setObjectName("rowcard")
        f.setStyleSheet("QFrame#rowcard{background:rgb(25,19,17);border:1px solid rgba(255,168,108,26);border-radius:14px;}"
                        "QFrame#rowcard QLabel{background:transparent;border:none;}")
        v = QVBoxLayout(f)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(8)
        return f, v

    @staticmethod
    def _sep():
        s = QFrame()
        s.setFixedHeight(1)
        s.setStyleSheet("background: rgba(255,168,108,22); border: none;")
        return s

    @staticmethod
    def _title_desc(title, desc, tsize=13.0):
        box = QVBoxLayout()
        box.setSpacing(2)
        a = QLabel(title)
        a.setFont(font_px(tsize))
        b = QLabel(desc)
        b.setFont(font_px(11))
        b.setStyleSheet("color: rgb(166,144,130);")
        box.addWidget(a)
        box.addWidget(b)
        return box

    def _seg_buttons(self, items, current, on_pick):
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        btns = {}
        row = QHBoxLayout()
        row.setSpacing(4)
        for val, lbl in items:
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(val == current)
            b.setStyleSheet("QPushButton{background:transparent;border:none;border-radius:8px;padding:4px 10px;color:rgb(166,144,130);}"
                            "QPushButton:hover{background:rgb(42,27,19);}"
                            "QPushButton:checked{background:rgb(224,88,32);color:rgb(255,248,240);}")
            grp.addButton(b)
            b.clicked.connect(lambda _=False, v=val: on_pick(v))
            row.addWidget(b)
            btns[val] = b
        return row, btns

    # pages
    def _rebuild_pages(self):
        cur_sec = self.section
        while self.stack.count():
            wdg = self.stack.widget(0)
            self.stack.removeWidget(wdg)
            wdg.deleteLater()
        self.pages = {}
        self._build_general()
        self._build_lm()
        self._build_voice()
        self._build_memory()
        for k in ("general", "lm", "voice", "memory"):
            self.stack.addWidget(self.pages[k])
        lang = self.app.cfg.language
        self.setWindowTitle(f"Kitsu - {i18n.t(lang, 'settings_title')}")
        self.nav["general"].setText(i18n.t(lang, "sec_general"))
        self.nav["lm"].setText(i18n.t(lang, "sec_lm"))
        self.nav["voice"].setText(i18n.t(lang, "sec_voice"))
        self.nav["memory"].setText(i18n.t(lang, "sec_memory"))
        self.set_section(cur_sec)
        self.banner.update()

    def _build_general(self):
        w, v = self._page()
        cfg = self.app.cfg
        L = lambda k: i18n.t(cfg.language, k)
        v.addWidget(self._cap(L("cap_general")))
        card, cv = self._card()

        def set_cfg(attr):
            def f(val):
                setattr(self.app.cfg, attr, val)
                self.app.cfg.save()
            return f

        r0 = QHBoxLayout()
        r0.addLayout(self._title_desc(L("lang_title"), L("lang_desc")), 1)
        self.lang_cb = QComboBox()
        self.lang_cb.setFixedWidth(180)
        self._lang_codes = list(i18n.LANGUAGES.keys())
        for code in self._lang_codes:
            self.lang_cb.addItem(i18n.LANGUAGES[code]["label"], code)
        cur_idx = self._lang_codes.index(cfg.language) if cfg.language in self._lang_codes else 0
        self.lang_cb.setCurrentIndex(cur_idx)
        self.lang_cb.activated.connect(self._pick_language)
        r0.addWidget(self.lang_cb)
        cv.addLayout(r0)
        cv.addWidget(self._sep())

        r1 = QHBoxLayout()
        r1.addLayout(self._title_desc(L("vision_title"), L("vision_desc")), 1)
        self.t_vision = Toggle(cfg.vision_enabled, set_cfg("vision_enabled"))
        r1.addWidget(self.t_vision)
        cv.addLayout(r1)
        cv.addWidget(self._sep())
        r2 = QHBoxLayout()
        r2.addLayout(self._title_desc(L("autospeak_title"), L("autospeak_desc")), 1)
        self.t_speak = Toggle(cfg.voice_auto_speak, set_cfg("voice_auto_speak"))
        r2.addWidget(self.t_speak)
        cv.addLayout(r2)
        cv.addWidget(self._sep())
        r3 = QHBoxLayout()
        r3.addLayout(self._title_desc(L("mode_title"), L("mode_desc")), 1)
        seg, self.mode_btns = self._seg_buttons(
            [("ask", L("mode_ask")), ("safe_auto", L("mode_safe")), ("autonomous", L("mode_auto"))],
            cfg.permission_mode,
            set_cfg("permission_mode"),
        )
        r3.addLayout(seg)
        cv.addLayout(r3)
        v.addWidget(card)
        v.addSpacing(6)
        v.addWidget(self._cap("AJAN, MCP & BECERILER"))
        card_ext, ce = self._card()
        r_ext = QHBoxLayout()
        r_ext.setSpacing(8)
        b_mcp = QPushButton("MCP Ayarlari")
        b_mcp.clicked.connect(lambda: win_tools.shell_open(str(__import__("kitsu.mcp_client", fromlist=["ensure_mcp_config"]).ensure_mcp_config())))
        b_sk = QPushButton("SKILL.md Klasoru")
        b_sk.clicked.connect(lambda: win_tools.shell_open(str(__import__("kitsu.workspace_tools", fromlist=["skills_dir"]).skills_dir())))
        b_rep = QPushButton("Son Gorevi Tekrarla")
        b_rep.clicked.connect(lambda: self.app.submit_prompt("son oturumu tekrar oynat", True))
        for bt in (b_mcp, b_sk, b_rep):
            r_ext.addWidget(bt)
        r_ext.addStretch(1)
        ce.addLayout(r_ext)
        v.addWidget(card_ext)
        v.addStretch(1)
        self.pages["general"] = w

    def _build_lm(self):
        w, v = self._page()
        v.addWidget(self._cap("LM STUDIO BAGLANTISI"))
        card, cv = self._card()
        row = QHBoxLayout()
        lbl = QLabel("Sunucu URL")
        lbl.setFont(font_px(12.5))
        row.addWidget(lbl)
        self.url_edit = QLineEdit(self.app.cfg.lm_studio_url)
        self.url_edit.setFixedWidth(300)
        self.url_edit.textChanged.connect(lambda s: setattr(self.app.cfg, "lm_studio_url", s))
        row.addWidget(self.url_edit)
        btn = QPushButton("Baglan / Yenile")
        btn.clicked.connect(self._refresh_models)
        row.addWidget(btn)
        row.addStretch(1)
        cv.addLayout(row)
        self.conn_lbl = QLabel(self.app.conn_status)
        self.conn_lbl.setFont(font_px(11))
        self.conn_lbl.setStyleSheet("color: rgb(138,142,152);")
        cv.addWidget(self.conn_lbl)
        cv.addWidget(self._sep())
        row = QHBoxLayout()
        lbl = QLabel("Aktif Model")
        lbl.setFont(font_px(12.5))
        row.addWidget(lbl)
        self.model_cb = QComboBox()
        self.model_cb.setFixedWidth(360)
        self.model_cb.activated.connect(self._pick_model)
        row.addWidget(self.model_cb)
        row.addStretch(1)
        cv.addLayout(row)
        v.addWidget(card)
        self.fill_models()
        v.addSpacing(6)
        v.addWidget(self._cap("RTX 4060 (8 GB) ONERILEN MODELLER"))
        card2, c2 = self._card()
        for idx, m in enumerate(RECOMMENDED_MODELS):
            if idx > 0:
                c2.addWidget(self._sep())
            r = QHBoxLayout()
            box = QVBoxLayout()
            box.setSpacing(2)
            a = QLabel(f"{_rec_get(m, 'name')} - {_rec_get(m, 'badge')}")
            a.setFont(font_px(12))
            b = QLabel(f"{_rec_get(m, 'vram')} | {_rec_get(m, 'notes')}")
            b.setFont(font_px(11))
            b.setStyleSheet("color: rgb(138,142,152);")
            b.setWordWrap(True)
            box.addWidget(a)
            box.addWidget(b)
            r.addLayout(box, 1)
            cb = QPushButton("Kopyala")
            q = _rec_get(m, "query")
            cb.clicked.connect(lambda _=False, q=q: self._copy(q))
            r.addWidget(cb)
            c2.addLayout(r)
        v.addWidget(card2)
        v.addStretch(1)
        self.pages["lm"] = w

    def _copy(self, text):
        QGuiApplication.clipboard().setText(text)

    def fill_models(self):
        self.model_cb.clear()
        items = list(self.app.available_models)
        for m in items:
            self.model_cb.addItem(m)
        cur = self.app.cfg.model
        if cur and cur not in items:
            self.model_cb.insertItem(0, cur)
        if cur:
            self.model_cb.setCurrentText(cur)

    def _pick_model(self, idx):
        self.app.cfg.model = self.model_cb.itemText(idx)
        self.app.cfg.save()

    def _refresh_models(self):
        app = self.app
        try:
            ms = lm_client.fetch_models(app.cfg.lm_studio_url, app.cfg.api_key)
        except Exception:
            ms = []
        if ms:
            app.lm_connected = True
            app.available_models = list(ms)
            if not app.cfg.model:
                app.cfg.model = ms[0]
            app.cfg.save()
            app.conn_status = f"[OK] {len(ms)} model bulundu"
        else:
            app.lm_connected = False
            app.conn_status = "LM Studio baglanamadi"
        self.fill_models()
        self.conn_lbl.setText(app.conn_status)

    def _build_voice(self):
        w, v = self._page()
        L = lambda k: i18n.t(self.app.cfg.language, k)
        v.addWidget(self._cap(L("cap_voice")))
        card, cv = self._card()
        row = QHBoxLayout()
        row.addLayout(self._title_desc(L("fox_voice_title"), L("fox_voice_desc")), 1)
        tb = QPushButton(L("test_voice"))
        tb.clicked.connect(lambda: voice_engine.speak_async(
            i18n.t(self.app.cfg.language, "test_phrase"),
            "fox",
            self.app.voice_q,
            lang=self.app.cfg.language,
        ))
        row.addWidget(tb)
        cv.addLayout(row)
        cv.addWidget(self._sep())
        row = QHBoxLayout()
        lbl = QLabel(L("mic_label"))
        lbl.setFont(font_px(13))
        row.addWidget(lbl)
        self.mic_cb = QComboBox()
        self.mic_cb.setFixedWidth(360)
        self.default_mic = L("default_mic")
        cur = self.app.cfg.mic_device_name
        for m in self.app.mic_devices:
            self.mic_cb.addItem(m)
        if not cur:
            self.mic_cb.insertItem(0, self.default_mic)
            self.mic_cb.setCurrentIndex(0)
        else:
            if cur not in self.app.mic_devices:
                self.mic_cb.insertItem(0, cur)
            self.mic_cb.setCurrentText(cur)
        self.mic_cb.activated.connect(self._pick_mic)
        row.addWidget(self.mic_cb)
        row.addStretch(1)
        cv.addLayout(row)
        v.addWidget(card)
        v.addStretch(1)
        self.pages["voice"] = w

    def _pick_language(self, idx):
        code = self._lang_codes[idx] if 0 <= idx < len(self._lang_codes) else "tr"
        self.app.cfg.language = code
        self.app.cfg.save()
        self.app.prompt_edit.setPlaceholderText(i18n.t(code, "chat_hint"))
        self.app.send_btn.setText(i18n.t(code, "send"))
        if not self.app.agent_running and not self.app.is_speaking:
            self.app.status_text = i18n.t(code, "listening" if self.app.voice_handle else "ready")
        QTimer.singleShot(0, self._rebuild_pages)
        # Restart mic stream with the newly selected STT language
        if self.app.voice_handle is not None:
            self.app.toggle_voice()
            self.app.toggle_voice()

    def _pick_mic(self, idx):
        t = self.mic_cb.itemText(idx)
        self.app.cfg.mic_device_name = "" if t == self.default_mic else t
        self.app.cfg.save()
        if self.app.voice_handle is not None:
            self.app.toggle_voice()
            self.app.toggle_voice()

    def _build_memory(self):
        w, v = self._page()
        v.addWidget(self._cap("SQLITE SISTEM HAFIZASI"))
        card, cv = self._card()
        self.mem_count = QLabel("")
        self.mem_count.setFont(font_px(13))
        cv.addWidget(self.mem_count)
        try:
            dbp = str(memory_db.db_path())
        except Exception:
            dbp = "-"
        d = QLabel(f"Veritabani: {dbp}")
        d.setFont(font_px(11))
        d.setStyleSheet("color: rgb(138,142,152);")
        d.setWordWrap(True)
        cv.addWidget(d)
        b = QPushButton("Uygulamalari Simdi Yeniden Tara")
        b.setFixedWidth(240)
        b.clicked.connect(lambda: threading.Thread(target=_safe(app_indexer.scan_all_apps), daemon=True).start())
        cv.addWidget(b)
        v.addWidget(card)
        v.addStretch(1)
        self.pages["memory"] = w

    def set_section(self, key):
        self.section = key
        for k, b in self.nav.items():
            b.setChecked(k == key)
        self.stack.setCurrentWidget(self.pages[key])
        self.banner.update()
        # stack height follows current page
        for k, pg in self.pages.items():
            pg.setSizePolicy(pg.sizePolicy().horizontalPolicy(), pg.sizePolicy().verticalPolicy())

    def refresh(self):
        a = self.app
        if self.status_lbl.text() != a.status_text:
            self.status_lbl.setText(a.status_text)
        nc = ACCENT_MINT if a.lm_connected else ACCENT_CRIMSON
        if self.dot.color != nc:
            self.dot.color = nc
            self.dot.update()
        mc = f"Indekslenmis Uygulama / EXE: {a.indexed_app_count}"
        if self.mem_count.text() != mc:
            self.mem_count.setText(mc)
        if self.conn_lbl.text() != a.conn_status:
            self.conn_lbl.setText(a.conn_status)
            self.fill_models()
        if self.mic_cb.count() != len(a.mic_devices):
            self.mic_cb.blockSignals(True)
            self.mic_cb.clear()
            for m in a.mic_devices:
                self.mic_cb.addItem(m)
            cur = a.cfg.mic_device_name or self.default_mic
            self.mic_cb.setCurrentText(cur)
            self.mic_cb.blockSignals(False)
        self.char.update()
        self.banner.update()

    def showEvent(self, e):
        super().showEvent(e)
        apply_affinity(self)
        if hasattr(self.app, "ico_path"):
            apply_win32_icon(self, self.app.ico_path)

    def closeEvent(self, e):
        self.app.cfg.save()
        super().closeEvent(e)


def _safe(fn):
    def w(*a, **k):
        try:
            return fn(*a, **k)
        except Exception:
            return None
    return w


# ---------------------------------------------------------------- Toast
class Toast(QWidget):
    W, H = 330, 82

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("KitsuToast")
        self.resize(self.W, self.H)
        self.title = "Kitsu"
        self.body = ""

    def show_msg(self, title, body, sw):
        self.title, self.body = title, body
        self.move(int(sw - self.W - 18), 18)
        self.show()
        apply_affinity(self)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rrect(p, QRectF(0.5, 0.5, self.W - 1, self.H - 1), 14.0, fill=C(10, 11, 14, 84), stroke=C(255, 255, 255, 38))
        draw_text(p, 12, 12 + 7, self.title, 10.5, C(245, 245, 247, 195))
        p.setFont(font_px(11.5))
        p.setPen(C(235, 237, 242, 200))
        p.setClipRect(QRectF(12, 30, self.W - 24, self.H - 36))
        p.drawText(QRectF(12, 30, self.W - 24, 200), Qt.TextWordWrap | Qt.AlignTop | Qt.AlignLeft, self.body)


class FoxDropOverlay(QWidget):
    """Floating glowing Fox orb shown while dragging Kitsu onto a target application window."""
    W, H = 220, 96

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("KitsuDrop")
        self.resize(self.W, self.H)
        self.target_label = ""
        self.phase = 0.0

    def update_pos(self, gx: float, gy: float, label: str, phase: float):
        self.target_label = label
        self.phase = phase
        self.move(int(gx - self.W * 0.5), int(gy - 34))
        if not self.isVisible():
            self.show()
            apply_affinity(self)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        paint_kitsu_character(p, QPointF(self.W * 0.5, 34), 0.72, self.phase, 0.0, 0.0, 0.0, "acting", True, True)
        if self.target_label:
            short = self.target_label[:28]
            pill = QRectF(10, 68, self.W - 20, 22)
            rrect(p, pill, 11.0, fill=C(18, 12, 10, 225), stroke=C(255, 136, 56, 180), width=1.2)
            draw_text(p, pill.center().x(), pill.center().y(), short, 10.5, TEXT_WHITE, "c")


class TargetFrameOverlay(QWidget):
    """Click-through fiery orange animated border drawn around the pinned target app window, with a Fox perched on top."""
    TOP_PAD = 28
    SIDE_PAD = 6

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("KitsuTargetFrame")
        self.phase = 0.0
        self.blink = 0.0
        self.mood = "watching"
        self._last_rect = None
        self._affinity_done = False

    def sync_to_hwnd(self, hwnd: int, phase: float, blink: float, mood: str) -> bool:
        """Follow target HWND live via GetWindowRect. Returns False if window was closed."""
        if not hwnd:
            if self.isVisible():
                self.hide()
            return False
        u32 = ctypes.windll.user32
        h = ctypes.c_void_p(hwnd)
        if not u32.IsWindow(h):
            if self.isVisible():
                self.hide()
            return False
        if not u32.IsWindowVisible(h) or u32.IsIconic(h):
            if self.isVisible():
                self.hide()
            return True

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rc = RECT()
        if not u32.GetWindowRect(h, ctypes.byref(rc)):
            return True
        rw, rh = rc.right - rc.left, rc.bottom - rc.top
        if rw < 120 or rh < 120:
            if self.isVisible():
                self.hide()
            return True

        self.phase, self.blink, self.mood = phase, blink, mood
        gx = rc.left - self.SIDE_PAD
        gy = max(0, rc.top - self.TOP_PAD)
        top_offset = rc.top - gy
        self._frame_top = top_offset
        gw = rw + self.SIDE_PAD * 2
        gh = rh + top_offset + self.SIDE_PAD
        geom = (gx, gy, gw, gh)
        if geom != self._last_rect:
            self._last_rect = geom
            self.setGeometry(gx, gy, gw, gh)
        if not self.isVisible():
            self.show()
        if not self._affinity_done:
            self._affinity_done = apply_affinity(self)
        self.update()
        return True

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        ft = float(getattr(self, "_frame_top", self.TOP_PAD))
        pad = float(self.SIDE_PAD)
        rect = QRectF(pad, ft, max(20.0, w - 2 * pad), max(20.0, h - ft - pad))

        t = self.phase
        flicker = 0.86 + 0.14 * (0.6 * math.sin(t * 7.2) + 0.4 * math.cos(t * 11.4))
        angle1 = (t * 105.0) % 360.0
        angle2 = (-t * 68.0) % 360.0

        bpath = QPainterPath()
        bpath.addRoundedRect(rect, 12.0, 12.0)

        # Outer fiery glow
        glow = QConicalGradient(rect.center(), angle2)
        glow.setColorAt(0.00, C(255, 198, 86, int(135 * flicker)))
        glow.setColorAt(0.22, C(255, 92, 24, int(85 * flicker)))
        glow.setColorAt(0.45, C(196, 36, 12, int(45 * flicker)))
        glow.setColorAt(0.70, C(255, 146, 46, int(130 * flicker)))
        glow.setColorAt(1.00, C(255, 198, 86, int(135 * flicker)))

        # Crisp molten flame border
        core = QConicalGradient(rect.center(), angle1)
        core.setColorAt(0.00, C(255, 228, 138, 255))
        core.setColorAt(0.16, C(255, 122, 32, 250))
        core.setColorAt(0.35, C(214, 48, 16, 190))
        core.setColorAt(0.55, C(255, 178, 68, 250))
        core.setColorAt(0.76, C(238, 74, 20, 230))
        core.setColorAt(1.00, C(255, 228, 138, 255))

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(glow), 7.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(bpath)
        p.setPen(QPen(QBrush(core), 2.8 + 0.55 * math.sin(t * 4.5) * flicker, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(bpath)

        # Glowing mini Fox mascot perched right on top-center of the fiery frame!
        fox_center = QPointF(rect.center().x(), max(16.0, ft - 2.0))
        badge_r = QRectF(fox_center.x() - 26, fox_center.y() - 16, 52, 32)
        rrect(p, badge_r, 14.0, fill=C(14, 9, 8, 238), stroke=C(255, 146, 58, 210), width=1.6)
        paint_kitsu_character(p, QPointF(fox_center.x(), fox_center.y() + 1.0), 0.44, t, self.blink, 0.0, 0.0, self.mood, False, False)


class ClickHighlightOverlay(QWidget):
    """Click-through animated Fox-amber target ring shown at (x, y) right before GUIAgent clicks/drags."""

    SIZE = 128

    def __init__(self):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("KitsuClickMarker")
        self._label = ""
        self._start = 0.0
        self._dur = 0.68
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.resize(self.SIZE, self.SIZE)
        self.hide()

    def trigger(self, x: int, y: int, label: str = "click"):
        self._label = (label or "click")[:16]
        self._start = time.monotonic()
        self.move(int(x - self.SIZE // 2), int(y - self.SIZE // 2))
        self.show()
        self.raise_()
        try:
            hwnd = int(self.winId())
            u32 = ctypes.windll.user32
            ex = u32.GetWindowLongW(hwnd, -20)
            u32.SetWindowLongW(hwnd, -20, ex | 0x00080000 | 0x00000020 | 0x08000000)
        except Exception:
            pass
        self._timer.start(22)
        self.update()

    def _tick(self):
        if time.monotonic() - self._start >= self._dur:
            self._timer.stop()
            self.hide()
            return
        self.update()

    def paintEvent(self, _e):
        prog = min(1.0, max(0.0, (time.monotonic() - self._start) / self._dur))
        alpha = int(255 * (1.0 - prog))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.SIZE * 0.5, self.SIZE * 0.5
        r1 = 10.0 + prog * 38.0
        r2 = 6.0 + prog * 22.0
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(C(255, 140, 42, alpha), 3.2))
        p.drawEllipse(QPointF(cx, cy), r1, r1)
        p.setPen(QPen(C(255, 224, 130, alpha), 2.0))
        p.drawEllipse(QPointF(cx, cy), r2, r2)
        circle(p, QPointF(cx, cy), 4.2, C(255, 110, 32, alpha))
        if self._label:
            draw_text(p, cx, cy + r1 + 11, self._label, 9.5, C(255, 232, 185, alpha), "c")


# ---------------------------------------------------------------- Main notch
class KitsuApp(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setWindowTitle("Kitsu")
        self.setStyleSheet(QSS_BASE)
        self._screen = QGuiApplication.primaryScreen().geometry()
        self.sw, self.sh = max(self._screen.width(), 1), max(self._screen.height(), 1)

        memory_db.init_db()
        threading.Thread(target=self._bg_sync, daemon=True).start()

        self.cfg = KitsuConfig.load()
        self.lm_connected, self.available_models, self.conn_status = False, [], "LM Studio baglaniyor..."

        self.agent_q = queue.Queue()
        self.voice_q = queue.Queue()
        self.history_q = None
        self.mic_devices = ["Windows Varsayilan Mikrofon"]
        self.indexed_app_count = _safe(memory_db.count_installed_apps)() or 0
        self._last_layout_key = None
        self._timer_ms = 33

        def _async_init():
            try:
                mics = voice_engine.list_input_microphones()
                if mics:
                    self.mic_devices = mics
            except Exception:
                pass
            try:
                ms = lm_client.fetch_models(self.cfg.lm_studio_url, self.cfg.api_key)
                if ms:
                    if not self.cfg.model or self.cfg.model not in ms:
                        self.cfg.model = ms[0]
                        self.cfg.save()
                    self.lm_connected, self.available_models = True, list(ms)
                    self.conn_status = f"[OK] Bagli ({len(ms)} model)"
                else:
                    self.conn_status = "LM Studio'da yuklu model yok"
            except Exception as ex:
                self.conn_status = f"LM Studio bagli degil ({ex})"

        threading.Thread(target=_async_init, daemon=True).start()

        self.view = HOME
        self.mood = "idle"
        self.status_text = "Hazir"
        self.chat_items = [("assistant", "Kitsu hazir. Uygulama acabilir, Discord/YouTube yonetebilir ve seninle sesli konusabilirim.")]
        self.history = []
        self.agent_running = False
        self.live_handle = None
        self.live_pix = None
        self.live_window_title = "-"
        self.voice_handle = None
        self.is_speaking = False
        self.recording_wf = False
        self.recorded_steps = []
        self.macro_recorder = MouseMacroRecorder()
        self.macro_stop_ev = threading.Event()
        self.macro_running_name = ""
        self.saved_workflows = _safe(memory_db.list_workflows)() or []
        self.live_subtab = "bento"  # bento | macro | preview
        self.last_click_ts = time.monotonic()
        self.prev_l = self.prev_r = False
        self.toast_until = 0.0
        self.toast_active = False
        self.start_time = time.monotonic()
        self.phase = 0.0
        self.blink_timer = 0.0
        self.eye_x = self.eye_y = 0.0
        self.last_hover_ts = time.monotonic() + 3.0
        self.home_split_mode = False
        self.live_show_preview = False
        self.last_db_poll = time.monotonic()
        self.anim_w, self.anim_h = NOTCH_W, NOTCH_HOME_H
        self.target_w, self.target_h = NOTCH_W, NOTCH_HOME_H
        self.affinity_applied = False
        self.update_ready = threading.Event()
        self.chat_scroll = 0.0
        self.chat_stick = True
        self.obs_scroll = 0.0
        self.hits = []
        self.mouse = None
        self.pressed = None
        self._drag_origin = None
        self._drag_start_cx = None
        self._dragging = False
        self._fox_drop_dragging = False
        self._drop_target_win = None
        self.pinned_target_hwnd = 0
        self.pinned_target_title = ""
        self.anchor_cx = max(0.05, min(0.95, float(getattr(self.cfg, "notch_cx", 0.5)))) * self.sw

        self.toast = Toast()
        self.drop_overlay = FoxDropOverlay()
        self.target_frame = TargetFrameOverlay()
        self.click_marker = ClickHighlightOverlay()
        self.step_progress = (0, 0, "")
        self.pending_approval = None
        self.hub = SettingsHub(self)

        self.prompt_edit = QLineEdit(self)
        self.prompt_edit.setPlaceholderText("Kitsu'ya yaz...")
        self.prompt_edit.returnPressed.connect(self._send_prompt)
        self.send_btn = QPushButton("Gonder", self)
        self.send_btn.clicked.connect(self._send_prompt)
        self.wf_edit = QLineEdit(self)
        self.wf_edit.setPlaceholderText("Akis adi")
        for wdg in (self.prompt_edit, self.send_btn, self.wf_edit):
            wdg.hide()

        if not os.environ.get("KITSU_NO_UPDATE"):
            threading.Thread(target=self._watch_updates, daemon=True).start()

        self.setGeometry(self._clamped_x(NOTCH_W), 0, int(NOTCH_W), int(NOTCH_HOME_H))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)

        # Always-on continuous microphone listening on startup
        if not os.environ.get("KITSU_NO_MIC"):
            self.toggle_voice()

        # Local background scheduler (Eigent-inspired reminders & timed tasks)
        from kitsu.workspace_tools import LocalScheduler
        self._sched_q = queue.Queue()
        self.scheduler = LocalScheduler(lambda item: self._sched_q.put(item)).start()

    # ----- background threads
    def _bg_sync(self):
        last_apps = time.monotonic() - (650 if memory_db.count_installed_apps() == 0 else 0)
        last_sys = 0.0
        last_desk = 0.0
        last_win, last_win_ts = "", time.monotonic()
        while True:
            try:
                now = time.monotonic()
                if now - last_desk >= 60:
                    memory_db.sync_desktop_items()
                    last_desk = now
                if now - last_sys >= 120 or last_sys == 0.0:
                    memory_db.set_system_fact("system_info", win_tools.get_detailed_system_info_json())
                    memory_db.set_system_fact("default_apps", win_tools.get_default_apps_json())
                    last_sys = now
                cur = win_tools.active_window_title()
                if cur != last_win:
                    if last_win:
                        memory_db.log_activity(last_win, int(now - last_win_ts))
                    last_win, last_win_ts = cur, now
                if now - last_apps >= 600 or memory_db.count_installed_apps() == 0:
                    app_indexer.scan_all_apps()
                    last_apps = now
            except Exception:
                pass
            time.sleep(15)

    def _watch_updates(self):
        root = Path(__file__).resolve().parent.parent
        last = snapshot_src_mtime(root)
        while True:
            time.sleep(3)
            cur = snapshot_src_mtime(root)
            if cur != last and cur != 0:
                last = cur
                time.sleep(1)
                try:
                    import py_compile
                    for f in (root / "kitsu").glob("*.py"):
                        py_compile.compile(str(f), doraise=True)
                except Exception:
                    continue
                self.update_ready.set()
                return

    # ----- state
    def set_view(self, view):
        self.view = view
        self.target_w, self.target_h = {COLLAPSED: (COMPACT_W, COMPACT_H), HOME: (NOTCH_W, NOTCH_HOME_H),
                                        CHAT: (NOTCH_W, NOTCH_PANEL_H), LIVE: (NOTCH_W, NOTCH_PANEL_H)}[view]
        if view == CHAT:
            self.chat_stick = True

    def _clamped_x(self, width: float) -> int:
        hw = width * 0.5
        cx = max(hw, min(self.sw - hw, self.anchor_cx))
        return int(round(cx - hw))

    def tick_notch_animation(self):
        dw, dh = self.target_w - self.anim_w, self.target_h - self.anim_h
        if abs(dw) > 0.5 or abs(dh) > 0.5:
            self.anim_w += dw * 0.30
            self.anim_h += dh * 0.30
            if abs(self.target_w - self.anim_w) <= 0.8:
                self.anim_w = self.target_w
            if abs(self.target_h - self.anim_h) <= 0.8:
                self.anim_h = self.target_h
            self.setGeometry(self._clamped_x(self.anim_w), 0, int(round(self.anim_w)), int(round(self.anim_h)))

    def show_toast(self, title, msg, secs):
        # Right-side popups disabled by user preference
        self.toast_active = False
        self.toast.hide()

    def start_universal_scroll(self, interval_sec: float = 5.0):
        """Auto-scroll smoothly on top of whatever app/window is currently active (Reels/TikTok/Shorts/any app)."""
        self.stop_macro()
        self.macro_stop_ev.clear()
        self.macro_running_name = f"oto_kaydir ({interval_sec:.0f}sn)"
        self.status_text = f"Kaydiriyor ({interval_sec:.0f}sn)"

        def _run():
            u32 = ctypes.windll.user32
            skip_titles = {"kitsu", "kitsu - ayarlar", "kitsutoast", "kitsudrop", "kitsutargetframe", "program manager", "windows input experience"}
            try:
                while not self.macro_stop_ev.is_set() and (u32.GetAsyncKeyState(0x1B) & 0x8000) == 0:
                    # Prefer pinned drop-target window if user dropped Kitsu on an app, else topmost visible non-Kitsu window
                    wins = win_tools.enum_windows()
                    target_win = None
                    if self.pinned_target_hwnd:
                        for w in wins:
                            if w.hwnd == self.pinned_target_hwnd:
                                target_win = w
                                break
                    if target_win is None:
                        for w in wins:
                            if w.title.strip().lower() in skip_titles:
                                continue
                            l, t, r, b = w.rect
                            if (r - l) < 160 or (b - t) < 160 or r <= 0 or b <= 0:
                                continue
                            if w.active:
                                target_win = w
                                break
                            if target_win is None:
                                target_win = w

                    if target_win is not None:
                        l, t, r, b = target_win.rect
                        # Target the main content area of the opened application window
                        tx = max(0, min(self.sw - 1, (l + r) // 2))
                        ty = max(60, min(self.sh - 1, t + int((b - t) * 0.55)))
                    else:
                        tx, ty = int(self.sw * 0.5), int(self.sh * 0.5)

                    win_tools.mouse_move_px(tx, ty)
                    time.sleep(0.05)
                    win_tools.mouse_scroll(-5)
                    waited = 0.0
                    while waited < interval_sec:
                        if self.macro_stop_ev.is_set() or (u32.GetAsyncKeyState(0x1B) & 0x8000) != 0:
                            return
                        dt = min(0.05, interval_sec - waited)
                        time.sleep(dt)
                        waited += dt
            finally:
                self.macro_running_name = ""
                if not self.agent_running and not self.is_speaking:
                    self.status_text = "Dinliyor" if self.voice_handle else "Hazir"

        threading.Thread(target=_run, daemon=True).start()

    def _try_macro_voice_command(self, clean: str) -> str | None:
        """Instant (<20ms) voice/chat fast-path for starting/stopping saved macros & universal Reels/TikTok/Shorts scrolling."""
        import re
        tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
        low = clean.translate(tr_map).lower().strip()

        # 0. Direct voice control for Kitsu's own microphone (close/mute mic)
        if any(k in low for k in ("mikrofonu kapat", "mic kapat", "mikrofon kapat", "mute mic")):
            if self.voice_handle is not None:
                self.toggle_voice()
                return "Mikrofon kapatildi."
            return "Mikrofon zaten kapali."

        # 0b. Direct Terminal fast-path when locked onto CMD/PowerShell OR user says "terminalden / cmd'den"
        pt_low = (self.pinned_target_title or "").translate(tr_map).lower()
        pinned_is_term = any(k in pt_low for k in ("komut", "cmd", "powershell", "terminal", "bash"))
        asked_term = any(k in low for k in ("terminalden", "terminalde", "cmd den", "cmdden", "komut istemi"))
        if pinned_is_term or asked_term:
            term_rules = [
                (("bilgisayarimin ad", "bilgisayar ad", "pc ad", "cihaz ad", "hostname"), "hostname"),
                (("ip ogren", "ip adres", "ipconfig", "ip goster", "ip bul"), "ipconfig"),
                (("mac adres", "getmac"), "getmac"),
                (("windows surum", "isletim sistemi surum", "winver"), "ver"),
                (("google ping", "ping at", "internet test"), "ping google.com"),
                (("dosyalari listele", "klasorleri listele", "dir"), "dir"),
                (("ekrani temizle", "temizle", "cls"), "cls"),
                (("sistem bilgisi", "systeminfo"), "systeminfo"),
                (("ag baglanti", "portlari goster", "netstat"), "netstat -ano"),
                (("kullanici adi", "whoami"), "whoami"),
                (("calisan program", "gorev listesi", "tasklist"), "tasklist"),
                (("tarih", "saat"), "date /t && time /t"),
            ]
            for triggers, cmd_str in term_rules:
                if any(tr_k in low for tr_k in triggers):
                    target_t = self.pinned_target_title if pinned_is_term else "Komut"
                    threading.Thread(
                        target=_safe(lambda c=cmd_str, t=target_t: win_tools.write_in_app(c, app_title=t, press_enter=True)),
                        daemon=True,
                    ).start()
                    return f"Terminale '{cmd_str}' yazilip calistirildi."

        # 1. Stop running macro
        if self.macro_running_name and any(k in low for k in ("durdur", "dur ", "bitir", "kapat", "kes")):
            if any(k in low for k in ("kaydir", "makro", "reels", "tiktok", "shorts", "dongu")) or low in ("dur", "durdur", "tamam dur"):
                self.stop_macro()
                return "Otomatik kaydirma durduruldu."

        # 2. Match any user-saved workflow/macro by name
        saved = _safe(memory_db.list_workflows)() or []
        wants_run = any(k in low for k in ("yap", "calistir", "baslat", "oynat", "dongu", "kaydir", "tekrarla"))
        wants_loop = any(k in low for k in ("dongu", "surekli", "otomatik", "kaydir", "tekrarla"))
        if wants_run:
            for wf_name, _cnt in saved:
                wf_norm = wf_name.translate(tr_map).lower().replace("_", " ")
                words = [w for w in wf_norm.split() if len(w) >= 3]
                if wf_norm in low or (words and all(w in low for w in words)):
                    self.play_macro(wf_name, loop=wants_loop)
                    return f"{wf_name} makrosu baslatildi. Durdurmak icin ESC'ye bas veya durdur de."

        # 3. Universal Reels / TikTok / Shorts / Auto-Scroll on ANY active app
        if any(k in low for k in ("reels kaydir", "tiktok kaydir", "shorts kaydir", "otomatik kaydir", "surekli kaydir", "asagi kaydir")):
            m = re.search(r"(\d+)\s*(?:sn|saniye)", low)
            sec = float(m.group(1)) if m else 5.0
            sec = max(1.0, min(30.0, sec))
            self.start_universal_scroll(sec)
            return f"Aktif uygulamada her {int(sec)} saniyede bir kaydirma baslatildi. Durdurmak icin ESC veya durdur de."

        return None

    def submit_prompt(self, text, open_chat):
        clean = text.strip()
        if not clean:
            return
        # Instant macro fast-path (works even without waiting for LLM!)
        macro_reply = self._try_macro_voice_command(clean)
        if macro_reply is not None:
            self.chat_items.append(("user", clean))
            self.chat_items.append(("assistant", macro_reply))
            self.chat_stick = True
            if self.voice_handle or self.cfg.voice_auto_speak:
                self.is_speaking = True
                self.mood, self.status_text = "speaking", i18n.t(self.cfg.language, "speaking")
                if self.voice_handle:
                    self.voice_handle.set_paused(True)
                voice_engine.speak_async(macro_reply, self.cfg.voice_gender, self.voice_q, lang=self.cfg.language)
            return
        if self.agent_running:
            return
        if open_chat and self.view != CHAT:
            self.set_view(CHAT)
        self.chat_items.append(("user", clean))
        self.chat_stick = True
        self.agent_running = True
        if self.live_handle:
            self.live_handle.set_paused(True)
        if self.voice_handle:
            self.voice_handle.set_paused(True)
        live_ctx = self.live_handle.timeline_text() if self.live_handle else ""
        if self.pinned_target_title:
            tl = self.pinned_target_title.lower()
            if any(k in tl for k in ("visual studio code", "vscode", "cursor", "pycharm", "notepad", "sublime")):
                hint = (f"ODAKLANILAN KOD EDITORU: {self.pinned_target_title}. "
                        "Kullanici kod veya yazi istediginde ASLA sadece sohbete yazma; "
                        f"mutlaka write_in_app aracini app_title='{self.pinned_target_title}' ile cagirip kodu dogrudan editorun icine yaz!")
            elif any(k in tl for k in ("komut", "powershell", "cmd", "terminal", "bash")):
                hint = (f"ODAKLANILAN TERMINAL: {self.pinned_target_title}. "
                        f"Kullanici bir bilgi veya komut istediginde ASLA sadece sohbete yazma; "
                        f"mutlaka write_in_app (text='<komut>', app_title='{self.pinned_target_title}', press_enter=true) ile dogrudan terminale yazip calistir!")
            else:
                hint = (f"ODAKLANILAN UYGULAMA PENCERESI: {self.pinned_target_title}. "
                        f"Metin veya islem istediginde write_in_app (app_title='{self.pinned_target_title}') veya uygun araci kullan.")
            live_ctx = f"{hint}\n{live_ctx}".strip()
        cfg, hist, tx = self.cfg, list(self.history), self.agent_q
        hq = queue.Queue()
        self.history_q = hq

        def work():
            try:
                nh = lm_client.run_agent_turn(cfg, hist, clean, live_ctx, tx)
            except Exception as ex:
                tx.put(lm_client.AgentEvent.Reply(f"Hata: {ex}"))
                tx.put(lm_client.AgentEvent.Finished())
                nh = hist
            hq.put(nh)

        threading.Thread(target=work, daemon=True).start()

    def _send_prompt(self):
        text = self.prompt_edit.text()
        if text.strip():
            self.prompt_edit.clear()
            self.submit_prompt(text, True)

    def toggle_live(self):
        if self.live_handle:
            self.live_handle.stop()
            self.live_handle = None
            self.mood, self.status_text = "idle", "Hazir"
        else:
            self.live_handle = LiveWatcherHandle.start(self.cfg)
            self.mood, self.status_text = "watching", "Canli Izliyor"

    def toggle_voice(self):
        if self.voice_handle:
            self.voice_handle.stop()
            self.voice_handle = None
            self.mood = "watching" if self.live_handle else "idle"
            self.status_text = "Canli Izliyor" if self.live_handle else "Hazir"
        else:
            self.voice_handle = ContinuousMicHandle.start(self.cfg.mic_device_name, self.voice_q, lang=self.cfg.language)
            self.mood, self.status_text = "listening", i18n.t(self.cfg.language, "listening")

    def toggle_hub(self):
        if self.hub.isVisible():
            self.hub.hide()
        else:
            self.hub.show()
            self.hub.raise_()

    def open_app(self, name, label):
        self.show_toast("Kitsu", f"{label} aciliyor...", 2)
        threading.Thread(target=_safe(lambda: win_tools.execute_tool("open_app", {"app_name": name})), daemon=True).start()

    def open_url(self, url, label):
        self.show_toast("Kitsu", f"{label} aciliyor...", 2)
        threading.Thread(target=_safe(lambda: win_tools.shell_open(url)), daemon=True).start()

    def poll_workflow_mouse(self):
        if not self.recording_wf:
            return
        u32 = ctypes.windll.user32
        l_down = (u32.GetAsyncKeyState(0x01) & 0x8000) != 0
        r_down = (u32.GetAsyncKeyState(0x02) & 0x8000) != 0
        btn = None
        if l_down and not self.prev_l:
            btn = "left"
        elif r_down and not self.prev_r:
            btn = "right"
        self.prev_l, self.prev_r = l_down, r_down
        if btn:
            class PT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            pt = PT()
            u32.GetCursorPos(ctypes.byref(pt))
            if pt.y < 60:
                return
            now = time.monotonic()
            delay = min(3.0, max(0.2, now - self.last_click_ts))
            self.last_click_ts = now
            self.recorded_steps.append(WorkflowStep(x_px=pt.x, y_px=pt.y, button=btn,
                                                    window_title=win_tools.active_window_title(), delay_sec=delay))

    def toggle_record(self):
        if self.macro_recorder.active:
            steps = self.macro_recorder.stop()
            self.recording_wf = False
            if steps:
                name = self.wf_edit.text().strip() or f"makro_{len(steps)}"
                memory_db.save_workflow(name, steps)
                self.wf_edit.clear()
                self.saved_workflows = _safe(memory_db.list_workflows)() or []
                self.status_text = f"Kaydedildi: {name}"
        else:
            self.stop_macro()
            self.recording_wf = True
            self.macro_recorder.start()
            self.status_text = "Makro Kaydediyor..."

    def add_reels_preset(self):
        sw, sh = win_tools.screen_size()
        steps = [
            WorkflowStep(int(sw * 0.5), int(sh * 0.5), "scroll_down", "TikTok / Reels", 5.0, -5),
        ]
        memory_db.save_workflow("tiktok_reels", steps)
        self.saved_workflows = _safe(memory_db.list_workflows)() or []
        self.status_text = "Hazir: tiktok_reels"

    def play_macro(self, name: str, loop: bool = False):
        self.stop_macro()
        got = memory_db.get_workflow(name)
        if not got:
            return
        real_name, steps = got
        self.macro_stop_ev.clear()
        self.macro_running_name = real_name
        self.status_text = f"{'Dongu' if loop else 'Oynat'}: {real_name}"

        def _run():
            try:
                win_tools.replay_workflow_steps(steps, repeat=(0 if loop else 1), stop_event=self.macro_stop_ev)
            finally:
                self.macro_running_name = ""
                if not self.agent_running and not self.is_speaking:
                    self.status_text = "Dinliyor" if self.voice_handle else "Hazir"

        threading.Thread(target=_run, daemon=True).start()

    def stop_macro(self):
        self.macro_stop_ev.set()
        self.macro_running_name = ""

    def delete_macro(self, name: str):
        if self.macro_running_name == name:
            self.stop_macro()
        memory_db.delete_workflow(name)
        self.saved_workflows = _safe(memory_db.list_workflows)() or []

    def restart_process(self):
        root = Path(__file__).resolve().parent.parent
        try:
            subprocess.Popen([sys.executable, "-m", "kitsu"], cwd=str(root), creationflags=CREATE_NO_WINDOW | 0x00000008)
        except Exception:
            return
        os._exit(0)

    # ----- tick
    def _drain(self):
        while True:
            try:
                ev = self.agent_q.get_nowait()
            except queue.Empty:
                break
            k, pl = ev.kind, ev.payload
            if k == "State":
                self.mood, self.status_text = pl[0], pl[1]
            elif k == "StepProgress":
                self.step_progress = (int(pl[0]), int(pl[1]), str(pl[2]))
            elif k == "ClickMarker":
                self.click_marker.trigger(int(pl[0]), int(pl[1]), str(pl[2]))
            elif k == "ApprovalRequest":
                self.pending_approval = (str(pl[0]), str(pl[1]), str(pl[2]))
                if self.view == COLLAPSED:
                    self.set_view(HOME)
            elif k == "ToolLog":
                self.chat_items.append(("tool", f"[OK] {pl[0]}: {str(pl[1])[:120]}"))
            elif k == "Reply":
                msg = pl[0]
                self.chat_items.append(("assistant", msg))
                if self.view != CHAT:
                    self.show_toast("Kitsu", msg, 2)
                if self.voice_handle or self.cfg.voice_auto_speak:
                    self.is_speaking = True
                    self.mood, self.status_text = "speaking", i18n.t(self.cfg.language, "speaking")
                    if self.voice_handle:
                        self.voice_handle.set_paused(True)
                    voice_engine.speak_async(msg, self.cfg.voice_gender, self.voice_q, lang=self.cfg.language)
            elif k == "Finished":
                self.agent_running = False
                self.step_progress = (0, 0, "")
                self.pending_approval = None
                if self.history_q is not None:
                    try:
                        self.history = self.history_q.get_nowait()
                    except queue.Empty:
                        pass
                    self.history_q = None
                if self.live_handle:
                    self.live_handle.set_paused(False)
                if not self.is_speaking:
                    self._idle_state(resume_voice=True)
        while True:
            try:
                ev = self.voice_q.get_nowait()
            except queue.Empty:
                break
            k, pl = ev.kind, ev.payload
            if k == "Status":
                if not self.agent_running and not self.is_speaking:
                    self.status_text = pl[0]
            elif k == "Transcript":
                heard = str(pl[0]).strip()
                if heard:
                    if self.view != CHAT:
                        self.show_toast("Duydum", heard, 2)
                    if not self.agent_running:
                        self.submit_prompt(heard, self.view == CHAT)
                    elif self.voice_handle:
                        self.voice_handle.set_paused(False)
                elif self.voice_handle:
                    self.voice_handle.set_paused(False)
            elif k == "SpeakingDone":
                self.is_speaking = False
                if self.voice_handle:
                    if not self.agent_running:
                        self.voice_handle.set_paused(False)
                        self.mood, self.status_text = "listening", "Dinliyor"
                else:
                    self._idle_state(resume_voice=False)
        while hasattr(self, "_sched_q"):
            try:
                due = self._sched_q.get_nowait()
            except queue.Empty:
                break
            pr = str(due.get("prompt", "")).strip()
            lbl = str(due.get("label", "Hatirlatici")).strip()
            if pr and not self.agent_running:
                self.submit_prompt(pr, False)
            elif lbl:
                self.chat_items.append(("assistant", f"Hatirlatici: {lbl}"))

    def _idle_state(self, resume_voice):
        if self.voice_handle and resume_voice:
            self.voice_handle.set_paused(False)
            self.mood, self.status_text = "listening", "Dinliyor"
        elif self.live_handle:
            self.mood, self.status_text = "watching", "Canli Izliyor"
        else:
            self.mood, self.status_text = "idle", "Hazir"

    def _live_poll(self):
        lh = self.live_handle
        if not lh:
            return
        with lh.lock:
            prev, lh.latest_preview = lh.latest_preview, None
            tmsg, lh.latest_toast = lh.latest_toast, None
        if prev is not None:
            self.live_window_title = prev.active_window
            img = QImage(bytes(prev.rgba), prev.width, prev.height, prev.width * 4, QImage.Format_RGBA8888)
            self.live_pix = QPixmap.fromImage(img.copy())
        if tmsg:
            entry = f"[Canli] {tmsg}"
            if not (self.chat_items and self.chat_items[-1][1] == entry):
                self.chat_items.append(("live", entry))
                if len(self.chat_items) > 120:
                    self.chat_items.pop(0)

    def _set_timer_interval(self, ms: int):
        if self._timer_ms != ms:
            self._timer_ms = ms
            self.timer.setInterval(ms)

    def tick(self):
        now = time.monotonic()
        self.phase = now - self.start_time
        self.blink_timer = smooth_blink(self.phase)

        self._drain()
        self._live_poll()
        self.poll_workflow_mouse()

        if self.update_ready.is_set() and not self.agent_running:
            self.restart_process()

        if now - self.last_db_poll >= 15:
            self.indexed_app_count = _safe(memory_db.count_installed_apps)() or self.indexed_app_count
            self.last_db_poll = now

        if self.toast_active and now >= self.toast_until:
            self.toast_active = False
            self.toast.hide()

        # Keep fiery orange frame + top Fox badge synced around the pinned target application window
        if self.pinned_target_hwnd:
            alive = self.target_frame.sync_to_hwnd(self.pinned_target_hwnd, self.phase, self.blink_timer, self.mood)
            if not alive:
                self.pinned_target_hwnd = 0
                self.pinned_target_title = ""
        elif self.target_frame.isVisible():
            self.target_frame.hide()

        if self.hub.isVisible():
            self.hub.refresh()

        # Near-zero CPU when hidden in system tray
        if not self.isVisible():
            self._set_timer_interval(150)
            return

        if not self.affinity_applied:
            self.affinity_applied = apply_affinity(self)
        animating = abs(self.target_w - self.anim_w) > 0.5 or abs(self.target_h - self.anim_h) > 0.5
        self.tick_notch_animation()

        pos = QCursor.pos()
        px, py = pos.x(), pos.y()
        tex = max(-3.2, min(3.2, ((px / self.sw) - 0.5) * 5.2))
        tey = max(-2.0, min(2.2, ((py / self.sh) - 0.14) * 3.0))
        self.eye_x += (tex - self.eye_x) * 0.14
        self.eye_y += (tey - self.eye_y) * 0.14

        nl = float(self._clamped_x(self.anim_w))
        nr = nl + self.anim_w
        in_notch = (nl - 14 <= px <= nr + 14) and py <= self.anim_h + 16
        if in_notch or self._dragging:
            self.last_hover_ts = now
            if self.view == COLLAPSED and not self._dragging:
                self.set_view(HOME)
        elif (self.view == HOME and not self.agent_running and not self.is_speaking
              and now > self.last_hover_ts and now - self.last_hover_ts >= 0.85):
            self.set_view(COLLAPSED)

        self._set_timer_interval(33)
        self._layout_children()
        self.update()

    def _layout_children(self):
        w, h = self.width(), self.height()
        key = (self.view, self.live_subtab, w, h)
        if key == self._last_layout_key:
            return
        self._last_layout_key = key
        show_chat = self.view == CHAT
        show_wf = self.view == LIVE and self.live_subtab == "macro"
        self.prompt_edit.setVisible(show_chat)
        self.send_btn.setVisible(show_chat)
        self.wf_edit.setVisible(show_wf)
        if show_chat:
            iw = w - 44
            y = h - 6 - 12 - 28
            self.prompt_edit.setGeometry(22, y, int(iw - 78), 28)
            self.send_btn.setGeometry(int(22 + iw - 70), y, 70, 28)
        if show_wf:
            self.wf_edit.setPlaceholderText("Makro adi (orn: tiktok_reels)")
            self.wf_edit.setGeometry(24, 84, 190, 26)

    # ----- mouse
    def hit(self, rect, cb):
        self.hits.append((rect, cb))

    def hovered(self, rect):
        return self.mouse is not None and rect.contains(self.mouse)

    def _find(self, pos):
        for rect, cb in reversed(self.hits):
            if rect.contains(pos):
                return rect, cb
        return None

    def _window_at_point(self, gx: int, gy: int):
        skip = {"kitsu", "kitsu - ayarlar", "kitsutoast", "kitsudrop", "kitsutargetframe", "program manager", "windows input experience"}
        for w in win_tools.enum_windows():
            tl = w.title.strip().lower()
            if tl in skip or tl.startswith("kitsu"):
                continue
            l, t, r, b = w.rect
            if (r - l) >= 120 and (b - t) >= 120 and l <= gx <= r and t <= gy <= b:
                return w
        return None

    def mouseMoveEvent(self, e):
        self.mouse = e.position()
        if self._drag_origin is not None:
            gp = e.globalPosition()
            dx = gp.x() - self._drag_origin.x()
            dy = gp.y() - self._drag_origin.y()
            # Dragging downward (> 42px) detaches a glowing Fox orb to drop onto any app window!
            if not self._fox_drop_dragging and dy >= 42.0:
                self._fox_drop_dragging = True
                self._dragging = False
                self.pressed = None
            if self._fox_drop_dragging:
                tw = self._window_at_point(int(gp.x()), int(gp.y()))
                self._drop_target_win = tw
                lbl = f"Odak: {tw.title}" if tw else "Bir pencereye birak..."
                self.drop_overlay.update_pos(gp.x(), gp.y(), lbl, self.phase)
                return
            if not self._dragging and abs(dx) >= 6.0:
                self._dragging = True
                self.pressed = None
            if self._dragging:
                hw = self.anim_w * 0.5
                self.anchor_cx = max(hw, min(self.sw - hw, self._drag_start_cx + dx))
                self.move(self._clamped_x(self.anim_w), 0)

    def leaveEvent(self, e):
        if not self._dragging and not self._fox_drop_dragging:
            self.mouse = None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.pressed = self._find(e.position())
            self._drag_origin = e.globalPosition()
            self._drag_start_cx = self.anchor_cx
            self._dragging = False
            self._fox_drop_dragging = False
            self._drop_target_win = None

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            if self._fox_drop_dragging:
                self.drop_overlay.hide()
                tw = self._drop_target_win
                self._fox_drop_dragging = False
                self._drop_target_win = None
                if tw is not None:
                    self.pinned_target_hwnd = tw.hwnd
                    self.pinned_target_title = tw.title
                    tl = tw.title.lower()
                    if "visual studio code" in tl or "vscode" in tl:
                        app_short = "VS Code"
                        greet = "VS Code algilandi ve odaklandim. Ne kodu yazmami istersin?"
                    elif "cursor" in tl:
                        app_short = "Cursor"
                        greet = "Cursor editoru algilandi. Hangi kodu yazayim?"
                    elif any(k in tl for k in ("komut", "powershell", "cmd", "terminal", "bash")):
                        app_short = "Terminal"
                        greet = "Terminal algilandi. Hangi komutu calistirayim?"
                    else:
                        app_short = tw.title[:18]
                        greet = f"{app_short} algilandi ve odaklandim. Bu ekranda ne yapmami istersin?"
                    self.status_text = f"Odak: {app_short}"
                    threading.Thread(
                        target=_safe(lambda: win_tools.execute_tool("window_action", {"title": tw.title, "action": "focus"})),
                        daemon=True,
                    ).start()
                    if self.live_handle is None:
                        self.toggle_live()
                    self.chat_items.append(("assistant", greet))
                    self.chat_stick = True
                    if self.voice_handle or self.cfg.voice_auto_speak:
                        self.is_speaking = True
                        self.mood, self.status_text = "speaking", i18n.t(self.cfg.language, "speaking")
                        if self.voice_handle:
                            self.voice_handle.set_paused(True)
                        voice_engine.speak_async(greet, "fox", self.voice_q, lang=self.cfg.language)
                else:
                    self.pinned_target_hwnd = 0
                    self.pinned_target_title = ""
            elif self._dragging:
                self.cfg.notch_cx = round(self.anchor_cx / max(self.sw, 1), 4)
                self.cfg.save()
            elif self.pressed:
                f = self._find(e.position())
                if f and f[0] == self.pressed[0]:
                    cb = f[1]
                    QTimer.singleShot(0, cb)
        self.pressed = None
        self._drag_origin = None
        self._drag_start_cx = None
        self._dragging = False

    def wheelEvent(self, e):
        dy = e.angleDelta().y() / 120.0 * 36.0
        if self.view == CHAT:
            self.chat_scroll -= dy
            self.chat_stick = False
        elif self.view == LIVE and self.live_show_preview:
            self.obs_scroll = max(0.0, self.obs_scroll - dy)

    # ----- painting
    def paintEvent(self, e):
        self.hits = []
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = float(self.width()), float(self.height())
        rad = min(22.0, h * 0.48)
        path = QPainterPath()
        path.moveTo(0, 0)
        path.lineTo(w, 0)
        path.lineTo(w, h - rad)
        path.arcTo(QRectF(w - 2 * rad, h - 2 * rad, 2 * rad, 2 * rad), 0, -90)
        path.lineTo(rad, h)
        path.arcTo(QRectF(0, h - 2 * rad, 2 * rad, 2 * rad), 270, -90)
        path.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(BG_PURE_BLACK)
        p.drawPath(path)

        # Flowing fiery Fox-Flame animated border (active on both collapsed & expanded notch!)
        ins = 1.6
        irad = max(2.0, rad - ins)
        bpath = QPainterPath()
        bpath.moveTo(ins, 0.0)
        bpath.lineTo(ins, h - ins - irad)
        bpath.arcTo(QRectF(ins, h - ins - 2 * irad, 2 * irad, 2 * irad), 180, 90)
        bpath.lineTo(w - ins - irad, h - ins)
        bpath.arcTo(QRectF(w - ins - 2 * irad, h - ins - 2 * irad, 2 * irad, 2 * irad), 270, 90)
        bpath.lineTo(w - ins, 0.0)

        t = self.phase
        flicker = 0.86 + 0.14 * (0.6 * math.sin(t * 7.2) + 0.4 * math.cos(t * 11.4))
        angle1 = (t * 105.0) % 360.0
        angle2 = (-t * 68.0) % 360.0

        # Outer warm crimson-to-gold flame glow (counter-flowing for living fire feel)
        flame_glow = QConicalGradient(QPointF(w * 0.5, h * 0.5), angle2)
        a_hi = int(128 * flicker)
        a_mid = int(78 * flicker)
        a_lo = int(38 * flicker)
        flame_glow.setColorAt(0.00, C(255, 198, 86, a_hi))
        flame_glow.setColorAt(0.18, C(255, 92, 24, a_mid))
        flame_glow.setColorAt(0.40, C(196, 36, 12, a_lo))
        flame_glow.setColorAt(0.62, C(255, 138, 38, a_hi))
        flame_glow.setColorAt(0.84, C(184, 34, 10, a_lo))
        flame_glow.setColorAt(1.00, C(255, 198, 86, a_hi))

        # Crisp molten flame core stroke
        flame_core = QConicalGradient(QPointF(w * 0.5, h * 0.5), angle1)
        flame_core.setColorAt(0.00, C(255, 228, 138, 255))
        flame_core.setColorAt(0.14, C(255, 122, 32, 250))
        flame_core.setColorAt(0.32, C(214, 48, 16, 175))
        flame_core.setColorAt(0.50, C(255, 178, 68, 248))
        flame_core.setColorAt(0.68, C(238, 74, 20, 225))
        flame_core.setColorAt(0.85, C(168, 34, 12, 135))
        flame_core.setColorAt(1.00, C(255, 228, 138, 255))

        p.save()
        p.setClipPath(path)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(flame_glow), 6.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(bpath)
        wave_w = 2.45 + 0.50 * math.sin(t * 4.5) * flicker
        p.setPen(QPen(QBrush(flame_core), wave_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(bpath)
        p.restore()

        if self.view == COLLAPSED:
            self._paint_collapsed(p, w, h)
            return
        self._paint_bar(p, w)
        if self.view == HOME:
            self._paint_home(p, w, h)
        else:
            self._paint_stage_views(p, w, h)
        if self.pending_approval is not None:
            self._paint_approval_card(p, w, h)

    def _toggle_agent_pause(self):
        from kitsu import gui_agent
        if gui_agent.ACTIVE_CONTROLLER.is_paused:
            gui_agent.ACTIVE_CONTROLLER.resume()
            self.status_text = "Devam ediyor..."
        else:
            gui_agent.ACTIVE_CONTROLLER.pause()
            self.status_text = "Duraklatildi"

    def _stop_agent_now(self):
        from kitsu import gui_agent
        gui_agent.ACTIVE_CONTROLLER.stop()
        self.pending_approval = None
        self.step_progress = (0, 0, "")
        self.status_text = "Durduruluyor..."

    def _resolve_approval(self, ok: bool):
        from kitsu import gui_agent
        pa = self.pending_approval
        self.pending_approval = None
        if pa is not None:
            gui_agent.ACTIVE_CONTROLLER.resolve_approval(pa[0], ok)

    def _paint_approval_card(self, p, w, h):
        req_id, title, detail = self.pending_approval
        _ = req_id
        card = QRectF(18, 48, w - 36, min(132.0, h - 58))
        rrect(p, card, 14.0, fill=C(16, 11, 9, 248), stroke=ACCENT_FOX, width=1.8)
        draw_text(p, card.left() + 14, card.top() + 20, title, 12.5, ACCENT_FOX)
        elided = QFontMetricsF(font_px(11.0)).elidedText(detail, Qt.ElideRight, card.width() - 28)
        draw_text(p, card.left() + 14, card.top() + 44, elided, 11.0, TEXT_WHITE)
        bw, bh = 104.0, 28.0
        by = card.bottom() - bh - 12
        ok_r = QRectF(card.right() - bw * 2 - 22, by, bw, bh)
        no_r = QRectF(card.right() - bw - 12, by, bw, bh)
        rrect(p, ok_r, 8.0, fill=C(26, 94, 58) if self.hovered(ok_r) else C(20, 74, 46), stroke=ACCENT_MINT, width=1.2)
        draw_text(p, ok_r.center().x(), ok_r.center().y(), "Onayla", 11.0, TEXT_WHITE, "c")
        self.hit(ok_r, lambda: self._resolve_approval(True))
        rrect(p, no_r, 8.0, fill=C(120, 32, 32) if self.hovered(no_r) else C(88, 24, 24), stroke=ACCENT_CRIMSON, width=1.2)
        draw_text(p, no_r.center().x(), no_r.center().y(), "Reddet", 11.0, TEXT_WHITE, "c")
        self.hit(no_r, lambda: self._resolve_approval(False))

    def _icon(self, p, x, y, kind, active, active_col, cb):
        r = QRectF(x, y, 34, 26)
        paint_icon(p, r, kind, active, active_col, self.hovered(r))
        self.hit(r, cb)

    def _mic_state_color(self):
        """Green = actively listening, Yellow = waiting/processing/speaking, Red = muted/off."""
        if self.voice_handle is None:
            return ACCENT_CRIMSON
        if self.agent_running or self.is_speaking or "Anlasil" in self.status_text or "Dusun" in self.status_text:
            return ACCENT_YELLOW
        return ACCENT_MINT

    def _toggle_auto_speak(self):
        self.cfg.voice_auto_speak = not self.cfg.voice_auto_speak
        self.cfg.save()
        if hasattr(self, "hub") and hasattr(self.hub, "t_speak"):
            self.hub.t_speak.set_value(self.cfg.voice_auto_speak)

    def _paint_collapsed(self, p, w, h):
        cy = h / 2
        r = QRectF(12, cy - 12, 26, 24)
        paint_kitsu_character(p, r.center(), 0.34, self.phase, self.blink_timer, self.eye_x, self.eye_y, self.mood, False, False)
        mic_col = self._mic_state_color()
        ex = w - 10 - 34
        mic_x = ex - 6 - 34
        # Live listening indicator dot next to Kitsu label
        circle(p, QPointF(45, cy), 3.3, mic_col)
        short_st = self.status_text.replace("Konusma algilandi...", "Algilandi...").replace("Mikrofon acik (Dinliyor...)", "Dinliyor")
        label = f"Kitsu  {short_st}"
        max_tw = max(40.0, mic_x - 60.0)
        elided = QFontMetricsF(font_px(11.5)).elidedText(label, Qt.ElideRight, max_tw)
        p.save()
        p.setClipRect(QRectF(53, 0, max_tw + 2, h))
        draw_text(p, 53, cy, elided, 11.5, TEXT_WHITE)
        p.restore()
        self.hit(QRectF(10, 0, mic_x - 14, h), lambda: self.set_view(HOME))
        self._icon(p, ex, cy - 13, "expand", False, TEXT_WHITE, lambda: self.set_view(HOME))
        self._icon(p, mic_x, cy - 13, "mic", True, mic_col, self.toggle_voice)

    def _toggle_view(self, v):
        self.set_view(COLLAPSED if self.view == v else v)

    def _paint_bar(self, p, w):
        y = 6
        self._icon(p, 10, y, "home", self.view == HOME, ACCENT_FOX, lambda: self._toggle_view(HOME))
        self._icon(p, 52, y, "chat", self.view == CHAT, ACCENT_FOX, lambda: self._toggle_view(CHAT))
        live_on = self.live_handle is not None
        self._icon(p, 94, y, "live", self.view == LIVE or live_on, ACCENT_CYAN if live_on else ACCENT_FOX,
                   lambda: self._toggle_view(LIVE))
        # Mic button right next to '+': Green (listening), Yellow (waiting/processing), Red (off)
        mic_col = self._mic_state_color()
        self._icon(p, 136, y, "mic", True, mic_col, self.toggle_voice)
        # Live pulsing status dot beside Mic icon
        dot_alpha = int(170 + 85 * abs(math.sin(self.phase * 3.0))) if mic_col == ACCENT_MINT else 235
        circle(p, QPointF(177, y + 13), 3.2, C(mic_col.red(), mic_col.green(), mic_col.blue(), dot_alpha))

        self._icon(p, w - 10 - 34, y, "tray", False, TEXT_WHITE, self.hide_to_tray)
        self._icon(p, w - 10 - 74, y, "collapse", False, TEXT_WHITE, lambda: self.set_view(COLLAPSED))
        spk_on = bool(self.cfg.voice_auto_speak)
        self._icon(p, w - 10 - 114, y, "voice", spk_on, ACCENT_FOX if spk_on else TEXT_DIM, self._toggle_auto_speak)
        self._icon(p, w - 10 - 154, y, "settings", self.hub.isVisible(), ACCENT_FOX, self.toggle_hub)
        if self.agent_running:
            from kitsu import gui_agent
            paused = gui_agent.ACTIVE_CONTROLLER.is_paused
            st_cur, st_tot, _st_lbl = self.step_progress
            cx = w * 0.5
            badge_txt = f"Adim {st_cur}/{st_tot}" if st_tot > 0 else "Calisiyor"
            pr = QRectF(cx - 106, y + 3, 72, 20)
            br = QRectF(cx - 28, y + 3, 62, 20)
            sr = QRectF(cx + 40, y + 3, 64, 20)
            rrect(p, pr, 9.0, fill=C(28, 20, 16), stroke=C(255, 138, 42, 120), width=1.0)
            draw_text(p, pr.center().x(), pr.center().y(), badge_txt, 9.5, ACCENT_FOX, "c")
            rrect(p, br, 9.0, fill=C(46, 36, 18) if self.hovered(br) else C(30, 24, 16), stroke=ACCENT_YELLOW, width=1.0)
            draw_text(p, br.center().x(), br.center().y(), "Devam" if paused else "Duraklat", 9.5, ACCENT_YELLOW, "c")
            self.hit(br, self._toggle_agent_pause)
            rrect(p, sr, 9.0, fill=C(92, 26, 26) if self.hovered(sr) else C(58, 20, 20), stroke=ACCENT_CRIMSON, width=1.0)
            draw_text(p, sr.center().x(), sr.center().y(), "Durdur", 9.5, TEXT_WHITE, "c")
            self.hit(sr, self._stop_agent_now)
        else:
            circle(p, QPointF(w / 2, y + 13), 3.2, C(34, 24, 20))

    def _stage_rect(self, w, h):
        return QRectF(10, 44, w - 20, h - 6 - 44)

    def _paint_home(self, p, w, h):
        stage = self._stage_rect(w, h)
        if not self.home_split_mode:
            rrect(p, stage, 16.0, fill=BG_STAGE, stroke=BORDER_HAIRLINE)
            clip = QPainterPath()
            clip.addRoundedRect(stage.adjusted(0.5, 0.5, -0.5, -0.5), 15.5, 15.5)
            r = stage.adjusted(10, 10, -10, -10)
            hov = self.hovered(r)
            self.hit(r, lambda: self.set_view(CHAT))
            p.save()
            p.setClipPath(clip)
            paint_kitsu_character(p, QPointF(r.center().x(), r.center().y()), 1.16, self.phase, self.blink_timer,
                                 self.eye_x, self.eye_y, self.mood, True, hov)
            if hov:
                pill = QRectF(r.right() - 56, r.bottom() - 20, 52, 18)
                rrect(p, pill, 9.0, fill=BG_PILL_ACTIVE if self.hovered(pill) else C(22, 23, 28))
                draw_text(p, pill.center().x(), pill.center().y(), "Panel", 10, TEXT_DIM, "c")
                self.hit(pill, self._to_split)
            p.restore()
            return

        gap = 8.0
        availw = stage.width()
        left_w = math.floor((availw - gap) * 0.51)
        right_w = math.floor(availw - gap - left_w)
        card_h = max(stage.height(), 132.0)
        lr = QRectF(stage.left(), stage.top(), left_w, card_h)
        rr = QRectF(stage.left() + left_w + gap, stage.top(), right_w, card_h)
        rrect(p, lr, 16.0, fill=BG_STAGE, stroke=BORDER_HAIRLINE)
        rrect(p, rr, 16.0, fill=BG_STAGE, stroke=BORDER_HAIRLINE)

        lclip = QPainterPath()
        lclip.addRoundedRect(lr.adjusted(0.5, 0.5, -0.5, -0.5), 15.5, 15.5)
        hero = {"listening": ACCENT_CRIMSON, "speaking": ACCENT_MINT, "watching": ACCENT_CYAN,
                "thinking": C(250, 204, 21), "acting": C(250, 204, 21)}.get(self.mood, ACCENT_FOX)
        mr = QRectF(lr.left() + 12, lr.top() + 10, 78, card_h - 24)
        float_y = math.sin(self.phase * 1.6) * 2.8
        talk_b = -abs(math.sin(self.phase * 6.0)) * 2.2 if self.mood == "speaking" else 0.0
        p.save()
        p.setClipPath(lclip)
        paint_kitsu_colored(p, QPointF(mr.center().x(), mr.center().y() + float_y + talk_b), 1.16, hero,
                           self.hovered(mr) or self.mood == "speaking", True)
        p.restore()
        self.hit(mr, self._to_home_stage)

        tx = mr.right() + 8
        tr = lr.right() - 12
        ty = lr.top() + 10 + 2
        circle(p, QPointF(tx + 3.5, ty + 8), 3.2, hero)
        draw_text(p, tx + 11, ty + 8, "Kitsu", 12.5, TEXT_WHITE)
        draw_text(p, tx + 11 + text_width("Kitsu", 12.5) + 8, ty + 8, self.status_text, 11, TEXT_DIM)
        ty += 22
        L = lambda k: i18n.t(self.cfg.language, k)
        draw_text(p, tx, ty + 12, str(self.indexed_app_count), 21, TEXT_WHITE)
        draw_text(p, tx + text_width(str(self.indexed_app_count), 21) + 6, ty + 16, L("apps_short"), 10, TEXT_DIM)
        ty += 36
        lm = (L("connected"), ACCENT_MINT) if self.lm_connected else (L("offline"), ACCENT_CRIMSON)
        mic = (L("on"), ACCENT_MINT) if self.voice_handle else (L("ready"), TEXT_DIM)
        liv = (L("watching"), ACCENT_CYAN) if self.live_handle else (L("idle_wait"), TEXT_DIM)
        for name, st, col in ((("LM Studio",) + lm), ((L("voice_mode"),) + mic), ((L("live_watch"),) + liv)):
            circle(p, QPointF(tx + 3, ty + 8), 2.5, col)
            draw_text(p, tx + 12, ty + 8, name, 11, TEXT_WHITE)
            draw_text(p, tr, ty + 8, st, 10.5, col, "r")
            ty += 20

        inner_w = right_w - 24
        inner_h = card_h - 20
        pill_gap = 8.0
        pw = math.floor((inner_w - pill_gap) * 0.5)
        ph = 36.0
        y0 = rr.top() + 10 + max(inner_h - (ph * 2 + 10), 0.0) * 0.5
        x0 = rr.left() + 12
        items = [("VS Code", C(245, 246, 250), lambda: self.open_app("vscode", "VS Code")),
                 ("YouTube", C(248, 90, 90), lambda: self.open_url("https://www.youtube.com", "YouTube")),
                 ("Discord", C(245, 166, 35), lambda: self.open_app("discord", "Discord")),
                 ("Spotify", C(124, 107, 245), lambda: self.open_app("spotify", "Spotify"))]
        for i, (label, col, cb) in enumerate(items):
            r = QRectF(x0 + (i % 2) * (pw + pill_gap), y0 + (i // 2) * (ph + 10), pw, ph)
            self._quick_pill(p, r, label, col, cb)

    def _to_split(self):
        self.home_split_mode = True

    def _to_home_stage(self):
        self.home_split_mode = False

    def _quick_pill(self, p, r, label, accent, cb):
        hov = self.hovered(r)
        fill = C(40, 27, 21) if hov else C(22, 17, 15)
        border = C(accent.red(), accent.green(), accent.blue(), 145 if hov else 68)
        rrect(p, r, r.height() * 0.5, fill=fill, stroke=border)
        paint_kitsu_colored(p, QPointF(r.left() + 22, r.center().y() + 1), 0.44, accent, False, False)
        draw_text(p, r.left() + 44 + (r.width() - 50) * 0.5, r.center().y(), label, 12.5, TEXT_WHITE, "c")
        self.hit(r, cb)

    def _small_button(self, p, r, label, cb, selected=None):
        hov = self.hovered(r)
        if selected is True:
            rrect(p, r, 8.0, fill=ACCENT_FOX_DEEP)
        elif hov:
            rrect(p, r, 8.0, fill=BG_PILL_ACTIVE)
        elif selected is None:
            rrect(p, r, 10.0, fill=BG_ROW_CARD, stroke=BORDER_HAIRLINE)
        draw_text(p, r.center().x(), r.center().y(), label, 12, TEXT_WHITE if (selected or selected is None or hov) else TEXT_DIM, "c")
        self.hit(r, cb)

    def _paint_stage_views(self, p, w, h):
        stage = self._stage_rect(w, h)
        rrect(p, stage, 16.0, fill=BG_STAGE, stroke=BORDER_HAIRLINE)
        inner = stage.adjusted(12, 12, -12, -12)
        if self.view == CHAT:
            self._paint_chat(p, inner)
        elif self.view == LIVE:
            self._paint_live(p, inner)

    def _paint_chat(self, p, inner):
        region = QRectF(inner.left(), inner.top(), inner.width(), inner.height() - 42)
        font = font_px(12)
        fm = QFontMetricsF(font)
        tw = region.width() - 20
        layout = []
        total = 0.0
        for role, text in self.chat_items:
            br = fm.boundingRect(QRectF(0, 0, tw, 100000), Qt.TextWordWrap, text)
            bh = br.height() + 14
            layout.append((role, text, total, bh))
            total += bh + 5
        maxscroll = max(0.0, total - region.height())
        if self.chat_stick:
            self.chat_scroll = maxscroll
        self.chat_scroll = max(0.0, min(self.chat_scroll, maxscroll))
        if self.chat_scroll >= maxscroll - 0.5:
            self.chat_stick = True
        p.save()
        p.setClipRect(region)
        for role, text, y, bh in layout:
            bg, col = {"user": (BG_PILL_ACTIVE, TEXT_WHITE), "tool": (C(14, 22, 20), ACCENT_MINT),
                       "live": (C(14, 20, 28), ACCENT_CYAN)}.get(role, (BG_ROW_CARD, TEXT_WHITE))
            r = QRectF(region.left(), region.top() + y - self.chat_scroll, region.width(), bh)
            if r.bottom() < region.top() or r.top() > region.bottom():
                continue
            rrect(p, r, 10.0, fill=bg)
            p.setFont(font)
            p.setPen(col)
            p.drawText(QRectF(r.left() + 10, r.top() + 7, tw, bh - 14), Qt.TextWordWrap | Qt.AlignTop | Qt.AlignLeft, text)
        p.restore()

    def _paint_live(self, p, inner):
        L = lambda k: i18n.t(self.cfg.language, k)
        x0, y = inner.left(), inner.top()
        draw_text(p, x0, y + 9, L("hdr_widgets"), 10.5, TEXT_DIM)
        b3 = QRectF(inner.right() - 62, y - 1, 62, 20)
        b2 = QRectF(b3.left() - 6 - 62, y - 1, 62, 20)
        b1 = QRectF(b2.left() - 6 - 62, y - 1, 62, 20)
        self._small_button(p, b3, L("tab_screen"), lambda: setattr(self, "live_subtab", "preview"), self.live_subtab == "preview")
        self._small_button(p, b2, L("tab_macro"), lambda: (setattr(self, "live_subtab", "macro"), setattr(self, "saved_workflows", _safe(memory_db.list_workflows)() or [])), self.live_subtab == "macro")
        self._small_button(p, b1, L("tab_bento"), lambda: setattr(self, "live_subtab", "bento"), self.live_subtab == "bento")
        y += 26
        if self.live_subtab == "bento":
            self._paint_bento(p, inner, y)
        elif self.live_subtab == "macro":
            self._paint_macro(p, inner, y)
        else:
            self._paint_preview(p, inner, y)

    def _paint_macro(self, p, inner, y):
        L = lambda k: i18n.t(self.cfg.language, k)
        x0 = inner.left()
        rec_lbl = f"{L('rec_stop')} ({self.macro_recorder.step_count()})" if self.macro_recorder.active else L("rec_start")
        rec_r = QRectF(x0 + 198, y, 92, 26)
        self._small_button(p, rec_r, rec_lbl, self.toggle_record, True if self.macro_recorder.active else None)

        pre_r = QRectF(rec_r.right() + 6, y, 122, 26)
        self._small_button(p, pre_r, "+ Reels/TikTok", self.add_reels_preset)

        if self.macro_running_name:
            stp_r = QRectF(pre_r.right() + 6, y, 96, 26)
            self._small_button(p, stp_r, L("stop_esc"), self.stop_macro, True)

        y += 34
        info = L("macro_hint")
        draw_text(p, x0, y + 7, info, 10.8, ACCENT_FOX if (self.macro_recorder.active or self.macro_running_name) else TEXT_DIM)
        y += 22

        if not self.saved_workflows:
            card = QRectF(x0, y, inner.width(), 54)
            rrect(p, card, 12.0, fill=BG_ROW_CARD, stroke=BORDER_HAIRLINE)
            draw_text(p, card.center().x(), card.center().y(), L("macro_empty"), 11.5, TEXT_DIM, "c")
            return

        for name, cnt in self.saved_workflows[:7]:
            row = QRectF(x0, y, inner.width(), 36)
            if row.bottom() > inner.bottom():
                break
            is_run = (self.macro_running_name == name)
            rrect(p, row, 10.0, fill=BG_PILL_ACTIVE if is_run else BG_ROW_CARD, stroke=BORDER_HAIRLINE)
            draw_text(p, row.left() + 12, row.center().y(), f"{name}  ({cnt} {L('steps')})", 12, TEXT_WHITE)
            del_r = QRectF(row.right() - 48, row.top() + 6, 42, 24)
            lop_r = QRectF(del_r.left() - 6 - 62, row.top() + 6, 62, 24)
            ply_r = QRectF(lop_r.left() - 6 - 58, row.top() + 6, 58, 24)
            self._small_button(p, ply_r, L("play"), lambda n=name: self.play_macro(n, False))
            self._small_button(p, lop_r, L("loop"), lambda n=name: self.play_macro(n, True), True if is_run else None)
            self._small_button(p, del_r, L("delete"), lambda n=name: self.delete_macro(n))
            y += 42

    def _paint_bento(self, p, inner, y):
        avail_w = inner.width()
        x0 = inner.left()
        card = QRectF(x0, y, avail_w, 146)
        rrect(p, card, 18.0, fill=C(24, 18, 16), stroke=BORDER_HAIRLINE)
        short = self.cfg.model[:24]
        lv = self.live_handle is not None
        vh = self.voice_handle is not None
        rows = [("LM Studio", short or "Yerel LLM", "her sey yolunda" if self.lm_connected else "kapali",
                 ACCENT_MINT if self.lm_connected else ACCENT_CRIMSON, ACCENT_FOX),
                ("Sesli Asistan", "Whisper + Piper", "dinliyor" if vh else "hazir", ACCENT_MINT if vh else TEXT_DIM, C(96, 62, 46)),
                ("Canli Izleme", "Ekran & Pencere", "izliyor" if lv else "sessiz", ACCENT_CYAN if lv else TEXT_DIM, C(196, 122, 68)),
                ("SQLite Hafiza", f"{self.indexed_app_count} uygulama", "aktif", ACCENT_MINT, C(132, 96, 78))]
        ry = card.top() + 10
        for title, sub, st, sc, sq in rows:
            sr = QRectF(card.left() + 14, ry, 24, 24)
            rrect(p, sr, 7.0, fill=sq)
            paint_kitsu_colored(p, QPointF(sr.center().x(), sr.center().y() + 1), 0.27, PEARL, False, False)
            tx = sr.right() + 12
            draw_text(p, tx, sr.center().y(), title, 13, TEXT_WHITE)
            draw_text(p, tx + text_width(title, 13) + 8, sr.center().y(), sub, 11.5, TEXT_DIM)
            draw_text(p, card.right() - 14, sr.center().y(), st, 11.5, sc, "r")
            ry += 34

        by = card.bottom() + 16
        bot_h, bot_gap = 184.0, 10.0
        half_w = math.floor((avail_w - bot_gap) * 0.5)
        g = QRectF(x0, by, half_w, bot_h)
        p.save()
        gp = QPainterPath()
        gp.addRoundedRect(g, 20, 20)
        p.setClipPath(gp)
        bg_grad = QLinearGradient(g.topLeft(), g.bottomRight())
        bg_grad.setColorAt(0.0, C(78, 34, 18))
        bg_grad.setColorAt(0.55, C(32, 17, 13))
        bg_grad.setColorAt(1.0, C(18, 12, 11))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(bg_grad))
        p.drawRect(g)
        _draw_radial_glow(p, QPointF(g.left() + 54, g.top() + 50), 124.0, 255, 136, 56, 82)
        p.restore()
        rrect(p, g, 20.0, stroke=C(255, 156, 84, 62))
        paint_kitsu_colored(p, QPointF(g.left() + 52, g.top() + 54), 0.86, PEARL, False, True)
        up = int(time.monotonic() - self.start_time)
        up_str = f"{up // 3600} sa {(up % 3600) // 60} dk" if up >= 3600 else f"{up // 60} dk {up % 60} sn"
        draw_text(p, g.left() + 20, g.bottom() - 62, "Kitsu AI", 20, TEXT_WHITE)
        draw_text(p, g.left() + 20, g.bottom() - 38, f"yerel - {self.status_text}", 12, C(218, 192, 176))
        draw_text(p, g.left() + 20, g.bottom() - 19, f"her sey yolunda - {up_str}", 11.5, ACCENT_MINT)
        self.hit(g, lambda: self.set_view(CHAT))

        t = QRectF(x0 + half_w + bot_gap, by, avail_w - half_w - bot_gap, bot_h)
        rrect(p, t, 20.0, fill=C(22, 16, 14), stroke=BORDER_HAIRLINE)
        inner_w, inner_h = t.width() - 20, bot_h - 20
        tg = 8.0
        tw_ = math.floor((inner_w - tg) * 0.5)
        th_ = math.floor((inner_h - tg) * 0.5)
        tiles = [("VS Code", PEARL, False, lambda: self.open_app("vscode", "VS Code")),
                 ("YouTube", C(248, 92, 72), False, lambda: self.open_url("https://www.youtube.com", "YouTube")),
                 ("Canli Izle", ACCENT_FOX, lv, self.toggle_live),
                 ("Discord", C(238, 164, 68), False, lambda: self.open_app("discord", "Discord"))]
        for i, (label, col, dot, cb) in enumerate(tiles):
            r = QRectF(t.left() + 10 + (i % 2) * (tw_ + tg), t.top() + 10 + (i // 2) * (th_ + tg), tw_, th_)
            rrect(p, r, 14.0, fill=C(46, 31, 23) if self.hovered(r) else C(31, 22, 19))
            paint_kitsu_colored(p, QPointF(r.center().x(), r.center().y() - 7), 0.62, col, False, False)
            if dot:
                circle(p, QPointF(r.right() - 13, r.top() + 13), 4.2, ACCENT_MINT)
            draw_text(p, r.center().x(), r.bottom() - 13, label, 11, TEXT_WHITE, "c")
            self.hit(r, cb)

    def _paint_preview(self, p, inner, y):
        x0 = inner.left()
        img_r = QRectF(x0, y, 200, 112)
        if self.live_pix is not None:
            p.drawPixmap(img_r.toRect(), self.live_pix)
        else:
            rrect(p, img_r, 10.0, fill=BG_PURE_BLACK)
            draw_text(p, img_r.center().x(), img_r.center().y(), "Onizleme kapali", 11, TEXT_DIM, "c")
        tx = x0 + 200 + 8
        if self.live_handle:
            with self.live_handle.lock:
                st = self.live_handle.status
                obs = list(self.live_handle.observations)
        else:
            st, obs = "Kapali", []
        draw_text(p, tx, y + 8, st, 12, TEXT_WHITE)
        draw_text(p, tx, y + 26, self.live_window_title, 11, TEXT_DIM)
        label = "Durdur" if self.live_handle else "Canli Izlemeyi Baslat"
        bw = text_width(label, 12) + 24
        self._small_button(p, QRectF(tx, y + 36, bw, 26), label, self.toggle_live)
        rl = f"Bitir ({len(self.recorded_steps)})" if self.recording_wf else "Fare Kaydet"
        rw = text_width(rl, 12) + 24
        self._small_button(p, QRectF(tx + 110 + 8, y + 112 - 26 - 4 + 0, rw, 26), rl, self.toggle_record)

        ly = y + 112 + 6
        region = QRectF(x0, ly, inner.width(), inner.bottom() - ly)
        fm = QFontMetricsF(font_px(11.5))
        tw = region.width() - 16
        items, total = [], 0.0
        for ts, o in obs:
            s = f"[{ts}] {o}"
            bh = fm.boundingRect(QRectF(0, 0, tw, 100000), Qt.TextWordWrap, s).height() + 16
            items.append((s, total, bh))
            total += bh + 4
        self.obs_scroll = max(0.0, min(self.obs_scroll, max(0.0, total - region.height())))
        p.save()
        p.setClipRect(region)
        for s, yy, bh in items:
            r = QRectF(region.left(), region.top() + yy - self.obs_scroll, region.width(), bh)
            rrect(p, r, 10.0, fill=BG_ROW_CARD)
            p.setFont(font_px(11.5))
            p.setPen(TEXT_WHITE)
            p.drawText(QRectF(r.left() + 8, r.top() + 8, tw, bh - 16), Qt.TextWordWrap | Qt.AlignTop | Qt.AlignLeft, s)
        p.restore()

    def hide_to_tray(self):
        self.hide()
        tray = getattr(self, "_tray", None)
        if tray is not None and not getattr(self, "_tray_hint_shown", False):
            self._tray_hint_shown = True
            try:
                tray.showMessage("Kitsu", "Arka planda gizli simgelerde calisiyor. Acmak icin tilki ikonuna tikla.", QSystemTrayIcon.Information, 2500)
            except Exception:
                pass

    def restore_from_tray(self):
        self.show()
        self.set_view(HOME)
        self.raise_()
        self.activateWindow()

    def toggle_tray_visibility(self):
        if self.isVisible():
            self.hide_to_tray()
        else:
            self.restore_from_tray()

    def force_quit(self):
        self._quitting = True
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.hide()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, e):
        if not getattr(self, "_quitting", False) and getattr(self, "_tray", None) is not None:
            e.ignore()
            self.hide_to_tray()
            return
        self.stop_macro()
        try:
            self.macro_recorder.stop()
        except Exception:
            pass
        for h in (self.live_handle, self.voice_handle, getattr(self, "scheduler", None)):
            try:
                if h:
                    h.stop()
            except Exception:
                pass
        try:
            from kitsu import gui_agent
            gui_agent.ACTIVE_CONTROLLER.stop()
        except Exception:
            pass
        self.toast.close()
        self.drop_overlay.close()
        self.target_frame.close()
        self.click_marker.close()
        self.hub.close()
        super().closeEvent(e)


def run_test_tts():
    from kitsu.config import config_dir
    log = ""
    for g in ("fox", "female", "male"):
        try:
            b = voice_engine.synthesize_edge_mp3("Merhaba, ben Kitsu.", g)
            log += f"TTS_{g}: OK ({len(b)} bytes)\n"
        except Exception as ex:
            log += f"TTS_{g}: ERR ({ex})\n"
    d = config_dir()
    Path(d).mkdir(parents=True, exist_ok=True)
    (Path(d) / "tts_test.txt").write_text(log, encoding="utf-8")


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if "--test-tts" in argv:
        run_test_tts()
        return 0
    try:
        win_tools.enable_dpi_awareness()
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Kitsu.AI.FoxCompanion")
    except Exception:
        pass
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Kitsu")
    app.setApplicationDisplayName("Kitsu")
    app.setQuitOnLastWindowClosed(False)

    icon, ico_path = ensure_kitsu_icon()
    app.setWindowIcon(icon)

    w = KitsuApp()
    w.ico_path = ico_path
    w.setWindowIcon(icon)
    w.hub.setWindowIcon(icon)
    w.show()
    apply_win32_icon(w, ico_path)

    # System tray icon with Fox logo (Windows "Gizli Simgeleri Goster" area)
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(icon, app)
        tray.setToolTip("Kitsu - Tilki AI Asistani (Tikla: Goster / Gizle)")
        menu = QMenu()
        a_toggle = QAction("Kitsu'yu Goster / Gizle", menu)
        a_toggle.triggered.connect(w.toggle_tray_visibility)
        a_voice = QAction("Sesli Dinleme (Ac / Kapat)", menu)
        a_voice.triggered.connect(w.toggle_voice)
        a_live = QAction("Canli Izleme (Ac / Kapat)", menu)
        a_live.triggered.connect(w.toggle_live)
        a_set = QAction("Ayarlar", menu)
        a_set.triggered.connect(w.toggle_hub)
        a_quit = QAction("Cikis", menu)
        a_quit.triggered.connect(w.force_quit)
        menu.addAction(a_toggle)
        menu.addSeparator()
        menu.addAction(a_voice)
        menu.addAction(a_live)
        menu.addAction(a_set)
        menu.addSeparator()
        menu.addAction(a_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: w.toggle_tray_visibility()
            if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick)
            else None
        )
        tray.show()
        w._tray = tray

    return app.exec()
