"""Plan generation.

Pipeline (simple and fast):
  1. The app calls the two data tools directly: weather (Open-Meteo) and holidays (Nager.Date).
  2. ONE Gemini call writes the 7-day plan from that real data (JSON output).
  3. If the AI is slow, unavailable or returns bad output, a built-in rule-based
     planner writes the plan from the same real data, and the plan is labelled as such.

Every step is logged with timing and shown in the UI ("Activity" panel).
"""
import asyncio
import json
import os
import re
import time
from datetime import date, timedelta

import requests

from tools import get_public_holidays, get_weather_forecast

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
FORMATS = {"Reel", "Post", "Story", "Carousel"}
REQUIRED_POST_FIELDS = ("date", "format", "idea", "caption", "hashtags", "best_time", "why")
_thinking_supported = True  # switched off if the model rejects thinkingConfig


class AgentError(Exception):
    """An error with a message that is safe and useful to show to the user."""


PROMPT = """You are a social media planner for a small local food business.
Write a 7-day Instagram plan for the dates {dates}.

BUSINESS
{business}

REAL WEATHER FORECAST (from Open-Meteo)
{weather}

PUBLIC HOLIDAYS IN THIS WEEK (from Nager.Date)
{holidays}

RULES
- Match posts to the real weather (hot -> cold items, rain/cold -> cosy warm items) and to any holiday.
- Only promote items from the menu and offers given. Never invent prices or discounts.
- If the weather data says "unavailable", do not invent weather; plan without it and say so in summary.
- Captions in {language}, {tone} tone, max 220 characters, up to 2 emojis.
- 3 to 5 hashtags per post. "idea" and "why" max 15 words each.
- Reply with ONLY this JSON (exactly 7 posts, one per date, in order):
{{"summary": "1-2 sentences on how the weather/holidays shaped the week",
 "posts": [{{"date": "YYYY-MM-DD", "format": "Reel|Post|Story|Carousel", "idea": "...",
            "caption": "...", "hashtags": ["#a", "#b", "#c"], "best_time": "HH:MM", "why": "..."}}]}}"""


def _rain_text(d):
    if d.get("rain_chance_pct") is not None:
        return f"rain {d['rain_chance_pct']}%"
    return f"{d.get('rain_mm', 0)} mm rain"


