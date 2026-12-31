import csv
import html
import io
import json
import re
import urllib.parse
import urllib.request
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "latest.json"
RESORT_CONFIG = ROOT / "config" / "resorts.json"
TZ = ZoneInfo("Asia/Tokyo")
IWAPARRA_DAILY_CACHE = None
HTTP_BYTES_CACHE = {}
SNOWJAPAN_TEXT_CACHE = None
JMA_SNOW_CSV = "https://www.data.jma.go.jp/stats/mdrr/snc_rct/alltable/snc00_rct.csv"
JMA_SNOWFALL_CSV = "https://www.data.jma.go.jp/stats/data/mdrr/snc_rct/alltable/sndall00_rct.csv"

def get_bytes(url):
    if url in HTTP_BYTES_CACHE:
        return HTTP_BYTES_CACHE[url]
    req = urllib.request.Request(url, headers={"User-Agent": "SnowMonitor/1.0 (public snow dashboard)"})
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                payload = response.read()
                HTTP_BYTES_CACHE[url] = payload
                return payload
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise last_error

def get_json(url):
    return json.loads(get_bytes(url).decode("utf-8"))

def load_resorts():
    resorts = json.loads(RESORT_CONFIG.read_text(encoding="utf-8"))
    if not isinstance(resorts, list) or not resorts:
        raise ValueError("config/resorts.json must contain a non-empty list")
    ids = [r.get("id") for r in resorts]
    if any(not x for x in ids) or len(ids) != len(set(ids)):
        raise ValueError("Every resort needs a unique, non-empty id")
    for r in resorts:
        for key in ("name", "area", "lat", "lon", "elevation_m"):
            if key not in r:
                raise ValueError(f"Resort {r.get('id')} is missing {key}")
        if not (-90 <= float(r["lat"]) <= 90 and -180 <= float(r["lon"]) <= 180):
            raise ValueError(f"Invalid coordinates for {r['id']}")
    return resorts

def number(value):
    if value is None:
        return None
    s = str(value).strip()
    if not s or s in {"///", "×", "--", "-", "欠測"}:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None

