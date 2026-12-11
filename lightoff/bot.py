"""Telegram-бот: підписки + фонова перевірка графіків кожні N хвилин."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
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
from .messages import CHANGED, CURRENT, HELP, NEW, WELCOME, schedule_text
from .render import render_schedule
from .render_clocks import render_clocks
from .render_dial import render_dial
from .schedule import RegionData, parse_payload, short_update
from .storage import Storage

log = logging.getLogger("lightoff")

BTN_NOW = "📅 Графік"
BTN_ADD = "➕ Додати чергу"
BTN_MY = "📋 Мої черги"

MAIN_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_NOW)], [KeyboardButton(text=BTN_ADD), KeyboardButton(text=BTN_MY)]],
    resize_keyboard=True,
    is_persistent=True,
)


@dataclass
class Notification:
    kind: str
    region: str
    group: str
    day: date
    slots: str
    old_slots: str | None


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
        self._register()

    # ================================================================ дані
    def now(self) -> datetime:
        return datetime.now(self.cfg.tz)

    def region_name(self, region: str) -> str:
        return REGION_NAMES.get(region, region)

    async def fetch(self, region: str) -> RegionData:
        url = self.cfg.source_url(region)
        params = {"t": str(int(time.time()))} if url.endswith(".json") else None  # обхід кешу CDN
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
            for group, slots in data.days[day].items():
                old = self.storage.get_slots(region, group, day)
                if old == slots:
                    continue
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
        while True:
            started = time.monotonic()
            try:
                await self.check_all()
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
    async def _call(self, chat_id: int, coro_factory):
        """Виклик Bot API з повтором при флуд-контролі і відпискою заблокованих чатів."""
        for _ in range(4):
            try:
                return await coro_factory()
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramForbiddenError:
                log.info("Чат %s заблокував бота — видаляю підписки", chat_id)
                self.storage.unsubscribe(chat_id)
                return None
            except TelegramBadRequest as exc:
                if "chat not found" in str(exc).lower():
                    self.storage.unsubscribe(chat_id)
                else:
                    log.warning("Помилка відправки в %s: %s", chat_id, exc)
                return None
            except Exception as exc:  # noqa: BLE001
                log.warning("Помилка відправки в %s: %s", chat_id, exc)
                await asyncio.sleep(2)
        return None

    async def send_schedule(
        self, chat_id: int, region: str, group: str, day: date, slots: str, updated_raw: str | None,
        *, kind: str, old_slots: str | None = None,
    ) -> None:
        data = self.cache.get(region)
        group_name = data.group_name(group) if data else group
        updated = short_update(updated_raw)

        style = self.cfg.image_style
        key = f"{day.isoformat()}:{region}:{group}:" + hashlib.sha1(f"{slots}|{updated}|{style}".encode()).hexdigest()[:16]
        file_id = self.storage.get_photo(key)
        if file_id:
            photo = file_id
        else:
            render = {"dial": render_dial, "clocks": render_clocks}.get(style, render_schedule)
            png = await asyncio.to_thread(render, day, group_name, slots, updated, self.region_name(region))
            photo = BufferedInputFile(png, filename=f"{group}_{day.isoformat()}.png")

        msg = await self._call(chat_id, lambda: self.bot.send_photo(chat_id, photo))
        if msg is None:
            return
        if not file_id and msg.photo:
            self.storage.save_photo(key, msg.photo[-1].file_id)

        # Одразу наступним повідомленням — текст
        text = schedule_text(
            kind=kind, day=day, now=self.now(), region_name=self.region_name(region),
            group_name=group_name, slots=slots, updated=updated, old_slots=old_slots,
        )
        await self._call(chat_id, lambda: self.bot.send_message(chat_id, text, reply_markup=MAIN_KB))

    async def send_current(self, chat_id: int, region: str, group: str) -> bool:
        data = await self.get_data(region)
        if data is None:
            await self.bot.send_message(chat_id, "😔 Не вдалося отримати дані з сайту ДТЕК. Спробуйте трохи пізніше.")
            return False
        today = self.now().date()
        sent = False
        for day in sorted(data.days):
            if day < today or group not in data.days[day]:
                continue
            await self.send_schedule(chat_id, region, group, day, data.days[day][group], data.updated, kind=CURRENT)
            sent = True
        if not sent:
            await self.bot.send_message(
                chat_id,
                f"ℹ️ Для {self.region_name(region)} · {data.group_name(group)} графіка поки немає. "
                "Щойно він з’явиться — я надішлю.",
            )
        return sent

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

    async def my_text_kb(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        subs = self.storage.user_subscriptions(chat_id)
        rows = []
        if not subs:
            text = "У вас поки немає підписок. Натисніть «➕ Додати чергу»."
        else:
            lines = ["<b>Ваші черги:</b>"]
            for region, group in subs:
                data = self.cache.get(region)
                name = f"{self.region_name(region)} · {data.group_name(group) if data else group}"
                lines.append(f"• {name}")
                rows.append([InlineKeyboardButton(text=f"❌ {name}", callback_data=f"u:{region}:{group}")])
            lines.append("\nНатисніть на чергу, щоб відписатися.")
            text = "\n".join(lines)
        rows.append([InlineKeyboardButton(text=BTN_ADD, callback_data="back")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    # ============================================================ хендлери
    def _register(self) -> None:
        dp = self.dp

        @dp.message(CommandStart())
        @dp.message(F.text == BTN_ADD)
        async def start(message: Message) -> None:
            if message.text != BTN_ADD:
                await message.answer(WELCOME, reply_markup=MAIN_KB)
            await message.answer("Оберіть регіон:", reply_markup=self.regions_kb())

        @dp.message(Command("help"))
        async def help_(message: Message) -> None:
            await message.answer(HELP, reply_markup=MAIN_KB)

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

        @dp.message(Command("stop"))
        async def stop(message: Message) -> None:
            n = self.storage.unsubscribe(message.chat.id)
            await message.answer(
                "🔕 Ви відписалися від усіх черг." if n else "У вас і так немає підписок.",
                reply_markup=MAIN_KB,
            )

        @dp.message(Command("stats"))
        async def stats(message: Message) -> None:
            if message.from_user and message.from_user.id in self.cfg.admin_ids:
                users, subs = self.storage.stats()
                await message.answer(f"👥 Чатів: {users}\n🔔 Підписок: {subs}")

        @dp.callback_query(F.data == "back")
        async def back(cb: CallbackQuery) -> None:
            await cb.message.edit_text("Оберіть регіон:", reply_markup=self.regions_kb())
            await cb.answer()

        @dp.callback_query(F.data.startswith("r:"))
        async def choose_region(cb: CallbackQuery) -> None:
            region = cb.data.split(":", 1)[1]
            data = await self.get_data(region)
            if data is None or not data.groups():
                await cb.answer("Не вдалося отримати список черг, спробуйте пізніше", show_alert=True)
                return
            await cb.message.edit_text(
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
            await cb.message.edit_text(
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
            await cb.message.edit_text(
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
            await cb.message.edit_text(text, reply_markup=kb)
            await cb.answer("Відписано")

    # ================================================================ запуск
    async def run(self) -> None:
        await self.bot.set_my_commands([
            BotCommand(command="start", description="Підписатися на чергу"),
            BotCommand(command="now", description="Графік на сьогодні і завтра"),
            BotCommand(command="my", description="Мої черги / відписатися"),
            BotCommand(command="stop", description="Відписатися від усього"),
            BotCommand(command="help", description="Допомога"),
        ])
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
