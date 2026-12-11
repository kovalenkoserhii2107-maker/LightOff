"""Малювання картинки з графіком (як на скриншоті: вертикальна шкала 00–24 і блоки відключень)."""
from __future__ import annotations

import io
from datetime import date
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .schedule import OFF, day_title, fmt_hours, fmt_minutes, slots_to_intervals, total_hours

FONTS = Path(__file__).resolve().parent.parent / "fonts"

W = 1080
PAD = 40
GRID_LEFT = 164
GRID_RIGHT = W - PAD
GRID_TOP = 176
HOUR_H = 58
GRID_BOTTOM = GRID_TOP + 24 * HOUR_H
H = GRID_BOTTOM + 86

BG = "#F4F5F7"
INK = "#151A23"
SUB = "#2E3A4E"
MUTED = "#3A4458"
GRID_BG = "#FFFFFF"
LINE = "#C3CBD8"
LINE_STRONG = "#98A3B6"
BLOCK = "#1F242D"
BLOCK_BAR = "#C41E1E"
PILL = "#33405A"
PILL_TEXT = "#E8ECF2"
BOLT = "#F7C948"
STRIKE = "#E5383B"
GOOD = "#1E8E4E"


@lru_cache(maxsize=None)
def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    files = {"black": "Inter-Black.otf", "bold": "Inter-Bold.otf", "medium": "Inter-Medium.otf"}
    try:
        return ImageFont.truetype(str(FONTS / files[weight]), size)
    except OSError:
        for fallback in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "arial.ttf"):
            try:
                return ImageFont.truetype(fallback, size)
            except OSError:
                continue
        return ImageFont.load_default(size)


def _y(minutes: int) -> int:
    return GRID_TOP + round(minutes * HOUR_H / 60)


def _text_h(draw: ImageDraw.ImageDraw, text: str, f) -> tuple[int, int, int]:
    l, t, r, b = draw.textbbox((0, 0), text, font=f)
    return r - l, b - t, t


def draw_icon(draw: ImageDraw.ImageDraw, cx: float, cy: float, size: float, bolt: str = BOLT, strike: str = STRIKE) -> None:
    """Блискавка, перекреслена червоною лінією."""
    s = size / 2
    pts = [
        (cx + 0.10 * s, cy - 1.00 * s),
        (cx - 0.55 * s, cy + 0.12 * s),
        (cx - 0.02 * s, cy + 0.12 * s),
        (cx - 0.20 * s, cy + 1.00 * s),
        (cx + 0.55 * s, cy - 0.15 * s),
        (cx + 0.03 * s, cy - 0.15 * s),
    ]
    draw.polygon(pts, fill=bolt)
    w = max(2, round(size * 0.11))
    draw.line([(cx - 0.95 * s, cy - 0.95 * s), (cx + 0.95 * s, cy + 0.95 * s)], fill=strike, width=w)


def _draw_block(draw: ImageDraw.ImageDraw, start: int, end: int) -> None:
    y0, y1 = _y(start), _y(end)
    h = y1 - y0
    draw.rounded_rectangle([GRID_LEFT, y0, GRID_RIGHT, y1], radius=min(12, h // 2), fill=BLOCK)
    draw.rectangle([GRID_LEFT, y0, GRID_LEFT + 9, y1], fill=BLOCK_BAR)

    duration = f"{fmt_hours((end - start) / 60)} год"
    label = f"{fmt_minutes(start)} – {fmt_minutes(end)}"
    cy = (y0 + y1) / 2

    if h >= 52:
        big = h >= 80
        f_main = font("black", 46 if big else 34)
        draw_icon(draw, 222, cy, 44 if big else 32)
        _, th, top = _text_h(draw, label, f_main)
        draw.text((268, cy - th / 2 - top), label, font=f_main, fill="#FFFFFF")

        f_pill = font("bold", 32 if big else 26)
        pw, ph, ptop = _text_h(draw, duration, f_pill)
        pill_h = min(58, h - 14)
        px1 = GRID_RIGHT - 22
        px0 = px1 - (pw + 60)
        draw.rounded_rectangle([px0, cy - pill_h / 2, px1, cy + pill_h / 2], radius=pill_h / 2, fill=PILL)
        draw.text((px0 + 30, cy - ph / 2 - ptop), duration, font=f_pill, fill=PILL_TEXT)
    else:
        # короткий блок (30 хв): один рядок дрібнішим шрифтом
        size = max(14, min(24, h - 6))
        f_small = font("bold", size)
        draw_icon(draw, 200, cy, size)
        text = f"{label}  ·  {duration}"
        _, th, top = _text_h(draw, text, f_small)
        draw.text((226, cy - th / 2 - top), text, font=f_small, fill="#FFFFFF")


def render_schedule(day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None) -> bytes:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # Заголовок
    draw.text((PAD, 34), day_title(day), font=font("black", 46), fill=INK)

    # Плашка з чергою
    f_pill = font("black", 28)
    pw, ph, ptop = _text_h(draw, group_name, f_pill)
    pill_w = max(228, pw + 80)
    draw.rounded_rectangle([GRID_RIGHT - pill_w, 38, GRID_RIGHT, 96], radius=29, fill=BLOCK)
    draw.text((GRID_RIGHT - pill_w / 2 - pw / 2, 67 - ph / 2 - ptop), group_name, font=f_pill, fill="#FFFFFF")

    # Підсумок
    off = total_hours(slots, OFF)
    f_sub = font("bold", 28)
    draw_icon(draw, PAD + 13, 121, 24, bolt=SUB, strike=STRIKE)
    summary = f"Всього: {fmt_hours(off)} год"
    draw.text((PAD + 38, 106), summary, font=f_sub, fill=SUB)
    if region_name:
        f_reg = font("medium", 22)
        rw, _, _ = _text_h(draw, region_name, f_reg)
        draw.text((GRID_RIGHT - rw, 110), region_name, font=f_reg, fill=MUTED)

    # Сітка
    draw.rectangle([GRID_LEFT, GRID_TOP, GRID_RIGHT, GRID_BOTTOM], fill=GRID_BG, outline=LINE_STRONG, width=2)
    for hour in range(25):
        y = GRID_TOP + hour * HOUR_H
        strong = hour % 6 == 0
        if 0 < hour < 24:
            draw.line([(GRID_LEFT, y), (GRID_RIGHT, y)], fill=LINE_STRONG if strong else LINE, width=2 if strong else 1)
        f_lbl = font("bold" if strong else "medium", 24)
        lbl = f"{hour:02d}:00"
        lw, lh, ltop = _text_h(draw, lbl, f_lbl)
        draw.text((GRID_LEFT - 20 - lw, y - lh / 2 - ltop), lbl, font=f_lbl, fill=INK if strong else SUB)

    intervals = slots_to_intervals(slots)
    for iv in intervals:
        _draw_block(draw, iv.start, iv.end)

    if not intervals:
        msg = "Відключень не заплановано"
        f_msg = font("black", 44)
        mw, mh, mtop = _text_h(draw, msg, f_msg)
        cx = (GRID_LEFT + GRID_RIGHT) / 2
        cy = (GRID_TOP + GRID_BOTTOM) / 2
        draw.rounded_rectangle([cx - mw / 2 - 40, cy - 60, cx + mw / 2 + 40, cy + 60], radius=24, fill="#E6F5EC")
        draw.text((cx - mw / 2, cy - mh / 2 - mtop), msg, font=f_msg, fill=GOOD)

    # Підвал
    if updated:
        draw.text((PAD, GRID_BOTTOM + 34), f"Оновлено ДТЕК: {updated}", font=font("medium", 22), fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
