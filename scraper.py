from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from bs4 import BeautifulSoup, Tag
import httpx

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:
    CurlAsyncSession = None  # type: ignore[assignment]

from config import (
    CATEGORIES,
    CategoryConfig,
    LOCATION_ID,
    MAX_PRICE,
    MIN_PRICE,
    POSTAL_CODE,
    RADIUS_KM,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://www.kleinanzeigen.de"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
}

# 1. Объявления «Куплю / Ищу / Только обмен / Аренда»
WANTED_OR_RENT_RE = re.compile(
    r"(^\s*(suche\b|suche:|kaufe\b|ankauf\b|wir\s+kaufen\b|gesucht\b|tausche\b))|"
    r"\b(vermietung|zu\s+vermieten)\b",
    re.IGNORECASE,
)

# 2a. Мопеды, мофа, 50-кубовые скутеры/роллеры (проверяем по заголовку + по кубатуре <= 55 ccm)
MOPED_TITLE_RE = re.compile(
    r"\b("
    r"mofa|moped|mokick|motorroller|roller\b|kleinkraftrad|s50|s51|kr51|schwalbe|sr50|spatz|star\s+sr4|"
    r"25\s*km/?h|45\s*km/?h|49\s*ccm|50\s*ccm|50ccm|49ccm"
    r")\b",
    re.IGNORECASE,
)

# 2b. Электросамокаты (E-Scooter / Kickscooter) и инвалидные коляски (в заголовке или описании)
KICK_SCOOTER_RE = re.compile(
    r"\b("
    r"e-scooter|e\s+scooter|escooter|elektroscooter|elektro-scooter|elektroroller|"
    r"tretroller|stehroller|kickscooter|kick-scooter|cityroller|ekfv|"
    r"faltbar(er|es)?|klappbar(er|es)?|faltschloss|"
    r"xiaomi|ninebot|segway|soflow|vmax|iscooter|i-scooter|kukirin|fynzo|"
    r"streetbooster|egret|io\s*hawk|evercross|odys|navee|epf-1|epf-2|epowerfun|"
    r"trittbrett|joyor|hitway|doc\s+green|iconbit|zwheel|moovi|mi\s+scooter|"
    r"seniorenmobil|seniorenroller|krankenfahrstuhl"
    r")\b",
    re.IGNORECASE,
)

# 3. Квадроциклы, детская техника, питбайки-игрушки, разборки, запчасти, шины/диски, аксессуары, сувениры
HARD_JUNK_RE = re.compile(
    r"\b("
    r"quad|atv|kinderquad|kindermotorrad|kindercross|kinderroller|kindermoped|"
    r"kinder\s+(quad|atv|cross|motorrad|moped)|für\s+kids|für\s+kinder|"
    r"pocketbike|pocket\s*bike|pocket\s*quad|minibike|mini\s*bike|mini\s*cross|laufrad|"
    r"36\s*v(olt)?|48\s*v(olt)?|([2-9]\d{2}|1[0-9]{3})\s*w\s+abe|"
    r"schlachtfest|wird\s+geschlachtet|in\s+einzelteilen|nur\s+in\s+teilen|nur\s+teile|"
    r"teileverkauf|ersatzteilspender|teileträger|ersatzteilträger|teilespender|"
    r"plastikteile|verkleidungsteile|motorteile|ersatzteilpaket|teilepaket|"
    r"kompletträder|komplettrad|radsatz|felgensatz|stahlfelgen|alufelgen|"
    r"geländereifen|winterreifen|sommerreifen|stollenreifen|motorradreifen|"
    r"lacksatz|tankset|tank\s+set|zylinderkit|zylinderkitt|kupplungsfeder|"
    r"endschalldämpfer|auspuffanlage|lenkererhöhung|zündbox|rennzündung|"
    r"hinterachse|vorderachse|kickstarter|schutzblech|kotflügel|rücklichthalterung|"
    r"bremsbeläge|bremsscheibe|bremssattel|kabelbaum|lichtmaschine|federbein|"
    r"wp\s+feder|gabelbrücke|kettensatz|ladegerät|steuergerät|hilfsmotor(en)?|"
    r"auffahrrampe(n)?|auffahrampen?|hebebühne|montageständer|motorradwippe|"
    r"quadbox|transportbox|frontbumper|heckbumper|"
    r"heckbügel|nerfbars|spurverbreiterung|schneeschild|seilwinde|mopedanhänger|"
    r"sitzpank|universelle\s+sitzbank|sitzbank\s+für|"
    r"motorradjacke|motorradhose|motorradhelm|integralhelm|crosshelm|lederkombi|motorradstiefel|"
    r"reparaturanleitung|betriebsanleitung|werkstatthandbuch|prospekt|postkarte|"
    r"modellauto|räuchermännl|blechschild|metall\s+emblem|schlüsselanhänger"
    r")\b",
    re.IGNORECASE,
)

