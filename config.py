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


# 3 категории двухколёсной мототехники на Kleinanzeigen (c305, без квадроциклов)
CATEGORIES: dict[str, CategoryConfig] = {
    "motorrad": CategoryConfig(
        key="motorrad",
        title_ru="Мотоцикл",
        emoji="🏍",
        path_slug="motorrad",
        filter_param="+motorraeder_roller.type_s:motorrad",
    ),
    "roller": CategoryConfig(
        key="roller",
        title_ru="Скутер / Роллер",
        emoji="🛵",
        path_slug="roller",
        filter_param="+motorraeder_roller.type_s:roller",
    ),
    "mofa": CategoryConfig(
        key="mofa",
        title_ru="Мопед / Мофа",
        emoji="🚲",
        path_slug="mofa",
        filter_param="+motorraeder_roller.type_s:mofa",
    ),
}

# Параметры поиска: 06618 (Naumburg, l2333) + 100 км, до 600 €, частные продавцы
POSTAL_CODE: str = os.getenv("KLEINANZEIGEN_PLZ", "06618").strip()
LOCATION_ID: str = os.getenv("KLEINANZEIGEN_LOCATION_ID", "l2333").strip()
RADIUS_KM: int = int(os.getenv("KLEINANZEIGEN_RADIUS_KM", "100"))
MAX_PRICE: int = int(os.getenv("KLEINANZEIGEN_MAX_PRICE", "600"))
MIN_PRICE: int = int(os.getenv("KLEINANZEIGEN_MIN_PRICE", "0"))

TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()

CHECK_INTERVAL_SECONDS: int = int(os.getenv("CHECK_INTERVAL_SECONDS", "180"))
SEEN_ADS_FILE: Path = BASE_DIR / os.getenv("SEEN_ADS_FILE", "seen_ads.json")
