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


def get_weather_forecast(city: str) -> dict:
    """7-day forecast for a city, via Open-Meteo geocoding + forecast APIs."""
    city = (city or "").strip()
    if not city:
        return {"error": "No city given."}
    try:
        geo = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": "en", "format": "json"},
            timeout=HTTP_TIMEOUT,
        )
        geo.raise_for_status()
        results = geo.json().get("results") or []
        if not results:
            return {"error": f"City '{city}' was not found by the weather service."}
        place = results[0]

        fc = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                         "precipitation_probability_max",
                "timezone": "auto",
                "forecast_days": 7,
            },
            timeout=HTTP_TIMEOUT,
        )
        fc.raise_for_status()
        d = fc.json()["daily"]
    except requests.Timeout:
        return {"error": "The weather service timed out."}
    except (requests.RequestException, KeyError, ValueError) as exc:
        return {"error": f"The weather service failed: {type(exc).__name__}."}

    days = []
    for i, day in enumerate(d.get("time", [])):
        code = d["weather_code"][i]
        days.append({
            "date": day,
            "conditions": WEATHER_CODES.get(code, f"code {code}"),
            "max_c": _round(d["temperature_2m_max"][i]),
            "min_c": _round(d["temperature_2m_min"][i]),
            "rain_chance_pct": d["precipitation_probability_max"][i],
        })
    return {
        "location": f"{place.get('name')}, {place.get('country', '')}".strip(", "),
        "days": days,
    }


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
