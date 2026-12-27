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

# 1. Объявления «Куплю / Ищу / Только обмен / Аренда» (проверяем только по заголовку)
WANTED_OR_RENT_RE = re.compile(
    r"(^\s*(suche\b|suche:|kaufe\b|ankauf\b|wir\s+kaufen\b|gesucht\b|tausche\b))|"
    r"\b(vermietung|zu\s+vermieten)\b",
    re.IGNORECASE,
)

# 2. Мопеды, мофа, скутеры, макси-скутеры и питбайки (проверяем по заголовку + по кубатуре <= 105 ccm)
NON_MOTO_TITLE_RE = re.compile(
    r"\b("
    # Мопеды, мофа, Simson и 50-100cc
    r"mofa|moped|mokick|kleinkraftrad|hilfsmotor|saxonette|"
    r"simson|schwalbe|s50|s51|s70|sr50|sr4|spatz|habicht|sperber|hercules\s+prima|"
    r"puch\s+maxi|kreidler\s+flory|piaggio\s+(ciao|bravo|si)|"
    r"25\s*km/?h|45\s*km/?h|49\s*ccm|50\s*ccm|50ccm|49ccm|49\s*cc|80\s*ccm|98\s*ccm|98ccm|"
    # Скутеры и макси-скутеры (Großroller)
    r"motorroller|großroller|roller|scooter|maxi-?scooter|vespa|piaggio|gilera|kymco|"
    r"burgman|burgmann|teos|majesty|x-?max|n-?max|t-?max|cygnus|aerox|neox|"
    r"hexagon|beverly|mp3|otello|silver\s*wing|s-?wing|pantheon|foresight|forza|pcx|"
    r"sh\s*(125|150|300)|satelis|elystar|elyseo|speedfight|jetforce|vivacity|kisbee|"
    r"atlantic|leonardo|scarabeo|skyliner|mbk|znen|baotian|luxxon|sym\s+\w+|"
    # Питбайки / мини-кросс
    r"pitbike|pit\s+bike|dirtbike|dirt\s+bike|minicross|mini\s+cross|kxd\b|"
    # Немотоциклы (мебель и т.п.)
    r"tisch\b"
    r")\b",
    re.IGNORECASE,
)

# 3. Электросамокаты, квадроциклы, детские игрушки и разборка (безопасно проверять и в заголовке, и в описании)
DESC_SAFE_JUNK_RE = re.compile(
    r"\b("
    r"e-scooter|e\s+scooter|escooter|elektroscooter|elektro-scooter|elektroroller|"
    r"tretroller|stehroller|kickscooter|kick-scooter|cityroller|ekfv|"
    r"xiaomi|ninebot|segway|soflow|vmax|iscooter|i-scooter|kukirin|fynzo|"
    r"streetbooster|egret|io\s*hawk|evercross|navee|epf-1|epf-2|epowerfun|"
    r"seniorenmobil|seniorenroller|krankenfahrstuhl|"
    r"kinderquad|kindermotorrad|kindercross|kinderroller|kindermoped|"
    r"kinder\s+(quad|atv|cross|motorrad|moped)|motorrad\s+kinder|"
    r"für\s+kinder|für\s+kids|ab\s+[3-9]\s+jahren|malagut{1,2}i\s+grizzly|pw\s*50|crf\s*50|sx\s*50|"
    r"pocketbike|pocket\s*bike|pocket\s*quad|minibike|mini\s*bike|mini\s*cross|laufrad|"
    r"36\s*v(olt)?|48\s*v(olt)?|([2-9]\d{2}|1[0-9]{3})\s*w\s+abe|"
    r"schlachtfest|wird\s+geschlachtet|nur\s+in\s+einzelteilen|verkaufe\s+nur\s+teile|"
    r"kein\s+komplettes\s+motorrad"
    r")\b",
    re.IGNORECASE,
)

# 3b. Описание начинается прямо с названия запчасти или состоит из 2-5 слов о запчасти (напр. "Endschaldämpfer Sherco")
DESC_STARTS_WITH_PART_RE = re.compile(
    r"^\s*(verkaufe\s+|biete\s+(hier\s+)?)?(einen?\s+|meinen?\s+|original(en?)?\s+|gebrauchten?\s+|neuen?\s+)?("
    r"endschal{1,2}dämpfer|auspuff(anlage)?|krümmer|endtopf|schalldämpfer|"
    r"kompletträder|radsatz|felgen(satz)?|reifen|sitzbank|komfortsitzbank|"
    r"vergaser|kabelbaum|lichtmaschine|federbein|telegabel|gabelbrücke|"
    r"verkleidung|windschild|scheinwerfer|rücklicht|tacho(meter)?|koffer(satz)?|"
    r"motorblock|rumpfmotor|rahmen|benzintank|tankset|lacksatz|handbuch|werkstatthandbuch|"
    r"motorradhelm|motorradjacke|lederkombi|bremsbeläge|bremsscheibe|bremssattel"
    r")\b",
    re.IGNORECASE,
)

