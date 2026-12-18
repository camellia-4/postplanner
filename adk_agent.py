"""Google ADK agent: Gemini calls two real tools (weather, holidays) itself, then writes the plan.

Uses the Agent Development Kit (pip package `google-adk`). Each tool call is recorded
(name, arguments the model chose, result, time) so the app can show it to the user.
"""
import asyncio
import inspect
import os
import time

from tools import get_public_holidays as _holidays
from tools import get_weather_forecast as _weather


class ADKUnavailable(Exception):
    """google-adk is not installed or can't start; the app uses its direct pipeline instead."""


INSTRUCTION = """You are PostPlanner, a social media planning agent for a small local food business.

Steps:
1. Call get_weather_forecast with the business's city.
2. Call get_public_holidays with the business's country code, the start date and days=7.
3. Using ONLY those real results and the business details, write a 7-day Instagram plan.

Rules:
- Match posts to the weather (hot -> cold items; rain or cold -> cosy warm items) and to any holiday.
- Promote only items from the menu and offers given. Never invent prices or discounts.
- If a tool returns an error, do not invent that data; plan without it and say so in "summary".
- Captions in the requested language and tone, max 220 characters, up to 2 emojis.
- 3 to 5 hashtags per post. "idea" and "why" max 15 words each.
- Final answer: ONLY this JSON, exactly 7 posts, one per date in order:
{"summary": "1-2 sentences on how the weather/holidays shaped the week",
 "posts": [{"date": "YYYY-MM-DD", "format": "Reel|Post|Story|Carousel", "idea": "...",
            "caption": "...", "hashtags": ["#a", "#b", "#c"], "best_time": "HH:MM", "why": "..."}]}"""


def _import_adk():
    try:
        from google.adk.agents import Agent
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types
    except Exception as exc:  # not installed or broken install
        raise ADKUnavailable(f"Google ADK is not available ({type(exc).__name__})")
    return Agent, Runner, InMemorySessionService, types


def run_adk_agent(user_message: str, api_key: str, model: str, timeout: float, log: list) -> str:
    """Runs the agent once and returns its final text. Tool calls are appended to `log`.

    Raises ADKUnavailable if ADK can't run, TimeoutError if it is too slow,
    and other exceptions for model/API errors.
    """
    Agent, Runner, InMemorySessionService, types = _import_adk()
    os.environ.setdefault("GOOGLE_API_KEY", api_key)       # ADK reads the key from here
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

    # The tools the agent can call. No default values: Gemini's tool schema doesn't accept them.
    def get_weather_forecast(city: str) -> dict:
        """Get the real 7-day weather forecast for a city (temperatures, conditions, rain)."""
        t0 = time.time()
        result = _weather(city)
        log.append({"tool": "get_weather_forecast", "args": {"city": city}, "result": result,
                    "ms": int((time.time() - t0) * 1000), "by": "agent"})
        return result

    def get_public_holidays(country_code: str, start_date: str, days: int) -> dict:
        """Get official public holidays in a country (2-letter code) from start_date (YYYY-MM-DD) for `days` days."""
        t0 = time.time()
        result = _holidays(country_code, start_date, days)
        log.append({"tool": "get_public_holidays",
                    "args": {"country_code": country_code, "start_date": start_date, "days": days},
                    "result": result, "ms": int((time.time() - t0) * 1000), "by": "agent"})
        return result

    config = None
    thinking = os.environ.get("GEMINI_THINKING", "low").strip().lower()
    try:
        kwargs = {"temperature": 0.7}
        if thinking not in ("", "off", "default"):
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking)
        config = types.GenerateContentConfig(**kwargs)
    except Exception:
        try:
            config = types.GenerateContentConfig(temperature=0.7)  # older SDK without thinking_level
        except Exception:
            config = None

    agent_kwargs = dict(name="postplanner_agent", model=model, instruction=INSTRUCTION,
                        description="Plans a week of Instagram posts from real weather and holidays.",
                        tools=[get_weather_forecast, get_public_holidays])
    if config is not None:
        agent_kwargs["generate_content_config"] = config
    agent = Agent(**agent_kwargs)

    async def _run():
        sessions = InMemorySessionService()
        runner = Runner(agent=agent, app_name="postplanner", session_service=sessions)
        session = sessions.create_session(app_name="postplanner", user_id="planner")
        if inspect.isawaitable(session):
            session = await session
        message = types.Content(role="user", parts=[types.Part(text=user_message)])
        final = ""
        async for event in runner.run_async(user_id="planner", session_id=session.id, new_message=message):
            if event.is_final_response() and event.content and event.content.parts:
                final = "".join(p.text for p in event.content.parts
                                if getattr(p, "text", None) and not getattr(p, "thought", False))
        return final

    async def _with_timeout():
        return await asyncio.wait_for(_run(), timeout=timeout)

    return asyncio.run(_with_timeout())