# Запчасти и шины в ЗАГОЛОВКЕ (отсекаются, если перед ними нет "mit / inkl / neu...", чтобы не задеть "Roller mit neuen Reifen")
TITLE_ONLY_PARTS_RE = re.compile(
    r"(?<!mit\s)(?<!inkl\.\s)(?<!inkl\s)(?<!neuer\s)(?<!neue\s)(?<!neuen\s)(?<!neues\s)(?<!neuem\s)\b("
    r"reifen|felgen|ersatzteile?|einzelteile|auspuff|krümmer|endtopf|schalldämpfer|"
    r"vergaser|zylinder(kopf)?|kurbelwelle|kupplung|stoßdämpfer|telegabel|"
    r"tachometer|blinker\s*set|scheinwerfer|rücklicht|sitzbank|benzintank|"
    r"verkleidung|windschild|spiegel\s*set|hinterrad|vorderrad|"
    r"motorblock|rumpfmotor|akku|batterie|koffersatz|topcase|"
    r"hauptständer|fußrasten|emblem|anhänger|"
    r"rahmen\s+mit\s+papieren|rahmen\s+papiere|fahrgestell\s+rahmen"
    r")\b",
    re.IGNORECASE,
)

# Сигналы серьёзной поломки/ДТП (не ставим значок 🔥)
DAMAGE_RE = re.compile(
    r"\b("
    r"unfallfahrzeug|totalschaden|motorschaden|getriebeschaden|rahmen\s+verzogen|"
    r"nicht\s+fahrbereit|bedingt\s+fahrbereit|springt\s+nicht\s+an|"
    r"keine\s+papiere|ohne\s+papiere|zum\s+ausschlachten|als\s+ersatzteil"
    r")\b",
    re.IGNORECASE,
)

# Положительные сигналы живого мотоцикла (для метки 🔥)
RUNNING_GOOD_RE = re.compile(
    r"\b("
    r"voll\s+fahrbereit|sofort\s+fahrbereit|ist\s+fahrbereit|\bfahrbereit\b|"
    r"läuft\s+einwandfrei|läuft\s+super|läuft\s+top|läuft\s+gut|springt\s+sofort\s+an|"
    r"tüv\s+neu|frischer\s+tüv"
    r")\b",
    re.IGNORECASE,
)

PAPERS_GOOD_RE = re.compile(
    r"\b(papiere\s+vorhanden|mit\s+papieren|original(e)?\s+papiere|betriebserlaubnis\s+vorhanden|fahrzeugbrief\s+vorhanden)\b",
    re.IGNORECASE,
)

PRICE_DIGITS_RE = re.compile(r"(\d[\d\.]*)")
YEAR_4DIGIT_RE = re.compile(r"(202[6-9]|203\d)")


@dataclass
class Listing:
    ad_id: str
    category_key: str
    category_title_ru: str
    category_emoji: str
    title: str
    price: str
    price_eur: int | None
    is_vb: bool
    location: str
    distance: str
    posted_at: str
    image_url: str | None
    url: str
    preview_description: str = ""
    # Детали со страницы самого объявления:
    brand: str = ""
    year: str = ""
    mileage: str = ""
    displacement: str = ""
    power: str = ""
    hu_until: str = ""
    transmission: str = ""
    full_description: str = ""
    is_hot_deal: bool = False
    hot_reasons: list[str] = field(default_factory=list)


def build_category_url(
    category_key: str,
    *,
    min_price: int = MIN_PRICE,
    max_price: int = MAX_PRICE,
    postal_code: str = POSTAL_CODE,
    location_id: str = LOCATION_ID,
    radius_km: int = RADIUS_KM,
    page: int = 1,
) -> str:
    cat: CategoryConfig = CATEGORIES[category_key]
    min_part = str(min_price) if min_price > 0 else ""
    price_segment = f"preis:{min_part}:{max_price}"
    page_segment = f"/seite:{page}" if page > 1 else ""

    return (
        f"{BASE_URL}/s-motorraeder-roller/{cat.path_slug}/{postal_code}"
        f"/anbieter:privat/anzeige:angebote/{price_segment}/sortierung:neuste"
        f"{page_segment}/c305{location_id}r{radius_km}{cat.filter_param}"
    )


def _parse_price(price_text: str) -> tuple[int | None, bool]:
    clean = " ".join(price_text.split())
    is_vb = "vb" in clean.lower()
    if "zu verschenken" in clean.lower():
        return 0, False
    match = PRICE_DIGITS_RE.search(clean)
    if not match:
        # Чистый "VB" без суммы -> price_eur=None, is_vb=True
        return None, is_vb
    try:
        return int(match.group(1).replace(".", "")), is_vb
    except ValueError:
        return None, is_vb


