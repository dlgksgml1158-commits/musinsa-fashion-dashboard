"""Fetches only public, non-proprietary data and writes JSON snapshots into ../data.

Sources reused (public, already-computed): musinsa/29cm real-time ranking + search trend feeds,
synced from the author's own already-public GitHub Pages data endpoint.
Sources fetched fresh (public, no auth): weather (Naver Weather search widget), fashion news (Google News RSS).
"""
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from bs4 import BeautifulSoup

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

UPSTREAM_BASE = "https://dlgksgml1158-commits.github.io/musinsa-dashboard/data"
PUBLIC_UPSTREAM_FILES = [
    "musinsa.json",
    "29cm.json",
    "musinsa_search_trends.json",
    "naver_trends.json",
]

HEADERS = {"User-Agent": "musinsa-fashion-dashboard-bot"}
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ko-KR,ko;q=0.9",
}


def fetch(url, headers=None):
    req = urllib.request.Request(url, headers=headers or HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def fetch_json(url, headers=None):
    return json.loads(fetch(url, headers))


def fetch_text(url, headers=None):
    return fetch(url, headers).decode("utf-8", errors="replace")


def sync_public_upstream_files():
    for name in PUBLIC_UPSTREAM_FILES:
        try:
            data = fetch_json(f"{UPSTREAM_BASE}/{name}?t={int(time.time() * 1000)}")
            # brandPriceStats holds the seller's own brand pricing stats (proprietary) — never publish it
            data.pop("brandPriceStats", None)
            (DATA_DIR / name).write_text(json.dumps(data, ensure_ascii=False, indent=2))
            print(f"synced {name}")
        except Exception as e:
            print(f"failed {name}: {e}")


def _parse_naver_date(md_text, today):
    # md_text like "7.24." -> nearest matching date on/after `today`
    month, day = (int(x) for x in md_text.strip(".").split("."))
    year = today.year
    candidate = datetime(year, month, day).date()
    if candidate < today - timedelta(days=180):
        candidate = datetime(year + 1, month, day).date()
    return candidate.isoformat()


def _fetch_weather_naver():
    html = fetch_text("https://search.naver.com/search.naver?query=%EC%84%9C%EC%9A%B8%EB%82%A0%EC%94%A8")
    soup = BeautifulSoup(html, "html.parser")
    today = datetime.now(timezone.utc).astimezone().date()

    cur_temp_el = soup.select_one(".temperature_text")
    cur_temp = None
    if cur_temp_el:
        m = re.search(r"-?\d+(\.\d+)?", cur_temp_el.get_text())
        cur_temp = float(m.group()) if m else None
    cur_label_el = soup.select_one(".weather_main .blind")
    cur_label = cur_label_el.get_text(strip=True) if cur_label_el else "-"
    cur_detail_el = soup.select_one(".temperature_wrap .summary_list") or soup.select_one(".summary_list")
    feels_like = humidity = wind_speed = None
    if cur_detail_el:
        detail_text = cur_detail_el.get_text(" ", strip=True)
        m = re.search(r"체감\s*(-?\d+(\.\d+)?)", detail_text)
        feels_like = float(m.group(1)) if m else None
        m = re.search(r"습도\s*(\d+)", detail_text)
        humidity = int(m.group(1)) if m else None
        m = re.search(r"(\d+(\.\d+)?)\s*m/s", detail_text)
        wind_speed = float(m.group(1)) if m else None

    days = []
    for item in soup.select(".list_box._weekly_weather .week_item")[:7]:
        day_label = item.select_one(".day")
        date_el = item.select_one(".date")
        lowest_el = item.select_one(".lowest")
        highest_el = item.select_one(".highest")
        weather_blocks = item.select(".cell_weather .weather_inner")
        pm_block = weather_blocks[-1] if weather_blocks else None
        pm_icon_label = pm_block.select_one("i.wt_icon .blind") if pm_block else None
        pm_rain_el = pm_block.select_one(".rainfall") if pm_block else None

        if not (date_el and lowest_el and highest_el):
            continue
        t_min = float(re.search(r"-?\d+", lowest_el.get_text()).group())
        t_max = float(re.search(r"-?\d+", highest_el.get_text()).group())
        precip_prob = int(re.search(r"\d+", pm_rain_el.get_text()).group()) if pm_rain_el else 0
        days.append({
            "date": _parse_naver_date(date_el.get_text(), today),
            "dayLabel": day_label.get_text(strip=True) if day_label else "",
            "tMax": t_max,
            "tMin": t_min,
            "precipProb": precip_prob,
            "weatherLabel": pm_icon_label.get_text(strip=True) if pm_icon_label else "-",
        })

    if not days:
        raise RuntimeError("failed to parse Naver weekly weather forecast")

    avg_max = round(sum(d["tMax"] for d in days) / len(days))
    avg_min = round(sum(d["tMin"] for d in days) / len(days))
    rain_days = sum(1 for d in days if d["precipProb"] >= 40)

    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "네이버 날씨",
        "city": "서울",
        "current": {
            "temp": cur_temp,
            "weatherLabel": cur_label,
            "feelsLike": feels_like,
            "humidity": humidity,
            "windSpeed": wind_speed,
        },
        "week": {
            "avgMax": avg_max,
            "avgMin": avg_min,
            "rainDays": rain_days,
            "summary": f"{days[0]['date']} ~ {days[-1]['date']} 서울 주간 날씨: 평균 최고 {avg_max}°C, 최저 {avg_min}°C. 비 오는 날 {rain_days}일 포함.",
        },
        "days": days,
    }


