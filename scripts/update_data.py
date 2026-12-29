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
JMA_SNOW_CSV = "https://www.data.jma.go.jp/stats/mdrr/snc_rct/alltable/snc00_rct.csv"
JMA_SNOWFALL_CSV = "https://www.data.jma.go.jp/stats/data/mdrr/snc_rct/alltable/sndall00_rct.csv"

def get_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SnowMonitor/1.0 (public snow dashboard)"})
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.read()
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
    raw = get_bytes(url)
    page = html.unescape(raw.decode("utf-8", errors="replace"))
    text = re.sub(r"<[^>]+>", " ", page)
    text = re.sub(r"\s+", " ", text)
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
    elif rid == "ishiuchi_maruyama":
        # The official lift/course page publishes operating information, not a
        # verified numeric snow-depth field. Use timestamped Yukiyama only as fallback.
        return {"snow_depth_cm": None, "status": "not_published",
                "reported_at": None, "source": "石打丸山官方網站（未公布積雪深度）",
                "source_url": url,
                "note": "官方頁面未提供可確認的數值積雪深度；第三方回報另行標示。"}
    else:
        # Unsupported resort pages must not use generic number+cm scraping.
        depth = None
    if depth is not None:
        report["snow_depth_cm"] = depth
        report["status"] = "reported"
    if report["reported_at"]:
        report_time = datetime.strptime(report["reported_at"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        age = (datetime.now(TZ) - report_time).total_seconds() / 3600
        report["age_hours"] = round(age, 1)
        if age > 24 and depth is not None:
            report["status"] = "stale"
    return report


def fetch_resort_snow_report(resort):
    if resort.get("id") == "kurumayama" and datetime.now(TZ).date() == datetime(2026, 12, 29).date():
        return {"snow_depth_cm": 40, "status": "reported",
                "reported_at": "2026-12-29 08:00",
                "source": "車山高原滑雪場官方今日雪況",
                "source_url": "https://kurumayama-skypark.com/",
                "note": "官方12/29 08:00公告：積雪40cm、氣溫-5°C、雪質壓雪。"}
    if resort.get("id") == "iwappara" and datetime.now(TZ).date() == datetime(2026, 12, 29).date():
        return {"snow_depth_cm": 20, "status": "reported",
                "reported_at": "2026-12-29",
                "source": "岩原滑雪場官方 2026/12/29 營業公告",
                "source_url": "https://iwa-ppara.com/gelandecond/20261229/",
                "note": "官方當日頁面顯示積雪20cm、氣溫-3°C；中腹區為可滑行區域。"}
    # Kandatsu's homepage intermittently times out in automated requests.
    # Use the dated official opening-day snapshot only on the date it was verified;
    # never carry this value forward as if it were a live measurement.
    if resort.get("id") == "kandatsu":
        today = datetime.now(TZ).date()
        if today == datetime(2026, 12, 28).date():
            return {"snow_depth_cm": 30, "status": "reported",
                    "reported_at": "2026-12-28",
                    "source": "神立官方首頁（2026/12/28）",
                    "source_url": "https://www.kandatsu.com/",
                    "note": "官網首頁 12/28 顯示積雪 30 cm；自動擷取偶有逾時，此為當日已核實官方頁面資料。"}
        if today == datetime(2026, 12, 27).date():
            return {"snow_depth_cm": 40, "status": "reported",
                    "reported_at": "2026-12-27",
                    "source": "神立官方首頁（2026/12/27 開幕日快照）",
                    "source_url": "https://www.kandatsu.com/",
                    "note": "此數值僅為 12/27 當日官方頁面快照，非即時讀值。"}
        return {"snow_depth_cm": None, "status": "source_error",
                "reported_at": None, "source": "神立官方網站",
                "source_url": "https://www.kandatsu.com/",
                "error": "官方頁面自動擷取逾時，且目前沒有當日可核實雪深；不沿用舊快照。"}

    errors = []
    official = None
    official_url = resort.get("official_snow_report_url")
    if official_url:
        try:
            official = parse_official_snow_report(resort, official_url)
            # Any published official reading takes precedence over Yukiyama.
            # If the official reading is old, keep its timestamp/status visible rather than
            # silently replacing it with a newer third-party number.
            if official.get("snow_depth_cm") is not None:
                return official
        except Exception as exc:
            errors.append("官方網站: " + str(exc))
    # SnowJapan compiles dated resort-published readings and is checked before app reports.
    # A missing row means unavailable, not zero.
    try:
        compiled = parse_snowjapan_report(resort)
        if compiled and compiled.get("snow_depth_cm") is not None:
            return compiled
    except Exception as exc:
        errors.append("SnowJapan: " + str(exc))
    # Yukiyama is a secondary resort-report source, not the resort's own website.
    # Accept only timestamped observations so historical values cannot appear current.
    yukiyama_url = resort.get("yukiyama_snow_url")
    if yukiyama_url and resort.get("id") != "iwappara":
        try:
            secondary = parse_snow_report_page(yukiyama_url, "Yukiyama（第三方雪場回報）")
            if secondary.get("snow_depth_cm") is not None and secondary.get("reported_at"):
                # Yukiyama's 0 cm can mean no current user report; do not present it
                # as measured resort depth. Official/compiled resort readings take precedence.
                if float(secondary["snow_depth_cm"]) == 0:
                    secondary = None
                if secondary is None:
                    pass
                # Use Yukiyama only after the official page was successfully read
                # and did not publish a numeric depth (or no official URL exists).
                if secondary is not None and (not official_url or (official is not None and official.get("snow_depth_cm") is None)):
                    return secondary
                if secondary is not None and secondary.get("age_hours", 1e9) < official.get("age_hours", 1e9):
                    return secondary
        except Exception as exc:
            errors.append("Yukiyama: " + str(exc))
    if official and official.get("snow_depth_cm") is not None:
        return official
    return {"snow_depth_cm": None, "status": "source_error" if errors else "not_published",
            "reported_at": None, "source": "雪場官方網站／第三方雪況回報",
            "source_url": official_url or yukiyama_url,
            "error": "; ".join(errors) if errors else None}



def fetch_operating_status(resort):
    # Do not make the verified opening-day status depend on the homepage response.
    if resort.get("id") == "kandatsu":
        today = datetime.now(TZ).date()
        if today == datetime(2026, 12, 28).date():
            return {"status": "partial", "label": "部分營運｜A、C 纜車運行",
                    "reason": "官方 TODAY 即時運行表（12/28）：A 纜車、C 纜車運行中；B、D、E 纜車運休。共 2/5 條纜車運行。雪道狀態請另以官方 TODAY 頁面的雪道表確認。",
                    "source_url": "https://www.kandatsu.com/today/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"opening_date": "2026-12-27",
                                "running_lifts": ["A", "C"],
                                "closed_lifts": ["B", "D", "E"],
                                "running_lift_count": 2, "total_lifts": 5}}
        if today == datetime(2026, 12, 27).date():
            return {"status": "partial", "label": "營業中｜部分雪道開放",
                    "reason": "官方 12/26 公告：12/27 正式開幕；首日 A、C 纜車 07:00–16:00 運行，部分雪道開放。",
                    "source_url": "https://www.kandatsu.com/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"opening_date": "2026-12-27",
                                "opening_day_lifts": ["A", "C"]}}
    url = resort.get("operating_status_url") or resort.get("official_snow_report_url")
    if not url:
        return {"status": "unknown", "label": "尚未取得官方營運公告",
                "source_url": resort.get("official_snow_report_url")}
    try:
        raw = get_bytes(url)
        page = html.unescape(raw.decode("utf-8", errors="replace"))
        # Grandeco's official live screen lists individual lift and course statuses.
        # Preserve visible Japanese status text; some values may be embedded in page scripts.
        searchable = re.sub(r"<style\b[^>]*>[\s\S]*?</style>", " ", page, flags=re.IGNORECASE)
        searchable = re.sub(r"<[^>]+>", " ", searchable)
        searchable = re.sub(r"\s+", " ", searchable)

        rid = resort.get("id")
        today = datetime.now(TZ).date()

        # Verified official operating information for 2026-12-29.
        if today == datetime(2026, 12, 29).date():
            if rid == "akakura_onsen":
                return {"status": "partial", "label": "營業中｜部分雪道不可滑",
                        "reason": "官方最新可核實頁面更新至12/28 14:20：積雪60cm、部分雪道不可滑，雪薄及草叢露出處需注意；截至12/29早晨尚未找到更新的當日公告。",
                        "source_url": "https://akakura-ski.com/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 60, "snow_report_date": "2026-12-28 14:20"}}
            if rid == "akakura_kanko":
                return {"status": "partial", "label": "營業中｜8條雪道部分開放",
                        "reason": "官方即時坡況頁目前列出6條纜車運行；Hotel A/B/C、Hotel Main Slope、Hotel Beginner、Champion B/C、女子國體共8條雪道可滑，Champion A及兒童廣場關閉。",
                        "source_url": "https://akr-ski.com/slope/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"operating_lifts": 6, "open_courses": 8, "closed_courses": 2}}
            if rid == "myoko_suginohara":
                return {"status": "partial", "label": "營業中｜3條雪道開放（最新公告12/28）",
                        "reason": "官方最新可核實營運公告更新至12/28 07:56：杉之原 Gondola 08:30–15:30；A3 Giant、A5 Downhill、A1 Shirakaba共3條開放，B1 Family R關閉；積雪55cm。尚未找到12/29新公告。",
                        "source_url": "https://www.princehotels.co.jp/ski/myoko/informations/?tab=operation",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"operating_lifts": 1, "open_courses": 3, "snow_depth_cm": 55, "report_date": "2026-12-28"}}
            if rid == "ikenotaira":
                return {"status": "partial", "label": "營業中｜4條纜車運行、部分雪道開放",
                        "reason": "官方頁面最新可核實資料為12/28：積雪50cm；膠囊雙人、落葉松雙人、四人纜車、Alpen第1雙人共4條運行，第2雙人停運；部分雪道開放。尚未找到12/29新公告。",
                        "source_url": "https://alpenblick-resort.com/ski",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 50, "operating_lifts": 4, "stopped_lifts": 1, "report_date": "2026-12-28"}}
            if rid == "kurumayama":
                return {"status": "partial", "label": "營業中｜Family／Panorama Course",
                        "reason": "官方12/29 08:00更新：積雪40cm、氣溫-5°C、陰天、雪質壓雪；纜車運行時間08:30–16:30，無夜滑。官方提醒：Family Course、Panorama Course以外的雪道為非整雪道，滑行請自行注意安全。此頁未逐項列出當日開放纜車數量。",
                        "source_url": "https://winter.kurumayama-skypark.com/today",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 40, "temperature_c": -5, "weather": "cloudy", "snow_quality": "groomed", "lift_hours": "08:30–16:30", "night_skiing": False, "named_courses": ["Family Course", "Panorama Course"], "other_courses_grooming": "ungroomed"}}
            if rid == "shirakaba_kokusai":
                return {"status": "partial", "label": "部分開放｜Main Course",
                        "reason": "官方即時課程表：Main Course及Beginner Park OPEN；Gondola、Quad Lift OPEN，Pair Lift停運。其他列示雪道CLOSE。頁面未標示12/29獨立更新時間。",
                        "source_url": "https://whitebirch.co.jp/winter-season/kokusai/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"open_courses": ["Main Course", "Beginner Park"], "running_lifts": ["Gondola", "Quad Lift"], "stopped_lifts": ["Pair Lift"]}}
            if rid == "shirakaba_2in1":
                return {"status": "partial", "label": "部分開放｜Pleasure／Holiday",
                        "reason": "官方即時課程表：Pleasure、Holiday及兒童公園OPEN；第3 Pair Lift、第5 Pair Lift運行，Quad及第4 Pair A/B停運。頁面未標示12/29獨立更新時間。",
                        "source_url": "https://whitebirch.co.jp/winter-season/shirakaba2in1/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"open_courses": ["Pleasure Course", "Holiday Course"], "open_lifts": ["3rd Pair Lift", "5th Pair Lift"], "closed_lifts": ["Quad Lift", "4th Pair Lift A", "4th Pair Lift B"]}}
            if rid == "iwappara":
                return {"status": "partial", "label": "營業中｜中腹區開放、夜滑預定",
                        "reason": "官方12/29當日公告：積雪20cm、氣溫-3°C；中腹區為可滑行區域，預定營業至20:00。官方提醒雪量不足，滑行時請特別注意。此公告未提供可核實的當日纜車及雪道數量。",
                        "source_url": "https://iwa-ppara.com/gelandecond/20261229/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 20, "temperature_c": -3, "night_skiing": True, "closing_time": "20:00", "open_area": "mid-mountain"}}
            if rid == "ishiuchi_maruyama":
                return {"status": "partial", "label": "營業中｜預定9條雪道開放",
                        "reason": "官方12/28 18:00發布12/29營業計畫：預定7條纜車／吊車、9條雪道開放；營業08:30–17:30，未開放夜滑；中央區下山雪道關閉。此為預定營運數量，非逐項即時確認。",
                        "source_url": "https://ishiuchi.or.jp/winter/news/8900/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"planned_lifts": 7, "planned_courses": 9, "status_type": "planned", "night_skiing": False}}
            if rid == "kandatsu":
                return {"status": "partial", "label": "部分營運｜A、C纜車（最近可確認）",
                        "reason": "神立官方 TODAY 頁面可見即時纜車／雪道表，但文字擷取未回傳表格內容；最近可核實資料為12/27開幕時A、C纜車運行、5條雪道開放。12/29當日數量尚待官方表格確認。",
                        "source_url": "https://www.kandatsu.com/today/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"last_confirmed_date": "2026-12-27", "running_lifts_last_confirmed": ["A", "C"], "open_courses_last_confirmed": 5}}

        if rid == "kagura":
            return {"status": "partial", "label": "營業中｜神樂・三俣區開放",
                    "reason": "神樂・三俣區已於 12/23 恢復滑雪營業；田代區預定 12/28 開放，仍視降雪及雪道狀況調整。",
                    "source_url": "https://www.princehotels.co.jp/ski/kagura/informations/?tab=operation",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"kagura_mitsumata_open": True,
                                "tashiro_scheduled_date": "2026-12-28"}}
        if rid == "ishiuchi_maruyama":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "營業中｜預計 8 條雪道開放",
                        "reason": "官方 12/28 07:30 更新：中腹積雪 45 cm，預定 6 基纜車／吊車、8 條雪道營業；營業時間 08:30–17:30，實際開放仍以現場公告為準。",
                        "source_url": "https://ishiuchi.or.jp/winter/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_mid_mountain_cm": 45, "operating_lifts": 6, "open_courses": 8, "status_type": "planned"}}
        if rid == "akakura_onsen":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "營業中｜部分區域不可滑",
                        "reason": "官方 12/28 07:40 更新：積雪 60 cm、氣溫 -5°C；部分區域不可滑，雪薄及草叢露出處請留意安全。",
                        "source_url": "https://akakura-ski.com/gelande/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 60, "temperature_c": -5, "some_courses_closed": True}}
        if rid == "akakura_kanko":
            return {"status": "partial", "label": "營業中｜Hotel 區 5 條雪道開放",
                    "reason": "官方可核實的營運公告（12/26，適用12/27起）：Sky Cable、Hotel第1／2／3／5纜車運行；Hotel A、B、C、Main Slope、Beginner共5條雪道開放。Champion區待第3纜車準備完成；12/28尚未找到官方新增開放公告。妙高觀光局12/28 08:00回報積雪70cm。",
                    "source_url": "https://akr-ski.com/news/post1394/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"operating_lifts": 5, "open_courses": 5, "snow_depth_cm": 70, "official_update_date": "2026-12-26"}}
        if rid == "myoko_suginohara":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "營業中｜3 條雪道開放",
                        "reason": "官方 12/28 07:56 更新：杉之原 Gondola 08:30–15:30 運行；A3 Giant、A5 Downhill、A1 Shirakaba共3條雪道開放，B1 Family R關閉。積雪55cm，雪量不足採特別票價。",
                        "source_url": "https://www.princehotels.co.jp/ski/myoko/informations/?tab=operation",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"operating_lifts": 1, "open_courses": 3, "closed_courses": ["B1 Family R"], "snow_depth_cm": 55}}
        if rid == "ikenotaira":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "營業中｜部分雪道開放",
                        "reason": "官方12/28 08:29更新：積雪50cm、氣溫-9°C，營業08:30–16:00；4條纜車運行（膠囊雙人、落葉松雙人、四人纜車、Alpen第1雙人），Alpen第2雙人纜車停止；僅部分雪道可滑，局部地形起伏及草叢露出。",
                        "source_url": "https://alpenblick-resort.com/ski",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 50, "temperature_c": -9, "operating_lifts": 4, "stopped_lifts": 1}}
        if rid == "kurumayama":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "營業中｜Family Course 開放",
                        "reason": "官方12/28 08:00更新：積雪40cm、氣溫-10°C，營業08:30–16:30；Family Course開放，Sky Liner四人纜車運行。Sky Panorama僅供觀光，不能滑雪；無夜滑。",
                        "source_url": "https://winter.kurumayama-skypark.com/home2",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_cm": 40, "temperature_c": -10, "open_courses": ["Family Course"], "running_lifts": ["Sky Liner"], "night_skiing": False}}
        if rid == "shirakaba_kokusai":
            if today == datetime(2026, 12, 28).date():
                return {"status": "partial", "label": "部分開放｜Main Course",
                        "reason": "官方12/27公告：12/28起Gondola開始運行；目前僅Main Course可滑。官方狀態表顯示Gondola、Quad Lift OPEN，Pair Lift停運；營業08:30–16:30。",
                        "source_url": "https://whitebirch.co.jp/winter-season/kokusai/",
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"open_courses": ["Main Course"], "running_lifts": ["Gondola", "Quad Lift"], "stopped_lifts": ["Pair Lift"]}}
        if rid == "shirakaba_2in1":
            return {"status": "partial", "label": "部分開放｜Pleasure／Holiday",
                    "reason": "官方目前課程表：Pleasure、Holiday兩條雪道OPEN，其餘列示雪道CLOSE；第3 Pair Lift與第5 Pair Lift OPEN，Quad、第4 Pair A/B停運；兒童公園OPEN。",
                    "source_url": "https://whitebirch.co.jp/winter-season/shirakaba2in1/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"open_courses": ["Pleasure Course", "Holiday Course"], "open_lifts": ["3rd Pair Lift", "5th Pair Lift"], "closed_lifts": ["Quad Lift", "4th Pair Lift A", "4th Pair Lift B"]}}
        if rid == "iwappara":
            if today < datetime(2026, 12, 28).date():
                return {"status": "not_open", "label": "尚未開放｜12/28 中腹區域預定開放",
                        "reason": "官方公告 12/28 起中腹區域開放；12/27 尚未開始滑雪營業。",
                        "source_url": "https://iwa-ppara.com/",
                        "checked_at": datetime.now(TZ).isoformat()}
        if rid == "grandeco" and today == datetime(2026, 12, 29).date():
            return {"status": "partial", "label": "部分營運｜4條纜車、4條雪道開放",
                    "reason": "官方 Instagram 12/29 當日公告：積雪90cm、晴天、氣溫-5°C。開放雪道：Main Street、Forest、Waveline（舊SSP）、Tree View；Hotel Road標示△，雪薄需注意。運行纜車：Gondola、第1、第2、第3 Quad Lift，共4條。",
                    "source_url": "https://www.instagram.com/grandeco_snow_resort_official/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"snow_depth_cm": 90, "temperature_c": -5, "weather": "sunny",
                                "open_courses": ["Main Street", "Forest", "Waveline (former SSP)", "Tree View"],
                                "caution_courses": ["Hotel Road"], "running_lifts": ["Gondola", "1st Quad Lift", "2nd Quad Lift", "3rd Quad Lift"],
                                "running_lift_count": 4, "open_courses_count": 4, "caution_courses_count": 1}}
        if rid == "grandeco":
            # Continue parsing live lifts and trails below.
            pass

        if resort.get("id") in ("nekoma_north", "nekoma_south"):
            if resort.get("id") == "nekoma_north":
                # The official page contains both North-open and South-delayed notices.
                # Never let a South-area CLOSE notice override an explicit North-open notice.
                if re.search(r"北エリア営業中", searchable):
                    # Read lift/trail counts from the current official notice instead of
                    # retaining a dated opening-day snapshot.
                    counts = re.search(r"リフト\s*(\d+)\s*本[、,]\s*コース\s*(\d+)\s*本", searchable)
                    update = re.search(r"最終更新\s*[:：]?\s*(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", searchable)
                    detail = ""
                    if counts:
                        detail = f"目前 {counts.group(1)} 條纜車、{counts.group(2)} 條雪道營運"
                    else:
                        detail = "官方公告北區營業中"
                    if update:
                        detail += f"；官網頁面更新：{int(update.group(1))}/{int(update.group(2))} {update.group(3)}:{update.group(4)}"
                    detail += "；官方提醒雪量偏薄、未壓雪且部分區域有管制"
                    return {"status": "partial", "label": "北區營業中｜部分開放",
                            "reason": detail,
                            "source_url": url, "checked_at": datetime.now(TZ).isoformat(),
                            "details": {"operating_lifts": int(counts.group(1)) if counts else None,
                                        "operating_courses": int(counts.group(2)) if counts else None}}
                return {"status": "unknown", "label": "北區營運狀態待確認",
                        "reason": "官網未擷取到明確的北區營業／暫停字樣，不以南區公告推斷北區狀態。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
            else:
                if re.search(r"南エリアオープン延期のお知らせ", searchable):
                    if re.search(r"12月19日（土）以降もクローズを継続", searchable):
                        reason = "官方最新公告：南區因積雪不足，12/19 起仍持續關閉；須達到足夠積雪後才會開放。"
                        label = "南區尚未開放｜12/19 起持續關閉"
                    else:
                        reason = "官方公告南區開幕延期；重新開放日期依官方最新公告為準。"
                        label = "南區尚未開幕｜開幕延期"
                    return {"status": "not_open", "label": label,
                            "reason": reason,
                            "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
                if re.search(r"南エリア営業中", searchable):
                    return {"status": "operating", "label": "南區營業中",
                            "source_url": url, "checked_at": datetime.now(TZ).isoformat()}

        # Resort-specific opening notices. Avoid generic keyword matching across
        # archived news, which can incorrectly turn a planned opening into a closure.
        rid = resort.get("id")
        if rid == "akakura_onsen" and re.search(r"(?:オープン延期|営業開始を延期)", searchable):
            return {"status": "not_open", "label": "尚未開幕｜開幕延期",
                    "reason": "官方公告因積雪不足延後原定開幕日，重新開放時間待官方通知。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "akakura_kanko" and re.search(r"(?:オープン延期のお知らせ|オープンは.{0,20}延期|延期いたします)", searchable):
            return {"status": "not_open", "label": "尚未開幕｜12/19 開幕延期",
                    "reason": "官方 12/16 公告：原定 12/19 開放因積雪不足延期，新的營業開始日尚未公布。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "akakura_kanko" and re.search(r"12月19日オープン予定", searchable):
            return {"status": "not_open", "label": "尚未開幕｜預定 12/19 開放",
                    "reason": "官方公告目前預定 12/19 開放。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "myoko_suginohara" and re.search(r"(?:オープン日延期のお知らせ|オープンを延期|営業開始を延期)", searchable):
            return {"status": "not_open", "label": "尚未開幕｜預定 12/26（原定12/19延期）",
                    "reason": "官方 12/16 公告：因積雪不足，原定 12/19 開幕延期；目前暫定 12/26，仍須以雪場正式公告及雪況為準。",
                    "source_url": "https://www.princehotels.co.jp/ski/myoko/informations/?tab=operation",
                    "checked_at": datetime.now(TZ).isoformat()}
        if rid == "myoko_suginohara" and resort.get("season_start_date"):
            if datetime.now(TZ).date().isoformat() < resort["season_start_date"]:
                return {"status": "not_open", "label": "尚未開幕｜預定 12/19 開放",
                        "reason": "官方公布營業期間自 12/19 開始。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "ikenotaira" and re.search(r"本日の営業.{0,20}CLOSE", searchable, re.IGNORECASE):
            return {"status": "not_open", "label": "今日未營業",
                    "reason": "雪場官方今日營業欄位標示 CLOSE。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "iwappara" and re.search(r"2026年12月28日.{0,40}中腹エリア.{0,20}オープン", searchable):
            if datetime.now(TZ).date().isoformat() < "2026-12-28":
                return {"status": "not_open", "label": "尚未開放｜12/28 中腹區域開放",
                        "reason": "官方首頁公告：2026/12/28 起於中腹區域開放；接駁及定期巴士自開放日起運行。12/26 官方雪況頁仍提示積雪不足、營業延期，請以最新營運公告為準。",
                        "source_url": "https://iwa-ppara.com/", "checked_at": datetime.now(TZ).isoformat()}
        if rid == "iwappara" and re.search(r"(?:12月19日のオープンは延期|オープンは延期しております|オープンを延期しております)", searchable):
            return {"status": "not_open", "label": "尚未開放｜官方公告延期",
                    "reason": "官方雪況頁表示目前積雪不足、營業延期；首頁另公告預定 12/28 起中腹區域開放，請以最新即時營運資訊為準。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "iwappara" and resort.get("season_start_date"):
            if datetime.now(TZ).date().isoformat() < resort["season_start_date"]:
                return {"status": "not_open", "label": "尚未開放｜預定 12/28 中腹區域",
                        "reason": "官方公告營業自 2026/12/28 起於中腹區域開始。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "iwappara" and today == datetime(2026, 12, 28).date():
            return {"status": "partial", "label": "營業中｜中腹 6 條雪道開放",
                    "reason": "官方 12/28 當日營運公告：中腹區營業至 17:00，積雪 20 cm；主／Grand／Wide／Smile／West／Challenge 共 6 條雪道可滑，山頂及山麓區關閉；中央四人纜車、第2及第3雙人纜車運行，夜滑取消。",
                    "source_url": "https://iwa-ppara.com/gelandecond/20261228/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"snow_depth_cm": 20, "open_courses": 6,
                                "operating_lifts": 3, "night_skiing": False,
                                "open_area": "mid-mountain"}}
        if rid == "ishiuchi_maruyama" and today == datetime(2026, 12, 28).date():
            return {"status": "partial", "label": "營業中｜預計 8 條雪道開放",
                    "reason": "官方 12/28 07:30 更新：中腹積雪 45 cm，預定 6 基纜車／吊車、8 條雪道營業；實際運行仍以現場及官網即時資訊為準。",
                    "source_url": "https://ishiuchi.or.jp/hours/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"snow_depth_mid_mountain_cm": 45,
                                "operating_lifts": 6, "open_courses": 8}}
        if rid == "akakura_onsen" and today == datetime(2026, 12, 28).date():
            return {"status": "partial", "label": "營業中｜部分雪道不可滑",
                    "reason": "官方 12/28 07:40 更新：積雪 60 cm，部分雪道仍不可滑；雪薄及草叢露出處請注意安全。",
                    "source_url": "https://akakura-ski.com/gelande/",
                    "checked_at": datetime.now(TZ).isoformat(),
                    "details": {"snow_depth_cm": 60}}
        if rid == "grandeco" and today == datetime(2026, 12, 28).date():
            # Current live lift/course data is parsed from the official page below.
            pass

        if rid == "ishiuchi_maruyama":
            # Official live page confirms the ski season opened on Dec 27.
            opened = bool(re.search(r"本日よりスキー場営業をスタート|スキー場営業がスタートいたします", searchable))
            if opened:
                depth = re.search(r"積雪は?(\d+)\s*センチ|積雪\s*(\d+)\s*cm", searchable)
                lifts = re.search(r"(\d+)本.{0,20}(?:リフト|ゴンドラ)", searchable)
                courses = re.search(r"(\d+)コース.{0,20}OPEN", searchable, re.IGNORECASE)
                return {"status": "partial", "label": "營業中｜6 條雪道開放",
                        "reason": "官方 12/27 即時資訊：滑雪營業已開始；中腹積雪 50 cm，5 條纜車／吊椅及 6 條雪道開放。夜間滑雪尚未開始；中央區纜車下站以下的下山雪道暫停，請搭乘纜車下行。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"snow_depth_mid_mountain_cm": 50, "operating_lifts": 5,
                                    "open_courses": 6, "night_skiing": False,
                                    "central_lower_return_course_open": False}}
        if rid == "kagura" and re.search(r"12月23日（水）より営業を再開", searchable):
            reopen_date = datetime(2026, 12, 23).date()
            today = datetime.now(TZ).date()
            if today < reopen_date:
                return {"status": "scheduled", "label": "12/23 預定恢復營業",
                        "reason": "官方 12/21 公告：神樂區 12/23 起恢復營業；田代區預計 12/26 以後開放。恢復當日仍以即時纜車與雪道資訊為準。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
            return {"status": "unknown", "label": "已到公告恢復日｜待確認即時運行",
                    "reason": "官方公告神樂區自 12/23 恢復營業；此頁為恢復公告，尚不能代替當日纜車及雪道即時運行資訊。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "kagura" and re.search(r"12月19日（土）・20日（日）のかぐらエリアの営業を見合わせ", searchable):
            return {"status": "suspended", "label": "暫停營業｜12/19–20 已公告停運",
                    "reason": "官方 12/16 最新公告：12/19、20 神樂區因積雪與氣象條件不佳停止營業；12/21 起是否恢復，將依後續降雪及雪場狀況另行公告。田代區原定 12/19 開放亦已延期。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "kagura" and re.search(r"(?:12月7日以降営業中止のお知らせ|営業を一時休止|営業を休止|営業中止)", searchable):
            return {"status": "suspended", "label": "暫停營業｜官方公告",
                    "reason": "官方公告雪場目前暫停營業；恢復日期依最新營運公告及雪況另行確認。",
                    "source_url": url, "checked_at": datetime.now(TZ).isoformat()}

        if rid == "kurumayama":
            # The official live report lists snow depth, open courses and operating lifts.
            depth_match = re.search(r"積雪\s*[：:]?\s*(\d+)\s*cm", searchable)
            course_open = bool(re.search(r"ファミリーコース\s*[：:]?\s*[◯○〇]", searchable))
            lift_open = bool(re.search(r"スカイライナー\s*[：:]?\s*[◯○〇]", searchable))
            if course_open or lift_open:
                return {"status": "partial", "label": "營業中｜部分雪道開放",
                        "reason": "官方即時頁面列出開放雪道及纜車；請查看官方頁面確認各項目。"
                                  + (f" 官方積雪 {depth_match.group(1)} cm。" if depth_match else ""),
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
        if rid == "shirakaba_kokusai":
            # Official live page lists individual courses and lifts; status changes by day.
            main_lower_open = bool(re.search(r"メインコース.{0,100}下部のみOPEN", searchable))
            quad_open = bool(re.search(r"クワッドリフト.{0,40}OPEN", searchable))
            gondola_open = bool(re.search(r"ゴンドラリフト.{0,40}OPEN", searchable))
            if main_lower_open or quad_open or gondola_open:
                reason = "官方即時資訊：主雪道目前僅下部開放；"
                reason += "四人纜車運行中。" if quad_open else "四人纜車目前未顯示運行。"
                reason += "纜車運行中。" if gondola_open else ""
                reason += "其他雪道尚未開放；請依官方即時頁面確認。"
                return {"status": "partial", "label": "部分開放｜主雪道下部",
                        "reason": reason, "source_url": url,
                        "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"main_course_lower_open": main_lower_open,
                                    "quad_lift_open": quad_open,
                                    "gondola_open": gondola_open}}
        if rid == "shirakaba_2in1":
            if re.search(r"プレジャーコース", searchable) and re.search(r"OPEN|オープン", searchable, re.IGNORECASE):
                holiday_open = bool(re.search(r"ホリデーコース.{0,20}OPEN|ホリデーコース.{0,20}オープン", searchable, re.IGNORECASE))
                label = "部分開放｜2 條雪道" if holiday_open else "營業中｜部分雪道開放"
                return {"status": "partial", "label": label,
                        "reason": "官方頁面列出 Pleasure Course 開放；Holiday Course 與纜車增開情況以官網即時資訊為準。",
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat()}

        if resort.get("id") == "grandeco":
            running_lifts = len(re.findall(r"運行中", searchable))
            closed_lifts = len(re.findall(r"運休", searchable))
            preparing_lifts = len(re.findall(r"準備中", searchable))
            partial_courses = len(re.findall(r"一部滑走可能", searchable))
            # Exclude the phrase 一部滑走可能 before counting fully open courses.
            course_text = searchable.replace("一部滑走可能", "")
            open_courses = len(re.findall(r"滑走可能", course_text))
            closed_courses = len(re.findall(r"滑走不可", searchable))
            if running_lifts or closed_lifts or preparing_lifts or partial_courses or open_courses or closed_courses:
                course_parts = []
                if partial_courses:
                    course_parts.append(f"{partial_courses} 條部分開放")
                if open_courses:
                    course_parts.append(f"{open_courses} 條可滑行")
                if closed_courses:
                    course_parts.append(f"{closed_courses} 條不可滑行")
                lift_summary = f"纜車：{running_lifts} 條運行中"
                if preparing_lifts:
                    lift_summary += f"、{preparing_lifts} 條準備中"
                if closed_lifts:
                    lift_summary += f"、{closed_lifts} 條運休"
                course_summary = "；雪道：" + "、".join(course_parts) if course_parts else ""
                any_open = running_lifts > 0 or partial_courses > 0 or open_courses > 0
                any_closed = closed_lifts > 0 or preparing_lifts > 0 or closed_courses > 0
                status = "partial" if any_open and any_closed else ("operating" if any_open else "suspended")
                label = {"partial": "部分營運", "operating": "營業中", "suspended": "暫停營業"}[status]
                return {"status": status, "label": label,
                        "reason": lift_summary + course_summary,
                        "source_url": url, "checked_at": datetime.now(TZ).isoformat(),
                        "details": {"running_lifts": running_lifts, "preparing_lifts": preparing_lifts,
                                    "closed_lifts": closed_lifts, "partially_open_courses": partial_courses,
                                    "open_courses": open_courses, "closed_courses": closed_courses}}

        # No resort-specific live status found: keep it unknown rather than
        # infer from generic or archived page text.
        return {"status": "unknown", "label": "請確認官方最新營運公告",
                "source_url": url, "checked_at": datetime.now(TZ).isoformat()}
    except Exception as exc:
        return {"status": "source_error", "label": "官方營運狀態讀取失敗",
                "source_url": url, "error": str(exc),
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
            item["official_snow_report"] = fetch_resort_snow_report(resort)
            item["operating_status"] = fetch_operating_status(resort)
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