def _extract_best_image(article: Tag) -> str | None:
    img = article.select_one("[data-image-container] img, .imagebox img, img")
    if img is None:
        return None

    candidates: list[str] = []
    srcset = img.get("srcset")
    if isinstance(srcset, str) and srcset.strip():
        for part in srcset.split(","):
            url_part = part.strip().split(" ")[0]
            if url_part.startswith("http"):
                candidates.append(url_part)

    for attr in ("src", "data-imgsrc"):
        val = img.get(attr)
        if isinstance(val, str) and val.startswith("http"):
            candidates.append(val)

    if not candidates:
        return None

    return re.sub(r"\$_\d+\.AUTO", "$_57.AUTO", candidates[-1])


def is_junk_listing(title: str, description: str = "") -> bool:
    if WANTED_OR_RENT_RE.search(title):
        return True
    if MOPED_TITLE_RE.search(title):
        return True
    if KICK_SCOOTER_RE.search(title) or KICK_SCOOTER_RE.search(description):
        return True
    if HARD_JUNK_RE.search(title) or HARD_JUNK_RE.search(description):
        return True
    if TITLE_ONLY_PARTS_RE.search(title):
        return True
    return False


def _parse_article(article: Tag, cat: CategoryConfig) -> Listing | None:
    ad_id = str(article.get("data-adid", "")).strip()
    if not ad_id:
        return None

    raw_href = str(article.get("data-href", "")).strip()
    if not raw_href:
        link_el = article.select_one("h3 a[href], h2 a[href]")
        if link_el and link_el.get("href"):
            raw_href = str(link_el["href"]).strip()
    if not raw_href:
        return None
    url = raw_href if raw_href.startswith("http") else f"{BASE_URL}{raw_href}"

    title_el = article.select_one("h3, h2")
    title = title_el.get_text(" ", strip=True) if title_el else ""
    if not title:
        return None

    location = ""
    distance = ""
    posted_at = ""
    header_row = article.select_one("div.mb-xsmall.flex.items-start.justify-between")
    if header_row is not None:
        top_divs = header_row.find_all("div", recursive=False)
        if len(top_divs) >= 1:
            loc_spans = top_divs[0].find_all("span")
            if len(loc_spans) >= 1:
                location = loc_spans[0].get_text(" ", strip=True)
            if len(loc_spans) >= 2:
                distance = loc_spans[1].get_text(" ", strip=True).strip("()")
        if len(top_divs) >= 2:
            posted_at = top_divs[1].get_text(" ", strip=True)

    desc_el = article.select_one("p.text-onSurfaceSubdued")
    preview_desc = desc_el.get_text(" ", strip=True) if desc_el else ""

    # Ищем именно элемент цены (пропуская описание p.text-onSurfaceSubdued и зачёркнутую старую цену)
    price = "VB"
    for p_el in article.select("p"):
        classes = p_el.get("class") or []
        if "line-through" in classes or "text-onSurfaceSubdued" in classes:
            continue
        txt = " ".join(p_el.get_text(" ", strip=True).split())
        if len(txt) <= 30 and (
            "€" in txt or txt.upper() == "VB" or "verschenken" in txt.lower()
        ):
            price = txt
            break

    price_eur, is_vb = _parse_price(price)

    return Listing(
        ad_id=ad_id,
        category_key=cat.key,
        category_title_ru=cat.title_ru,
        category_emoji=cat.emoji,
        title=title,
        price=price,
        price_eur=price_eur,
        is_vb=is_vb,
        location=location,
        distance=distance,
        posted_at=posted_at,
        image_url=_extract_best_image(article),
        url=url,
        preview_description=preview_desc,
    )


def parse_listings_html(
    html: str,
    category_key: str,
    *,
    min_price: int = MIN_PRICE,
    max_price: int = MAX_PRICE,
) -> list[Listing]:
    cat = CATEGORIES[category_key]
    soup = BeautifulSoup(html, "lxml")

    main_table = soup.select_one("#srchrslt-adtable")
    if main_table is None:
        return []

    results: list[Listing] = []
    seen_ids: set[str] = set()

    for article in main_table.select("article[data-adid]"):
        if "Top-Anzeige" in article.get_text(" ", strip=True):
            continue

        item = _parse_article(article, cat)
        if item is None or item.ad_id in seen_ids:
            continue

        if is_junk_listing(item.title, item.preview_description):
            continue

        # Пропускаем и числовую цену <= max_price, и чистый "VB" (price_eur is None, is_vb=True)!
        if item.price_eur is not None:
            if item.price_eur > max_price:
                continue
            if min_price > 0 and item.price_eur < min_price:
                continue
        elif not item.is_vb and min_price > 0:
            continue

        seen_ids.add(item.ad_id)
        results.append(item)

    return results