# WMO weather codes (Open-Meteo) -> the short Korean labels the dashboard matches on
# ("비"/"눈" substrings drive the umbrella / boots suggestions).
def _wmo_label(code):
    if code in (0, 1):
        return "맑음"
    if code == 2:
        return "구름많음"
    if code in (3, 45, 48):
        return "흐림"
    if code in (71, 73, 75, 77, 85, 86):
        return "눈"
    if code is None:
        return "-"
    return "비"  # drizzle / rain / showers / thunderstorm


def _fetch_weather_open_meteo():
    """Fallback when Naver blocks the runner (HTTP 403 from GitHub Actions IPs)."""
    url = (
        "https://api.open-meteo.com/v1/forecast?latitude=37.5665&longitude=126.978"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"
        "&timezone=Asia%2FSeoul&forecast_days=7&wind_speed_unit=ms"
    )
    data = fetch_json(url)
    cur, daily = data["current"], data["daily"]
    weekday = ["월", "화", "수", "목", "금", "토", "일"]
    days = []
    for i, date_str in enumerate(daily["time"]):
        d = datetime.strptime(date_str, "%Y-%m-%d")
        days.append({
            "date": date_str,
            "dayLabel": "오늘" if i == 0 else "내일" if i == 1 else weekday[d.weekday()],
            "tMax": float(round(daily["temperature_2m_max"][i])),
            "tMin": float(round(daily["temperature_2m_min"][i])),
            "precipProb": int(daily["precipitation_probability_max"][i] or 0),
            "weatherLabel": _wmo_label(daily["weather_code"][i]),
        })
    avg_max = round(sum(d["tMax"] for d in days) / len(days))
    avg_min = round(sum(d["tMin"] for d in days) / len(days))
    rain_days = sum(1 for d in days if d["precipProb"] >= 40)
    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "Open-Meteo",
        "city": "서울",
        "current": {
            "temp": cur["temperature_2m"],
            "weatherLabel": _wmo_label(cur["weather_code"]),
            "feelsLike": cur["apparent_temperature"],
            "humidity": int(cur["relative_humidity_2m"]),
            "windSpeed": cur["wind_speed_10m"],
        },
        "week": {
            "avgMax": avg_max,
            "avgMin": avg_min,
            "rainDays": rain_days,
            "summary": f"{days[0]['date']} ~ {days[-1]['date']} 서울 주간 날씨: 평균 최고 {avg_max}°C, 최저 {avg_min}°C. 비 오는 날 {rain_days}일 포함.",
        },
        "days": days,
    }


def fetch_weather():
    try:
        return _fetch_weather_naver()
    except Exception as e:
        print(f"naver weather failed ({e}); falling back to Open-Meteo")
        return _fetch_weather_open_meteo()


