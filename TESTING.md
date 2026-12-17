# Test record

## What ran (2026-12-18, in the build workspace, Python 3.13, Flask 3.1)
`python -m unittest discover -s tests -v` → **12 tests, all passed.**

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
