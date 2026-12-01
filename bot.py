from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import sys
from pathlib import Path
import httpx

from config import (
    CATEGORIES,
    CHECK_INTERVAL_SECONDS,
    POSTAL_CODE,
    SEEN_ADS_FILE,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
)
from scraper import Listing, enrich_listing_details, fetch_category_listings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
)
logger = logging.getLogger("moto_notifier")

MAX_STORED_IDS = 4000


def load_seen_ids(path: Path) -> tuple[list[str], bool]:
    if not path.exists():
        return [], True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data], len(data) == 0
    except Exception as exc:
        logger.warning("Could not read %s: %s", path, exc)
    return [], True


def save_seen_ids(path: Path, ordered_ids: list[str]) -> None:
    unique: list[str] = list(dict.fromkeys(ordered_ids))[-MAX_STORED_IDS:]
    path.write_text(json.dumps(unique, indent=2), encoding="utf-8")


def format_notification(item: Listing) -> str:
    lines: list[str] = []

    if item.is_hot_deal:
        reasons_str = ", ".join(item.hot_reasons)
        lines.append(f"🔥 <b>ЖИВОЙ ВАРИАНТ ({html.escape(reasons_str)})</b>")

    lines.append(
        f"{item.category_emoji} <b>{html.escape(item.category_title_ru)}</b> — "
        f"<b>{html.escape(item.price)}</b>"
    )
    lines.append(f"<b>{html.escape(item.title)}</b>")

    # Строка характеристик со страницы объявления
    spec_parts: list[str] = []
    if item.year:
        spec_parts.append(f"📅 {html.escape(item.year)}")
    if item.mileage:
        spec_parts.append(f"🛣 {html.escape(item.mileage)}")
    if item.displacement:
        spec_parts.append(f"⚙️ {html.escape(item.displacement)}")
    if item.power:
        spec_parts.append(f"💪 {html.escape(item.power)}")
    if item.hu_until:
        spec_parts.append(f"✅ TÜV: {html.escape(item.hu_until)}")

    if spec_parts:
        lines.append(" • ".join(spec_parts))

    loc = html.escape(item.location) if item.location else POSTAL_CODE
    if item.distance:
        loc = f"{loc} ({html.escape(item.distance)})"
    meta = f"📍 {loc}"
    if item.posted_at:
        meta = f"{meta} • {html.escape(item.posted_at)}"
    lines.append(meta)

    desc = (item.full_description or item.preview_description).strip()
    if desc:
        short_desc = desc[:240].rstrip() + ("..." if len(desc) > 240 else "")
        lines.append(f"\n<i>{html.escape(short_desc)}</i>")

    caption = "\n".join(lines)
    if len(caption) > 1020:
        caption = caption[:1017] + "..."
    return caption


async def resolve_chat_id(tg_client: httpx.AsyncClient) -> str:
    if TELEGRAM_CHAT_ID:
        return TELEGRAM_CHAT_ID
    resp = await tg_client.get(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates",
        params={"limit": 10},
    )
    data = resp.json()
    for upd in reversed(data.get("result", [])):
        msg = upd.get("message") or upd.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if chat.get("id"):
            return str(chat["id"])
    raise RuntimeError(
        "TELEGRAM_CHAT_ID не указан. Укажите TELEGRAM_CHAT_ID или напишите боту любое сообщение."
    )


async def _post_with_retry(
    tg_client: httpx.AsyncClient, url: str, payload: dict
) -> httpx.Response:
    for _ in range(3):
        resp = await tg_client.post(url, json=payload)
        if resp.status_code == 429:
            retry_after = int(
                resp.json().get("parameters", {}).get("retry_after", 5)
            )
            await asyncio.sleep(retry_after + 1)
            continue
        return resp
    return resp


async def send_telegram_alert(
    tg_client: httpx.AsyncClient, chat_id: str, item: Listing
) -> None:
    api_base = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
    caption = format_notification(item)
    reply_markup = {
        "inline_keyboard": [[{"text": "🔗 Открыть объявление", "url": item.url}]]
    }

    if item.image_url:
        resp = await _post_with_retry(
            tg_client,
            f"{api_base}/sendPhoto",
            {
                "chat_id": chat_id,
                "photo": item.image_url,
                "caption": caption,
                "parse_mode": "HTML",
                "reply_markup": reply_markup,
            },
        )
        if resp.status_code == 200 and resp.json().get("ok"):
            return

    resp = await _post_with_retry(
        tg_client,
        f"{api_base}/sendMessage",
        {
            "chat_id": chat_id,
            "text": caption,
            "parse_mode": "HTML",
            "reply_markup": reply_markup,
            "disable_web_page_preview": False,
        },
    )
    resp.raise_for_status()