# Verified against musinsa.com's live category tree (category/Category query under
# parents 001/002/003) — the seller's old dashboard used a stale code set that Musinsa
# has since renumbered (e.g. old "003002"="슬랙스" now resolves to "데님 팬츠").
MUSINSA_CATEGORY_LABELS = {
    "001001": "반소매 티셔츠",
    "001010": "긴소매 티셔츠",
    "001005": "맨투맨/스웨트",
    "001004": "후드 티셔츠",
    "001002": "셔츠/블라우스",
    "001006": "니트/스웨터",
    "002": "아우터",
    "003002": "데님 팬츠",
    "003008": "슬랙스",
    "003004": "트레이닝/조거",
    "003009": "반바지",
}


def _price_stats(items):
    prices = [i["finalPrice"] for i in items if i.get("finalPrice")]
    if not prices:
        return None
    return {
        "avg": round(sum(prices) / len(prices)),
        "min": min(prices),
        "max": max(prices),
        "count": len(prices),
    }


def fetch_musinsa_category_goods(code):
    # gf= in the URL is ignored by the server-rendered payload (always returns the
    # unfiltered popular list) — each item carries its own displayGenderText instead,
    # so gender split happens by grouping that field client-side (below).
    url = f"https://www.musinsa.com/category/{code}/goods?gf=A"
    html = fetch_text(url, headers=BROWSER_HEADERS)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise RuntimeError(f"no __NEXT_DATA__ for category {code}")
    data = json.loads(m.group(1))
    queries = data["props"]["pageProps"]["dehydratedState"]["queries"]
    target = next(q for q in queries if isinstance(q.get("queryKey"), list) and q["queryKey"][0] == code)
    return target["state"]["data"]["pages"][0]["data"]["list"]


def _normalize_item(raw, rank, code, label):
    return {
        "rank": rank,
        "id": f"ms-{raw.get('goodsNo')}",
        "brand": raw.get("brandName") or raw.get("brand") or "",
        "name": raw.get("goodsName", ""),
        "price": raw.get("normalPrice"),
        "originalPrice": raw.get("normalPrice"),
        "discountRate": raw.get("finalDiscount") or 0,
        "finalPrice": raw.get("finalPrice"),
        "category": code,
        "categoryLabel": label,
        "imgUrl": raw.get("thumbnail", ""),
        "productUrl": raw.get("goodsLinkUrl", ""),
        "displayGenderText": raw.get("displayGenderText", ""),
    }


def _regroup(items, limit=20):
    return [{**it, "rank": i + 1} for i, it in enumerate(items[:limit])]


def fetch_category_price_by_gender():
    categories = {}
    for code, label in MUSINSA_CATEGORY_LABELS.items():
        try:
            items = fetch_musinsa_category_goods(code)
        except Exception as e:
            print(f"failed musinsa category {code}: {e}")
            continue
        items = [it for it in items if it.get("goodsName")]  # category lists mix in banner cards (no goodsName)
        normalized = [_normalize_item(it, i + 1, code, label) for i, it in enumerate(items)]
        categories[code] = {
            "label": label,
            "all": _price_stats(items),
            "male": _price_stats([i for i in items if i.get("displayGenderText") == "남성"]),
            "female": _price_stats([i for i in items if i.get("displayGenderText") == "여성"]),
            "items": normalized[:20],
        }
        # 화면의 순위는 카테고리 페이지 목록(며칠씩 거의 안 바뀜)이 아니라 실시간 랭킹을 쓴다.
        # 가격 통계는 위의 카테고리 페이지 목록 기준 그대로다.
        try:
            categories[code]["live"] = {
                key: fetch_musinsa_overall_ranking(gf, limit=20, category_code=code)
                for key, gf in (("items", "A"), ("itemsMale", "M"), ("itemsFemale", "F"))
            }
        except Exception as e:
            print(f"failed live ranking for {code}: {e}")
        time.sleep(0.5)
    return {"updatedAt": datetime.now(timezone.utc).isoformat(), "categories": categories}


