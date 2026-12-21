"""Варіант картинки «Доба в чотири рядки»: ніч, ранок, день, вечір.

Угорі — точний час відключень великими цифрами, нижче — ті самі відключення на шкалі.
Колір світлих ділянок показує день і ніч за реальним сонцем.
"""
from __future__ import annotations

import io
import math
from datetime import date

from PIL import Image, ImageDraw

from .render import BG, BLOCK, INK, MUTED, PILL_TEXT, SUB
from .render_dial import GOOD, NEW_STRIPE, REMOVED_CARD, REMOVED_TEXT, S, W, _f, _p, _plus, _runs, _text, _text_w
from .schedule import (
    DAYS_UA, MONTHS_UA_GEN, OFF, ON, fmt_hours, fmt_minutes, hours_word, slots_to_intervals, total_hours,
)
from .sun import DEFAULT_COORDS, day_weight_fn

PARTS = ("Ніч", "Ранок", "День", "Вечір")
SKY_DAY = (255, 226, 150)
SKY_NIGHT = (186, 199, 232)
SKY_DUSK = (246, 200, 176)  # щоб сутінки не сіріли між жовтим і синім
REMOVED_LINE = "#8D97A8"
PAD = 40
X0, X1 = 196, W - PAD          # шкала рядка
SLOT = (X1 - X0) / 12          # ширина пів години
BAR_H = 96
ROW_H = 172
CARD_H = 124


def _sky(img: Image.Image, weight, row: int, y: float) -> None:
    d = ImageDraw.Draw(img)
    n = _p(X1 - X0)
    for px in range(n):
        w = weight(row * 6 + 6 * px / n)
        a, b, t = (SKY_NIGHT, SKY_DUSK, w * 2) if w < 0.5 else (SKY_DUSK, SKY_DAY, w * 2 - 1)
        col = tuple(round(u + (v - u) * t) for u, v in zip(a, b))
        d.line([(_p(X0) + px, _p(y)), (_p(X0) + px, _p(y + BAR_H) - 1)], fill=col)


def _stripes(img: Image.Image, box, color: str, width: float, spacing: float) -> None:
    """Косе штрихування всередині прямокутника."""
    x0, y0, x1, y1 = (_p(v) for v in box)
    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    md = ImageDraw.Draw(mask)
    h = y1 - y0
    for x in range(-h, x1 - x0 + h, _p(spacing)):
        md.line([(x, h), (x + h, 0)], fill=255, width=_p(width))
    img.paste(Image.new("RGB", mask.size, color), (x0, y0), mask)


def _pieces(runs, row: int):
    """Частини відрізків, що потрапляють у рядок: (початок, кінець, чи справжній початок, чи справжній кінець)."""
    lo, hi = row * 12, row * 12 + 12
    for a, b in runs:
        if a < hi and b > lo:
            yield max(a, lo) - lo, min(b, hi) - lo, a >= lo, b <= hi, a, b


