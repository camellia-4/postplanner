"""The two tools the agent can call. Both use free, keyless public APIs.

Each tool returns a plain dict. On failure it returns {"error": "..."} instead
of raising, so the agent can see the problem and keep working.
"""
from datetime import date, timedelta

import requests

HTTP_TIMEOUT = 10  # seconds

WEATHER_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow",
    73: "snow", 75: "heavy snow", 77: "snow grains", 80: "rain showers",
    81: "rain showers", 82: "violent rain showers", 85: "snow showers",
    86: "heavy snow showers", 95: "thunderstorm", 96: "thunderstorm with hail",
    99: "thunderstorm with hail",
}


def _round(x):
    return round(x) if isinstance(x, (int, float)) else None


USER_AGENT = "PostPlanner/1.0 (student project; https://postplanner.onrender.com)"

MET_WORDS = {
    "clearsky": "clear sky", "fair": "mainly clear", "partlycloudy": "partly cloudy",
    "cloudy": "overcast", "fog": "fog", "lightrain": "light rain", "rain": "rain",
    "heavyrain": "heavy rain", "lightrainshowers": "rain showers", "rainshowers": "rain showers",
    "heavyrainshowers": "violent rain showers", "lightsleet": "light sleet", "sleet": "sleet",
    "lightsnow": "light snow", "snow": "snow", "heavysnow": "heavy snow",
    "snowshowers": "snow showers", "lightsnowshowers": "snow showers",
}


def _geocode(city):
    """Returns (place dict) or None if not found. Open-Meteo first, OpenStreetMap as backup."""
    try:
        geo = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                           params={"name": city, "count": 1, "language": "en", "format": "json"},
                           timeout=HTTP_TIMEOUT)
        geo.raise_for_status()
        results = geo.json().get("results") or []
        if results:
            p = results[0]
            return {"name": p.get("name"), "country": p.get("country", ""),
                    "latitude": p["latitude"], "longitude": p["longitude"]}
    except (requests.RequestException, KeyError, ValueError):
        pass
    r = requests.get("https://nominatim.openstreetmap.org/search",
                     params={"q": city, "format": "json", "limit": 1, "accept-language": "en"},
                     headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    found = r.json()
    if not found:
        return None
    parts = found[0].get("display_name", city).split(",")
    return {"name": parts[0].strip(), "country": parts[-1].strip() if len(parts) > 1 else "",
            "latitude": float(found[0]["lat"]), "longitude": float(found[0]["lon"])}


def _open_meteo_days(lat, lon):
    fc = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": lat, "longitude": lon,
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                         "precipitation_probability_max",
                "timezone": "auto", "forecast_days": 7},
        timeout=HTTP_TIMEOUT)
    fc.raise_for_status()
    d = fc.json()["daily"]
    days = []
    for i, day in enumerate(d.get("time", [])):
        code = d["weather_code"][i]
        days.append({"date": day, "conditions": WEATHER_CODES.get(code, f"code {code}"),
                     "max_c": _round(d["temperature_2m_max"][i]),
                     "min_c": _round(d["temperature_2m_min"][i]),
                     "rain_chance_pct": d["precipitation_probability_max"][i]})
    return days