def fetch_musinsa_sales_ranking(code, sort_code="SALE_ONE_WEEK_COUNT", size=30, gf="A"):  # fetch extra: banner cards get dropped, then top 20 products kept
    # Found by watching the real sort dropdown on musinsa.com (판매수량순 → 1주일) fire this
    # exact request in the browser network log — plain HTTP, no session/auth needed.
    url = (
        "https://api.musinsa.com/api2/dp/v2/plp/goods"
        f"?gf={gf}&sortCode={sort_code}&category={code}&size={size}&testGroup=&caller=CATEGORY&page=1&seen=0&seenAds="
    )
    for attempt in range(3):
        try:
            data = fetch_json(url, headers=BROWSER_HEADERS)
            return data["data"]["list"]
        except urllib.error.HTTPError as e:
            # 연속 요청 시 일시적으로 403/429가 나므로 잠시 쉬고 재시도한다.
            if e.code not in (403, 429) or attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def fetch_gender_ranking(code, label, gf, gender_text, sort_code, limit=20):
    # gf=M/F still mixes in 공용(unisex); keep only items labeled exactly 남성/여성.
    # page 2+ is refused without a browser session, so this works within the top 100 only.
    raw = fetch_musinsa_sales_ranking(code, sort_code=sort_code, size=100, gf=gf)
    picked = [x for x in raw if x.get("goodsName") and x.get("displayGenderText") == gender_text]
    return [_normalize_item(it, i + 1, code, label) for i, it in enumerate(picked[:limit])]


def _top_products(raw_items, code, label, limit=20, gender_text=None):
    products = [x for x in raw_items if x.get("goodsName")]
    if gender_text:
        # gf=M/F still mixes in 공용(unisex); keep only items labeled exactly 남성/여성.
        products = [x for x in products if x.get("displayGenderText") == gender_text]
    products = products[:limit]
    return [_normalize_item(it, i + 1, code, label) for i, it in enumerate(products)]


def fetch_category_sales_ranking():
    # gf=A/M/F (전체/남성/여성) is honored by this endpoint, so each gender gets its own real ranking.
    categories = {}
    for code, label in MUSINSA_CATEGORY_LABELS.items():
        try:
            entry = {"label": label, "items": _top_products(fetch_musinsa_sales_ranking(code, gf="A"), code, label)}
        except Exception as e:
            print(f"failed sales ranking for {code}: {e}")
            continue
        for key, gf, gender_text in (("itemsMale", "M", "남성"), ("itemsFemale", "F", "여성")):
            time.sleep(0.5)
            try:
                entry[key] = fetch_gender_ranking(code, label, gf, gender_text, "SALE_ONE_WEEK_COUNT")
            except Exception as e:
                print(f"failed sales ranking for {code} gf={gf}: {e}")
        categories[code] = entry
        time.sleep(0.5)
    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "period": "최근 1주일 판매량순",
        "categories": categories,
    }


RANKING_API_HEADERS = {
    **BROWSER_HEADERS,
    "Referer": "https://www.musinsa.com/",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.musinsa.com",
}


def fetch_musinsa_overall_ranking(gf, limit=30, category_code="000"):
    # musinsa.com 랭킹 페이지의 성별 필터와 같은 API: gf=A(전체)/M(남성)/F(여성), 전체 연령대, categoryCode 000은 전체 카테고리.
    q = urllib.parse.urlencode({
        "storeCode": "musinsa", "sectionId": "200", "gf": gf,
        "categoryCode": category_code, "ageBand": "AGE_BAND_ALL",
    })
    data = fetch_json(f"https://client.musinsa.com/api/home/web/v5/pans/ranking?{q}", headers=RANKING_API_HEADERS)
    cols = [
        item
        for mod in data.get("data", {}).get("modules", [])
        if mod.get("type") == "MULTICOLUMN"
        for item in mod.get("items", [])
        if item.get("type") == "PRODUCT_COLUMN"
    ]
    cols.sort(key=lambda x: x.get("image", {}).get("rank", 9999))
    items = []
    for col in cols:
        info = col.get("info", {})
        if not info.get("productName"):
            continue
        goods_no = str(col.get("id", ""))
        final_price = info.get("finalPrice") or 0
        discount = info.get("discountRatio") or 0
        original = round(final_price / (1 - discount / 100)) if discount else final_price
        items.append({
            "rank": len(items) + 1,
            "id": f"ms-{goods_no}",
            "brand": info.get("brandName", ""),
            "name": info.get("productName", ""),
            "price": original,
            "originalPrice": original,
            "discountRate": discount,
            "finalPrice": final_price,
            "imgUrl": col.get("image", {}).get("url", ""),
            "productUrl": col.get("link", {}).get("url") or f"https://www.musinsa.com/products/{goods_no}",
        })
        if len(items) >= limit:
            break
    return items


