"""Telegram-бот: підписки + фонова перевірка графіків кожні N хвилин."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from html import escape
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from .config import REGION_NAMES, Config
from .branding import apply_branding, area_genitive
from .messages import (
    ADMIN_HELP, CHANGED, CURRENT, NEW, help_text, night_status, schedule_text, welcome_text,
)
from .render import render_schedule
from .render_dial import render_dial
from .sun import DEFAULT_COORDS, REGION_COORDS
from .schedule import RegionData, parse_payload, short_update
from .storage import Storage

log = logging.getLogger("lightoff")
_RAW_GITHUB = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+?)(?:\?.*)?$")

# Збільшуйте, коли змінюється вигляд картинки, — щоб не надсилати старі закешовані фото
RENDER_VERSION = 4
# Години (за Києвом), коли розсилки приходять без звуку, якщо користувач не ввімкнув його сам
QUIET_HOURS = range(0, 6)

BTN_NOW = "📅 Графік"
BTN_ADD = "➕ Додати чергу"
BTN_MY = "📋 Мої черги"

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_NOW)], [KeyboardButton(text=BTN_ADD), KeyboardButton(text=BTN_MY)]],
    resize_keyboard=True,
    is_persistent=True,
)


def _chat_info(chat) -> tuple[str | None, str | None, str | None]:
    """(тип, username, ім'я) для приватного чату або групи."""
    kind = getattr(chat, "type", None)
    kind = getattr(kind, "value", kind)
    if kind == "private":
        name = " ".join(x for x in (chat.first_name, chat.last_name) if x) or None
    else:
        name = getattr(chat, "title", None)
    return kind, getattr(chat, "username", None), name


@dataclass
class Notification:
    kind: str
    region: str
    group: str
    day: date
    slots: str
    old_slots: str | None


async def _edit(cb: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    """Змінює повідомлення з кнопками. Повторне натискання тієї ж кнопки дає той самий текст —
    Telegram відповідає помилкою «message is not modified», і це не привід переривати обробку."""
    try:
        await cb.message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


class LightOffBot:
    def __init__(self, config: Config):
        self.cfg = config
        self.storage = Storage(config.db_path)
        self.bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher()
        self.http = httpx.AsyncClient(
            timeout=30,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (LightOff schedule bot)", "Cache-Control": "no-cache"},
        )
        self.cache: dict[str, RegionData] = {}
        self.cache_time: dict[str, float] = {}
        self.etags: dict[str, str] = {}
        self._register()

    # ================================================================ дані
    def now(self) -> datetime:
        return datetime.now(self.cfg.tz)

    def region_name(self, region: str) -> str:
        return REGION_NAMES.get(region, region)

    def welcome(self) -> str:
        return welcome_text(area_genitive(self.cfg.regions), self.cfg.image_style == "dial")

    def help(self) -> str:
        return help_text(area_genitive(self.cfg.regions), self.cfg.image_style == "dial")

    def place_label(self, region: str) -> str:
        """Назва регіону в текстах; у режимі однієї черги не показуємо."""
        return "" if self.cfg.fixed_queues else self.region_name(region)

    def group_label(self, region: str, group: str) -> str:
        data = self.cache.get(region)
        return data.group_name(group) if data else group.replace("GPV", "Черга ")

    def kb(self, chat_id: int) -> ReplyKeyboardMarkup:
        return MAIN_KB

    def is_allowed(self, region: str, group: str) -> bool:
        return any(r == region and g in (group, "*") for r, g in self.cfg.fixed_queues)

    def allowed_queues(self) -> list[tuple[str, str]]:
        """Дозволені черги; "*" розгортається в усі черги регіону з останніх даних ДТЕК."""
        out: list[tuple[str, str]] = []
        for r, g in self.cfg.fixed_queues:
            if g == "*":
                data = self.cache.get(r)
                out += [(r, x) for x in (data.groups() if data else [])]
            else:
                out.append((r, g))
        return list(dict.fromkeys(out))

    async def ensure_fixed_data(self) -> None:
        for r in {r for r, g in self.cfg.fixed_queues if g == "*"}:
            await self.get_data(r)

    def fixed_kb(self, chat_id: int) -> InlineKeyboardMarkup:
        """Кнопки з дозволеними чергами; ✅ — вже підписані."""
        subs = set(self.storage.user_subscriptions(chat_id))
        queues = self.allowed_queues()
        buttons = [
            InlineKeyboardButton(
                text=("✅ " if (r, g) in subs else "") + self.group_label(r, g), callback_data=f"g:{r}:{g}",
            )
            for r, g in queues
        ]
        return InlineKeyboardMarkup(inline_keyboard=self._grid(buttons, 3 if len(buttons) > 4 else 2))

    async def _fetch_github_api(self, region: str, url: str) -> RegionData | None:
        """Читає файл дзеркала через GitHub API: без 5-хвилинного кешу CDN raw.githubusercontent.com.

        Умовний запит з ETag: відповідь 304 («не змінилось») не витрачає ліміт запитів.
        Повертає None, якщо API недоступне — тоді беремо звичайне посилання.
        """
        m = _RAW_GITHUB.match(url)
        if not m or not self.cfg.github_token:
            return None
        owner, repo, ref, path = m.groups()
        headers = {
            "Accept": "application/vnd.github.raw+json",
            "Authorization": f"Bearer {self.cfg.github_token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        etag = self.etags.get(region)
        if etag and region in self.cache:
            headers["If-None-Match"] = etag
        try:
            resp = await self.http.get(
                f"https://api.github.com/repos/{owner}/{repo}/contents/{path}", params={"ref": ref}, headers=headers,
            )
            if resp.status_code == 304:
                return self.cache[region]
            resp.raise_for_status()
            data = parse_payload(region, resp.text, self.cfg.tz)
        except Exception as exc:  # noqa: BLE001
            log.warning("GitHub API для %s недоступне (%s) — беру звичайне посилання", region, exc)
            return None
        if resp.headers.get("ETag"):
            self.etags[region] = resp.headers["ETag"]
        return data

    async def fetch(self, region: str) -> RegionData:
        url = self.cfg.source_url(region)
        data = await self._fetch_github_api(region, url)
        if data is None:
            params = {"t": str(int(time.time()))} if url.endswith(".json") else None
            resp = await self.http.get(url, params=params)
            resp.raise_for_status()
            data = parse_payload(region, resp.text, self.cfg.tz)
        self.cache[region] = data
        self.cache_time[region] = time.time()
        return data

    async def get_data(self, region: str) -> RegionData | None:
        data = self.cache.get(region)
        if data is None or time.time() - self.cache_time.get(region, 0) > self.cfg.check_interval * 2:
            try:
                data = await self.fetch(region)
            except Exception as exc:  # noqa: BLE001
                log.warning("Не вдалося отримати %s: %s", region, exc)
        return data

    # ============================================================ перевірка
    async def check_region(self, region: str) -> list[Notification]:
        data = await self.fetch(region)
        first_run = not self.storage.region_initialized(region)
        today = self.now().date()
        result: list[Notification] = []
        for day in sorted(data.days):
            if day < today:
                continue
            # Майбутній день без жодного відключення в усіх черг — ще не опублікований графік.
            # Якщо відключень справді немає, повідомимо, коли цей день настане.
            unpublished = day > today and not self.storage.day_has_outages(region, day)
            if unpublished and data.is_blank(day):
                continue
            for group, slots in data.days[day].items():
                old = self.storage.get_slots(region, group, day)
                if old == slots:
                    continue
                if unpublished:  # збережено лише порожню заготовку — це перший графік, а не зміни
                    old = None
                self.storage.save_slots(region, group, day, slots, data.updated)
                if not first_run:
                    result.append(Notification(NEW if old is None else CHANGED, region, group, day, slots, old))
        self.storage.commit()
        self.storage.set_region_state(region, data.content_hash)
        if first_run:
            log.info("%s: збережено початковий стан (%d днів), без розсилки", region, len(data.days))
        return result

    async def check_all(self) -> None:
        for region in self.cfg.regions:
            try:
                notes = await self.check_region(region)
            except Exception as exc:  # noqa: BLE001
                log.warning("Перевірка %s не вдалася: %s", region, exc)
                continue
            if notes:
                log.info("%s: %d змін(и) у графіках", region, len(notes))
            for note in notes:
                await self.broadcast(note)
        self.storage.prune(self.now().date() - timedelta(days=2))

    async def checker_loop(self) -> None:
        first = True
        while True:
            started = time.monotonic()
            try:
                await self.check_all()
                if first:
                    first = False
                    await self.migrate_to_fixed()
                    await self.startup_broadcast()
                    await self.fill_user_info()
            except Exception:  # noqa: BLE001
                log.exception("Помилка в циклі перевірки")
            await asyncio.sleep(max(5.0, self.cfg.check_interval - (time.monotonic() - started)))

    async def broadcast(self, note: Notification) -> None:
        chats = self.storage.subscribers(note.region, note.group)
        if not chats:
            return
        data = self.cache.get(note.region)
        updated = data.updated if data else None
        for chat_id in chats:
            await self.send_schedule(
                chat_id, note.region, note.group, note.day, note.slots, updated,
                kind=note.kind, old_slots=note.old_slots,
            )
            await asyncio.sleep(0.07)  # ліміти Telegram (~30 повідомлень/с)

    # ============================================================ відправка
    def is_quiet(self, chat_id: int) -> bool:
        """Чи надсилати розсилку цьому чату зараз без звуку."""
        return self.now().hour in QUIET_HOURS and not self.storage.night_sound(chat_id)

    async def _call(self, chat_id: int, coro_factory):
        """Виклик Bot API з повтором при флуд-контролі і відпискою заблокованих чатів."""
        for _ in range(4):
            try:
                return await coro_factory()
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramForbiddenError:
                log.info("Чат заблокував бота — позначаю і видаляю підписки")
                self.storage.mark_blocked(chat_id)
                return None
            except TelegramBadRequest as exc:
                if "chat not found" in str(exc).lower():
                    self.storage.mark_blocked(chat_id)
                else:
                    log.warning("Помилка відправки в %s: %s", chat_id, exc)
                return None
            except Exception as exc:  # noqa: BLE001
                log.warning("Помилка відправки в %s: %s", chat_id, exc)
                await asyncio.sleep(2)
        return None

    async def send_schedule(
        self, chat_id: int, region: str, group: str, day: date, slots: str, updated_raw: str | None,
        *, kind: str, old_slots: str | None = None, mass: bool = True,
    ) -> None:
        """mass — це розсилка (вночі без звуку), а не відповідь на дію користувача."""
        silent = mass and self.is_quiet(chat_id)
        data = self.cache.get(region)
        group_name = data.group_name(group) if data else group
        updated = short_update(updated_raw)

        style = self.cfg.image_style
        # на картинці «Зміни» позначаємо додані/скасовані години — тож попередній графік входить у ключ кешу
        prev = old_slots if kind == CHANGED else None
        key = f"{day.isoformat()}:{region}:{group}:" + hashlib.sha1(
            f"{slots}|{prev}|{updated}|{style}|{RENDER_VERSION}".encode()).hexdigest()[:16]
        file_id = self.storage.get_photo(key)
        if file_id:
            photo = file_id
        else:
            if style == "dial":
                png = await asyncio.to_thread(
                    render_dial, day, group_name, slots, updated, self.region_name(region),
                    old_slots=prev, coords=REGION_COORDS.get(region, DEFAULT_COORDS),
                )
            else:
                png = await asyncio.to_thread(render_schedule, day, group_name, slots, updated, self.region_name(region))
            photo = BufferedInputFile(png, filename=f"{group}_{day.isoformat()}.png")

        msg = await self._call(chat_id, lambda: self.bot.send_photo(chat_id, photo, disable_notification=silent))
        if msg is None:
            return
        if not file_id and msg.photo:
            self.storage.save_photo(key, msg.photo[-1].file_id)

        # Одразу наступним повідомленням — текст
        text = schedule_text(
            kind=kind, day=day, now=self.now(), region_name=self.place_label(region),
            group_name=group_name, slots=slots, updated=updated, old_slots=old_slots,
        )
        kb = self.kb(chat_id)
        await self._call(chat_id, lambda: self.bot.send_message(
            chat_id, text, reply_markup=kb, disable_notification=silent))

    async def send_current(self, chat_id: int, region: str, group: str, *, mass: bool = False) -> bool:
        data = await self.get_data(region)
        if data is None:
            await self._call(chat_id, lambda: self.bot.send_message(
                chat_id, "😔 Не вдалося отримати дані з сайту ДТЕК. Спробуйте трохи пізніше.",
                disable_notification=mass and self.is_quiet(chat_id)))
            return False
        today = self.now().date()
        sent = False
        for day in sorted(data.days):
            if day < today or group not in data.days[day] or (day > today and data.is_blank(day)):
                continue
            await self.send_schedule(
                chat_id, region, group, day, data.days[day][group], data.updated, kind=CURRENT, mass=mass)
            sent = True
        if not sent:
            place = " · ".join(x for x in (self.place_label(region), data.group_name(group)) if x)
            text = (f"ℹ️ Для {place} графіка поки немає. "
                    "Щойно він з’явиться — я надішлю.")
            await self._call(chat_id, lambda: self.bot.send_message(
                chat_id, text, disable_notification=mass and self.is_quiet(chat_id)))
        return sent

    # ============================================================ розсилки
    async def broadcast_current(self, intro: str | None = None) -> int:
        """Надіслати кожному підписнику актуальний графік його черг. Повертає кількість чатів."""
        by_chat: dict[int, list[tuple[str, str]]] = {}
        for chat_id, region, group in self.storage.all_subscriptions():
            by_chat.setdefault(chat_id, []).append((region, group))
        for chat_id, subs in by_chat.items():
            if intro:
                if await self._call(chat_id, lambda: self.bot.send_message(
                        chat_id, intro, disable_notification=self.is_quiet(chat_id))) is None:
                    continue
            for region, group in subs:
                await self.send_current(chat_id, region, group, mass=True)
                await asyncio.sleep(0.1)
        return len(by_chat)

    async def broadcast_text(self, text: str) -> tuple[int, int]:
        ok = 0
        ids = self.storage.active_user_ids()
        for chat_id in ids:
            if await self._call(chat_id, lambda: self.bot.send_message(
                    chat_id, text, reply_markup=MAIN_KB, disable_notification=self.is_quiet(chat_id))):
                ok += 1
            await asyncio.sleep(0.07)
        return ok, len(ids)

    async def startup_broadcast(self) -> None:
        """Разова розсилка після оновлення (BROADCAST_TAG змінився) — не повторюється."""
        tag = self.cfg.broadcast_tag
        if not tag or self.storage.get_meta("broadcast_tag") == tag:
            return
        self.storage.set_meta("broadcast_tag", tag)  # спершу позначаємо, щоб не надіслати двічі
        n = await self.broadcast_current(self.cfg.broadcast_text or None)
        log.info("Розсилка «%s»: %d чатів", tag, n)

    async def fill_user_info(self) -> None:
        """Підтягнути імена користувачів, про яких ще нічого не відомо (старі підписники)."""
        for chat_id in self.storage.users_without_info():
            try:
                chat = await self.bot.get_chat(chat_id)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
                continue
            except TelegramForbiddenError:
                self.storage.mark_blocked(chat_id)
                continue
            except Exception:  # noqa: BLE001
                continue
            kind, username, name = _chat_info(chat)
            self.storage.update_user_info(chat_id, kind, username, name)
            await asyncio.sleep(0.1)

    async def migrate_to_fixed(self) -> None:
        """Якщо задано FIXED_QUEUES — прибрати підписки на інші черги і повідомити цих людей."""
        if not self.cfg.fixed_queues:
            return
        await self.ensure_fixed_data()
        if any(g == "*" for _, g in self.cfg.fixed_queues):
            what = "для Одещини"
        else:
            what = "лише для: <b>" + " і ".join(self.group_label(r, g) for r, g in self.cfg.fixed_queues) + "</b> (Одещина)"
        for chat_id, region, group in self.storage.all_subscriptions():
            if self.is_allowed(region, group):
                continue
            self.storage.unsubscribe(chat_id, region, group)
            if not self.storage.user_subscriptions(chat_id):
                text = f"ℹ️ Бот тепер надсилає графіки {what}. Оберіть свою чергу:"
                kb = self.fixed_kb(chat_id)
                await self._call(chat_id, lambda: self.bot.send_message(
                    chat_id, text, reply_markup=kb, disable_notification=self.is_quiet(chat_id)))
                await asyncio.sleep(0.1)

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and (user_id in self.cfg.admin_ids or self.storage.is_admin(user_id))

    # ============================================================ клавіатури
    def regions_kb(self) -> InlineKeyboardMarkup:
        rows = [[InlineKeyboardButton(text=self.region_name(r), callback_data=f"r:{r}")] for r in self.cfg.regions]
        region, group = self.cfg.default_region, self.cfg.default_group
        if region in self.cfg.regions and group:
            data = self.cache.get(region)
            name = data.group_name(group) if data else group.replace("GPV", "Черга ")
            rows.insert(0, [InlineKeyboardButton(
                text=f"⚡ {self.region_name(region)} · {name}", callback_data=f"g:{region}:{group}",
            )])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _grid(buttons: list[InlineKeyboardButton], width: int) -> list[list[InlineKeyboardButton]]:
        return [buttons[i:i + width] for i in range(0, len(buttons), width)]

    def queues_kb(self, region: str, groups: list[str]) -> InlineKeyboardMarkup:
        majors: dict[str, list[str]] = {}
        plain = []
        for g in groups:
            m = re.fullmatch(r"GPV(\d+)\.(\d+)", g)
            if m:
                majors.setdefault(m.group(1), []).append(g)
            else:
                plain.append(g)
        if plain or not majors:
            buttons = [InlineKeyboardButton(text=g, callback_data=f"g:{region}:{g}") for g in groups]
            rows = self._grid(buttons, 3)
        else:
            buttons = []
            for major, subs in sorted(majors.items(), key=lambda kv: int(kv[0])):
                if len(subs) == 1:
                    buttons.append(InlineKeyboardButton(text=major, callback_data=f"g:{region}:{subs[0]}"))
                else:
                    buttons.append(InlineKeyboardButton(text=major, callback_data=f"q:{region}:{major}"))
            rows = self._grid(buttons, 5)
        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="back")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def subqueues_kb(self, region: str, data: RegionData, major: str) -> InlineKeyboardMarkup:
        subs = [g for g in data.groups() if re.fullmatch(rf"GPV{re.escape(major)}\.\d+", g)]
        buttons = [InlineKeyboardButton(text=data.group_name(g), callback_data=f"g:{region}:{g}") for g in subs]
        rows = self._grid(buttons, 2)
        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"r:{region}")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def night_button(self, chat_id: int, screen: str) -> InlineKeyboardButton:
        """Перемикач звуку вночі; у кнопці — бажаний стан, тож подвійне натискання нічого не ламає."""
        on = self.storage.night_sound(chat_id)
        return InlineKeyboardButton(
            text="🌙 Вимкнути звук уночі" if on else "🔔 Увімкнути звук уночі",
            callback_data=f"n:{screen}:{0 if on else 1}",
        )

    def night_text_kb(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        text = night_status(self.storage.night_sound(chat_id)) + \
            "\nСтосується нових графіків і змін; удень усе приходить як завжди."
        return text, InlineKeyboardMarkup(inline_keyboard=[[self.night_button(chat_id, "night")]])

    async def my_text_kb(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        subs = self.storage.user_subscriptions(chat_id)
        rows = []
        if not subs:
            text = "У вас поки немає підписок. Натисніть «➕ Додати чергу»."
        else:
            lines = ["<b>Ваші черги:</b>"]
            for region, group in subs:
                data = self.cache.get(region)
                name = " · ".join(x for x in (self.place_label(region), self.group_label(region, group)) if x)
                lines.append(f"• {name}")
                rows.append([InlineKeyboardButton(text=f"❌ {name}", callback_data=f"u:{region}:{group}")])
            lines.append("\nНатисніть на чергу, щоб відписатися.")
            lines.append("\n" + night_status(self.storage.night_sound(chat_id)))
            rows.append([self.night_button(chat_id, "my")])
            text = "\n".join(lines)
        rows.append([InlineKeyboardButton(text=BTN_ADD, callback_data="back")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    # ============================================================ хендлери
    def _register(self) -> None:
        dp = self.dp

        async def track_user(handler, event, data):
            chat = event.message.chat if isinstance(event, CallbackQuery) and event.message else getattr(event, "chat", None)
            if chat is not None:
                try:
                    self.storage.touch_user(chat.id, *_chat_info(chat))
                except Exception:  # noqa: BLE001
                    log.exception("Не вдалося записати користувача")
            return await handler(event, data)

        dp.message.outer_middleware(track_user)
        dp.callback_query.outer_middleware(track_user)

        if self.cfg.fixed_queues:
            self._register_fixed()

        @dp.message(CommandStart())
        @dp.message(F.text == BTN_ADD)
        async def start(message: Message) -> None:
            if message.text != BTN_ADD:
                await message.answer(self.welcome(), reply_markup=MAIN_KB)
            await message.answer("Оберіть регіон:", reply_markup=self.regions_kb())

        @dp.message(Command("help"))
        async def help_(message: Message) -> None:
            await message.answer(self.help(), reply_markup=MAIN_KB)

        @dp.message(Command("now"))
        @dp.message(F.text == BTN_NOW)
        async def now(message: Message) -> None:
            subs = self.storage.user_subscriptions(message.chat.id)
            if not subs:
                await message.answer("Спершу оберіть свою чергу 👇", reply_markup=self.regions_kb())
                return
            for region, group in subs:
                await self.send_current(message.chat.id, region, group)

        @dp.message(Command("my"))
        @dp.message(F.text == BTN_MY)
        async def my(message: Message) -> None:
            text, kb = await self.my_text_kb(message.chat.id)
            await message.answer(text, reply_markup=kb)

        @dp.message(Command("night"))
        async def night(message: Message) -> None:
            text, kb = self.night_text_kb(message.chat.id)
            await message.answer(text, reply_markup=kb)

        @dp.callback_query(F.data.regexp(r"^n:(my|night):[01]$"))
        async def toggle_night(cb: CallbackQuery) -> None:
            _, screen, value = cb.data.split(":")
            chat_id = cb.message.chat.id
            self.storage.set_night_sound(chat_id, value == "1")
            text, kb = await self.my_text_kb(chat_id) if screen == "my" else self.night_text_kb(chat_id)
            await _edit(cb, text, reply_markup=kb)
            await cb.answer("Звук уночі ввімкнено" if value == "1" else "Уночі — без звуку")

        @dp.message(Command("stop"))
        async def stop(message: Message) -> None:
            n = self.storage.unsubscribe(message.chat.id)
            await message.answer(
                "🔕 Ви відписалися від усіх черг." if n else "У вас і так немає підписок.",
                reply_markup=MAIN_KB,
            )

        @dp.message(Command("admin"))
        async def admin(message: Message) -> None:
            code = (message.text or "").split(maxsplit=1)[1:] or [""]
            if message.from_user and code[0].strip() == self.cfg.bot_token[-8:]:
                self.storage.add_admin(message.from_user.id)
                try:
                    await message.delete()  # прибрати код із чату
                except Exception:  # noqa: BLE001
                    pass
                await message.answer("🔑 Ви адміністратор бота.\n\n" + ADMIN_HELP)

        @dp.message(Command("stats"))
        async def stats(message: Message) -> None:
            if not self.is_admin(message.from_user and message.from_user.id):
                return
            st = self.storage.stats()
            lines = [
                "<b>📊 Статистика</b>",
                f"👥 Користувачів усього: <b>{st['users']}</b> (груп: {st['groups']})",
                f"✅ Активних: <b>{st['active']}</b> · 🚫 заблокували: {st['blocked']}",
                f"🔔 З підпискою: <b>{st['subscribed']}</b> (підписок: {st['subscriptions']})",
                f"🆕 Нових за добу: {st['new_day']} · за тиждень: {st['new_week']}",
                f"👀 Заходили за добу: {st['seen_day']}",
            ]
            if st["by_queue"]:
                lines += ["", "<b>Популярні черги:</b>"]
                for region, group, c in st["by_queue"]:
                    data = self.cache.get(region)
                    name = data.group_name(group) if data else group
                    lines.append(f"• {self.region_name(region)} · {name} — {c}")
            await message.answer("\n".join(lines))

        @dp.message(Command("users"))
        async def users(message: Message) -> None:
            if not self.is_admin(message.from_user and message.from_user.id):
                return
            rows = self.storage.users_list(40)
            lines = [f"<b>👥 Користувачі</b> (останні {len(rows)}, за останнім візитом):"]
            for chat_id, kind, username, name, first_seen, last_seen, blocked, subs in rows:
                who = escape(name or "без імені")
                if username:
                    who += f" @{escape(username)}"
                if kind and kind != "private":
                    who += " 👥"
                queues = ", ".join(
                    f"{self.region_name(r)} {g.replace('GPV', '')}"
                    for r, g in (x.split(":", 1) for x in subs.split(", "))
                ) if subs else "без підписки"
                seen = datetime.fromtimestamp(last_seen, self.cfg.tz).strftime("%d.%m %H:%M")
                lines.append(f"{'🚫' if blocked else '•'} {who} — {escape(queues)} · {seen}")
            text = "\n".join(lines)
            for i in range(0, len(text), 3800):
                await message.answer(text[i:i + 3800])

        @dp.message(Command("send"))
        async def send(message: Message) -> None:
            if not self.is_admin(message.from_user and message.from_user.id):
                return
            parts = (message.html_text or "").split(maxsplit=1)
            if len(parts) < 2:
                await message.answer("Напишіть так: <code>/send текст повідомлення</code>")
                return
            await message.answer("📤 Надсилаю всім…")
            ok, total = await self.broadcast_text(parts[1])
            await message.answer(f"✅ Доставлено {ok} з {total}")

        @dp.message(Command("broadcast"))
        async def broadcast(message: Message) -> None:
            if not self.is_admin(message.from_user and message.from_user.id):
                return
            await message.answer("📤 Надсилаю всім підписникам їхній актуальний графік…")
            n = await self.broadcast_current()
            await message.answer(f"✅ Надіслано в {n} чатів")

        @dp.callback_query(F.data == "back")
        async def back(cb: CallbackQuery) -> None:
            await _edit(cb, "Оберіть регіон:", reply_markup=self.regions_kb())
            await cb.answer()

        @dp.callback_query(F.data.startswith("r:"))
        async def choose_region(cb: CallbackQuery) -> None:
            region = cb.data.split(":", 1)[1]
            data = await self.get_data(region)
            if data is None or not data.groups():
                await cb.answer("Не вдалося отримати список черг, спробуйте пізніше", show_alert=True)
                return
            await _edit(
                cb,
                f"<b>{self.region_name(region)}</b>\nОберіть номер черги:",
                reply_markup=self.queues_kb(region, data.groups()),
            )
            await cb.answer()

        @dp.callback_query(F.data.startswith("q:"))
        async def choose_major(cb: CallbackQuery) -> None:
            _, region, major = cb.data.split(":", 2)
            data = await self.get_data(region)
            if data is None:
                await cb.answer("Не вдалося отримати дані", show_alert=True)
                return
            await _edit(
                cb,
                f"<b>{self.region_name(region)}</b> · черга {major}\nОберіть підчергу:",
                reply_markup=self.subqueues_kb(region, data, major),
            )
            await cb.answer()

        @dp.callback_query(F.data.startswith("g:"))
        async def choose_group(cb: CallbackQuery) -> None:
            _, region, group = cb.data.split(":", 2)
            chat_id = cb.message.chat.id
            data = await self.get_data(region)
            name = data.group_name(group) if data else group
            added = self.storage.subscribe(chat_id, region, group)
            await _edit(
                cb,
                f"✅ {'Підписка оформлена' if added else 'Ви вже підписані'}: "
                f"<b>{self.region_name(region)} · {name}</b>\n\n"
                "Надсилатиму графік на завтра, щойно він з’явиться, і всі зміни."
            )
            await cb.answer()
            await self.send_current(chat_id, region, group)

        @dp.callback_query(F.data.startswith("u:"))
        async def unsubscribe(cb: CallbackQuery) -> None:
            _, region, group = cb.data.split(":", 2)
            self.storage.unsubscribe(cb.message.chat.id, region, group)
            text, kb = await self.my_text_kb(cb.message.chat.id)
            await _edit(cb, text, reply_markup=kb)
            await cb.answer("Відписано")

    def _register_fixed(self) -> None:
        """Обмежений набір черг: /start одразу пропонує черги, без регіонів. Реєструється першим."""
        dp = self.dp

        async def offer(chat_id: int) -> None:
            await self.ensure_fixed_data()
            queues = self.allowed_queues()
            if len(queues) == 1:  # одна черга — одразу підписуємо
                region, group = queues[0]
                self.storage.subscribe(chat_id, region, group)
                await self.bot.send_message(chat_id, f"✅ Ви підписані: <b>{self.group_label(region, group)}</b>")
                await self.send_current(chat_id, region, group)
                return
            if not queues:
                await self.bot.send_message(chat_id, "😔 Не вдалося отримати список черг з сайту ДТЕК. Спробуйте пізніше.")
                return
            await self.bot.send_message(chat_id, "Оберіть свою чергу:", reply_markup=self.fixed_kb(chat_id))

        @dp.message(CommandStart())
        async def f_start(message: Message) -> None:
            subs = [s for s in self.storage.user_subscriptions(message.chat.id) if self.is_allowed(*s)]
            if subs:  # уже користується — коротко
                names = ", ".join(self.group_label(r, g) for r, g in subs)
                await message.answer(f"👋 З поверненням! Ваші черги: <b>{names}</b>.\n"
                                     "Довідка — /help", reply_markup=MAIN_KB)
            else:
                await message.answer(self.welcome(), reply_markup=MAIN_KB)
            await offer(message.chat.id)

        @dp.message(F.text == BTN_ADD)
        async def f_add(message: Message) -> None:
            await offer(message.chat.id)

        @dp.message(Command("now"))
        @dp.message(F.text == BTN_NOW)
        async def f_now(message: Message) -> None:
            subs = [s for s in self.storage.user_subscriptions(message.chat.id) if self.is_allowed(*s)]
            if not subs:
                await offer(message.chat.id)
                return
            for region, group in subs:
                await self.send_current(message.chat.id, region, group)

        @dp.callback_query(F.data.startswith("g:"))
        async def f_choose(cb: CallbackQuery) -> None:
            _, region, group = cb.data.split(":", 2)
            if not self.is_allowed(region, group):
                await cb.answer("Ця черга більше не підтримується", show_alert=True)
                return
            await self.ensure_fixed_data()
            chat_id = cb.message.chat.id
            added = self.storage.subscribe(chat_id, region, group)
            await cb.answer("Підписано" if added else "Ви вже підписані")
            await _edit(
                cb,
                f"✅ {'Підписка оформлена' if added else 'Ви вже підписані'}: <b>{self.group_label(region, group)}</b>\n\n"
                "Надсилатиму графік на завтра, щойно він з’явиться, і всі зміни.\n"
                "Можна підписатися ще на одну чергу 👇",
                reply_markup=self.fixed_kb(chat_id),
            )
            await self.send_current(chat_id, region, group)

        @dp.callback_query(F.data.regexp(r"^(r|q):") | (F.data == "back"))
        async def f_old_buttons(cb: CallbackQuery) -> None:
            await self.ensure_fixed_data()
            await _edit(cb, "Оберіть свою чергу:", reply_markup=self.fixed_kb(cb.message.chat.id))
            await cb.answer()

    # ================================================================ запуск
    async def run(self) -> None:
        if self.cfg.fixed_queues:
            commands = [
                BotCommand(command="start", description="Обрати чергу"),
                BotCommand(command="now", description="Графік на сьогодні і завтра"),
                BotCommand(command="my", description="Мої черги / відписатися"),
                BotCommand(command="night", description="Звук уночі"),
                BotCommand(command="stop", description="Відписатися від усього"),
                BotCommand(command="help", description="Допомога"),
            ]
        else:
            commands = None
        await self.bot.set_my_commands(commands or [
            BotCommand(command="start", description="Підписатися на чергу"),
            BotCommand(command="now", description="Графік на сьогодні і завтра"),
            BotCommand(command="my", description="Мої черги / відписатися"),
            BotCommand(command="night", description="Звук уночі"),
            BotCommand(command="stop", description="Відписатися від усього"),
            BotCommand(command="help", description="Допомога"),
        ])
        await apply_branding(self.bot, self.storage, self.cfg.regions)
        checker = asyncio.create_task(self.checker_loop())
        if self.cfg.max_runtime > 0:
            async def stop_later() -> None:
                await asyncio.sleep(self.cfg.max_runtime)
                log.info("Минуло MAX_RUNTIME=%s с — зупиняюся", self.cfg.max_runtime)
                await self.dp.stop_polling()
            asyncio.create_task(stop_later())
        try:
            await self.dp.start_polling(self.bot, allowed_updates=self.dp.resolve_used_update_types())
        finally:
            checker.cancel()
            await self.http.aclose()
            await self.bot.session.close()
