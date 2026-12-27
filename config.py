from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class CategoryConfig:
    key: str
    title_ru: str
    emoji: str
    path_slug: str
    filter_param: str


# Только мотоциклы (Motorräder — без скутеров, мопедов и квадроциклов)
CATEGORIES: dict[str, CategoryConfig] = {
    "motorrad": CategoryConfig(
        key="motorrad",
        title_ru="Мотоцикл",
        emoji="🏍",
        path_slug="motorrad",
        filter_param="+motorraeder_roller.type_s:motorrad",
    ),
}

# Параметры поиска: 06618 (Naumburg, l2333) + 150 км, от 150 до 1500 € + VB, частные продавцы
POSTAL_CODE: str = os.getenv("KLEINANZEIGEN_PLZ", "06618").strip()
LOCATION_ID: str = os.getenv("KLEINANZEIGEN_LOCATION_ID", "l2333").strip()
RADIUS_KM: int = int(os.getenv("KLEINANZEIGEN_RADIUS_KM", "150"))
MIN_PRICE: int = int(os.getenv("KLEINANZEIGEN_MIN_PRICE", "150"))
MAX_PRICE: int = int(os.getenv("KLEINANZEIGEN_MAX_PRICE", "1500"))
PAGES_PER_CHECK: int = int(os.getenv("KLEINANZEIGEN_PAGES", "2"))

TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()

CHECK_INTERVAL_SECONDS: int = int(os.getenv("CHECK_INTERVAL_SECONDS", "45"))
SEEN_ADS_FILE: Path = BASE_DIR / os.getenv("SEEN_ADS_FILE", "seen_ads.json")
SEEN_PRICES_FILE: Path = BASE_DIR / os.getenv("SEEN_PRICES_FILE", "seen_prices.json")
