# PostPlanner — Project Specification

**One sentence:** PostPlanner is an AI agent that writes a ready-to-post, 7-day Instagram plan for a small local food business. It checks the real weather forecast and upcoming public holidays for the shop's city first, so the posts fit the week.

## Audience
Owners of small local food businesses (cafés, bakeries, dessert shops, juice bars) who run their own Instagram page with no marketing staff.

## Problem
These owners know they should post regularly but have no time to plan. Generic AI prompts give generic posts that ignore what's actually happening that week. For example, a heatwave should mean cold drinks, a rainy day should mean comfort food, and a public holiday should mean a holiday offer.

## What the user achieves
In about one minute, the owner gets a full week of post ideas. Each post includes a format, a caption, hashtags, a posting time and a reason. The plan is grounded in that week's real forecast and holidays and is saved so they can edit it and tick posts off as they publish them.

## 3 core features
1. **Business profile.** Enter the business name, city, country, type, menu highlights, current offers, tone and caption language. Saved in the database.
2. **AI weekly plan (agent with 2 tools).** A Gemini agent calls:
   - `get_weather_forecast(city)` → Open-Meteo geocoding + 7-day forecast (free, no key)
   - `get_public_holidays(country_code, start_date, days)` → Nager.Date public holidays API (free, no key)

   It then returns 7 structured posts. The page shows every tool call, its arguments and what it returned.
3. **Saved plans.** You can see past plans, edit any caption, mark posts as posted, and delete a plan.

## Demo flow (fresh input → useful result)
1. Create a profile: "Mavi Café", Istanbul, TR, café, menu "iced latte, salep, cheesecake", tone "friendly", language English.
2. Click **Generate this week's plan**.
3. Show the **Agent activity** panel: both tool calls with real forecast and holiday data.
4. Point at a post whose "why" refers to the weather or a holiday.
5. Edit one caption, mark it posted, then reload to show it was saved.
6. Failure case: create a profile with a city that doesn't exist (e.g. "Xqzzy"). The weather tool returns "city not found", and the agent still produces a plan that says the weather data was unavailable instead of crashing or inventing weather.

## Architecture
```
Browser (HTML forms)
   │
Flask app (app.py) ── SQLite (businesses, plans)
   │
agent.py ── Gemini API (function calling loop, max 6 rounds)
   │            │
   │       tool calls
   ▼            ▼
tools.py: get_weather_forecast → Open-Meteo
          get_public_holidays  → Nager.Date
```
- **Key technical decision:** the agent loop is written by hand against the Gemini REST API rather than through an SDK. This means every tool call is logged and shown in the UI, which is what the presentation needs.
- **Secrets:** `GEMINI_API_KEY` is read from an environment variable only, never stored in code or the database.

## Acceptance criteria
- [ ] A profile with invalid input (empty name, bad country code, too-long menu) is rejected with a clear message.
- [ ] Generating a plan triggers both tool calls, which are visible in the Agent activity panel.
- [ ] A plan has exactly 7 posts with date, format, idea, caption, hashtags, time and reason.
- [ ] Plans persist: reloading shows saved plans, edited captions and posted status.
- [ ] Unknown city → the plan is still generated and the weather failure is shown honestly.
- [ ] Missing or invalid API key, rate limits and timeouts → a readable error, not a crash.
- [ ] The app runs online on a free host.

## Known limitations (honest)
- On Render's free tier, the SQLite file is reset when the service redeploys or restarts, so saved data isn't permanent there.
- The free web service sleeps after inactivity, so the first load can take about a minute.
- No user accounts, so anyone with the link can see all profiles. Fine for a demo, not for production.
- Gemini free tier has rate limits, so several generations in quick succession may be refused.
