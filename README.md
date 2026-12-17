# PostPlanner

An AI agent that writes a 7-day Instagram plan for a small local food business. It uses the real weather forecast and upcoming public holidays for the business's city. See `SPEC.md` for the full specification.

**Stack:** Python · Flask · Postgres on Neon (SQLite locally) · Google Gemini · Brevo email API · Open-Meteo + MET Norway · Nager.Date. Everything here is free.

**Environment variables on Render:**
- `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_THINKING`
- `SECRET_KEY` (auto-generated)
- `DATABASE_URL` (Neon link)
- `BREVO_API_KEY`
- `MAIL_FROM` (your sender email, verified in Brevo)

To log in locally without email, set `DEV_SHOW_CODES=1`; the code is then shown on screen.

---

## Step 1: Get a free Gemini API key (2 min)
1. Go to **https://aistudio.google.com/apikey** and sign in with a Google account.
2. Click **Create API key** and copy it. Keep it private: never paste it into code or GitHub.
3. On that site, check that `gemini-2.5-flash` is still offered on the free tier. If it isn't, use the current free "Flash" model name for `GEMINI_MODEL`.

## Step 2: Run it on your computer (optional, 5 min)
You need Python 3.10 or newer.
```bash
cd postplanner
python -m venv .venv
# Windows: .venv\Scripts\activate     Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
# Windows (PowerShell): $env:GEMINI_API_KEY="paste-key-here"
# Mac/Linux:            export GEMINI_API_KEY="paste-key-here"
python app.py
```
Open http://127.0.0.1:5000

Run the tests: `python -m unittest discover -s tests -v`

## Step 3: Put the code on GitHub (5 min)
1. Create a free account at https://github.com, then click **New repository** and name it `postplanner`.
2. Click **uploading an existing file** and drag in everything inside the `postplanner` folder. Don't upload a `.db` file or anything containing your key.
3. Click **Commit changes**.

## Step 4: Deploy free on Render (10 min)
1. Sign up at https://render.com with your GitHub account. The free plan is enough.
2. Click **New → Blueprint**, pick your `postplanner` repo, and Render reads `render.yaml`.
3. When it asks for `GEMINI_API_KEY`, paste your key, then click **Apply / Deploy**.
4. Wait for "Live". Your link looks like `https://postplanner-xxxx.onrender.com`.
5. Check `https://…onrender.com/health`. It should say `"ai_key_set": true`.

If Blueprint doesn't appear, use **New → Web Service** instead and set:
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app --timeout 120 --workers 1`
- Instance type: **Free**
- Environment variables: `GEMINI_API_KEY`, plus `PYTHON_VERSION` = `3.12.7`

**Free-tier facts to know before you present:**
- The service sleeps after about 15 minutes with no visitors, so the first load can take up to a minute. Open the link a couple of minutes before you present.
- The SQLite database is wiped when the service restarts or redeploys. Create your demo business shortly before presenting.

## How the agent works
1. `agent.py` sends the business profile to Gemini along with the declarations of two tools.
2. Gemini replies with *function calls*. The app runs them (`tools.py`):
   - `get_weather_forecast(city)` → Open-Meteo geocoding + 7-day forecast
   - `get_public_holidays(country_code, start_date, days)` → Nager.Date
3. The results go back to Gemini, which writes 7 posts as JSON.
4. The app validates the plan (exactly 7 posts, required fields, normalised formats and hashtags) and saves it with the tool log. The **Agent activity** panel shows each call.
5. Safeguards:
   - If a tool fails, it returns an error to the model instead of crashing. The model is told never to invent the missing data.
   - If the model skips a tool, it is reminded once.
   - If its JSON is invalid, it is asked once to fix it.
   - Missing or invalid keys, rate limits and timeouts produce readable messages.

## Test record
See `TESTING.md`.
