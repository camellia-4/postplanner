# Test record

## What ran (2026-12-18, in the build workspace, Python 3.13, Flask 3.1)
`python -m unittest discover -s tests -v` → **16 tests, all passed** (after the redesign below).

In these tests, **Gemini, Open-Meteo and Nager.Date were mocked.** They check the app's own logic, not the live services.

| Test | What it proves |
|---|---|
| test_bad_input_rejected | Empty name, 1-letter city, "TUR" country code, a 700-character menu and an invalid tone or language are all rejected with clear messages (HTTP 400) |
| test_valid_business_saved | A valid profile is stored, and the country code is upper-cased |
| test_success_two_tools_called_and_plan_saved | Both tools are called, their results are sent back to the model, 7 posts are shown, and the plan is saved in SQLite |
| test_failure_unknown_city_still_plans_honestly | **Failure case:** the city "Xqzzy" is not found, the tool returns an error, the UI marks it as failed, and a plan is still produced |
| test_reminds_model_when_it_skips_tools | If the model answers without calling tools, it is reminded and then calls them |
| test_bad_json_twice_gives_clear_error | Bad model output gives a readable error, not a crash |
| test_missing_key / test_rate_limit | A missing key or HTTP 429 gives a clear message |
| test_edit_caption_and_mark_posted | Edits and posted status persist; an empty caption is rejected; a bad index gives 404 |
| test_holidays_cross_new_year | The holiday window from Dec 28 to Jan 3 correctly reads both years |
| test_holidays_bad_inputs / test_weather_timeout | Tool input validation and timeout handling |

The UI was also opened in a headless browser with mocked data to check the home page, the validation errors and the plan page.

## NOT yet tested (do these yourself and record the results)
- [ ] A **live** run with a real Gemini key, plus real Open-Meteo and Nager.Date calls. The build workspace could not reach these sites.
- [ ] Whether the model actually follows the rules, i.e. uses the weather in its reasons and doesn't invent prices.
- [ ] The live unknown-city run (enter "Xqzzy" as the city).
- [ ] The deployed version on Render.

Take screenshots of the live success run and the live failure run for your slides and as a backup.

## Challenge found in the live test, and what changed
- **Live result (2026-12-18, on Render):** every "Generate" failed with "The AI service took too long to answer."
- **Cause:** the first design let the AI call the tools itself, so one plan needed 2–3 slow AI requests, each made with the model's default high "thinking" level.
- **Change:**
  1. The app now fetches the weather and holidays itself (about 1 s).
  2. One AI request writes the plan, with low thinking, JSON output and shorter captions.
  3. If the AI fails, a built-in rule-based planner writes the plan from the same real data, labelled "Built-in planner used".
- **Diagnostic:** `/health?ai=1` measures how long a tiny AI request takes.
- New tests: one AI call only; real data reaches the prompt; timeout, bad output and rate limits all fall back to rules; the rules match items to the weather (no iced drinks on rainy days).

## Version 2: accounts, permanent database, client menu, new design (2026-12-18)
`python -m unittest discover -s tests -v` → **28 tests, all passed.** Gemini, Brevo and the weather and holiday APIs were mocked, and the database was a temporary SQLite file.

The tests cover:
- **Login:** signup flow, codes stored hashed, bad email, 5-try lockout, expiry, an old code being invalidated, the code-request rate limit, email failure, pages needing login, and CSRF blocking a forged form.
- **Privacy:** user B gets 404 on user A's business and plan, and can't edit or delete them.
- **Businesses and plans:** editing a business, the hourly plan limit, and progress counts.
- **Account:** rename, data export, and delete-account removing every row.
- **Weather backup:** when Open-Meteo is down, MET Norway is used and rain is shown in mm.

The UI was also clicked through in a headless browser (landing → login code → add business → plan → dashboard → account → phone layout).

**NOT tested here (check these live):**
- The real Postgres/Neon connection. The SQL is written to be portable and placeholders are converted, but this workspace has no Postgres.
- Real email delivery through Brevo.
- Real MET Norway and Nominatim responses. Their formats were coded from the services' documentation.

## Version 3: saving posts (2026-12-18)
- **How it works now:**
  - The dashboard shows the full plan history, with all 7 posts in each plan.
  - "Save" marks single posts, and the button turns into "✓ Saved" without reloading the page.
  - "Saved plans" lists only the plans that have saved posts, grouped by week.
  - Opening a saved plan shows only the saved posts. That's where "Posted" is ticked, and "Remove" unsaves a post.
- **Automated tests:** 31, all passed.
- **Real headless-browser run:** save turns the button into "✓ Saved" with no page reload, the counter goes to 2, editing a caption turns the button into "Save changes", the saved view shows 2 cards, and Remove leaves 1.
- **A bug the browser run caught, which the unit tests had missed:** buttons named `action` hid the form's own address in JavaScript, so saves were sent to `/plans/[object RadioNodeList]`. Fixed by reading `getAttribute("action")`.

## Version 4: Google ADK agent and removing posts (2026-12-18)
- **ADK agent:** `adk_agent.py` (`PLANNER_MODE=adk`, the default). A Google ADK `Agent` gets two Python tools, `get_weather_forecast(city)` and `get_public_holidays(country_code, start_date, days)`. The model decides to call them, and each call is logged with the arguments the model chose. The UI marks those calls "called by the agent".
- **Fallbacks:**
  - If the agent times out (`ADK_TIMEOUT`, 150 s) or returns bad output, the built-in rules write the plan from the data the agent already fetched. The app fetches whatever is missing.
  - If ADK isn't installed, the direct pipeline is used.
  - `PLANNER_MODE=direct` switches the agent off.
- **Remove:**
  - On the full plan, "Remove" now takes a post out of the plan, and a "Show again" button restores it.
  - On the saved view, "Remove" only unsaves the post.
  - Root cause of the old bug: `button { display:inline-block }` overrode the `hidden` attribute, so a Remove button showed on unsaved posts and did nothing.
- **Automated tests:** 38, all passed. The ADK tests use a small stand-in for the `google-adk` package, so they check this app's glue code (tools passed, docstrings, no default arguments, logging, timeout, fallbacks), **not the real ADK library**.
- **Browser run:** removing 2 posts leaves 5 cards, which stay at 5 after a reload; "Show again" brings back 7. The ADK banner and the "called by the agent" badges render.
- **NOT tested here:** the real `google-adk` package and real Gemini. The first live run is the real test.

## Version 4.1: busy-model handling (2026-12-18)
- **Live result:** ADK ran on Render, but Gemini answered `503 UNAVAILABLE: This model is currently experiencing high demand`. The fallback produced a plan from the real weather (Open-Meteo, 903 ms) and holidays (198 ms).
- **Change:** on a busy, rate-limited or not-found model, the agent now retries once after 3 s, then tries each model in `GEMINI_FALLBACK_MODELS`. Only then does the built-in planner take over. Every attempt is listed in "How this plan was made".
- **Tests:** 40, all passed. They include: busy model → retry → backup model writes the plan; busy everywhere → rules with real data. The ADK stand-in is used, as before.
