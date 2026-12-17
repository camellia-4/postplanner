"""Gemini agent: a hand-written function-calling loop over the Gemini REST API.

Written by hand (not via an SDK) so every tool call can be logged and shown
in the UI.
"""
import json
import os
import re
import time
from datetime import date, timedelta

import requests

from tools import TOOL_DECLARATIONS, TOOLS

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_ROUNDS = 6
FORMATS = {"Reel", "Post", "Story", "Carousel"}
REQUIRED_POST_FIELDS = ("date", "format", "idea", "caption", "hashtags", "best_time", "why")


class AgentError(Exception):
    """An error with a message that is safe and useful to show to the user."""


SYSTEM_PROMPT = """You are a social media planner for a small local food business.
Your job: write a 7-day Instagram plan that fits THIS week.

Rules:
1. Before writing the plan you MUST call get_weather_forecast (with the business city)
   and get_public_holidays (with the country code, the start date and days=7).
2. Use the real results. Match posts to the weather (hot -> cold items, rain -> cosy
   comfort food, etc.) and to any holiday in the week. Only promote items from the menu
   and offers you were given. Never invent prices or discounts.
3. If a tool returns an error, do NOT invent that data. Plan without it and say so in
   "summary".
4. Write captions in the requested language and tone. Up to 2 emojis per caption.
5. Reply with ONLY a JSON object, no markdown, in exactly this shape:
{"summary": "one or two sentences on how the week's weather/holidays shaped the plan",
 "posts": [{"date": "YYYY-MM-DD", "format": "Reel|Post|Story|Carousel",
            "idea": "what to film or photograph", "caption": "ready-to-post caption",
            "hashtags": ["#tag1", "#tag2"], "best_time": "HH:MM",
            "why": "which weather/holiday/menu fact this uses"}]}
There must be exactly 7 posts, one per day, starting from the start date."""


TOTAL_BUDGET = int(os.environ.get("AGENT_TIME_BUDGET", "240"))  # seconds for the whole plan
_thinking_supported = True  # switched off if the model rejects thinkingConfig


def _call_gemini(contents: list, api_key: str, model: str, deadline: float) -> dict:
    global _thinking_supported
    thinking = os.environ.get("GEMINI_THINKING", "low").strip().lower()
    gen_config = {"temperature": 0.7}
    if thinking not in ("", "off", "default") and _thinking_supported:
        # Lower thinking = much faster answers. Our task doesn't need deep reasoning.
        gen_config["thinkingConfig"] = {"thinkingLevel": thinking}
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
        "generationConfig": gen_config,
    }
    remaining = deadline - time.time()
    if remaining < 5:
        raise AgentError("The AI took too long overall. Please try again.")
    try:
        r = requests.post(
            GEMINI_URL.format(model=model),
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=body,
            timeout=(10, min(120, remaining)),  # (connect, read) seconds
        )
    except requests.Timeout:
        raise AgentError("The AI service took too long to answer. Please try again.")
    except requests.RequestException:
        raise AgentError("Could not reach the AI service. Check the internet connection.")

    # If this model doesn't accept the thinking setting, retry once without it.
    if r.status_code == 400 and "thinkingConfig" in gen_config and "think" in r.text.lower():
        _thinking_supported = False
        return _call_gemini(contents, api_key, model, deadline)

    if r.status_code == 429:
        raise AgentError("The free AI quota is used up for now. Wait a minute and try again.")
    if r.status_code in (400, 401, 403):
        detail = ""
        try:
            detail = r.json().get("error", {}).get("message", "")
        except ValueError:
            pass
        if "API key" in detail or r.status_code in (401, 403):
            raise AgentError("The Gemini API key is missing or invalid. Check GEMINI_API_KEY.")
        raise AgentError(f"The AI service rejected the request: {detail[:200]}")
    if r.status_code == 404:
        raise AgentError(f"AI model '{model}' was not found. Set GEMINI_MODEL to a current model.")
    if not r.ok:
        raise AgentError(f"The AI service returned an error (HTTP {r.status_code}).")
    return r.json()


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)  # strip code fences
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object found")
    return json.loads(text[start:end + 1])


def validate_plan(plan: dict) -> dict:
    """Check the model's plan and normalise it. Raises ValueError if unusable."""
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
            "date": p["date"],
            "format": fmt if fmt in FORMATS else "Post",
            "idea": str(p["idea"])[:500],
            "caption": str(p["caption"])[:2200],  # Instagram caption limit
            "hashtags": [("#" + t.lstrip("#")) for t in tags][:15],
            "best_time": str(p["best_time"])[:5],
            "why": str(p["why"])[:500],
            "posted": False,
        })
    return {"summary": str(plan.get("summary", ""))[:600], "posts": clean}


def generate_plan(business: dict, start: date | None = None) -> dict:
    """Run the agent. Returns {"summary", "posts", "tool_log"}; raises AgentError."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise AgentError("GEMINI_API_KEY is not set on the server, so the AI can't run.")
    model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()
    start = start or date.today() + timedelta(days=1)

    user_msg = (
        f"Business name: {business['name']}\n"
        f"Type: {business['business_type']}\n"
        f"City: {business['city']}\nCountry code: {business['country_code']}\n"
        f"Menu highlights: {business['menu']}\n"
        f"Current offers: {business['offers'] or 'none'}\n"
        f"Tone: {business['tone']}\nCaption language: {business['language']}\n"
        f"Start date: {start.isoformat()}\n"
        "Make the 7-day plan."
    )
    contents = [{"role": "user", "parts": [{"text": user_msg}]}]
    tool_log, called, reminded, fixed = [], set(), False, False
    deadline = time.time() + TOTAL_BUDGET

    for _ in range(MAX_ROUNDS):
        data = _call_gemini(contents, api_key, model, deadline)
        candidates = data.get("candidates") or []
        if not candidates or "content" not in candidates[0]:
            reason = (candidates[0].get("finishReason") if candidates else None) or "empty reply"
            raise AgentError(f"The AI returned no answer ({reason}). Please try again.")
        content = candidates[0]["content"]
        parts = content.get("parts", [])
        contents.append(content)

        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if calls:
            responses = []
            for call in calls:
                name, args = call.get("name"), call.get("args", {}) or {}
                t0 = time.time()
                fn = TOOLS.get(name)
                try:
                    result = fn(**args) if fn else {"error": f"Unknown tool {name}"}
                except TypeError:
                    result = {"error": f"Bad arguments for {name}."}
                tool_log.append({"tool": name, "args": args, "result": result,
                                 "ms": int((time.time() - t0) * 1000)})
                called.add(name)
                responses.append({"functionResponse": {"name": name, "response": {"result": result}}})
            contents.append({"role": "user", "parts": responses})
            continue

        # No tool calls: this should be the final plan.
        missing = set(TOOLS) - called
        if missing and not reminded:
            reminded = True
            contents.append({"role": "user", "parts": [{"text":
                f"You have not called {', '.join(sorted(missing))} yet. Call it before writing the plan."}]})
            continue

        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        try:
            plan = validate_plan(_extract_json(text))
        except (ValueError, json.JSONDecodeError) as exc:
            if fixed:
                raise AgentError("The AI's plan was not in the expected format. Please try again.")
            fixed = True
            contents.append({"role": "user", "parts": [{"text":
                f"Your reply was not valid ({exc}). Reply again with ONLY the JSON object, 7 posts."}]})
            continue
        plan["tool_log"] = tool_log
        return plan

    raise AgentError("The AI did not finish the plan in time. Please try again.")