def fetch_overall_ranking_by_gender():
    result = {"updatedAt": datetime.now(timezone.utc).isoformat()}
    for key, gf in (("items", "A"), ("itemsMale", "M"), ("itemsFemale", "F")):
        result[key] = fetch_musinsa_overall_ranking(gf)
        time.sleep(0.5)
    return result


ENTITY_MAP = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'"}


def decode_entities(s):
    for k, v in ENTITY_MAP.items():
        s = s.replace(k, v)
    return s


# Sale headlines commonly carry their own end date ("~8/10", "8월 10일까지"); pull the
# latest date mentioned and treat it as the sale's end so expired promos can be dropped
# even when the article itself was published recently.
_DATE_PATTERNS = [
    re.compile(r"(\d{1,2})월\s*(\d{1,2})일"),
    re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)"),
]


def _extract_latest_date(text, ref_dt):
    dates = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            month, day = int(m.group(1)), int(m.group(2))
            if not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            try:
                dates.append(datetime(ref_dt.year, month, day, tzinfo=timezone.utc))
            except ValueError:
                continue
    return max(dates) if dates else None


def _sale_still_active(title, pub_dt, now):
    end_date = _extract_latest_date(title, pub_dt or now)
    if end_date is None:
        return True  # no parseable date — can't confirm it's expired, so keep it
    return end_date >= (now - timedelta(days=1))


def _fetch_google_news(query, max_age_days=None, limit=10, active_sale_only=False):
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=ko&gl=KR&ceid=KR:ko"
    xml = fetch_text(url)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=max_age_days) if max_age_days else None
    items = []
    for block in re.findall(r"<item>([\s\S]*?)</item>", xml)[:30]:
        title_m = re.search(r"<title>([\s\S]*?)</title>", block)
        link_m = re.search(r"<link>([\s\S]*?)</link>", block)
        pub_m = re.search(r"<pubDate>([\s\S]*?)</pubDate>", block)
        src_m = re.search(r"<source[^>]*>([\s\S]*?)</source>", block)
        title = decode_entities(title_m.group(1)) if title_m else ""
        pub_date_str = pub_m.group(1) if pub_m else ""
        pub_dt = None
        if pub_date_str:
            try:
                pub_dt = parsedate_to_datetime(pub_date_str)
            except Exception:
                pub_dt = None
        if cutoff and pub_dt and pub_dt < cutoff:
            continue
        if active_sale_only and not _sale_still_active(title, pub_dt, now):
            continue
        items.append({
            "title": title,
            "link": link_m.group(1) if link_m else "",
            "pubDate": pub_date_str,
            "source": decode_entities(src_m.group(1)) if src_m else "",
        })
        if len(items) >= limit:
            break
    return {"updatedAt": datetime.now(timezone.utc).isoformat(), "items": items}


def fetch_fashion_news():
    return _fetch_google_news("패션 브랜드")


# Direct-link press RSS feeds (no Google News redirect, no JS needed) used specifically
# for 할인 so we can actually open each article and verify its sale period. Google News
# RSS links can't be resolved server-side (JS-rendered interstitial, no HTTP redirect),
# and Naver News search markup is fully obfuscated (hashed classes, no stable selector) —
# both were tried and ruled out. These publisher feeds give plain <link> URLs that fetch
# real HTML directly.
# hankyung.com 403s our normal Chrome-style BROWSER_HEADERS specifically — a bare
# "Mozilla/5.0" gets through, so these feeds/articles use their own minimal UA.
DISCOUNT_HEADERS = {"User-Agent": "Mozilla/5.0"}