def fetch_jma_snow():
    raw = get_bytes(JMA_SNOW_CSV)
    text = None
    for encoding in ("cp932", "shift_jis", "utf-8-sig"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode JMA snow CSV")
    rows = list(csv.DictReader(io.StringIO(text)))
    by_id = {}
    for row in rows:
        sid = str(row.get("観測所番号", "")).strip()
        if sid:
            by_id[sid] = row
    return by_id

def fetch_jma_snowfall():
    raw = get_bytes(JMA_SNOWFALL_CSV)
    text = None
    for encoding in ("cp932", "shift_jis", "utf-8-sig"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode JMA snowfall CSV")
    rows = list(csv.DictReader(io.StringIO(text)))
    return {str(row.get("観測所番号", "")).strip(): row for row in rows if row.get("観測所番号")}

def jma_observation(resort, station_rows, snowfall_rows):
    sid = str(resort.get("jma_station_id") or "").strip()
    if not sid or sid not in station_rows:
        return None
    row = station_rows[sid]
    depth = number(row.get("現在の積雪の深さ(cm)"))
    quality = row.get("現在の積雪の深さの品質情報")
    snow_row = snowfall_rows.get(sid, {})
    snowfall_3h = number(snow_row.get("3時間降雪量 現在値(cm)"))
    snowfall_24h = number(snow_row.get("24時間降雪量 現在値(cm)"))
    snowfall_quality_3h = snow_row.get("3時間降雪量 現在値の品質情報")
    snowfall_quality_24h = snow_row.get("24時間降雪量 現在値の品質情報")
    y = row.get("現在時刻(年)", "")
    mo = row.get("現在時刻(月)", "")
    d = row.get("現在時刻(日)", "")
    h = row.get("現在時刻(時)", "")
    mi = row.get("現在時刻(分)", "")
    stamp = "-".join([str(y).strip(), str(mo).strip().zfill(2), str(d).strip().zfill(2)]) + " " + str(h).strip().zfill(2) + ":" + str(mi).strip().zfill(2)
    return {
        "station_id": sid,
        "station_name": resort.get("jma_station_name") or row.get("地点"),
        "prefecture": row.get("都道府県"),
        "snow_depth_cm": depth,
        "quality_code": str(quality).strip() if quality is not None else None,
        "quality_label": {"8": "正常値", "5": "準正常值", "4": "資料不足", "2": "疑問値", "1": "欠測"}.get(str(quality).strip() if quality is not None else "", "未提供"),
        "snowfall_3h_cm": snowfall_3h,
        "snowfall_3h_quality_code": str(snowfall_quality_3h).strip() if snowfall_quality_3h is not None else None,
        "snowfall_24h_cm": snowfall_24h,
        "snowfall_24h_quality_code": str(snowfall_quality_24h).strip() if snowfall_quality_24h is not None else None,
        "snowfall_source_url": JMA_SNOWFALL_CSV,
        "observed_at_jst": stamp,
        "source": "Japan Meteorological Agency (JMA) latest snow CSV",
        "source_url": JMA_SNOW_CSV,
        "distance_from_resort_km": resort.get("jma_distance_km"),
        "station_elevation_m": resort.get("jma_station_elevation_m"),
        "status": "observed" if depth is not None else "no_valid_value"
    }


def parse_snow_report_page(url, source_name):
    raw = get_bytes(url)
    page = html.unescape(raw.decode("utf-8", errors="replace"))
    page = re.sub(r"<img\b[^>]*\balt=[\"']([^\"']*)[\"'][^>]*>", r" \1 ", page, flags=re.IGNORECASE)
    page = re.sub(r"<[^>]+>", " ", page)
    page = re.sub(r"\s+", " ", page)
    depth = None
    for pattern in (
        r"積雪\s*[:：]?\s*(\d+(?:\.\d+)?)\s*cm",
        r"(\d+(?:\.\d+)?)\s*cm\s*積雪",
        r"積雪.{0,40}?(\d+(?:\.\d+)?)\s*cm"
    ):
        match = re.search(pattern, page, re.IGNORECASE)
        if match:
            depth = float(match.group(1))
            break
    stamp = re.search(r"最終更新\s*[:：]?\s*(20\d{2})[年/-](\d{1,2})[月/-](\d{1,2})日?\s+(\d{1,2}):(\d{2})", page)
    if not stamp:
        stamp = re.search(r"(?:Last Update|UPDATE)\s*[:：]?\s*(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\s+(\d{1,2}):(\d{2})", page, re.IGNORECASE)
    reported_at = f"{stamp.group(1)}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}" if stamp else None
    result = {"snow_depth_cm": depth, "status": "reported" if depth is not None else "not_published",
              "reported_at": reported_at, "source": source_name, "source_url": url}
    if reported_at:
        report_time = datetime.strptime(reported_at, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        age = (datetime.now(TZ) - report_time).total_seconds() / 3600
        result["age_hours"] = round(age, 1)
        if age > 24 and depth is not None:
            result["status"] = "stale"
    return result



def parse_snowjapan_report(resort):
    """Fallback compiled from ski areas' own published reports; missing rows stay unknown."""
    aliases = {
        "grandeco": "Grandeco Snow Resort",
        "nekoma_north": "Hoshino Resorts NEKOMA Mountain",
        "akakura_kanko": "Akakura Kanko Resort",
        "myoko_suginohara": "Myoko Suginohara",
        "ikenotaira": "Ikenotaira Onsen Alpen Blick",
        "shirakaba_kokusai": "Shirakaba Kogen Kokusai",
        "shirakaba_2in1": "Shirakaba 2in1",
        "kurumayama": "Kurumayama Kogen SKYPARK",
        "kagura": "Kagura",
    }
    name = aliases.get(resort.get("id"))
    if not name:
        return None
    url = "https://www.snowjapan.com/official-ski-area-snow-depth"
    global SNOWJAPAN_TEXT_CACHE
    if SNOWJAPAN_TEXT_CACHE is None:
        raw = get_bytes(url)
        page = html.unescape(raw.decode("utf-8", errors="replace"))
        page = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", " ", page, flags=re.IGNORECASE)
        SNOWJAPAN_TEXT_CACHE = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
    text = SNOWJAPAN_TEXT_CACHE
    pos = text.lower().find(name.lower())
    if pos < 0:
        return None
    # In this table the first depth value immediately before the resort name is
    # the resort-reported depth; the following value is the change since last report.
    before = text[max(0, pos - 140):pos]
    values = re.findall(r"(\d+(?:\.\d+)?)\s*cm", before, re.IGNORECASE)
    if not values:
        return None
    depth = float(values[-2] if len(values) >= 2 else values[-1])
    stamp = re.search(r"Updated at\s+(\d{1,2}):(\d{2})(am|pm)\s+on\s+(\d{1,2})(?:st|nd|rd|th)\s+([A-Za-z]+)\s+(20\d{2})", text, re.IGNORECASE)
    reported_at = None
    if stamp:
        month = datetime.strptime(stamp.group(5), "%B").month
        hour = int(stamp.group(1)) % 12 + (12 if stamp.group(3).lower() == "pm" else 0)
        reported_at = f"{int(stamp.group(6)):04d}-{month:02d}-{int(stamp.group(4)):02d} {hour:02d}:{stamp.group(2)}"
    result = {"snow_depth_cm": depth, "status": "reported", "reported_at": reported_at,
              "source": "SnowJapan（雪場官方資料彙整）", "source_url": url}
    if reported_at:
        report_time = datetime.strptime(reported_at, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        result["age_hours"] = round((datetime.now(TZ) - report_time).total_seconds() / 3600, 1)
    return result


def parse_official_snow_report(resort, url):
    raw = get_bytes(url)
    page = html.unescape(raw.decode("utf-8", errors="replace"))
    page = re.sub(r"""<img\b[^>]*\balt=(?:"([^"]*)"|'([^']*)')[^>]*>""", r" Image: \1\2 ", page, flags=re.IGNORECASE)
    text = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", " ", page, flags=re.IGNORECASE)
    text = re.sub(r"<style\b[^>]*>[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    report = {"snow_depth_cm": None, "status": "not_published",
              "reported_at": None, "source": "雪場官方網站", "source_url": url}
    # Official pages that publish a dated live snow report.
    stamp = re.search(r"(?:Last Update|UPDATE|最終更新)\s*[:：]?\s*(20\d{2})[年/-](\d{1,2})[月/-](\d{1,2})日?\s+(\d{1,2}):(\d{2})", text, re.IGNORECASE)
    if stamp:
        report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
    # AKAKAN's official homepage publishes the current date beside today's weather block.
    if not report["reported_at"] and resort.get("id") == "akakura_kanko":
        date_only = re.search(r"(20\\d{2})[./年](\\d{1,2})[./月](\\d{1,2})", text)
        if date_only:
            report["reported_at"] = f"{int(date_only.group(1)):04d}-{int(date_only.group(2)):02d}-{int(date_only.group(3)):02d}"
    # Ikenotaira's official page shows a date-only update such as 2026.12.09.
    if not report["reported_at"] and resort.get("id") == "ikenotaira":
        date_only = re.search(r"(20\d{2})[./年](\d{1,2})[./月](\d{1,2})", text)
        if date_only:
            report["reported_at"] = f"{int(date_only.group(1)):04d}-{int(date_only.group(2)):02d}-{int(date_only.group(3)):02d} 00:00"
    # NEKOMA uses "Last updated: MM/DD HH:MM" without the year.
    if not report["reported_at"] and resort.get("id") == "nekoma_north":
        short_stamp = re.search(r"(?:Last updated|最終更新)\s*[:：]?\s*(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", text, re.IGNORECASE)
        if short_stamp:
            year = datetime.now(TZ).year
            report["reported_at"] = f"{year:04d}-{int(short_stamp.group(1)):02d}-{int(short_stamp.group(2)):02d} {int(short_stamp.group(3)):02d}:{short_stamp.group(4)}"
    # Prince Hotels Kagura page uses a Japanese date line such as
    # 2026年12月6日(日) 7:00A.M. 現在.
    if not report["reported_at"] and resort.get("id") == "kagura":
        stamp = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日\s*\([^)]*\)\s*(\d{1,2}):(\d{2})\s*(A\.M\.|P\.M\.)", text, re.IGNORECASE)
        if stamp:
            hour = int(stamp.group(4)) % 12
            if stamp.group(6).upper().startswith("P"):
                hour += 12
            report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {hour:02d}:{stamp.group(5)}"
    rid = resort.get("id")
    depth = None
    # The shared NEKOMA homepage's weather/snow block is currently displayed
    # alongside North Area status. It is not a separately identified South Area
    # measurement, so never attribute it to the South Area.
    if rid == "nekoma_south":
        return {"snow_depth_cm": None, "status": "not_published",
                "reported_at": report["reported_at"], "source": "NEKOMA 官方網站",
                "source_url": url,
                "note": "官方首頁的積雪欄位未標示為南區數據；南區積雪深度不明，不沿用北區讀值。"}
    if rid == "nekoma_north" or rid == "nekoma_south":
        # NEKOMA publishes separate summit/base readings. Do not infer summit depth from base depth.
        m_top = re.search(r"積雪\s*[（(]\s*山頂\s*[）)]\s*(\d+(?:\.\d+)?)\s*(?:cm|㎝)", text)
        m_base = re.search(r"積雪\s*[（(]\s*山麓\s*[）)]\s*(\d+(?:\.\d+)?)\s*(?:cm|㎝)", text)
        if m_top: report["summit_snow_depth_cm"] = float(m_top.group(1))
        if m_base: report["base_snow_depth_cm"] = float(m_base.group(1))
        depth = float(m_top.group(1)) if m_top else (float(m_base.group(1)) if m_base else None)
        weather = re.search(r"(?:Image: )?(晴れ|晴|くもり|曇り|雨|雪|みぞれ|曇りのち時々雪)", text)
        temp = re.search(r"(-?\d+(?:\.\d+)?)℃\s*/\s*(-?\d+(?:\.\d+)?)℃", text)
        if weather: report["weather"] = weather.group(1)
        if temp: report["temperature_min_c"], report["temperature_max_c"] = float(temp.group(1)), float(temp.group(2))
    elif rid == "grandeco":
        m = re.search(r"積雪\s*[:：]?\s*(\d+(?:\.\d+)?)\s*cm", text)
        if m: depth = float(m.group(1))
        weather = re.search(r"天候\s*(晴れ|晴|曇り|くもり|雨|雪|みぞれ)", text)
        temp = re.search(r"気温\s*(-?\d+(?:\.\d+)?)\s*℃", text)
        if weather: report["weather"] = weather.group(1)
        if temp: report["temperature_c"] = float(temp.group(1))
    elif rid == "akakura_onsen":
        # The official page has a dated "本日の営業" block; require its own update stamp.
        m = re.search(r"(?:UPDATE|最終更新).*?\b(\d{1,3})\s*(?:cm|㎝)", text, re.IGNORECASE)
        if m: depth = float(m.group(1))
        temp = re.search(r"\b(-?\d{1,2})\s*℃", text)
        if temp: report["temperature_c"] = float(temp.group(1))
    elif rid == "ikenotaira":
        # Official page labels the value as 積雪 but may omit the "cm" suffix.
        m = re.search(r"\[?\s*積\s*雪\s*\]?\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(?:cm|㎝)?", text)
        if m: depth = float(m.group(1))
        weather = re.search(r"天気\s*([晴曇雪雨強風]+)", text)
        if weather: report["weather"] = weather.group(1)
    elif rid == "akakura_kanko":
        # AKAKAN's official homepage explicitly shows today's snow depth and weather.
        m = re.search(r"積雪量\s*snowfall\s*(\d+(?:\.\d+)?)\s*cm", text, re.IGNORECASE)
        if not m:
            m = re.search(r"snowfall\s*(\d+(?:\.\d+)?)\s*cm", text, re.IGNORECASE)
        if m: depth = float(m.group(1))
        temp = re.search(r"気温temperature\s*(-?\d+(?:\.\d+)?)\s*℃", text, re.IGNORECASE)
        if temp: report["temperature_c"] = float(temp.group(1))
        weather = re.search(r"(?:Image:\s*)?(雪|晴れ|曇り|くもり|雨)", text)
        if weather: report["weather"] = weather.group(1)
    elif rid == "myoko_suginohara":
        # The official winter page provides one timestamp for weather, summit/base depth and course/lift/park counts.
        stamp = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日\s*[^0-9]{0,12}(\d{1,2}):(\d{2})\s*(?:現在)?", text)
        if stamp:
            report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
        top = re.search(r"山頂\s*([0-9]+(?:\.[0-9]+)?)\s*(?:cm|㎝)", text)
        base = re.search(r"山麓\s*([0-9]+(?:\.[0-9]+)?)\s*(?:cm|㎝)", text)
        if top:
            report["summit_snow_depth_cm"] = float(top.group(1))
        if base:
            report["base_snow_depth_cm"] = float(base.group(1))
        depth = float(top.group(1)) if top else (float(base.group(1)) if base else None)
        temp = re.search(r"([\-−－]?\s*[0-9]+(?:\.[0-9]+)?)\s*℃", text)
        if temp:
            report["temperature_c"] = float(temp.group(1).replace("−", "-").replace("－", "-").replace(" ", ""))
        quality = re.search(r"雪質\s*([^\s|]+)", text)
        if quality:
            report["snow_quality"] = quality.group(1)
        road = re.search(r"路面状況\s*([^\s|]+)", text)
        if road:
            report["road_condition"] = road.group(1)
        if re.search(r"(?:Image:\s*)?雪", text):
            report["weather"] = "雪"
    elif rid == "kurumayama":
        # Official TODAY page publishes the exact observation time and snow depth.
        stamp = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[^0-9]{0,20}(\d{1,2}):(\d{2})", text)
        if stamp:
            report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
        m = re.search(r"積雪\s*[：:]\s*(\d+(?:\.\d+)?)\s*cm", text)
        if m: depth = float(m.group(1))
        temp = re.search(r"現在の気温\s*(-?\d+(?:\.\d+)?)\s*°?C", text)
        if temp: report["temperature_c"] = float(temp.group(1))
        weather = re.search(r"天気\s*([晴曇雪雨]+)", text)
        if weather: report["weather"] = weather.group(1)
        quality = re.search(r"雪質\s*([圧雪新雪湿雪]+)", text)
        if quality: report["snow_quality"] = quality.group(1)
    elif rid == "kandatsu":
        # Official homepage publishes a date-stamped snow-depth block.
        stamp = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[^更新]{0,12}更新", text)
        if stamp:
            report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d}"
        m = re.search(r"積雪\s*(\d+(?:\.\d+)?)\s*cm", text)
        if m: depth = float(m.group(1))
        temp = re.search(r"気温\s*(-?\d+(?:\.\d+)?)\s*°?C", text)
        if temp: report["temperature_c"] = float(temp.group(1))
        quality = re.search(r"雪質\s*([圧雪新雪湿雪]+)", text)
        if quality: report["snow_quality"] = quality.group(1)
        weather = re.search(r"(?:天気|天候)\s*(?:Image:\s*)?(Cloudy|Sunny|Snowy|Rainy|曇り|くもり|晴れ|雪|雨)", text, re.IGNORECASE)
        if weather:
            weather_value = weather.group(1)
            report["weather"] = {"Cloudy": "陰天", "Sunny": "晴天", "Snowy": "降雪", "Rainy": "雨"}.get(weather_value, weather_value)
    elif rid == "ishiuchi_maruyama":
        # Official daily page provides mid-mountain snow depth and its update date.
        m = re.search(r"積雪\s*中腹\s*(\d+(?:\.\d+)?)\s*(?:cm|センチ)", text)
        if not m:
            m = re.search(r"積雪中腹(\d+(?:\.\d+)?)\s*(?:cm|センチ)", text)
        if m: depth = float(m.group(1))
        stamp = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[^0-9]{0,18}(\d{1,2}):(\d{2})", text)
        if stamp:
            report["reported_at"] = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
        elif re.search(r"12/29\s*Tue", text, re.IGNORECASE):
            report["reported_at"] = f"{datetime.now(TZ).year}-12-29"
        temp = re.search(r"気温\s*(-?\d+(?:\.\d+)?)\s*℃", text)
        if temp: report["temperature_c"] = float(temp.group(1))
        weather = re.search(r"今朝の天候は(晴|曇|雪|雨)", text)
        if weather: report["weather"] = weather.group(1)
    elif rid == "kagura":
        # Official Kagura report explicitly separates summit and base snow depth.
        m_top = re.search(r"山頂\s*(\d+(?:\.\d+)?)\s*cm", text)
        m_base = re.search(r"山麓\s*(\d+(?:\.\d+)?)\s*cm", text)
        if m_top:
            report["summit_snow_depth_cm"] = float(m_top.group(1))
        if m_base:
            report["base_snow_depth_cm"] = float(m_base.group(1))
        # Use summit depth as the primary resort figure, while preserving both readings.
        depth = float(m_top.group(1)) if m_top else (float(m_base.group(1)) if m_base else None)
    elif rid == "iwappara":
        # Iwappara's public page labels the snow field but often leaves the value blank.
        m = re.search(r"本日の天気.{0,80}?積雪.{0,20}?(\d+(?:\.\d+)?)\s*cm", text)
        if m: depth = float(m.group(1))
    else:
        # Unsupported resort pages must not use generic number+cm scraping.
        depth = None
    if depth is not None:
        report["snow_depth_cm"] = depth
        report["status"] = "reported"
    if report["reported_at"]:
        try:
            report_time = datetime.strptime(report["reported_at"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        except ValueError:
            report_time = datetime.strptime(report["reported_at"], "%Y-%m-%d").replace(tzinfo=TZ)
        age = (datetime.now(TZ) - report_time).total_seconds() / 3600
        report["age_hours"] = round(age, 1)
        if age > 24 and depth is not None:
            report["status"] = "stale"
    return report


def fetch_resort_snow_report(resort):
    """Fetch current dated reports; never substitute hard-coded historical snapshots."""
    errors = []
    official_url = resort.get("official_snow_report_url")

    # White Birch resorts publish their most usable current snow figures on
    # partner snow-report pages when the official HTML page omits a numeric depth.
    rid = resort.get("id")
    if rid == "shirakaba_kokusai":
        url = "https://yukiyama-web.com/skiarea/242/weather"
        try:
            text = page_text(get_bytes(url))
            stamp = re.search(r"最終更新\s*[:：]?\s*(20\d{2})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", text)
            depth_match = re.search(r"積雪\s*(\d+(?:\.\d+)?)\s*(?:cm|㎝)", text)
            if stamp and depth_match:
                reported_at = f"{int(stamp.group(1)):04d}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
                return {"snow_depth_cm": float(depth_match.group(1)), "status": "reported",
                        "reported_at": reported_at, "source": "Yukiyama（第三方雪場回報）",
                        "source_url": url, "note": "第三方雪場頁面標示的積雪深度；非雪場官方即時測量。"}
        except Exception as exc:
            errors.append("Yukiyama 白樺高原國際: " + str(exc))

    if rid == "shirakaba_2in1":
        url = "https://skinow.au/jp/shirakaba-2-in-1?lang=ja"
        try:
            text = page_text(get_bytes(url))
            depth_match = re.search(r"山麓\s*(\d+(?:\.\d+)?)\s*cm", text)
            date_match = re.search(r"(\d{1,2})月(\d{1,2})日\s*報告\s*[·・]\s*Weathernews Ski", text)
            if depth_match and date_match:
                year = datetime.now(TZ).year
                reported_at = f"{year:04d}-{int(date_match.group(1)):02d}-{int(date_match.group(2)):02d}"
                return {"snow_depth_cm": float(depth_match.group(1)), "status": "reported",
                        "reported_at": reported_at, "source": "Skinow／Weathernews Ski（第三方雪場回報）",
                        "source_url": url, "note": "第三方頁面列出的山麓回報值；非山頂實測，與官方數值分開標示。"}
        except Exception as exc:
            errors.append("Skinow 白樺 2in1: " + str(exc))
    if resort.get("id") == "iwappara":
        try:
            source_url, raw, text = fetch_iwappara_today_page(resort)
            row = re.search(r"(?:Image:\s*)?([^|\n]+?)\s*\|\s*(\d+(?:\.\d+)?)\s*cm\s*\|\s*(-?\d+(?:\.\d+)?)\s*℃", text)
            if row and "本日のゲレンデ" in text and "積雪" in text:
                return {"snow_depth_cm": float(row.group(2)), "status": "reported",
                        "reported_at": datetime.now(TZ).date().isoformat(),
                        "source": "岩原官方當日營運公告", "source_url": source_url,
                        "weather": row.group(1).replace("Image:", "").strip(),
                        "temperature_c": float(row.group(3)),
                        "note": "取自當日營運頁的雪場積雪欄位。"}
            return {"snow_depth_cm": None, "status": "not_published", "reported_at": None,
                    "source": "岩原官方當日營運公告", "source_url": source_url,
                    "note": "已找到當日公告，但未能從積雪表格擷取數值。"}
        except Exception as exc:
            return {"snow_depth_cm": None, "status": "source_error", "reported_at": None,
                    "source": "岩原官方當日營運公告",
                    "source_url": "https://iwa-ppara.com/gelandecond/", "error": str(exc)}

    official = None
    if official_url:
        try:
            official = parse_official_snow_report(resort, official_url)
            if official.get("snow_depth_cm") is not None:
                return official
        except Exception as exc:
            errors.append("官方網站: " + str(exc))
    try:
        compiled = parse_snowjapan_report(resort)
        if compiled and compiled.get("snow_depth_cm") is not None and compiled.get("reported_at") and compiled.get("age_hours", 1e9) <= 36:
            return compiled
    except Exception as exc:
        errors.append("SnowJapan: " + str(exc))
    yukiyama_url = resort.get("yukiyama_snow_url")
    if yukiyama_url:
        try:
            secondary = parse_snow_report_page(yukiyama_url, "Yukiyama（第三方雪場回報）")
            if secondary.get("snow_depth_cm") is not None and secondary.get("reported_at") and secondary.get("age_hours", 1e9) <= 36 and float(secondary["snow_depth_cm"]) > 0:
                return secondary
        except Exception as exc:
            errors.append("Yukiyama: " + str(exc))
    return {"snow_depth_cm": None, "status": "source_error" if errors else "not_published",
            "reported_at": None, "source": "雪場官方網站／第三方雪況回報",
            "source_url": official_url or yukiyama_url,
            "error": "; ".join(errors) if errors else None,
            "note": "沒有取得具有效回報時間的積雪數值；不沿用舊快照或以附近氣象站代替雪場雪深。"}



def page_text(raw):
    """Extract readable text while preserving table row, cell and image-alt content."""
    page = html.unescape(raw.decode("utf-8", errors="replace"))
    page = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", " ", page, flags=re.IGNORECASE)
    page = re.sub(r"""<img\b[^>]*\balt=(?:"([^"]*)"|'([^']*)')[^>]*>""", r"Image: \1\2", page, flags=re.IGNORECASE)
    page = re.sub(r"</(?:tr|p|li|h[1-6])\s*>", "\n", page, flags=re.IGNORECASE)
    page = re.sub(r"</(?:td|th)\s*>", " | ", page, flags=re.IGNORECASE)
    page = re.sub(r"<br\s*/?>", "\n", page, flags=re.IGNORECASE)
    page = re.sub(r"<[^>]+>", " ", page)
    return re.sub(r"[ \t]+", " ", page)



def fetch_iwappara_today_page(resort):
    """Select the article for today's operation date, not simply the newest post."""
    global IWAPARRA_DAILY_CACHE
    target = datetime.now(TZ).date()
    if IWAPARRA_DAILY_CACHE and IWAPARRA_DAILY_CACHE[0] == target.isoformat():
        return IWAPARRA_DAILY_CACHE[1], IWAPARRA_DAILY_CACHE[2], IWAPARRA_DAILY_CACHE[3]
    category_url = "https://iwa-ppara.com/gelandecond/"
    listing_raw = get_bytes(category_url)
    listing = html.unescape(listing_raw.decode("utf-8", errors="replace"))
    matches = re.findall(r'href=["\']([^"\']*gelandecond/(20\d{6})/?)[ "\']', listing, re.IGNORECASE)
    candidates = {}
    for href, published in matches:
        candidates[urllib.parse.urljoin(category_url, href)] = published
    heading = f"{target.year}年{target.month}月{target.day}日の営業について"
    for url, _ in sorted(candidates.items(), key=lambda item: item[1], reverse=True)[:12]:
        raw = get_bytes(url)
        text = page_text(raw)
        if heading in text:
            IWAPARRA_DAILY_CACHE = (target.isoformat(), url, raw, text)
            return url, raw, text
    raise ValueError(f"岩原官方尚未找到 {target.isoformat()} 當日營運公告")



def fetch_operating_status(resort):
    """Read the resort's current official operation page and return a concise structured summary."""
    rid = resort.get("id")
    configured_url = resort.get("operating_status_url") or resort.get("official_snow_report_url")
    if not configured_url:
        return {"status": "unknown", "label": "尚未設定官方營運資料來源"}
    try:
        source_url = configured_url
        if rid == "iwappara":
            source_url, raw, text = fetch_iwappara_today_page(resort)
        else:
            raw = get_bytes(source_url)
            text = page_text(raw)
        checked = datetime.now(TZ).isoformat()

        if rid == "ishiuchi_maruyama":
            # Parse the complete official lift/course table, including codes such as
            # A-1, C-2/C-3. The old parser only matched a narrow subset of lift names.
            lift_rows = []
            course_rows = []
            seen_lifts = set()
            for line in text.splitlines():
                cells = [cell.strip() for cell in line.split("|") if cell.strip()]
                joined = " ".join(cells)
                code_match = re.search(r"\\b([A-C]-[1-5](?:/C-[1-5])?)\\b", joined)
                if code_match and re.search(r"リフト|エクスプレス|ゴンドラ", joined):
                    code = code_match.group(1)
                    if code not in seen_lifts:
                        seen_lifts.add(code)
                        status_match = re.search(r"(運行中|運休中|運休)", joined)
                        lift_rows.append({"name": code, "status": status_match.group(1) if status_match else "未標示"})
                    continue
                course_match = re.search(r"^\\s*(\\d{1,2})\\s+(.+?)\\s+(営業中|滑走可能|滑走不可|運休)\\s*$", joined)
                if course_match:
                    course_rows.append({"number": int(course_match.group(1)), "name": course_match.group(2).strip(),
                                        "status": course_match.group(3)})

            running_lifts = sum(x["status"] == "運行中" for x in lift_rows)
            closed_lifts = sum(x["status"] in ("運休", "運休中") for x in lift_rows)
            open_courses = [x["name"] for x in course_rows if x["status"] in ("営業中", "滑走可能")]
            closed_courses = [x["name"] for x in course_rows if x["status"] in ("滑走不可", "運休")]
            # The official page publishes 12 planned lifts and 18 courses (16 ski + 2 connectors).
            # A blank lift status remains unconfirmed, not silently counted as closed.
            total_lifts = max(len(lift_rows), 12 if re.search(r"ゴンドラ・リフト\\s*12本", text) else 0)
            course_total_match = re.search(r"全(\\d+)コース", text)
            total_courses = int(course_total_match.group(1)) if course_total_match else (len(course_rows) or None)
            stamp = re.search(r"(\\d{1,2})月(\\d{1,2})日\\s*(\\d{1,2}):(\\d{2})更新", text)
            reported_at = (f"{datetime.now(TZ).year}-{int(stamp.group(1)):02d}-{int(stamp.group(2)):02d} {int(stamp.group(3)):02d}:{stamp.group(4)}" if stamp else None)
            if lift_rows or course_rows or re.search(r"全面OPEN|\\bOPEN\\b", text):
                summary_parts = []
                if total_lifts:
                    summary_parts.append(f"纜車 {running_lifts}/{total_lifts} 條運行")
                if total_courses:
                    summary_parts.append(f"雪道 {len(open_courses)}/{total_courses} 條開放")
                summary = "；".join(summary_parts)
                return {"status": "operating" if running_lifts else "partial",
                        "label": summary, "reason": summary + "。未標示的纜車狀態不推定為運行或停運。",
                        "source_url": source_url, "checked_at": checked, "reported_at": reported_at,
                        "details": {"lifts": lift_rows, "running_lifts": running_lifts,
                                    "closed_lifts": closed_lifts, "total_lifts": total_lifts,
                                    "courses": course_rows, "open_courses": open_courses,
                                    "closed_courses": closed_courses, "total_courses": total_courses}}

        if rid in ("nekoma_north", "nekoma_south"):
            north_open = bool(re.search(r"North Area\s*OPEN|北エリア[^\n]{0,50}OPEN", text, re.IGNORECASE))
            south_open = bool(re.search(r"South Area\s*OPEN|南エリア[^\n]{0,50}OPEN", text, re.IGNORECASE))
            south_closed = bool(re.search(r"South Area\s*CLOSE|南エリア[^\n]{0,50}CLOSE", text, re.IGNORECASE))
            stamp = re.search(r"Last updated:?\s*(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", text, re.IGNORECASE)
            stamp_text = (f"{datetime.now(TZ).year}-{int(stamp.group(1)):02d}-{int(stamp.group(2)):02d} {int(stamp.group(3)):02d}:{stamp.group(4)}" if stamp else None)
            if rid == "nekoma_north" and north_open:
                lift_count = re.search(r"リフト\s*(\d+)", text)
                course_count = re.search(r"コース\s*(\d+)", text)
                return {"status": "operating", "label": "北區營業中｜近乎全區開放",
                        "reason": "NEKOMA 官方今日狀態：北區 OPEN；官方表示北區幾乎全區開放，積雪較薄且部分區域未壓雪。",
                        "source_url": "https://en.nekoma.co.jp/liftguide/",
                        "checked_at": checked, "reported_at": stamp_text,
                        "details": {"operating_lifts": int(lift_count.group(1)) if lift_count else None,
                                    "operating_courses": int(course_count.group(1)) if course_count else None}}
            if rid == "nekoma_south" and south_closed:
                return {"status": "not_open", "label": "南區尚未開放",
                        "reason": "NEKOMA 官方今日狀態明確標示 South Area CLOSE；南區因積雪不足，待雪量足夠後再開放。",
                        "source_url": "https://en.nekoma.co.jp/liftguide/",
                        "checked_at": checked, "reported_at": stamp_text}
            if rid == "nekoma_south" and south_open:
                return {"status": "operating", "label": "南區營業中",
                        "reason": "NEKOMA 官方今日狀態標示 South Area OPEN。",
                        "source_url": "https://en.nekoma.co.jp/liftguide/",
                        "checked_at": checked, "reported_at": stamp_text}

        if rid == "grandeco":
            # Parse each labeled line from the official live screen. Parks are kept
            # separate from ski courses to avoid counting PLAY GROUND as a trail.
            lift_specs = [
                ("ゴンドラ", "Gondola"),
                ("第一クワッドリフト", "第1 Quad Lift"),
                ("第二クワッドリフト", "第2 Quad Lift"),
                ("第三クワッドリフト", "第3 Quad Lift"),
            ]
            lift_rows = []
            for jp_name, display_name in lift_specs:
                match = re.search(
                    re.escape(jp_name) + r"\s*(\d{1,2}:\d{2})\s*[～〜~\-–]\s*(\d{1,2}:\d{2})\s*(運行中|運休中|運休|準備中)",
                    text
                )
                if match:
                    lift_rows.append({"name": display_name, "hours": match.group(1) + "–" + match.group(2), "status": match.group(3)})

            course_names = ["The Rock", "View", "Powder", "Tree", "Main Street",
                            "Freeride", "Alpen", "Forest", "Fall Line", "Hotel Road", "Road To Powder"]
            park_names = ["SSP SNOW SURF PARK", "FRP FREE RIDE PARK", "KIDS PARK",
                          "PLAY GROUND", "SNOW ACTIVITY PARK"]

            def read_named_status(names):
                rows = []
                for name in names:
                    match = re.search(re.escape(name) + r"\s*(一部滑走可能|滑走可能|滑走不可)", text, re.IGNORECASE)
                    if match:
                        rows.append({"name": name, "status": match.group(1)})
                return rows

            course_rows = read_named_status(course_names)
            park_rows = read_named_status(park_names)
            open_courses = [x["name"] for x in course_rows if x["status"] == "滑走可能"]
            closed_courses = [x["name"] for x in course_rows if x["status"] == "滑走不可"]
            partial_courses = [x["name"] for x in course_rows if x["status"] == "一部滑走可能"]
            open_parks = [x["name"] for x in park_rows if x["status"] == "滑走可能"]
            closed_parks = [x["name"] for x in park_rows if x["status"] == "滑走不可"]
            running_lifts = sum(x["status"] == "運行中" for x in lift_rows)
            closed_lifts = sum(x["status"] in ("運休", "運休中") for x in lift_rows)
            preparing_lifts = sum(x["status"] == "準備中" for x in lift_rows)

            if lift_rows or course_rows or park_rows:
                details = {
                    "lifts": lift_rows,
                    "running_lifts": running_lifts,
                    "total_lifts": len(lift_specs),
                    "closed_lifts": closed_lifts,
                    "preparing_lifts": preparing_lifts,
                    "courses": course_rows,
                    "open_courses": open_courses,
                    "partial_courses": partial_courses,
                    "closed_courses": closed_courses,
                    "open_parks": open_parks,
                    "closed_parks": closed_parks,
                    "total_parks": len(park_names)
                }
                summary = f"{running_lifts}條纜車運行"
                if closed_lifts:
                    summary += f"、{closed_lifts}條停運"
                if preparing_lifts:
                    summary += f"、{preparing_lifts}條準備中"
                summary += f"；雪道{len(open_courses)}條開放"
                if partial_courses:
                    summary += f"、{len(partial_courses)}條部分開放"
                if closed_courses:
                    summary += f"、{len(closed_courses)}條關閉"
                summary += f"；遊憩園區{len(open_parks)}/{len(park_names)}開放"
                return {"status": "operating" if running_lifts else "partial",
                        "label": "營業中｜" + summary,
                        "reason": summary + "。纜車時段依官方即時頁標示。",
                        "source_url": source_url, "checked_at": checked, "details": details}

        if rid == "kurumayama":
            course_rows = re.findall(r"(ファミリーコース|スラロームコース|パノラマコース|ビーナスコース|トレビアンコース|スポーツマンコース)\s*[：:]\s*([◯○〇×ー-])", text)
            lift_rows = re.findall(r"(スカイライナー|スカイジェッター|スカイパノラマ|第\d+ロマンス)\s*[：:]\s*([◯○〇×ー-])", text)
            if course_rows or lift_rows:
                details = {"courses": [{"name": n, "status": st} for n, st in course_rows],
                           "lifts": [{"name": n, "status": st} for n, st in lift_rows],
                           "open_courses": [n for n, st in course_rows if st in ("◯", "○", "〇")],
                           "running_lifts": [n for n, st in lift_rows if st in ("◯", "○", "〇")]}
                return {"status": "partial", "label": "營業中｜官方今日表已解析",
                        "reason": f"官方今日表：{len(details['running_lifts'])} 條纜車運行、{len(details['open_courses'])} 條雪道開放。",
                        "source_url": source_url, "checked_at": checked, "details": details}

        if rid == "kandatsu":
            # TODAY table is client-rendered by JavaScript; read the rendered DOM in Chromium.
            try:
                from playwright.sync_api import sync_playwright
                rendered_rows = []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(locale="ja-JP")
                    page.goto(source_url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2500)
                    for frame in page.frames:
                        try:
                            frame.wait_for_function(
                                "() => document.body && /[A-E]\s*リフト/.test(document.body.innerText)",
                                timeout=12000
                            )
                        except Exception:
                            pass
                        rows = frame.locator("tr").evaluate_all(
                            "(els) => els.map(tr => Array.from(tr.querySelectorAll('th,td')).map(td => td.innerText.trim()).filter(Boolean))"
                        )
                        rendered_rows.extend(rows)
                    browser.close()
                lifts = []
                seen = set()
                for cells in rendered_rows:
                    joined = " ".join(cells)
                    match = re.search(r"(?<![A-Z])([A-E])\s*リフト", joined, re.IGNORECASE)
                    if not match:
                        continue
                    code = match.group(1).upper()
                    if code in seen:
                        continue
                    if "運休" in joined:
                        status = "運休"
                    elif "運行中" in joined:
                        status = "運行中"
                    else:
                        continue
                    seen.add(code)
                    lifts.append({"name": code + " Lift", "status": status})
                if len(lifts) == 5 and seen == set("ABCDE"):
                    running = [x["name"] for x in lifts if x["status"] == "運行中"]
                    closed = [x["name"] for x in lifts if x["status"] == "運休"]
                    summary = f"{len(running)}/5 條纜車運行（{', '.join(x[0] for x in running)}）；{len(closed)}/5 條停運"
                    return {"status": "partial", "label": "部分營運｜" + summary,
                            "reason": "神立官方 TODAY 動態表已逐條讀取：" + summary + "。",
                            "source_url": source_url, "checked_at": checked,
                            "reported_at": datetime.now(TZ).date().isoformat(),
                            "details": {"lifts": lifts, "running_lifts": running,
                                        "closed_lifts": closed, "running_lift_count": len(running),
                                        "closed_lift_count": len(closed), "total_lifts": 5}}
                raise ValueError("官方 TODAY 動態表未能完整讀取 A–E 五條纜車")
            except Exception as exc:
                return {"status": "source_error", "label": "神立官方即時纜車表暫時讀取失敗",
                        "reason": "官方 TODAY 表由 JavaScript 動態載入；本次未能完整讀取 A–E 狀態，不以頁面文字次數推算。",
                        "source_url": source_url, "error": str(exc), "checked_at": checked}

        if rid == "iwappara":
            course_rows = re.findall(r"(?m)^\s*(\d{1,2})\s*\|\s*([^|\n]+?)\s*\|\s*([○◯〇×△])\s*(?:\|\s*)?$", text)
            lift_rows = re.findall(r"(?m)^\s*([^|\n]*リフト)\s*\|\s*([^|\n]+?)\s*(?:\|\s*)?$", text)
            course_data = [{"number": int(num), "name": name.strip(), "status": st} for num, name, st in course_rows]
            lift_data = [{"name": name.strip(), "hours_or_status": st.strip(),
                          "status": ("運休" if "運休" in st else "運行中" if re.search(r"\d{1,2}:\d{2}", st) else "未標示")}
                         for name, st in lift_rows if name.strip() != "リフト"]
            running_lifts = [x["name"] for x in lift_data if x["status"] == "運行中"]
            closed_lifts = [x["name"] for x in lift_data if x["status"] == "運休"]
            open_courses = [x["name"] for x in course_data if x["status"] in ("○", "◯", "〇")]
            closed_courses = [x["name"] for x in course_data if x["status"] == "×"]
            details = {"courses": course_data, "lifts": lift_data,
                       "running_lifts": running_lifts, "closed_lifts": closed_lifts,
                       "running_lift_count": len(running_lifts), "closed_lift_count": len(closed_lifts),
                       "total_lifts": len(lift_data),
                       "open_courses": open_courses, "closed_courses": closed_courses,
                       "open_courses_count": len(open_courses), "closed_courses_count": len(closed_courses),
                       "total_courses": len(course_data), "open_area": "中腹區"}
            summary = f"中腹區雪道 {len(open_courses)}/{len(course_data)} 條開放"
            if lift_data:
                summary += f"；纜車 {len(running_lifts)}/{len(lift_data)} 條運行"
            return {"status": "partial", "label": "營業中｜" + summary,
                    "reason": summary + "。纜車依官方公告分別列出營運時段或停運狀態。",
                    "source_url": source_url, "checked_at": checked, "details": details}

        if rid == "myoko_suginohara":
            # Same official winter page: counters are published as コース 9/16, リフト 2/5, パーク 0/3.
            course = re.search(r"コース\s*(\d+)\s*/\s*(\d+)", text)
            lift = re.search(r"リフト\s*(\d+)\s*/\s*(\d+)", text)
            park = re.search(r"パーク\s*(\d+)\s*/\s*(\d+)", text)
            if course or lift or park:
                details = {}
                if course:
                    details.update({"operating_courses": int(course.group(1)), "total_courses": int(course.group(2))})
                if lift:
                    details.update({"operating_lifts": int(lift.group(1)), "total_lifts": int(lift.group(2))})
                if park:
                    details.update({"open_parks": int(park.group(1)), "total_parks": int(park.group(2))})
                summary_parts = []
                if course: summary_parts.append(f"雪道 {course.group(1)}/{course.group(2)} 開放")
                if lift: summary_parts.append(f"纜車 {lift.group(1)}/{lift.group(2)} 運行")
                if park: summary_parts.append(f"園區 {park.group(1)}/{park.group(2)} 開放")
                summary = "；".join(summary_parts)
                return {"status": "partial", "label": "營業中｜" + summary,
                        "reason": "杉之原官方冬季頁面當日營運統計：" + summary + "。",
                        "source_url": source_url, "checked_at": checked, "details": details}

        running = len(re.findall(r"運行中|運行", text))
        closed = len(re.findall(r"運休中|運休", text))
        open_courses = len(re.findall(r"滑走可能|滑走可", text))
        closed_courses = len(re.findall(r"滑走不可", text))
        if running or closed or open_courses or closed_courses:
            summary = f"纜車運行標示 {running} 項、停運 {closed} 項；雪道開放標示 {open_courses} 項、關閉 {closed_courses} 項"
            return {"status": "partial", "label": "官方頁面已讀取營運狀態",
                    "reason": summary + "（未逐項解析）",
                    "source_url": source_url, "checked_at": checked,
                    "details": {"running_lifts": running, "closed_lifts": closed,
                                "open_courses": open_courses, "closed_courses": closed_courses}}
        return {"status": "unknown", "label": "官方今日營運狀態尚未取得",
                "reason": "官方頁面已讀取，但未找到明確的當日營運標示。",
                "source_url": source_url, "checked_at": checked}
    except Exception as exc:
        return {"status": "source_error", "label": "官方營運資料讀取失敗",
                "source_url": configured_url, "error": str(exc),
                "checked_at": datetime.now(TZ).isoformat()}



def fetch_forecast(resort):
    params = {
        "latitude": resort["lat"], "longitude": resort["lon"],
        "elevation": resort["elevation_m"],
        "hourly": "temperature_2m,snowfall,snow_depth,wind_speed_10m,precipitation_probability",
        "daily": "snowfall_sum,temperature_2m_min,temperature_2m_max,wind_speed_10m_max",
        "forecast_days": 7, "past_days": 1, "timezone": "Asia/Tokyo",
        "cell_selection": "land"
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    payload = get_json(url)
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])
    now = datetime.now(TZ)
    idx = max((i for i, t in enumerate(times)
               if datetime.fromisoformat(t).replace(tzinfo=TZ) <= now), default=0)

    def at(key):
        values = hourly.get(key) or []
        return values[idx] if idx < len(values) else None

    snowfall_values = hourly.get("snowfall") or []
    next_values = snowfall_values[idx + 1:idx + 25]
    next24 = round(sum(v for v in next_values if isinstance(v, (int, float))), 1) if next_values else None
    previous_values = snowfall_values[max(0, idx - 23):idx + 1]
    previous24 = round(sum(v for v in previous_values if isinstance(v, (int, float))), 1) if len(previous_values) == 24 else None
    return {
        **resort,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "source": "Open-Meteo forecast model",
        "model_elevation_m": payload.get("elevation"),
        "current_model": {
            "time": times[idx] if idx < len(times) else None,
            "temperature_c": at("temperature_2m"),
            "snow_depth_m": at("snow_depth"),
            "wind_speed_kmh": at("wind_speed_10m"),
            "precipitation_probability_pct": at("precipitation_probability")
        },
        "forecast_next_24h_snowfall_cm": next24,
        "model_previous_24h_snowfall_cm": previous24,
        "daily": payload.get("daily", {})
    }

def main():
    resorts = load_resorts()
    try:
        jma_rows = fetch_jma_snow()
        jma_snowfall_rows = fetch_jma_snowfall()
        jma_error = None
    except Exception as exc:
        jma_rows = {}
        jma_snowfall_rows = {}
        jma_error = str(exc)

    results, errors = [], []
    station_index = {}
    previous_by_id = {}
    if OUT.exists():
        try:
            previous_by_id = {x.get("id"): x for x in json.loads(OUT.read_text(encoding="utf-8")).get("resorts", [])}
        except Exception:
            previous_by_id = {}
    for resort in resorts:
        try:
            item = fetch_forecast(resort)
            latest_snow = fetch_resort_snow_report(resort)
            previous = previous_by_id.get(resort["id"], {})
            previous_snow = previous.get("official_snow_report") or {}
            if latest_snow.get("snow_depth_cm") is None and previous_snow.get("snow_depth_cm") is not None:
                previous_stamp = previous_snow.get("reported_at")
                previous_time = None
                if previous_stamp:
                    try:
                        previous_time = datetime.strptime(previous_stamp, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
                    except ValueError:
                        try:
                            previous_time = datetime.strptime(previous_stamp, "%Y-%m-%d").replace(tzinfo=TZ)
                        except ValueError:
                            previous_time = None
                if previous_time and (datetime.now(TZ) - previous_time).total_seconds() <= 48 * 3600:
                    latest_snow = dict(previous_snow)
                    latest_snow["status"] = "stale"
                    latest_snow["last_checked_at"] = datetime.now(TZ).isoformat()
                    latest_snow["refresh_error"] = latest_snow.get("error") or "本次官方網站讀取失敗"
                    latest_snow["note"] = "官方頁面暫時無法讀取；保留最後一次有效雪場回報，並標示為舊資料，未冒充今日新讀值。"
            item["official_snow_report"] = latest_snow
            latest_operation = fetch_operating_status(resort)
            previous_operation = previous.get("operating_status") or {}
            if latest_operation.get("status") in ("source_error", "unknown") and previous_operation.get("status") in ("partial", "operating", "not_open", "suspended"):
                latest_operation = dict(previous_operation)
                latest_operation["status"] = "partial"
                fetch_error = "官方動態營運表本次讀取失敗；保留最後一次有效資料。"
                # A failed refresh may happen repeatedly. Always rebuild the fallback
                # label/reason from a de-duplicated prior value instead of appending
                # another "最近確認" or "(待更新)" marker on every run.
                base_label = previous_operation.get("label") or "營運狀態"
                base_label = re.sub(r"^(?:最近確認[｜|]\s*)+", "", base_label)
                base_label = re.sub(r"(?:\s*（待更新）)+$", "", base_label)
                base_label = re.sub(r"\s+", " ", base_label).strip()
                latest_operation["label"] = "最近確認｜" + base_label + "（待更新）"
                latest_operation["last_checked_at"] = datetime.now(TZ).isoformat()
                latest_operation["refresh_error"] = fetch_error
                base_reason = previous_operation.get("reason") or ""
                base_reason = base_reason.replace(fetch_error, "").replace("此狀態不是本輪即時確認。", "")
                base_reason = re.sub(r"\s+", " ", base_reason).strip()
                latest_operation["reason"] = (base_reason + " " + fetch_error + " 此狀態不是本輪即時確認。").strip()
            item["operating_status"] = latest_operation
            item["jma_observation"] = jma_observation(resort, jma_rows, jma_snowfall_rows)
            if item["jma_observation"]:
                sid = item["jma_observation"]["station_id"]
                station_index[sid] = {
                    "station_id": sid,
                    "station_name": item["jma_observation"]["station_name"],
                    "resorts": sorted(set(station_index.get(sid, {}).get("resorts", []) + [resort["name"]])),
                    "distance_by_resort_km": {
                        **station_index.get(sid, {}).get("distance_by_resort_km", {}),
                        resort["name"]: resort.get("jma_distance_km")
                    }
                }
            results.append(item)
        except Exception as exc:
            errors.append({"resort": resort["id"], "error": str(exc)})
            # Never drop a configured resort from the public dashboard because one API request timed out.
            previous = previous_by_id.get(resort["id"])
            if previous:
                fallback = dict(previous)
                fallback["data_status"] = "stale"
                fallback["data_error"] = str(exc)
            else:
                fallback = {
                    **resort,
                    "retrieved_at": None,
                    "source": "Open-Meteo forecast model",
                    "current_model": {},
                    "forecast_next_24h_snowfall_cm": None,
                    "model_previous_24h_snowfall_cm": None,
                    "daily": {"time": [], "snowfall_sum": []},
                    "official_snow_report": {"status": "source_error"},
                    "jma_observation": None,
                    "data_status": "unavailable",
                    "data_error": str(exc)
                }
            results.append(fallback)

    # Keep configured order and guarantee every configured resort is represented.
    by_id = {x.get("id"): x for x in results}
    results = [by_id[r["id"]] for r in resorts if r["id"] in by_id]

    if not results:
        raise RuntimeError("All forecast requests failed: " + json.dumps(errors, ensure_ascii=False))

    document = {
        "generated_at": datetime.now(TZ).isoformat(),
        "source_status": "Official resort reports (explicit fields) + timestamped Yukiyama fallback + Open-Meteo forecast model + JMA station observations",
        "refresh_interval_hours": 3,
        "jma_source_status": "connected" if jma_rows else "unavailable",
        "jma_source_error": jma_error,
        "jma_stations": list(station_index.values()),
        "resorts": results,
        "errors": errors,
        "data_notes": [
            "Open-Meteo snowfall and snow depth are model outputs, not resort measurements.",
            "JMA snow depth is an official station observation, not the snow depth at the ski resort.",
            "Station distances and elevation differences are important when interpreting comparisons.",
            "JMA CSV quality information is retained; missing values are not treated as zero.",
            "JMA current snow and snowfall CSVs are official station observations; this workflow republishes the latest snapshot every three hours.",
            "The model recent 24-hour snowfall is calculated from the previous 24 hourly snowfall values; JMA 24-hour snowfall is a nearby station observation."
        ]
    }
    # Validate the final dataset before publishing it.
    configured_ids = [r["id"] for r in resorts]
    result_ids = [r.get("id") for r in results]
    if len(configured_ids) != len(set(configured_ids)):
        raise RuntimeError("Duplicate resort IDs in config/resorts.json")
    if result_ids != configured_ids:
        raise RuntimeError("Published resort IDs/order do not match configured resorts")
    for item in results:
        snow = item.get("official_snow_report") or {}
        depth = snow.get("snow_depth_cm")
        if depth is not None and (not isinstance(depth, (int, float)) or depth < 0):
            raise RuntimeError(f"Invalid snow depth for {item.get('id')}: {depth!r}")
        if snow.get("status") == "not_published" and depth is not None:
            raise RuntimeError(f"not_published resort has a snow depth: {item.get('id')}")
        if snow.get("status") in ("reported", "stale") and depth is None:
            raise RuntimeError(f"reported/stale resort has no snow depth: {item.get('id')}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} with {len(results)} resorts; JMA rows={len(jma_rows)}; errors={len(errors)}")

if __name__ == "__main__":
    main()