def _met_norway_days(lat, lon):
    """Backup forecast from MET Norway (free, needs a User-Agent). Days are in UTC."""
    r = requests.get("https://api.met.no/weatherapi/locationforecast/2.0/compact",
                     params={"lat": round(lat, 4), "lon": round(lon, 4)},
                     headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    by_day = {}
    for entry in r.json()["properties"]["timeseries"]:
        day, hour = entry["time"][:10], int(entry["time"][11:13])
        data = entry["data"]
        b = by_day.setdefault(day, {"temps": [], "rain_mm": 0.0, "symbol": None, "sym_dist": 99})
        b["temps"].append(data["instant"]["details"]["air_temperature"])
        nxt = data.get("next_6_hours") or data.get("next_1_hours")
        if data.get("next_6_hours") and hour in (0, 6, 12, 18):
            b["rain_mm"] += data["next_6_hours"].get("details", {}).get("precipitation_amount", 0) or 0
        if nxt and abs(hour - 12) < b["sym_dist"]:
            b["symbol"], b["sym_dist"] = nxt["summary"]["symbol_code"], abs(hour - 12)
    days = []
    for day in sorted(by_day)[:7]:
        b = by_day[day]
        key = (b["symbol"] or "").split("_")[0]
        days.append({"date": day, "conditions": MET_WORDS.get(key, key or "unknown"),
                     "max_c": _round(max(b["temps"])), "min_c": _round(min(b["temps"])),
                     "rain_chance_pct": None, "rain_mm": round(b["rain_mm"], 1)})
    return days


def get_weather_forecast(city: str) -> dict:
    """7-day forecast for a city. Open-Meteo first; MET Norway as a backup source."""
    city = (city or "").strip()
    if not city:
        return {"error": "No city given."}
    try:
        place = _geocode(city)
    except requests.Timeout:
        return {"error": "The weather service timed out."}
    except (requests.RequestException, KeyError, ValueError) as exc:
        return {"error": f"The weather service failed: {type(exc).__name__}."}
    if place is None:
        return {"error": f"City '{city}' was not found by the weather service."}

    source, days, first_error = "Open-Meteo", None, None
    try:
        days = _open_meteo_days(place["latitude"], place["longitude"])
    except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
        first_error = type(exc).__name__
    if not days:
        try:
            source, days = "MET Norway (backup)", _met_norway_days(place["latitude"], place["longitude"])
        except requests.Timeout:
            return {"error": "Both weather services timed out."}
        except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
            return {"error": f"Both weather services failed ({first_error}, {type(exc).__name__})."}
    return {"location": f"{place['name']}, {place['country']}".strip(", "),
            "source": source, "days": days}


def get_public_holidays(country_code: str, start_date: str, days: int = 14) -> dict:
    """Public holidays in a country between start_date and start_date + days."""
    cc = (country_code or "").strip().upper()
    if len(cc) != 2 or not cc.isalpha():
        return {"error": "country_code must be a 2-letter code like TR or US."}
    try:
        start = date.fromisoformat(start_date)
    except (TypeError, ValueError):
        return {"error": "start_date must be YYYY-MM-DD."}
    days = max(1, min(int(days or 14), 31))
    end = start + timedelta(days=days - 1)  # inclusive window of `days` days

    holidays = []
    try:
        for year in sorted({start.year, end.year}):  # window can cross New Year
            r = requests.get(
                f"https://date.nager.at/api/v3/PublicHolidays/{year}/{cc}",
                timeout=HTTP_TIMEOUT,
            )
            if r.status_code == 404:
                return {"error": f"No holiday data for country '{cc}'."}
            r.raise_for_status()
            if not r.content:  # Nager returns 204/empty for unsupported countries
                return {"error": f"No holiday data for country '{cc}'."}
            for h in r.json():
                d = date.fromisoformat(h["date"])
                if start <= d <= end:
                    holidays.append({"date": h["date"], "name": h["name"],
                                     "local_name": h.get("localName", "")})
    except requests.Timeout:
        return {"error": "The holidays service timed out."}
    except (requests.RequestException, KeyError, ValueError) as exc:
        return {"error": f"The holidays service failed: {type(exc).__name__}."}

    return {"country": cc, "from": start.isoformat(), "to": end.isoformat(),
            "holidays": holidays}


# Declarations sent to Gemini so it knows how to call the tools.
TOOL_DECLARATIONS = [
    {
        "name": "get_weather_forecast",
        "description": "Get the real 7-day weather forecast for the business's city.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"city": {"type": "STRING", "description": "City name, e.g. Istanbul"}},
            "required": ["city"],
        },
    },
    {
        "name": "get_public_holidays",
        "description": "Get official public holidays in a country for the coming days.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "country_code": {"type": "STRING", "description": "ISO 2-letter code, e.g. TR"},
                "start_date": {"type": "STRING", "description": "YYYY-MM-DD"},
                "days": {"type": "INTEGER", "description": "How many days ahead (max 31)"},
            },
            "required": ["country_code", "start_date"],
        },
    },
]

TOOLS = {
    "get_weather_forecast": get_weather_forecast,
    "get_public_holidays": get_public_holidays,
}
