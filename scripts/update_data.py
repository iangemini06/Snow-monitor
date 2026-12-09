import csv
import html
import io
import json
import re
import urllib.parse
import urllib.request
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
    with urllib.request.urlopen(req, timeout=40) as response:
        return response.read()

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


def fetch_official_snow_report(resort):
    url = resort.get("official_snow_report_url")
    result = {"snow_depth_cm": None, "status": "not_published",
              "reported_at": None, "source": "Resort official website",
              "source_url": url}
    try:
        raw = get_bytes(url)
        page = html.unescape(re.sub(r"<[^>]+>", " ", raw.decode("utf-8", errors="replace")))
        page = re.sub(r"\\s+", " ", page)
        match = re.search(r"積雪(?:深)?\\s*[:：]?\\s*(\\d+(?:\\.\\d+)?)\\s*cm", page, re.IGNORECASE)
        if not match:
            match = re.search(r"(\\d+(?:\\.\\d+)?)\\s*cm\\s*積雪", page, re.IGNORECASE)
        if match:
            result["snow_depth_cm"] = float(match.group(1))
            result["status"] = "reported"
        stamp = re.search(r"(?:Last Update|UPDATE)\\s*[:：]?\\s*(20\\d{2})[-/年](\\d{1,2})[-/月](\\d{1,2})(?:日)?\\s*(\\d{1,2}):(\\d{2})", page, re.IGNORECASE)
        if stamp:
            result["reported_at"] = f"{stamp.group(1)}-{int(stamp.group(2)):02d}-{int(stamp.group(3)):02d} {int(stamp.group(4)):02d}:{stamp.group(5)}"
            report_time = datetime.strptime(result["reported_at"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            age = (datetime.now(TZ) - report_time).total_seconds() / 3600
            result["age_hours"] = round(age, 1)
            if age > 24 and result["snow_depth_cm"] is not None:
                result["status"] = "stale"
    except Exception as exc:
        result["status"] = "source_error"
        result["error"] = str(exc)
    return result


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

def snow_season_start(now=None):
    now = now or datetime.now(TZ)
    year = now.year if now.month >= 11 else now.year - 1
    return datetime(year, 11, 1, tzinfo=TZ).date()


def fetch_snow_season_total(resort, start_date, end_date):
    if end_date < start_date:
        return {"snowfall_cm": 0.0, "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(), "status": "no_completed_days",
                "source": "Open-Meteo Historical Forecast API (ECMWF IFS)"}
    params = {
        "latitude": resort["lat"], "longitude": resort["lon"],
        "elevation": resort["elevation_m"], "daily": "snowfall_sum",
        "start_date": start_date.isoformat(), "end_date": end_date.isoformat(),
        "timezone": "Asia/Tokyo", "cell_selection": "land"
    }
    url = "https://historical-forecast-api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    payload = get_json(url)
    values = (payload.get("daily") or {}).get("snowfall_sum") or []
    valid = [v for v in values if isinstance(v, (int, float))]
    return {
        "snowfall_cm": round(sum(valid), 1) if valid else None,
        "start_date": start_date.isoformat(), "end_date": end_date.isoformat(),
        "days_with_data": len(valid),
        "status": "estimated" if valid else "unavailable",
        "source": "Open-Meteo Historical Forecast API (ECMWF IFS)"
    }


def append_history(results):
    history_path = ROOT / "data" / "history.json"
    history_path.parent.mkdir(parents=True, exist_ok=True)
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
            if not isinstance(history, list):
                history = []
        except (json.JSONDecodeError, OSError):
            history = []
    else:
        history = []

    captured_at = datetime.now(TZ).isoformat()
    existing = {
        (x.get("resort_id"), x.get("observed_at_jst"), x.get("model_time"))
        for x in history if isinstance(x, dict)
    }
    added = 0
    for resort in results:
        jma = resort.get("jma_observation") or {}
        model = resort.get("current_model") or {}
        record = {
            "captured_at": captured_at,
            "resort_id": resort.get("id"),
            "resort_name": resort.get("name"),
            "jma_station_id": jma.get("station_id"),
            "jma_station_name": jma.get("station_name"),
            "observed_at_jst": jma.get("observed_at_jst"),
            "jma_snow_depth_cm": jma.get("snow_depth_cm"),
            "jma_snowfall_3h_cm": jma.get("snowfall_3h_cm"),
            "jma_snowfall_24h_cm": jma.get("snowfall_24h_cm"),
            "jma_quality_code": jma.get("quality_code"),
            "jma_snowfall_3h_quality_code": jma.get("snowfall_3h_quality_code"),
            "jma_snowfall_24h_quality_code": jma.get("snowfall_24h_quality_code"),
            "jma_station_elevation_m": jma.get("station_elevation_m"),
            "jma_distance_from_resort_km": jma.get("distance_from_resort_km"),
            "model_time": model.get("time"),
            "model_snow_depth_cm": round(model["snow_depth_m"] * 100, 1) if isinstance(model.get("snow_depth_m"), (int, float)) else None,
            "model_temperature_c": model.get("temperature_c"),
            "model_snowfall_next24h_cm": resort.get("forecast_next_24h_snowfall_cm")
        }
        key = (record["resort_id"], record["observed_at_jst"], record["model_time"])
        if key not in existing:
            history.append(record)
            existing.add(key)
            added += 1

    cutoff = datetime.now(TZ).timestamp() - 180 * 24 * 60 * 60
    kept = []
    for item in history:
        try:
            stamp = datetime.fromisoformat(item["captured_at"]).timestamp()
            if stamp >= cutoff:
                kept.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    history_path.write_text(json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"History: added {added} records; retained {len(kept)} records (180-day rolling window)")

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
    season_start = snow_season_start()
    season_end = datetime.now(TZ).date() - timedelta(days=2)
    for resort in resorts:
        try:
            item = fetch_forecast(resort)
            try:
                item["snow_season"] = fetch_snow_season_total(resort, season_start, season_end)
            except Exception as season_exc:
                item["snow_season"] = {"snowfall_cm": None, "start_date": season_start.isoformat(), "end_date": season_end.isoformat(), "status": "unavailable", "source": "Open-Meteo Historical Forecast API (ECMWF IFS)", "error": str(season_exc)}
            item["official_snow_report"] = fetch_official_snow_report(resort)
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

    if not results:
        raise RuntimeError("All forecast requests failed: " + json.dumps(errors, ensure_ascii=False))

    append_history(results)

    document = {
        "generated_at": datetime.now(TZ).isoformat(),
        "source_status": "Open-Meteo forecast model + JMA latest snow observations",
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
            "Snow-season snowfall is an ECMWF IFS model estimate summed from daily snowfall since November 1; historical forecast data is delayed by approximately two days.",
            "The model recent 24-hour snowfall is calculated from the previous 24 hourly snowfall values; JMA 24-hour snowfall is a nearby station observation."
        ]
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} with {len(results)} resorts; JMA rows={len(jma_rows)}; errors={len(errors)}")

if __name__ == "__main__":
    main()