def parse_detail_html(html: str, item: Listing) -> Listing:
    """Извлекает характеристики (год, пробег, кубатуру, мощность, TÜV) и полный текст описания."""
    soup = BeautifulSoup(html, "lxml")

    price_el = soup.select_one("#viewad-price")
    if price_el is not None:
        clean_price = " ".join(price_el.get_text(" ", strip=True).split())
        if clean_price:
            item.price = clean_price
            item.price_eur, item.is_vb = _parse_price(clean_price)

    specs: dict[str, str] = {}
    for li in soup.select(".addetailslist--detail"):
        val_el = li.select_one(".addetailslist--detail--value")
        val = val_el.get_text(" ", strip=True) if val_el else ""
        key = li.get_text(" ", strip=True).replace(val, "").strip()
        if key and val:
            specs[key.lower()] = val

    for k, v in specs.items():
        if "marke" in k and v.lower() != "weitere motorräder":
            item.brand = v
        elif "erstzulassung" in k:
            item.year = v
        elif "kilometerstand" in k:
            item.mileage = v
        elif "hubraum" in k:
            item.displacement = v
        elif "leistung" in k:
            item.power = v
        elif k.startswith("hu") or "tüv" in k:
            item.hu_until = v
        elif "getriebe" in k:
            item.transmission = v

    desc_el = soup.select_one("#viewad-description-text")
    if desc_el is not None:
        # Сохраняем аккуратные переносы строк
        lines = [
            " ".join(line.split())
            for line in desc_el.get_text("\n").splitlines()
            if line.strip()
        ]
        item.full_description = "\n".join(lines)
    elif item.preview_description:
        item.full_description = item.preview_description

    if not item.image_url:
        hero_img = soup.select_one("#viewad-image")
        if hero_img and isinstance(hero_img.get("src"), str):
            item.image_url = hero_img["src"]

    _evaluate_hot_deal(item)
    return item


def _evaluate_hot_deal(item: Listing) -> None:
    combined_text = f"{item.title}\n{item.full_description or item.preview_description}"
    if DAMAGE_RE.search(combined_text):
        item.is_hot_deal = False
        item.hot_reasons = []
        return

    reasons: list[str] = []
    if item.hu_until and YEAR_4DIGIT_RE.search(item.hu_until):
        reasons.append(f"TÜV до {item.hu_until}")
    elif re.search(r"\btüv\s*(neu|bis\s*0?\d\s*/\s*202[7-9]|bis\s*202[7-9])\b", combined_text, re.I):
        reasons.append("свежий TÜV")

    if RUNNING_GOOD_RE.search(combined_text):
        reasons.append("на ходу")

    if PAPERS_GOOD_RE.search(combined_text):
        reasons.append("с документами")

    if reasons:
        item.is_hot_deal = True
        item.hot_reasons = reasons


async def fetch_html(url: str) -> str:
    if CurlAsyncSession is not None:
        async with CurlAsyncSession(impersonate="chrome", timeout=25) as session:
            resp = await session.get(url, headers={"Accept-Language": "de-DE,de;q=0.9"})
            resp.raise_for_status()
            return resp.text

    async with httpx.AsyncClient(
        headers=DEFAULT_HEADERS, follow_redirects=True, timeout=25.0
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.text


HIDDEN_HIGH_PRICE_RE = re.compile(
    r"(?<!neupreis\s)(?<!rechnung\süber\s)\b(1\.[6-9]\d{2}|[2-9]\.?\d{3})\s*(€|euro|eur)\b",
    re.IGNORECASE,
)


def _is_under_55cc(displacement_str: str) -> bool:
    m = PRICE_DIGITS_RE.search(displacement_str)
    if not m:
        return False
    try:
        cc = int(m.group(1).replace(".", ""))
        return 0 < cc <= 55
    except ValueError:
        return False


async def fetch_category_listings(category_key: str, *, page: int = 1) -> list[Listing]:
    url = build_category_url(category_key, page=page)
    html = await fetch_html(url)
    return parse_listings_html(html, category_key)


async def enrich_listing_details(item: Listing) -> Listing | None:
    """Подгружает характеристики со страницы объявления; возвращает None, если обнаружен мопед <=50cc или запчасти."""
    try:
        detail_html = await fetch_html(item.url)
        parse_detail_html(detail_html, item)
        if is_junk_listing(item.title, item.full_description):
            return None
        if item.displacement and _is_under_55cc(item.displacement):
            return None
        if (item.price_eur is None or item.price_eur <= 15) and HIDDEN_HIGH_PRICE_RE.search(
            item.full_description
        ):
            return None
    except Exception as exc:
        logger.warning("Не удалось подгрузить детали %s: %s", item.ad_id, exc)
        _evaluate_hot_deal(item)
    return item