# (feed url, is_fashion_scoped) — ktnews is a fashion trade press so every article is
# on-topic by definition; hankyung's economy/life feeds are general retail/economy news
# and can carry non-fashion sales (electronics, appliances, groceries...), so those need
# an extra fashion-context check below.
DISCOUNT_RSS_FEEDS = [
    ("https://www.ktnews.com/rss/allArticle.xml", True),   # 한국섬유신문 — fashion trade press
    ("https://www.hankyung.com/feed/economy", False),
    ("https://www.hankyung.com/feed/life", False),
]
DISCOUNT_KEYWORDS = ["할인", "세일", "특가"]
# The broad hankyung economy/life feeds occasionally mention "할인" in a macroeconomic
# sense (e.g. a telecom discount cited as a base effect in an inflation report) — exclude
# those so 할인 only shows actual retail sale news.
DISCOUNT_EXCLUDE_KEYWORDS = [
    "물가", "금리", "환율", "GDP", "통계청", "한은", "기준금리", "경상수지", "무역수지",
    # "세일즈"(sales, the job function) contains "세일" as a substring; "채용"/"인력" catch
    # hiring/recruitment posts more generally, since they're a recurring false-positive
    # category for any "세일"-matching keyword search.
    "세일즈", "채용", "인력 확대", "구인",
]
# For non-fashion-scoped feeds, also require an actual fashion/retail-context word —
# otherwise an "역대급 세일" on TVs or refrigerators slips through just as easily as one
# on clothing.
FASHION_CONTEXT_KEYWORDS = [
    "패션", "의류", "옷", "브랜드", "아울렛", "백화점", "무신사", "쇼핑몰", "SSG", "쓱닷컴",
    "롯데온", "지그재그", "에이블리", "스타일", "신발", "가방", "액세서리", "뷰티", "화장품",
    "코스메틱", "잡화", "슈즈", "니트", "셔츠", "팬츠", "원피스", "아우터",
]

# Keyword-anchored: only trust a date immediately next to "까지" or a "~" range marker,
# so an unrelated date elsewhere in the article (byline, other headlines in a related-
# articles rail, etc.) doesn't get misread as the sale's end date.
_END_DATE_NEAR_KEYWORD = [
    re.compile(r"(\d{1,2}월\s*\d{1,2}일|\d{1,2}/\d{1,2})\s*(?:까지)"),
    re.compile(r"[~∼-]\s*(\d{1,2}월\s*\d{1,2}일|\d{1,2}/\d{1,2})"),
]


def _parse_rss_pubdate(s):
    try:
        return parsedate_to_datetime(s)
    except Exception:
        pass
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _fetch_article_text(url):
    try:
        html = fetch_text(url, headers=DISCOUNT_HEADERS)
        return BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    except Exception as e:
        print(f"failed to fetch article {url}: {e}")
        return ""


def _sale_still_active_in_article(link, ref_dt, now):
    text = _fetch_article_text(link)
    if not text:
        return True  # couldn't load the article — don't penalize on a fetch hiccup
    candidates = []
    for pat in _END_DATE_NEAR_KEYWORD:
        for m in pat.finditer(text):
            d = _parse_date_fragment(m.group(1), ref_dt)
            if d:
                candidates.append(d)
    if not candidates:
        return True  # no clearly-marked end date in the body — keep it
    return max(candidates) >= (now - timedelta(days=1))


def _parse_date_fragment(frag, ref_dt):
    m = re.match(r"(\d{1,2})월\s*(\d{1,2})일", frag) or re.match(r"(\d{1,2})/(\d{1,2})", frag)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return datetime(ref_dt.year, month, day, tzinfo=timezone.utc)
    except ValueError:
        return None


def _strip_cdata(s):
    m = re.match(r"^\s*<!\[CDATA\[([\s\S]*?)\]\]>\s*$", s)
    return m.group(1).strip() if m else s.strip()


