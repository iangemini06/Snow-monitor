import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "latest.json"
RESORT_CONFIG = ROOT / "config" / "resorts.json"
TZ = ZoneInfo("Asia/Tokyo")

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SnowMonitor/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))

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

def fetch(resort):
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

    next_values = (hourly.get("snowfall") or [])[idx + 1:idx + 25]
    next24 = round(sum(v for v in next_values if isinstance(v, (int, float))), 1) if next_values else None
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
        "daily": payload.get("daily", {})
    }

def main():
    results, errors = [], []
    for resort in load_resorts():
        try:
            results.append(fetch(resort))
        except Exception as exc:
            errors.append({"resort": resort["id"], "error": str(exc)})
    if not results:
        raise RuntimeError("All forecast requests failed: " + json.dumps(errors, ensure_ascii=False))
    document = {
        "generated_at": datetime.now(TZ).isoformat(),
        "source_status": "Open-Meteo forecast model",
        "refresh_interval_hours": 3,
        "resorts": results,
        "errors": errors,
        "data_notes": [
            "Snowfall and snow depth are model outputs, not resort or weather-station measurements.",
            "JMA station observations and official resort snow reports are not yet integrated.",
            "A missing value is not zero.",
            "Forecast elevation is requested using the configured representative resort elevation."
        ]
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} with {len(results)} resort records; errors={len(errors)}")

if __name__ == "__main__":
    main()