def render_rows(
    day: date, group_name: str, slots: str, updated: str | None, region_name: str | None = None,
    old_slots: str | None = None, coords: tuple[float, float] = DEFAULT_COORDS,
) -> bytes:
    weight = day_weight_fn(day, coords)
    off_runs = _runs([s == OFF for s in slots])
    if old_slots and len(old_slots) == len(slots):
        added = [n == OFF and o != OFF for n, o in zip(slots, old_slots)]
        removed = [n != OFF and o == OFF for n, o in zip(slots, old_slots)]
    else:
        added = removed = [False] * len(slots)
    added_runs, removed_runs = _runs(added), _runs(removed)
    changed = bool(added_runs or removed_runs)

    cards = [(iv, False) for iv in slots_to_intervals(slots)]
    cards += [(iv, True) for iv in slots_to_intervals("".join(OFF if f else ON for f in removed))]
    cards.sort(key=lambda c: c[0].start)
    card_rows = max(1, math.ceil(len(cards) / 2))
    cards_top = 200
    rows_top = cards_top + card_rows * (CARD_H + 20) + 24
    H = round(rows_top + 4 * ROW_H + 76)

    img = Image.new("RGB", (_p(W), _p(H)), BG)
    d = ImageDraw.Draw(img)

    # --- Шапка
    _text(d, (PAD, 70), DAYS_UA[day.weekday()], _f("black", 76), INK, anchor="lm")
    _text(d, (PAD + 2, 140), f"{day.day} {MONTHS_UA_GEN[day.month - 1]}", _f("bold", 44), SUB, anchor="lm")
    pf = _f("black", 30)
    pill_w = max(228, _text_w(d, group_name, pf) + 72)
    d.rounded_rectangle([_p(W - PAD - pill_w), _p(40), _p(W - PAD), _p(100)], radius=_p(30), fill=BLOCK)
    _text(d, (W - PAD - pill_w / 2, 70), group_name, pf, "#FFFFFF", anchor="mm")
    off = total_hours(slots, OFF)
    if off:
        total = f"{fmt_hours(off)} {hours_word(off)} без світла"
        if changed:
            diff = off - total_hours(old_slots, OFF)
            if diff:
                total = f"{fmt_hours(off)} год без світла ({'+' if diff > 0 else '−'}{fmt_hours(abs(diff))})"
        _text(d, (W - PAD, 141), total, _f("bold", 32), SUB, anchor="rm")
    elif cards:  # усі відключення скасовано
        _text(d, (W - PAD, 141), "світло весь день", _f("bold", 32), GOOD, anchor="rm")

    # --- Відключення великими цифрами
    col_w = (W - PAD * 2 - 20) / 2
    if not cards:
        d.rounded_rectangle([_p(PAD), _p(cards_top), _p(W - PAD), _p(cards_top + CARD_H)], radius=_p(18), fill="#E6F5EC")
        _text(d, (W / 2, cards_top + CARD_H / 2), "Світло весь день", _f("black", 54), GOOD, anchor="mm")
    for k, (iv, gone) in enumerate(cards):
        x0 = PAD + (k % 2) * (col_w + 20)
        x1 = x0 + col_w
        if len(cards) % 2 and k == len(cards) - 1:
            x1 = W - PAD  # непарна картка — на всю ширину
        y0 = cards_top + (k // 2) * (CARD_H + 20)
        tf, sf = _f("black", 54), _f("bold", 28)
        d.rounded_rectangle([_p(x0), _p(y0), _p(x1), _p(y0 + CARD_H)], radius=_p(18),
                            fill=REMOVED_CARD if gone else BLOCK)
        fg = REMOVED_TEXT if gone else "#FFFFFF"
        _text(d, (x0 + 28, y0 + 46), iv.label(), tf, fg, anchor="lm")
        if gone:
            tw = _text_w(d, iv.label(), tf)
            d.line([(_p(x0 + 24), _p(y0 + 48)), (_p(x0 + 32 + tw), _p(y0 + 48))], fill=REMOVED_TEXT, width=_p(4))
            _text(d, (x0 + 30, y0 + 97), "скасовано, світло буде", sf, REMOVED_LINE, anchor="lm")
            continue
        note = f"{fmt_hours(iv.hours)} {hours_word(iv.hours)}"
        _text(d, (x0 + 30, y0 + 97), note, sf, PILL_TEXT, anchor="lm")
        new_min = 30 * sum(added[iv.start // 30:iv.end // 30])
        if new_min:
            tag = "нове" if new_min >= iv.end - iv.start else f"+{fmt_hours(new_min / 60)} год"
            gf = _f("black", 26)
            gw = _text_w(d, tag, gf) + 28
            gx = x0 + 30 + _text_w(d, note, sf) + 18
            d.rounded_rectangle([_p(gx), _p(y0 + 78), _p(gx + gw), _p(y0 + 115)], radius=_p(18), fill="#FFFFFF")
            _text(d, (gx + gw / 2, y0 + 96.5), tag, gf, INK, anchor="mm")

    # --- Чотири рядки доби
    for row, part in enumerate(PARTS):
        y = rows_top + row * ROW_H
        _text(d, (PAD, y + BAR_H / 2), part, _f("black", 38), INK, anchor="lm")
        _sky(img, weight, row, y)
        d = ImageDraw.Draw(img)
        for a, b, *_ in _pieces(removed_runs, row):
            _stripes(img, (X0 + a * SLOT, y, X0 + b * SLOT, y + BAR_H), "#FFFFFF", 5, 18)
        for h in range(1, 6):  # тонкі поділки годин
            x = X0 + h * 2 * SLOT
            d.line([(_p(x), _p(y)), (_p(x), _p(y + BAR_H) - 1)], fill="#FFFFFF", width=_p(2))
        # заокруглення країв шкали
        frame = Image.new("L", (_p(X1 - X0), _p(BAR_H)), 255)
        ImageDraw.Draw(frame).rounded_rectangle([0, 0, frame.width - 1, frame.height - 1], radius=_p(14), fill=0)
        img.paste(Image.new("RGB", frame.size, BG), (_p(X0), _p(y)), frame)

        bold_at: set[int] = set()
        short: list[int] = []
        for a, b, starts, ends, ra, rb in _pieces(off_runs, row):
            bx0, bx1 = X0 + a * SLOT, X0 + b * SLOT
            # край, де відключення триває в сусідньому рядку, — без заокруглення
            d.rounded_rectangle([_p(bx0), _p(y - 5), _p(bx1), _p(y + BAR_H + 5)], radius=_p(12), fill=BLOCK,
                                corners=(starts, ends, ends, starts))
            for na, nb, *_ in _pieces(added_runs, row):
                if na >= a and nb <= b:
                    _stripes(img, (X0 + na * SLOT + 3, y + 2, X0 + nb * SLOT - 3, y + BAR_H - 2), NEW_STRIPE, 5, 18)
            if starts and ends and b - a == 1:
                short.append(a)
                continue
            if starts:
                bold_at.add(a)
            if ends:
                bold_at.add(b)
        for na, nb, *_ in _pieces(added_runs, row):
            cx, cy = X0 + (na + nb) / 2 * SLOT, y + BAR_H / 2
            d.ellipse([_p(cx - 22), _p(cy - 22), _p(cx + 22), _p(cy + 22)], fill=BLOCK)
            _plus(d, cx, cy, 24, "#FFFFFF", 5)

        # підписи: точний час на межах відключень — жирно, решта годин — спокійно
        ly = y + BAR_H + 30
        taken: list[tuple[float, float]] = []

        def label(x: float, text: str, f, fill, gap: float) -> None:
            """Підпис по центру x, але в межах шкали; пропускаємо, якщо місце зайняте."""
            half = _text_w(d, text, f) / 2
            x = min(max(x, X0 + half), X1 - half)
            if any(x - half - gap < b and x + half + gap > a for a, b in taken):
                return
            taken.append((x - half, x + half))
            _text(d, (x, ly), text, f, fill, anchor="mm")

        # Короткі відключення (пів години) підписуємо одним «01:00–01:30»: два часи поруч не вміщаються.
        # Що не влізло, є на картках угорі.
        def at(slot: int) -> str:
            return fmt_minutes((row * 12 + slot) * 30)

        for m in short:
            label(X0 + (m + 0.5) * SLOT, f"{at(m)}–{at(m + 1)}", _f("black", 28), INK, 0)
        for m in sorted(bold_at):
            label(X0 + m * SLOT, at(m), _f("black", 32), INK, 4)
        for h in range(7):
            label(X0 + h * 2 * SLOT, f"{row * 6 + h:02d}", _f("medium", 28), MUTED, 14)

    # --- Підвал
    lf = _f("medium", 26)
    fy = H - 40
    if updated:
        _text(d, (PAD, fy), f"Оновлено ДТЕК: {updated}", lf, MUTED, anchor="lm")
    x = W - PAD
    for text, colors in (("немає", (BLOCK, BLOCK)), ("світло є", (SKY_DAY, SKY_NIGHT))):
        _text(d, (x, fy), text, lf, MUTED, anchor="rm")
        x -= _text_w(d, text, lf) + 12
        d.rounded_rectangle([_p(x - 44), _p(fy - 12), _p(x - 22), _p(fy + 12)], radius=_p(6), fill=colors[0],
                            corners=(True, False, False, True))
        d.rounded_rectangle([_p(x - 22), _p(fy - 12), _p(x), _p(fy + 12)], radius=_p(6), fill=colors[1],
                            corners=(False, True, True, False))
        x -= 44 + 28

    img = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