def fetch_discount_news():
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    candidates = []
    for feed_url, is_fashion_scoped in DISCOUNT_RSS_FEEDS:
        try:
            xml = fetch_text(feed_url, headers=DISCOUNT_HEADERS)
        except Exception as e:
            print(f"failed discount feed {feed_url}: {e}")
            continue
        source_m = re.search(r"<title>([\s\S]*?)</title>", xml)
        source_name = re.split(r" \| | - ", decode_entities(_strip_cdata(source_m.group(1))))[0] if source_m else feed_url
        for block in re.findall(r"<item>([\s\S]*?)</item>", xml):
            title_m = re.search(r"<title>([\s\S]*?)</title>", block)
            link_m = re.search(r"<link>([\s\S]*?)</link>", block)
            pub_m = re.search(r"<pubDate>([\s\S]*?)</pubDate>", block)
            title = decode_entities(_strip_cdata(title_m.group(1))) if title_m else ""
            if not any(k in title for k in DISCOUNT_KEYWORDS):
                continue
            if any(k in title for k in DISCOUNT_EXCLUDE_KEYWORDS):
                continue
            if not is_fashion_scoped and not any(k in title for k in FASHION_CONTEXT_KEYWORDS):
                continue
            pub_date_str = _strip_cdata(pub_m.group(1)) if pub_m else ""
            pub_dt = _parse_rss_pubdate(pub_date_str) if pub_date_str else None
            if pub_dt and pub_dt < cutoff:
                continue
            candidates.append({
                "title": title,
                "link": _strip_cdata(link_m.group(1)) if link_m else "",
                "pubDate": pub_date_str,
                "pubDt": pub_dt,
                "source": source_name,
            })

    candidates.sort(key=lambda c: c["pubDt"] or now, reverse=True)

    kept = []
    for item in candidates:
        if _sale_still_active_in_article(item["link"], item["pubDt"] or now, now):
            kept.append({k: v for k, v in item.items() if k != "pubDt"})
        time.sleep(0.3)
        if len(kept) >= 10:
            break
    return {"updatedAt": now.isoformat(), "items": kept}


def translate_ja_to_ko(text):
    # Unofficial (undocumented, no-auth) Google Translate endpoint — same one used by
    # the widely-used googletrans library. Best-effort: falls back to original text.
    try:
        q = urllib.parse.quote(text)
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=ja&tl=ko&dt=t&q={q}"
        data = fetch_json(url, headers=BROWSER_HEADERS)
        return "".join(chunk[0] for chunk in data[0])
    except Exception as e:
        print(f"translate failed for {text[:20]}...: {e}")
        return text


def _season_tag_to_code(tag):
    m = re.match(r"(\d{4})年(春夏|秋冬)", tag)
    if not m:
        return None
    yy = m.group(1)[-2:]
    code = "SS" if m.group(2) == "春夏" else "FW"
    return f"{yy}{code}"


# FASHIONSNAP tags each article with its own season (e.g. "2026年秋冬"). Querying that
# tag directly gives a real per-season archive (~20 articles), instead of relying on
# whichever season happens to bleed through the generic "トレンド" tag's front page.
SEASON_TAGS_JA = ["2027年春夏", "2026年秋冬", "2026年春夏"]

# Japanese color terms as they actually appear in FASHIONSNAP trend copy, longest-first
# so compounds (e.g. "ラベンダーピンク") match before their substrings ("ピンク").
COLOR_DICT = [
    ("オフホワイト", "오프화이트", "#F0EBE1"),
    ("ラベンダーピンク", "라벤더 핑크", "#D9A9C9"),
    ("ミントグリーン", "민트 그린", "#8FD9C4"),
    ("デザートカラー", "데저트 컬러", "#C9A876"),
    ("テラコッタ", "테라코타", "#C1652F"),
    ("ボルドー", "보르도", "#6D1F2C"),
    ("カーキ", "카키", "#7C7A4A"),
    ("ラベンダー", "라벤더", "#B7A6D9"),
    ("ネイビー", "네이비", "#22314F"),
    ("ベージュ", "베이지", "#D8C3A5"),
    ("ブラウン", "브라운", "#8B5E3C"),
    ("シルバー", "실버", "#C0C0C0"),
    ("ゴールド", "골드", "#C9A227"),
    ("ホワイト", "화이트", "#F5F5F5"),
    ("ブラック", "블랙", "#1A1A1A"),
    ("グレー", "그레이", "#9CA3AF"),
    ("レッド", "레드", "#D6455D"),
    ("グリーン", "그린", "#4B9B6E"),
    ("ブルー", "블루", "#3A6EA5"),
    ("イエロー", "옐로우", "#E8B923"),
    ("パープル", "퍼플", "#7A5DA8"),
    ("ピンク", "핑크", "#E39BB5"),
    ("オレンジ", "오렌지", "#E07A3F"),
]