# 3c. Коллекционные аукционы за "1 € VB" / "VB" без цены ("Kein Notverkauf", "aus meiner Sammlung", "macht mir ein Angebot")
COLLECTOR_AUCTION_RE = re.compile(
    r"\b("
    r"kein\s+notverkauf|aus\s+meiner\s+sammlung|sammlungsauflösung|höchstgebot|"
    r"unverschämte|macht\s+mir\s+(einfach\s+)?(ein\s+)?(realistisches\s+)?angebot|"
    r"realistische\s+angebote|gegen\s+gebot"
    r")\b",
    re.IGNORECASE,
)

# Признак того, что в заголовке продаётся целый мотоцикл с мелкой/исправимой проблемой (а не отдельная запчасть)
FIXABLE_BIKE_TITLE_RE = re.compile(
    r"\b("
    r"bastler(fahrzeug)?|projekt|defekt|leer|reinigen|gereinigt|säubern|einstellen|eingestellt|"
    r"rutscht|undicht|reparieren|gewechselt|gemacht|muss\s|braucht\s|"
    r"springt\s+nicht|läuft|fahrbereit|tüv|papiere|bj\.?\s*\d{2,4}|baujahr|"
    r"chopper|enduro|naked|streetfighter|supermoto|tourer|cruiser|scheunenfund"
    r")\b",
    re.IGNORECASE,
)

# 4a. Безусловные запчасти/экипировка/книги/детское в заголовке (даже если есть слова выше)
STRICT_TITLE_PARTS_RE = re.compile(
    r"\b("
    r"quad|atv|kinder|kids|ersatzteile?|einzelteile|teileverkauf|teilepaket|ersatzteilpaket|"
    r"plastikteile|verkleidungsteile|motorteile|"
    r"kompletträder|komplettrad|radsatz|felgensatz|stahlfelgen|alufelgen|"
    r"lacksatz|tankset|tank\s+set|zylinderkit|zylinderkitt|kupplungsfeder|"
    r"lenkererhöhung|hinterachse|vorderachse|rücklichthalterung|"
    r"wp\s+feder|gabelbrücke|kettensatz|ladegerät|hilfsmotor(en)?|"
    r"komfortsitzbank|sitzbank\s+für|sitzpank|"
    r"auffahrrampe(n)?|auffahrampen?|hebebühne|montageständer|motorradwippe|"
    r"quadbox|transportbox|frontbumper|heckbumper|heckbügel|nerfbars|schneeschild|seilwinde|"
    r"motorradjacke|motorradhose|motorradhelm|integralhelm|crosshelm|lederkombi|motorradstiefel|"
    r"reparaturanleitung|betriebsanleitung|werkstatthandbuch|handbuch|prospekt|postkarte|"
    r"modellauto|räuchermännl|blechschild|metall\s+emblem|schlüsselanhänger|"
    r"fahrgestell|rahmen\s+mit\s+papieren|rahmen\s+papiere|"
    r"motorblock|rumpfmotor|motor\s+original|original\s+motor\s+dreht"
    r")\b",
    re.IGNORECASE,
)

# 4b. Запчасти в заголовке, которые могут встречаться в заголовке мотоцикла с мелкой поломкой ("GS 500 Vergaser reinigen / Batterie leer")
SOFT_TITLE_PARTS_RE = re.compile(
    r"(?<!mit\s)(?<!inkl\.\s)(?<!inkl\s)(?<!neuer\s)(?<!neue\s)(?<!neuen\s)(?<!neues\s)(?<!neuem\s)\b("
    r"felgen|reifen|geländereifen|winterreifen|sommerreifen|stollenreifen|motorradreifen|"
    r"endschalldämpfer|auspuff(anlage)?|krümmer|endtopf|schalldämpfer|"
    r"zündbox|rennzündung|steuergerät|kickstarter|schutzblech|kotflügel|"
    r"bremsbeläge|bremsscheibe|bremssattel|kabelbaum|lichtmaschine|federbein|"
    r"telegabel|vergaser|zylinderkopf|kurbelwelle|kupplung|stoßdämpfer|"
    r"tachometer|blinker\s*set|scheinwerfer|rücklicht|sitzbank|benzintank|"
    r"verkleidung|windschild|spiegel\s*set|hinterrad|vorderrad|"
    r"akku|batterie|koffersatz|topcase|hauptständer|fußrasten"
    r")\b",
    re.IGNORECASE,
)