# ---------------------------------------------------------------- AI call
def _gemini(prompt: str, api_key: str, model: str, timeout: float, json_mode=True) -> str:
    global _thinking_supported
    thinking = os.environ.get("GEMINI_THINKING", "low").strip().lower()
    cfg = {"temperature": 0.7, "maxOutputTokens": 4096}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    if thinking not in ("", "off", "default") and _thinking_supported:
        cfg["thinkingConfig"] = {"thinkingLevel": thinking}
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": cfg}
    try:
        r = requests.post(GEMINI_URL.format(model=model), json=body, timeout=(10, timeout),
                          headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
    except requests.Timeout:
        raise AgentError(f"the AI did not answer within {int(timeout)} seconds")
    except requests.RequestException:
        raise AgentError("could not reach the AI service")

    if r.status_code == 400 and "thinkingConfig" in cfg and "think" in r.text.lower():
        _thinking_supported = False  # this model doesn't accept the setting; retry without it
        return _gemini(prompt, api_key, model, timeout, json_mode)
    if r.status_code == 429:
        raise AgentError("the free AI quota is used up for now (wait a minute)")
    if r.status_code in (401, 403) or (r.status_code == 400 and "API key" in r.text):
        raise AgentError("the Gemini API key is missing or invalid")
    if r.status_code == 404:
        raise AgentError(f"AI model '{model}' was not found (check GEMINI_MODEL)")
    if not r.ok:
        raise AgentError(f"the AI service returned HTTP {r.status_code}")

    data = r.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        raise AgentError("the AI returned an empty answer")
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def _extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found")
    return json.loads(text[start:end + 1])


def validate_plan(plan: dict) -> dict:
    """Check a plan and normalise it. Raises ValueError if unusable."""
    if not isinstance(plan, dict) or not isinstance(plan.get("posts"), list):
        raise ValueError("plan has no posts list")
    posts = plan["posts"]
    if len(posts) != 7:
        raise ValueError(f"plan has {len(posts)} posts, expected 7")
    clean = []
    for p in posts:
        missing = [f for f in REQUIRED_POST_FIELDS if not p.get(f)]
        if missing:
            raise ValueError(f"post missing {', '.join(missing)}")
        date.fromisoformat(p["date"])
        fmt = str(p["format"]).strip().title()
        tags = p["hashtags"]
        if isinstance(tags, str):
            tags = tags.split()
        clean.append({
            "date": p["date"], "format": fmt if fmt in FORMATS else "Post",
            "idea": str(p["idea"])[:500], "caption": str(p["caption"])[:2200],
            "hashtags": [("#" + str(t).lstrip("#")) for t in tags][:10],
            "best_time": str(p["best_time"])[:5], "why": str(p["why"])[:500], "posted": False,
        })
    return {"summary": str(plan.get("summary", ""))[:600], "posts": clean}


def ai_plan(business, dates, weather, holidays, api_key, model, timeout) -> dict:
    biz = (f"Name: {business['name']} | Type: {business['business_type']} | "
           f"City: {business['city']}, {business['country_code']}\n"
           f"Menu: {business['menu']}\nOffers: {business['offers'] or 'none'}")
    w = ("unavailable: " + weather["error"]) if "error" in weather else "\n".join(
        f"{d['date']}: {d['conditions']}, {d['min_c']}-{d['max_c']}°C, {_rain_text(d)}"
        for d in weather["days"])
    h = ("unavailable: " + holidays["error"]) if "error" in holidays else (
        "\n".join(f"{x['date']}: {x['name']}" for x in holidays["holidays"]) or "none")
    prompt = PROMPT.format(dates=", ".join(dates), business=biz, weather=w, holidays=h,
                           language=business["language"], tone=business["tone"])
    text = _gemini(prompt, api_key, model, timeout)
    try:
        return validate_plan(_extract_json(text))
    except (ValueError, json.JSONDecodeError) as exc:
        raise AgentError(f"the AI's answer was not a valid plan ({exc})")


# ---------------------------------------------------------- rule-based backup
def _slug(s):
    return re.sub(r"[\W_]", "", s.title())  # keeps letters like é, ş, ğ


COLD_ITEM = re.compile(r"iced|\bice\b|cold|frozen|smoothie|lemonade|juice|ice ?cream|dondurma|milkshake|frapp",
                       re.I)


def _pick(items, i, want):
    """Pick a menu item that suits the weather: want = 'warm', 'cold' or 'any'."""
    if want == "any":
        return items[i % len(items)]
    pool = [x for x in items if bool(COLD_ITEM.search(x)) == (want == "cold")]
    return (pool or items)[i % len(pool or items)]


def rule_plan(business, dates, weather, holidays) -> dict:
    """Deterministic plan from the same real data, used when the AI is unavailable."""
    items = [x.strip() for x in re.split(r"[,\n;]", business["menu"]) if x.strip()] or ["our menu"]
    days = {d["date"]: d for d in weather.get("days", [])}
    hols = {h["date"]: h["name"] for h in holidays.get("holidays", [])}
    formats = ["Reel", "Post", "Story", "Reel", "Carousel", "Post", "Story"]
    posts, rainy, hot, cold = [], 0, 0, 0
    for i, ds in enumerate(dates):
        d, weekday = days.get(ds), date.fromisoformat(ds).strftime("%A")
        fmt = formats[i]
        is_rainy = bool(d) and ((d.get("rain_chance_pct") or 0) >= 60 or (d.get("rain_mm") or 0) >= 2
                                or bool(re.search(
            r"rain|drizzle|snow|thunder|shower", d["conditions"])))
        is_hot = bool(d) and d["max_c"] is not None and d["max_c"] >= 25
        is_cold = bool(d) and d["max_c"] is not None and d["max_c"] <= 10
        item = _pick(items, i, "cold" if is_hot else "warm" if (is_rainy or is_cold) else "any")
        if ds in hols:
            idea = f"Holiday special featuring {item}"
            cap = f"Happy {hols[ds]}! 🎉 Celebrate with {item} at {business['name']}."
            why = f"{hols[ds]} is a public holiday"
            fmt = "Carousel"
        elif i == 1 and business["offers"]:
            idea = f"Show the offer in action with {item}"
            cap = f"Don't miss it: {business['offers']} ✨ Only at {business['name']}."
            why = "Reminds followers of the current offer"
        elif is_rainy:
            rainy += 1
            idea = f"Cosy close-up of {item} with rain on the window"
            cap = f"{d['conditions'].capitalize()} outside? ☔ Come in and warm up with {item}."
            why = f"Forecast: {d['conditions']}, {_rain_text(d)}"
        elif is_hot:
            hot += 1
            idea = f"Refreshing shot of {item} in the sun"
            cap = f"{d['max_c']}°C today 🔥 Cool down with {item} at {business['name']}."
            why = f"Hot day: {d['max_c']}°C"
        elif is_cold:
            cold += 1
            idea = f"Steamy, warm presentation of {item}"
            cap = f"Only {d['max_c']}°C today 🧣 Warm up with {item} at {business['name']}."
            why = f"Cold day: max {d['max_c']}°C"
        elif d:
            idea = f"Bright daylight shot of {item}"
            cap = f"{d['conditions'].capitalize()} {weekday} ☀️ The perfect time for {item}."
            why = f"Pleasant forecast: {d['conditions']}, {d['max_c']}°C"
        else:
            idea = f"Behind-the-scenes: preparing {item}"
            cap = f"Happy {weekday}! Fresh {item} waiting for you at {business['name']}."
            why = "Weather data unavailable, so a general post"
        tags = [f"#{_slug(business['city'])}", f"#{_slug(item)}", f"#{_slug(business['business_type'])}",
                "#foodie", "#supportlocal"]
        posts.append({"date": ds, "format": fmt, "idea": idea, "caption": cap,
                      "hashtags": [t for t in tags if len(t) > 1],
                      "best_time": "12:30" if weekday in ("Saturday", "Sunday") else "18:30",
                      "why": why, "posted": False})
    if "error" in weather:
        summary = "Weather data was unavailable, so posts focus on the menu and any holidays."
    else:
        bits = [f"{n} {w} day{'s' if n > 1 else ''}" for n, w in
                ((rainy, "rainy"), (cold, "cold"), (hot, "hot")) if n]
        summary = ("This week has " + ", ".join(bits) + ", and posts are matched to them."
                   if bits else "Mild week, so posts rotate through the menu highlights.")
    if hols:
        summary += " Includes: " + ", ".join(hols.values()) + "."
    return {"summary": summary, "posts": posts}


# --------------------------------------------------------------- pipeline
def _timed(log, name, args, fn):
    t0 = time.time()
    result = fn(**args)
    log.append({"tool": name, "args": args, "result": result, "ms": int((time.time() - t0) * 1000)})
    return result


def _business_message(business, dates):
    return (f"Business: {business['name']} ({business['business_type']})\n"
            f"City: {business['city']} | Country code: {business['country_code']}\n"
            f"Menu: {business['menu']}\nOffers: {business['offers'] or 'none'}\n"
            f"Tone: {business['tone']} | Caption language: {business['language']}\n"
            f"Start date: {dates[0]} (plan these 7 dates: {', '.join(dates)})\n"
            "Plan the week.")


def _last_result(log, tool):
    for entry in reversed(log):
        if entry["tool"] == tool:
            return entry["result"]
    return None


def generate_plan(business: dict, start: date | None = None) -> dict:
    """Returns {"summary", "posts", "tool_log", "source", "ai_error"}. Never raises for AI problems.

    PLANNER_MODE=adk (default): a Google ADK agent calls the weather and holiday tools itself,
    then writes the plan. PLANNER_MODE=direct: the app fetches the data, then one Gemini call.
    Either way, if the AI fails, the built-in rules write the plan from the same real data.
    """
    start = start or date.today() + timedelta(days=1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    log = []
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()
    mode = os.environ.get("PLANNER_MODE", "adk").strip().lower()
    error = None

    # 1) The ADK agent: the model decides to call the tools.
    if mode == "adk" and api_key:
        from adk_agent import ADKUnavailable, run_adk_agent
        backups = [m.strip() for m in os.environ.get("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]
        attempts = [model, model] + [m for m in backups if m != model]   # retry once, then backups
        deadline = time.time() + float(os.environ.get("ADK_TIMEOUT", "150"))
        reason, adk_missing = "the agent did not run", False
        for n, m in enumerate(attempts):
            remaining = deadline - time.time()
            if n > 0 and remaining < 10:     # not enough time left for another try
                reason = "the agent ran out of time"
                log.append({"tool": "adk_agent", "args": {"model": m},
                            "result": {"error": f"{reason}. Used the built-in planner instead."}, "ms": 0})
                break
            t0 = time.time()
            try:
                text = run_adk_agent(_business_message(business, dates), api_key, m, remaining, log)
                plan = validate_plan(_extract_json(text))
                calls = sum(1 for e in log if e.get("by") == "agent")
                plan.update(source="adk", ai_error=None, tool_log=log + [{
                    "tool": "adk_agent", "args": {"model": m},
                    "result": {"note": f"Google ADK agent: made {calls} tool call{'' if calls == 1 else 's'} "
                                       "above, then wrote the plan."},
                    "ms": int((time.time() - t0) * 1000)}])
                return plan
            except ADKUnavailable as exc:
                log.append({"tool": "adk_agent", "args": {"model": m},
                            "result": {"error": f"{exc}. Used the direct pipeline instead."}, "ms": 0})
                adk_missing = True
                break
            except Exception as exc:  # timeout, busy model, API error, bad JSON
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                    reason = "the agent did not finish in time"
                else:
                    reason = f"the agent failed ({type(exc).__name__}: {str(exc)[:120]})"
                text_exc = str(exc).upper()
                busy = any(k in text_exc for k in ("503", "UNAVAILABLE", "OVERLOADED", "HIGH DEMAND",
                                                   "429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND"))
                last = n == len(attempts) - 1
                if busy and not last:
                    nxt = attempts[n + 1]
                    log.append({"tool": "adk_agent", "args": {"model": m},
                                "result": {"error": f"{reason}. Trying again with {nxt}."},
                                "ms": int((time.time() - t0) * 1000)})
                    if nxt == m:
                        time.sleep(3)          # short pause before retrying the same model
                    continue
                log.append({"tool": "adk_agent", "args": {"model": m},
                            "result": {"error": f"{reason}. Used the built-in planner instead."},
                            "ms": int((time.time() - t0) * 1000)})
                break
        if not adk_missing:
            # Use whatever real data the agent already fetched; fetch the rest now.
            weather = _last_result(log, "get_weather_forecast") or _timed(
                log, "get_weather_forecast", {"city": business["city"]}, get_weather_forecast)
            holidays = _last_result(log, "get_public_holidays") or _timed(
                log, "get_public_holidays",
                {"country_code": business["country_code"], "start_date": dates[0], "days": 7},
                get_public_holidays)
            plan = rule_plan(business, dates, weather, holidays)
            plan.update(source="rules", ai_error=reason, tool_log=log)
            return plan

    # 2) Direct pipeline: the app fetches the data, then one AI call.
    weather = _timed(log, "get_weather_forecast", {"city": business["city"]}, get_weather_forecast)
    holidays = _timed(log, "get_public_holidays",
                      {"country_code": business["country_code"], "start_date": dates[0], "days": 7},
                      get_public_holidays)
    timeout = float(os.environ.get("AI_TIMEOUT", "80"))
    t0 = time.time()
    try:
        if not api_key:
            raise AgentError("GEMINI_API_KEY is not set on the server")
        plan = ai_plan(business, dates, weather, holidays, api_key, model, timeout)
        plan["source"], plan["ai_error"] = "ai", None
        log.append({"tool": "gemini_write_plan", "args": {"model": model},
                    "result": {"note": "AI wrote the plan from the data above."},
                    "ms": int((time.time() - t0) * 1000)})
    except AgentError as exc:
        plan = rule_plan(business, dates, weather, holidays)
        plan["source"], plan["ai_error"] = "rules", str(exc)
        log.append({"tool": "gemini_write_plan", "args": {"model": model},
                    "result": {"error": f"{exc}. Used the built-in planner instead."},
                    "ms": int((time.time() - t0) * 1000)})
    plan["tool_log"] = log
    return plan


def ping(api_key: str, model: str) -> dict:
    """Tiny AI call to measure speed (used by /health?ai=1)."""
    t0 = time.time()
    try:
        text = _gemini("Reply with the single word OK.", api_key, model, 60, json_mode=False)
        return {"ai_ok": True, "reply": text.strip()[:20], "seconds": round(time.time() - t0, 1)}
    except AgentError as exc:
        return {"ai_ok": False, "error": str(exc), "seconds": round(time.time() - t0, 1)}