async def run_check_cycle() -> int:
    seen_list, is_first_run = load_seen_ids(SEEN_ADS_FILE)
    seen_set = set(seen_list)

    candidates: list[Listing] = []
    fetched_ids: list[str] = []

    for cat_key in CATEGORIES:
        try:
            items = await fetch_category_listings(cat_key)
        except Exception as exc:
            logger.warning("Ошибка загрузки категории %s: %s", cat_key, exc)
            continue

        for it in items:
            fetched_ids.append(it.ad_id)
            if it.ad_id not in seen_set:
                seen_set.add(it.ad_id)
                candidates.append(it)

        await asyncio.sleep(0.8)

    if not fetched_ids:
        logger.warning("Не получено ни одного объявления (проверьте соединение).")
        return 0

    async with httpx.AsyncClient(timeout=20.0) as tg_client:
        chat_id = await resolve_chat_id(tg_client)

        if is_first_run:
            sent_preview = 0
            for it in candidates:
                enriched = await enrich_listing_details(it)
                if enriched is not None:
                    await send_telegram_alert(tg_client, chat_id, enriched)
                    sent_preview = 1
                    break
            save_seen_ids(SEEN_ADS_FILE, [*seen_list, *fetched_ids])
            logger.info(
                "База инициализирована (%d объявлений запомнено, отправлено %d тестовое).",
                len(fetched_ids),
                sent_preview,
            )
            return sent_preview

        if not candidates:
            logger.info("Новых объявлений нет.")
            return 0

        # Подгружаем полные характеристики для новых объявлений и фильтруем разборки
        sent = 0
        for it in reversed(candidates[:15]):
            enriched = await enrich_listing_details(it)
            if enriched is None:
                continue
            await send_telegram_alert(tg_client, chat_id, enriched)
            sent += 1
            await asyncio.sleep(0.5)

    save_seen_ids(SEEN_ADS_FILE, [*seen_list, *fetched_ids])
    logger.info("Отправлено новых объявлений: %d", sent)
    return sent


async def run_test_preview() -> None:
    """Принудительно отправляет по 1 свежему объявлению из каждой категории с полными характеристиками."""
    async with httpx.AsyncClient(timeout=20.0) as tg_client:
        chat_id = await resolve_chat_id(tg_client)
        sent = 0
        for cat_key in CATEGORIES:
            items = await fetch_category_listings(cat_key)
            for candidate in items[:5]:
                enriched = await enrich_listing_details(candidate)
                if enriched is not None:
                    await send_telegram_alert(tg_client, chat_id, enriched)
                    sent += 1
                    await asyncio.sleep(0.5)
                    break
        logger.info("Тест завершён: отправлено %d объявлений.", sent)


async def run_send_existing_hot(pages_per_category: int = 5) -> None:
    """Сканирует уже существующие объявления по категориям и отправляет все варианты с пометкой 🔥."""
    seen_list, _ = load_seen_ids(SEEN_ADS_FILE)
    all_candidates: list[Listing] = []
    seen_batch: set[str] = set()

    for cat_key in CATEGORIES:
        for page in range(1, pages_per_category + 1):
            try:
                items = await fetch_category_listings(cat_key, page=page)
            except Exception as exc:
                logger.warning("Ошибка загрузки %s стр.%d: %s", cat_key, page, exc)
                break
            if not items:
                break
            for it in items:
                if it.ad_id not in seen_batch:
                    seen_batch.add(it.ad_id)
                    all_candidates.append(it)
            await asyncio.sleep(0.4)

    logger.info("Найдено %d кандидатов, проверяю характеристики на 🔥...", len(all_candidates))

    sem = asyncio.Semaphore(4)

    async def _check(it: Listing) -> Listing | None:
        async with sem:
            res = await enrich_listing_details(it)
            await asyncio.sleep(0.25)
            return res

    enriched_all = await asyncio.gather(*(_check(c) for c in all_candidates))
    hot_items = [it for it in enriched_all if it is not None and it.is_hot_deal]

    logger.info("Найдено живых вариантов с 🔥: %d. Отправляю в Telegram...", len(hot_items))

    async with httpx.AsyncClient(timeout=25.0) as tg_client:
        chat_id = await resolve_chat_id(tg_client)
        sent = 0
        for it in hot_items:
            await send_telegram_alert(tg_client, chat_id, it)
            sent += 1
            await asyncio.sleep(0.8)

    save_seen_ids(SEEN_ADS_FILE, [*seen_list, *(c.ad_id for c in all_candidates)])
    logger.info("Готово! Отправлено объявлений с 🔥: %d", sent)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--once",
        action="store_true",
        help="Проверить один раз и завершиться (для GitHub Actions)",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Прислать по 1 свежему объявлению из каждой категории для проверки",
    )
    parser.add_argument(
        "--send-hot",
        action="store_true",
        help="Найти и отправить все существующие объявления с пометкой 🔥",
    )
    args = parser.parse_args()

    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("Не задан TELEGRAM_BOT_TOKEN!")
        sys.exit(1)

    if args.send_hot:
        await run_send_existing_hot()
        return

    if args.test:
        await run_test_preview()
        return

    if args.once:
        await run_check_cycle()
        return

    logger.info(
        "Запущен непрерывный мониторинг (интервал %d сек)...", CHECK_INTERVAL_SECONDS
    )
    while True:
        try:
            await run_check_cycle()
        except Exception as exc:
            logger.exception("Ошибка в цикле проверки: %s", exc)
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