def _extract_colors(text, limit=6):
    remaining = text
    found = []
    for ja, ko, hex_ in COLOR_DICT:
        count = remaining.count(ja)
        if count:
            found.append({"label": ko, "hex": hex_, "count": count})
            remaining = remaining.replace(ja, "")
    found.sort(key=lambda c: -c["count"])
    return [{"label": c["label"], "hex": c["hex"]} for c in found[:limit]]


def fetch_seasonal_trends():
    items = []
    season_colors = {}
    for tag in SEASON_TAGS_JA:
        season = _season_tag_to_code(tag)
        try:
            url = "https://www.fashionsnap.com/article/inside/tags/?tag=" + urllib.parse.quote(tag)
            html = fetch_text(url, headers=BROWSER_HEADERS)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
            articles = json.loads(m.group(1))["props"]["pageProps"]["initialArticlesPerPage"][0]["articles"]
        except Exception as e:
            print(f"failed season tag {tag}: {e}")
            continue

        combined_text = " ".join(a["title"] + " " + a.get("excerpt", "") for a in articles)
        season_colors[season] = _extract_colors(combined_text)

        for a in articles[:5]:
            title_ja = a["title"]
            items.append({
                "title": translate_ja_to_ko(title_ja),
                "titleOriginal": title_ja,
                "link": "https://www.fashionsnap.com" + a["permalink"],
                "season": season,
                "pubDate": datetime.fromtimestamp(a["date"], tz=timezone.utc).isoformat(),
                "source": "FASHIONSNAP",
            })
        time.sleep(0.3)
    return {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "items": items,
        "seasonColors": season_colors,
    }


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sync_public_upstream_files()

    try:
        weather = fetch_weather()
        (DATA_DIR / "weather.json").write_text(json.dumps(weather, ensure_ascii=False, indent=2))
        print("synced weather.json")
    except Exception as e:
        print(f"failed weather.json: {e}")

    try:
        news = fetch_fashion_news()
        (DATA_DIR / "fashion_news.json").write_text(json.dumps(news, ensure_ascii=False, indent=2))
        print("synced fashion_news.json")
    except Exception as e:
        print(f"failed fashion_news.json: {e}")

    try:
        discount_news = fetch_discount_news()
        (DATA_DIR / "discount_news.json").write_text(json.dumps(discount_news, ensure_ascii=False, indent=2))
        print("synced discount_news.json")
    except Exception as e:
        print(f"failed discount_news.json: {e}")

    try:
        seasonal = fetch_seasonal_trends()
        (DATA_DIR / "seasonal_trends.json").write_text(json.dumps(seasonal, ensure_ascii=False, indent=2))
        print("synced seasonal_trends.json")
    except Exception as e:
        print(f"failed seasonal_trends.json: {e}")

    try:
        gender_price = fetch_category_price_by_gender()
        (DATA_DIR / "musinsa_category_price_by_gender.json").write_text(
            json.dumps(gender_price, ensure_ascii=False, indent=2)
        )
        print("synced musinsa_category_price_by_gender.json")
    except Exception as e:
        print(f"failed musinsa_category_price_by_gender.json: {e}")

    try:
        sales_ranking = fetch_category_sales_ranking()
        (DATA_DIR / "musinsa_category_sales_ranking.json").write_text(
            json.dumps(sales_ranking, ensure_ascii=False, indent=2)
        )
        print("synced musinsa_category_sales_ranking.json")
    except Exception as e:
        print(f"failed musinsa_category_sales_ranking.json: {e}")

    try:
        overall = fetch_overall_ranking_by_gender()
        (DATA_DIR / "musinsa_overall_by_gender.json").write_text(
            json.dumps(overall, ensure_ascii=False, indent=2)
        )
        print("synced musinsa_overall_by_gender.json")
    except Exception as e:
        print(f"failed musinsa_overall_by_gender.json: {e}")

    (DATA_DIR / "meta.json").write_text(
        json.dumps({"updatedAt": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2)
    )


if __name__ == "__main__":
    main()
