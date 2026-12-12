"""Налаштування бота. Усе береться зі змінних середовища (або файлу .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent

# Регіони ДТЕК: id -> назва для кнопок
REGION_NAMES: dict[str, str] = {
    "kyiv": "м. Київ",
    "kyiv-region": "Київщина",
    "odesa": "Одещина",
    "dnipro": "Дніпропетровщина",
}

DEFAULT_SOURCE = "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/{region}.json"


def _load_dotenv(path: Path) -> None:
    """Мінімальний парсер .env, щоб не тягнути зайву залежність."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Config:
    bot_token: str
    check_interval: int = 300
    regions: list[str] = field(default_factory=lambda: list(REGION_NAMES))
    source_template: str = DEFAULT_SOURCE
    source_overrides: dict[str, str] = field(default_factory=dict)
    db_path: Path = ROOT / "data" / "bot.db"
    tz: ZoneInfo = ZoneInfo("Europe/Kyiv")
    admin_ids: set[int] = field(default_factory=set)
    # Черга, яку бот пропонує першою кнопкою в /start (необов'язково)
    default_region: str | None = None
    default_group: str | None = None
    # Зупинитися через N секунд (для запуску в GitHub Actions змінами), 0 — працювати завжди
    max_runtime: int = 0
    # Стиль картинки: classic (вертикальна шкала) або dial (циферблат 24 год)
    image_style: str = "classic"
    # Разова розсилка актуального графіка всім підписникам: змініть тег — і після старту бот розішле
    broadcast_tag: str = ""
    # Обмежений набір черг [(регіон, група)]: /start одразу пропонує лише їх, без вибору регіону
    fixed_queues: list[tuple[str, str]] = field(default_factory=list)
    broadcast_text: str = ""
    # Токен GitHub: тоді дзеркало на GitHub читається через API — свіжі дані без кешу CDN
    github_token: str = ""

    def source_url(self, region: str) -> str:
        return self.source_overrides.get(region) or self.source_template.format(region=region)


def load_config() -> Config:
    _load_dotenv(ROOT / ".env")
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN не задано. Скопіюйте .env.example у .env і вкажіть токен від @BotFather.")

    regions = [r.strip() for r in os.environ.get("REGIONS", ",".join(REGION_NAMES)).split(",") if r.strip()]
    fixed: list[tuple[str, str]] = []
    for item in os.environ.get("FIXED_QUEUES", "").replace(" ", "").split(","):  # "odesa/3.1,odesa/6.1"
        if "/" in item:
            f_region, _, f_group = item.partition("/")
            # "*" — усі черги регіону (список береться з даних ДТЕК)
            fixed.append((f_region, "*" if f_group == "*" else _normalize_group(f_group) or ""))
    if fixed:
        regions = list(dict.fromkeys(r for r, _ in fixed))
    overrides = {}
    for region in regions:
        env_key = "SOURCE_URL_" + region.upper().replace("-", "_")
        if os.environ.get(env_key):
            overrides[region] = os.environ[env_key].strip()

    admin_ids = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}

    return Config(
        bot_token=token,
        check_interval=max(60, int(os.environ.get("CHECK_INTERVAL", "300"))),
        regions=regions,
        source_template=os.environ.get("SOURCE_TEMPLATE", DEFAULT_SOURCE).strip(),
        source_overrides=overrides,
        db_path=Path(os.environ.get("DB_PATH", str(ROOT / "data" / "bot.db"))),
        tz=ZoneInfo(os.environ.get("TIMEZONE", "Europe/Kyiv")),
        admin_ids=admin_ids,
        default_region=os.environ.get("DEFAULT_REGION", "").strip() or None,
        default_group=_normalize_group(os.environ.get("DEFAULT_GROUP", "")),
        max_runtime=int(os.environ.get("MAX_RUNTIME", "0") or 0),
        image_style=os.environ.get("IMAGE_STYLE", "classic").strip().lower() or "classic",
        broadcast_tag=os.environ.get("BROADCAST_TAG", "").strip(),
        fixed_queues=fixed,
        broadcast_text=os.environ.get("BROADCAST_TEXT", "").strip(),
        github_token=os.environ.get("SOURCE_GITHUB_TOKEN", "").strip(),
    )


def _normalize_group(value: str) -> str | None:
    """"3.1" або "GPV3.1" -> "GPV3.1"."""
    value = value.strip()
    if not value:
        return None
    return value if value.upper().startswith("GPV") else f"GPV{value}"
