"""Оформлення бота в Telegram: аватар (логотип), опис для картки посилання і екрана «Що вміє цей бот?»."""
from __future__ import annotations

import hashlib
import io
import logging
import math

from PIL import Image, ImageDraw

log = logging.getLogger("lightoff")

# Родовий відмінок для «графіки … для Одещини»
REGION_GENITIVE = {
    "kyiv": "Києва",
    "kyiv-region": "Київщини",
    "odesa": "Одещини",
    "dnipro": "Дніпропетровщини",
}

BG = (31, 36, 45)        # як темні блоки на картинці графіка
OFF = (58, 68, 88)
LIGHT = (247, 201, 72)
RED = (196, 30, 30)


def render_logo(size: int = 640) -> bytes:
    """Мінімалістичний логотип: 24-годинне кільце (жовте — світло є, темне — відключення) і блискавка."""
    S = 4
    n = size * S
    img = Image.new("RGB", (n, n), BG)
    d = ImageDraw.Draw(img)
    c = n / 2

    r_out, width = n * 0.36, n * 0.085
    box = [c - r_out, c - r_out, c + r_out, c + r_out]
    # два «відключення» на кільці, решта — світло; невеликі проміжки між ділянками
    segments = [(-150, 0, LIGHT), (0, 60, OFF), (60, 150, LIGHT), (150, 210, OFF)]
    gap = 3.5
    for a0, a1, color in segments:
        d.arc(box, a0 + gap / 2, a1 - gap / 2, fill=color, width=round(width))
        if color == OFF:  # червона смуга по внутрішньому краю, як на графіку
            rb = r_out - width
            d.arc([c - rb, c - rb, c + rb, c + rb], a0 + gap / 2, a1 - gap / 2, fill=RED, width=round(n * 0.014))

    # блискавка
    s = n * 0.2
    pts = [(0.16, -1.0), (-0.58, 0.14), (-0.04, 0.14), (-0.22, 1.0), (0.58, -0.16), (0.06, -0.16)]
    d.polygon([(c + x * s, c + y * s) for x, y in pts], fill=LIGHT)

    img = img.resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def area_genitive(regions: list[str]) -> str:
    return REGION_GENITIVE.get(regions[0], "") if len(regions) == 1 else ""


def short_description(regions: list[str]) -> str:
    """До 120 символів: показується в картці, коли пересилають посилання на бота, і в профілі."""
    area = area_genitive(regions)
    where = f" для {area}" if area else ""
    return f"Графіки відключень світла ДТЕК{where}. Графік на завтра і всі зміни — одразу в Telegram 💡"


def description(regions: list[str]) -> str:
    """До 512 символів: екран «Що вміє цей бот?» перед натисканням «Почати»."""
    area = area_genitive(regions)
    where = f" для {area}" if area else ""
    return (
        f"💡 Графіки відключень світла ДТЕК{where}.\n\n"
        "• Оберіть свою чергу — і бот сам надсилатиме графік.\n"
        "• Графік на завтра — щойно ДТЕК його опублікує (зазвичай увечері).\n"
        "• Якщо графік змінили — одразу нове повідомлення і що було раніше.\n"
        "• Сайт ДТЕК перевіряється кожні 5 хвилин.\n\n"
        "Кожен графік — наочний циферблат на 24 години і текст із точним часом відключень.\n\n"
        "Натисніть «Почати» 👇"
    )


async def apply_branding(bot, storage, regions: list[str]) -> None:
    """Встановити опис і аватар бота. Аватар завантажується лише коли змінився."""
    from aiogram.types import BufferedInputFile, InputProfilePhotoStatic

    try:
        await bot.set_my_short_description(short_description(regions))
        await bot.set_my_description(description(regions))
    except Exception as exc:  # noqa: BLE001
        log.warning("Не вдалося встановити опис бота: %s", exc)

    logo = render_logo()
    digest = hashlib.sha256(logo).hexdigest()[:16]
    if storage.get_meta("logo") == digest:
        return
    try:
        await bot.set_my_profile_photo(
            InputProfilePhotoStatic(photo=BufferedInputFile(logo, filename="logo.jpg"))
        )
        storage.set_meta("logo", digest)
        log.info("Аватар бота оновлено")
    except Exception as exc:  # noqa: BLE001
        log.warning("Не вдалося встановити аватар бота: %s", exc)