PRICE_DIGITS_RE = re.compile(r"(\d[\d\.]*)")
YEAR_4DIGIT_RE = re.compile(r"(202[6-9]|203\d)")

# Ликвидные бренды мотоциклов, которые быстро и выгодно перепродаются в Германии
LIQUID_BRAND_RE = re.compile(
    r"\b("
    r"honda|yamaha|suzuki|kawasaki|bmw|ktm|husqvarna|ducati|triumph|aprilia|"
    r"harley|beta|gasgas|sherco|mz\b|awo|jawa|moto\s+guzzi|royal\s+enfield|"
    r"gs\s*500|gsx|bandit|virago|xj\s*600|xjr|cbr|cbf|cb\s*500|gpz|er-?5|vn\s*15|"
    r"yzf|xt\s*\d{3}|dr\s*\d{3}|sv\s*650|fz|fazer|hornet|transalp|africa\s+twin|tenere"
    r")\b",
    re.IGNORECASE,
)

# Фатальные повреждения (дорого восстанавливать / тяжело продать — не помечаем 🔥)
FATAL_DAMAGE_RE = re.compile(
    r"\b("
    r"unfallfahrzeug|unfall\b|totalschaden|motorschaden|getriebeschaden|"
    r"brandschaden|rahmen\s+verzogen|rahmen\s+gerissen|zum\s+ausschlachten"
    r")\b",
    re.IGNORECASE,
)

# Лёгкий ремонт (золото для перепродажи: почистил карбюратор / поменял батарею и продал дороже)
EASY_FIX_RE = re.compile(
    r"\b("
    r"vergaser|batterie\s+(leer|defekt|schwach|muss\s+neu)|stand\s+(lange|einige|etwas|jahre)|"
    r"lange\s+gestanden|kleinigkeit|springt\s+nicht\s+an|tüv\s+abgelaufen|simmerring|kupplung"
    r")\b",
    re.IGNORECASE,
)

RUNNING_GOOD_RE = re.compile(
    r"\b("
    r"voll\s+fahrbereit|sofort\s+fahrbereit|ist\s+fahrbereit|\bfahrbereit\b|"
    r"läuft\s+einwandfrei|läuft\s+super|läuft\s+top|läuft\s+gut|springt\s+sofort\s+an|"
    r"tüv\s+neu|frischer\s+tüv"
    r")\b",
    re.IGNORECASE,
)

HIDDEN_HIGH_PRICE_RE = re.compile(
    r"(?<!neupreis\s)(?<!rechnung\süber\s)\b(1\.[6-9]\d{2}|[2-9]\.?\d{3})\s*(€|euro|eur)\b",
    re.IGNORECASE,
)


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
    is_resale_gem: bool = False
    resale_reasons: list[str] = field(default_factory=list)
    old_price_eur: int | None = None


def build_category_url(
    category_key: str,
    *,
    max_price: int = MAX_PRICE,
    postal_code: str = POSTAL_CODE,
    location_id: str = LOCATION_ID,
    radius_km: int = RADIUS_KM,
    page: int = 1,
) -> str:
    """Строим URL с preis::<max_price> (без нижнего лимита в URL), чтобы Kleinanzeigen отдавал и чистые VB, и 150-300 €!"""
    cat: CategoryConfig = CATEGORIES[category_key]
    price_segment = f"preis::{max_price}"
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
    if NON_MOTO_TITLE_RE.search(title):
        return True
    if STRICT_TITLE_PARTS_RE.search(title):
        return True
    if SOFT_TITLE_PARTS_RE.search(title) and not FIXABLE_BIKE_TITLE_RE.search(title):
        return True
    if DESC_SAFE_JUNK_RE.search(title) or DESC_SAFE_JUNK_RE.search(description):
        return True
    if description and DESC_STARTS_WITH_PART_RE.search(description):
        return True
    return False


