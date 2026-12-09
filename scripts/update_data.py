import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "latest.json"
TZ = ZoneInfo("Asia/Tokyo")
RESORTS = [
    {"id":"grandeco","name":"Grandeco Snow Resort","area":"福島・裏磐梯","lat":37.70588,"lon":140.12899,"elevation_m":1192},
    {"id":"nekoma_north","name":"NEKOMA Mountain 北區","area":"福島・裏磐梯","lat":37.6200,"lon":140.0400,"elevation_m":1170},
    {"id":"akakura_onsen","name":"赤倉溫泉 Akakura Onsen","area":"新潟・妙高","lat":36.89641,"lon":138.16918,"elevation_m":1149},
    {"id":"akakura_kanko","name":"赤倉觀光 AKAKAN","area":"新潟・妙高","lat":36.8902,"lon":138.1596,"elevation_m":1490},
    {"id":"iwappara","name":"岩原 Iwappara","area":"新潟・湯澤","lat":36.9389,"lon":138.8444,"elevation_m":692},
]

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent":"SnowMonitor/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))

def fetch(resort):
    params = {
        "latitude": resort["lat"], "longitude": resort["lon"],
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
    next_values = (hourly.get("snowfall") or [])[idx+1:idx+25]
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
    results = []
    errors = []
    for resort in RESORTS:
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
            "A missing value is not zero."
        ]
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} with {len(results)} resort records; errors={len(errors)}")

if __name__ == "__main__":
    main()