def _is_under_110cc(displacement_str: str) -> bool:
    """Отсекаем всё с кубатурой <= 105 ccm (мопеды 50cc, 80cc, антикварные 98cc и т.п.); мотоциклы начинаются от 125 ccm."""
    m = PRICE_DIGITS_RE.search(displacement_str)
    if not m:
        return False
    try:
        cc = int(m.group(1).replace(".", ""))
        return 0 < cc <= 105
    except ValueError:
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

        # Пропускаем:
        # 1) Любую цену от min_price (150 €) до max_price (1500 €)
        # 2) Чистые "VB" без указанной суммы И "1 € VB" (продавцы часто так выкладывают срочные мотоциклы!)
        if item.price_eur is not None:
            if item.price_eur > max_price:
                continue
            is_symbolic_vb = item.is_vb and item.price_eur <= 1
            if min_price > 0 and item.price_eur < min_price and not is_symbolic_vb:
                continue
        elif not item.is_vb:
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

    evaluate_resale_deal(item)
    return item


def _extract_cc(item: Listing) -> int:
    if item.displacement:
        m = PRICE_DIGITS_RE.search(item.displacement)
        if m:
            try:
                return int(m.group(1).replace(".", ""))
            except ValueError:
                pass
    m2 = re.search(r"\b(\d{3,4})\s*(ccm|cc)\b", item.title, re.I)
    if m2:
        try:
            return int(m2.group(1))
        except ValueError:
            pass
    return 0


def evaluate_resale_deal(item: Listing) -> None:
    """Определяет действительно выгодные мотоциклы под перепродажу (ликвидный бренд + низкая цена / лёгкий ремонт / TÜV)."""
    text = f"{item.title}\n{item.brand}\n{item.full_description or item.preview_description}"
    if FATAL_DAMAGE_RE.search(text):
        item.is_resale_gem = False
        item.resale_reasons = []
        return

    is_liquid = bool(LIQUID_BRAND_RE.search(f"{item.title} {item.brand}"))
    if not is_liquid:
        item.is_resale_gem = False
        item.resale_reasons = []
        return

    price = item.price_eur
    cc = _extract_cc(item)
    has_tuv = bool(
        (item.hu_until and YEAR_4DIGIT_RE.search(item.hu_until))
        or re.search(
            r"\btüv\s*(neu|bis\s*0?\d\s*/\s*202[7-9]|bis\s*202[7-9]|bis\s*2[7-9])\b",
            text,
            re.I,
        )
    )
    is_running = bool(RUNNING_GOOD_RE.search(text))
    is_easy_fix = bool(EASY_FIX_RE.search(text))

    reasons: list[str] = []

    if price is not None and 150 <= price <= 650:
        reasons.append("цена ниже рынка")
    elif price is not None and cc >= 480 and price <= 1150:
        reasons.append(f"{cc} ccm недорого")

    if has_tuv and (price is None or price <= 1350):
        reasons.append(f"TÜV до {item.hu_until}" if item.hu_until else "свежий TÜV")

    if is_running and (price is not None and price <= 1150):
        reasons.append("на ходу")
    elif is_easy_fix and (price is None or price <= 850):
        reasons.append("лёгкий ремонт")

    # Помечаем 🔥 только если есть сильный ценовой/маржинальный триггер
    if reasons and (
        (price is not None and price <= 650)
        or (price is not None and cc >= 480 and price <= 1150)
        or (has_tuv and (price is None or price <= 1250))
        or (is_easy_fix and (price is None or price <= 800))
    ):
        item.is_resale_gem = True
        item.resale_reasons = reasons
    else:
        item.is_resale_gem = False
        item.resale_reasons = []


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


async def fetch_category_listings(category_key: str, *, page: int = 1) -> list[Listing]:
    url = build_category_url(category_key, page=page)
    html = await fetch_html(url)
    return parse_listings_html(html, category_key)


async def enrich_listing_details(item: Listing) -> Listing | None:
    """Подгружает характеристики; отсеивает только 50cc мопеды, детские игрушки/разборку и скрытые цены > 1600 €."""
    try:
        detail_html = await fetch_html(item.url)
        parse_detail_html(detail_html, item)
        if is_junk_listing(item.title, item.full_description):
            return None
        if item.displacement and _is_under_110cc(item.displacement):
            return None
        if item.price_eur is None or item.price_eur <= 15:
            if HIDDEN_HIGH_PRICE_RE.search(item.full_description):
                return None
            if COLLECTOR_AUCTION_RE.search(item.full_description):
                return None
    except Exception as exc:
        logger.warning("Не удалось подгрузить детали %s: %s", item.ad_id, exc)
        evaluate_resale_deal(item)
    return item
