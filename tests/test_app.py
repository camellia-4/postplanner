"""Automated tests. External services (Gemini, Brevo email, Open-Meteo, MET Norway,
OpenStreetMap, Nager.Date) are MOCKED, and the database is a temporary SQLite file.

Run:  python -m unittest discover -s tests -v
"""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import date
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("DATABASE_URL", None)
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")
os.environ["SECRET_KEY"] = "test-secret"
os.environ["BREVO_API_KEY"] = "test-brevo"
os.environ["MAIL_FROM"] = "sender@example.com"

import requests  # noqa: E402

import agent  # noqa: E402
import app as webapp  # noqa: E402
import tools  # noqa: E402

DAYS = [f"2026-12-{d}" for d in range(19, 26)]
OPEN_METEO_DOWN = {"on": False}


class FakeResp:
    def __init__(self, data=None, status=200):
        self._data, self.status_code = data, status
        self.ok = 200 <= status < 300
        self.content = b"" if data is None else json.dumps(data).encode()
        self.text = self.content.decode()

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(str(self.status_code))


def met_series():
    out = []
    for i, day in enumerate(DAYS):
        for hour in (0, 6, 12, 18):
            out.append({"time": f"{day}T{hour:02d}:00:00Z", "data": {
                "instant": {"details": {"air_temperature": 5 + i + hour / 6}},
                "next_6_hours": {"summary": {"symbol_code": "rain" if i == 0 else "clearsky_day"},
                                 "details": {"precipitation_amount": 2.0 if i == 0 else 0}}}})
    return out


def fake_get(url, params=None, timeout=None, headers=None):
    if "geocoding-api" in url:
        if OPEN_METEO_DOWN["on"]:
            return FakeResp({"reason": "rate limited"}, status=429)
        if params["name"].lower() == "xqzzy":
            return FakeResp({"generationtime_ms": 0.5})
        return FakeResp({"results": [{"name": "Istanbul", "country": "Türkiye",
                                      "latitude": 41.01, "longitude": 28.95}]})
    if "nominatim" in url:
        assert headers and "User-Agent" in headers
        if params["q"].lower() == "xqzzy":
            return FakeResp([])
        return FakeResp([{"display_name": "Istanbul, Marmara Region, Türkiye", "lat": "41.01", "lon": "28.95"}])
    if "api.open-meteo.com" in url:
        if OPEN_METEO_DOWN["on"]:
            return FakeResp({"reason": "rate limited"}, status=429)
        return FakeResp({"daily": {"time": DAYS, "weather_code": [61, 3, 0, 1, 63, 2, 0],
                                   "temperature_2m_max": [9.4, 11, 13, 12, 8, 10, 12],
                                   "temperature_2m_min": [4, 5, 6, 6, 3, 4, 5],
                                   "precipitation_probability_max": [80, 20, 0, 5, 90, 30, 0]}})
    if "api.met.no" in url:
        assert headers and "User-Agent" in headers
        return FakeResp({"properties": {"timeseries": met_series()}})
    if "date.nager.at" in url:
        year = url.split("/")[-2]
        if year == "2027":
            return FakeResp([{"date": "2027-01-01", "name": "New Year's Day", "localName": "Yılbaşı"}])
        return FakeResp([{"date": "2026-10-29", "name": "Republic Day", "localName": "Cumhuriyet Bayramı"}])
    raise AssertionError(f"unexpected URL {url}")


def plan_json(n=7):
    return json.dumps({"summary": "Rainy start, so cosy drinks first.", "posts": [
        {"date": DAYS[i % 7], "format": "reel", "idea": f"Idea {i}", "caption": f"Caption {i} ☕",
         "hashtags": ["istanbulcafe", "#salep"], "best_time": "18:30", "why": "80% rain on day 1"}
        for i in range(n)]})


def gemini_reply(parts):
    return FakeResp({"candidates": [{"content": {"role": "model", "parts": parts}}]})


class Base(unittest.TestCase):
    def setUp(self):
        webapp.app.config["TESTING"] = True
        webapp.app.config["CSRF_DISABLED"] = True
        OPEN_METEO_DOWN["on"] = False
        agent._thinking_supported = True
        os.environ["GEMINI_API_KEY"] = "test-key"
        os.environ["PLANNER_MODE"] = "direct"     # ADK tests switch this on themselves
        self.c = webapp.app.test_client()
        with webapp.app.app_context():
            d = webapp.db()
            for t in ("plans", "businesses", "login_codes", "users"):
                d.run(f"DELETE FROM {t}")
            d.commit()
        self.sent = []

    # --- helpers
    def request_code(self, email="owner@example.com", client=None):
        c = client or self.c
        with mock.patch("app.send_login_code", side_effect=lambda e, code: self.sent.append((e, code))):
            return c.post("/login", data={"email": email})

    def login(self, email="owner@example.com", client=None):
        c = client or self.c
        self.request_code(email, c)
        code = [x for x in self.sent if x[0] == email][-1][1]
        r = c.post("/verify", data={"email": email, "code": code})
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:500])
        return r

    def make_business(self, city="Istanbul", client=None):
        c = client or self.c
        r = c.post("/businesses", data={
            "name": "Mavi Café", "city": city, "country_code": "tr", "business_type": "café",
            "menu": "iced latte, salep, cheesecake", "offers": "", "tone": "friendly",
            "language": "English"})
        self.assertEqual(r.status_code, 302)
        return int(r.headers["Location"].rstrip("/").split("/")[-1])

    def run_agent(self, bid, replies):
        with mock.patch("tools.requests.get", side_effect=fake_get), \
             mock.patch("agent.requests.post", side_effect=replies) as post, \
             mock.patch("agent.date") as d:
            d.today.return_value = date(2026, 12, 18)
            d.fromisoformat = date.fromisoformat
            r = self.c.post(f"/businesses/{bid}/plans", follow_redirects=True)
        return r, post


class TestLogin(Base):
    def test_full_signup_flow(self):
        r = self.request_code()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(len(self.sent), 1)
        self.assertRegex(self.sent[0][1], r"^\d{6}$")
        r = self.login()
        self.assertIn("/businesses", r.headers["Location"])     # first login -> add a business
        page = self.c.get("/dashboard").get_data(as_text=True)
        self.assertIn("owner@example.com", page)
        with webapp.app.app_context():
            row = webapp.db().one("SELECT code_hash FROM login_codes")
            self.assertNotIn(self.sent[0][1], row["code_hash"])  # code is stored hashed

    def test_returning_user_goes_to_dashboard(self):
        self.login()
        self.c.post("/logout")
        r = self.login()
        self.assertIn("/dashboard", r.headers["Location"])

    def test_bad_email_rejected(self):
        r = self.request_code("not-an-email")
        self.assertEqual(r.status_code, 400)
        self.assertIn("valid email", r.get_data(as_text=True))
        self.assertEqual(self.sent, [])

    def test_wrong_code_counts_tries_then_locks(self):
        self.request_code()
        for _ in range(5):
            r = self.c.post("/verify", data={"email": "owner@example.com", "code": "000000"})
        self.assertIn("Too many wrong tries", r.get_data(as_text=True))
        right = self.sent[-1][1]
        r = self.c.post("/verify", data={"email": "owner@example.com", "code": right})
        self.assertEqual(r.status_code, 429)                     # even the right code is refused now

    def test_expired_code(self):
        self.request_code()
        with webapp.app.app_context():
            d = webapp.db(); d.run("UPDATE login_codes SET expires_ts = ?", (int(time.time()) - 1,)); d.commit()
        r = self.c.post("/verify", data={"email": "owner@example.com", "code": self.sent[-1][1]})
        self.assertIn("expired", r.get_data(as_text=True))

    def test_old_code_stops_working_when_new_one_sent(self):
        self.request_code()
        old = self.sent[-1][1]
        self.request_code()
        if old != self.sent[-1][1]:
            r = self.c.post("/verify", data={"email": "owner@example.com", "code": old})
            self.assertEqual(r.status_code, 400)

    def test_code_request_rate_limit(self):
        for _ in range(3):
            self.request_code()
        r = self.request_code()
        self.assertEqual(r.status_code, 429)
        self.assertEqual(len(self.sent), 3)

    def test_email_failure_shows_message(self):
        from mailer import MailError
        with mock.patch("app.send_login_code", side_effect=MailError("Email sending isn't set up")):
            r = self.c.post("/login", data={"email": "owner@example.com"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("Email sending isn&#39;t set up", r.get_data(as_text=True))

    def test_pages_need_login(self):
        for path in ("/dashboard", "/businesses", "/plans", "/account"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 302)
            self.assertIn("/login", r.headers["Location"])

    def test_csrf_blocks_forged_post(self):
        self.login()
        webapp.app.config["CSRF_DISABLED"] = False
        r = self.c.post("/businesses", data={"name": "X"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Page expired", r.get_data(as_text=True))

    def test_brevo_request_shape(self):
        import mailer
        with mock.patch("mailer.requests.post", return_value=FakeResp({"messageId": "1"}, 201)) as post:
            mailer.send_login_code("a@b.com", "123456")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["to"], [{"email": "a@b.com"}])
        self.assertIn("123456", body["subject"])
        self.assertEqual(post.call_args.kwargs["headers"]["api-key"], "test-brevo")


class TestPrivacy(Base):
    def test_users_cannot_see_each_others_data(self):
        self.login("a@example.com")
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        pid = int(r.request.path.split("/")[-1])
        other = webapp.app.test_client()
        self.login("b@example.com", other)
        self.assertEqual(other.get(f"/businesses/{bid}").status_code, 404)
        self.assertEqual(other.get(f"/plans/{pid}").status_code, 404)
        self.assertEqual(other.post(f"/businesses/{bid}/delete").status_code, 404)
        self.assertEqual(other.post(f"/plans/{pid}/posts/0", data={"caption": "hacked"}).status_code, 404)
        self.assertEqual(other.get(f"/saved/{pid}").status_code, 404)
        self.assertNotIn("Mavi", other.get("/dashboard").get_data(as_text=True))


class TestBusinesses(Base):
    def test_bad_input_rejected(self):
        self.login()
        r = self.c.post("/businesses", data={"name": "", "city": "I", "country_code": "TUR",
                                             "business_type": "café", "menu": "x" * 700,
                                             "tone": "angry", "language": "French"})
        self.assertEqual(r.status_code, 400)
        page = r.get_data(as_text=True)
        for msg in ["Business name is required", "City must be at least 2",
                    "Country code must be 2 letters", "at most 600 characters",
                    "Choose a tone", "Choose a caption language"]:
            self.assertIn(msg, page)

    def test_edit_business(self):
        self.login()
        bid = self.make_business()
        r = self.c.post(f"/businesses/{bid}/edit", data={
            "name": "Mavi Café Moda", "city": "Istanbul", "country_code": "TR", "business_type": "café",
            "menu": "salep", "offers": "free cookie", "tone": "fun", "language": "Turkish"},
            follow_redirects=True)
        page = r.get_data(as_text=True)
        self.assertIn("Mavi Café Moda", page)
        self.assertIn("captions in Turkish", page)


class TestPlans(Base):
    def setUp(self):
        super().setUp()
        self.login()

    def test_success_one_ai_call(self):
        bid = self.make_business()
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertEqual(post.call_count, 1)
        self.assertIn("Written by AI", page)
        self.assertIn("light rain", page)
        self.assertIn("source: Open-Meteo", page)
        self.assertEqual(page.count('class="card post'), 7)
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("2026-12-19: light rain, 4-9°C, rain 80%", prompt)
        dash = self.c.get("/dashboard").get_data(as_text=True)
        self.assertIn("0/7 saved", dash)                     # plan is in the dashboard history

    def test_weather_backup_used_when_open_meteo_down(self):
        OPEN_METEO_DOWN["on"] = True
        bid = self.make_business()
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertIn("MET Norway (backup)", page)
        self.assertIn("8.0 mm", page)        # 4 six-hour periods x 2 mm
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("2026-12-19: rain", prompt)
        self.assertIn("mm rain", prompt)

    def test_unknown_city_still_plans_honestly(self):
        bid = self.make_business(city="Xqzzy")
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertIn("was not found by the weather service", page)
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("unavailable: City 'Xqzzy' was not found", prompt)
        self.assertEqual(page.count('class="card post'), 7)

    def test_ai_timeout_falls_back_to_rules(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, requests.Timeout())
        page = r.get_data(as_text=True)
        self.assertIn("Built-in planner used", page)
        self.assertEqual(page.count('class="card post'), 7)
        self.assertIn("Cosy close-up of salep", page)      # warm item on the rainy day

    def test_bad_json_and_rate_limit_fall_back(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json(n=5)}])])
        self.assertIn("expected 7", r.get_data(as_text=True))
        r, _ = self.run_agent(bid, [FakeResp({"error": {}}, status=429)])
        self.assertIn("free AI quota is used up", r.get_data(as_text=True))

    def test_hourly_plan_limit(self):
        bid = self.make_business()
        with mock.patch.object(webapp, "PLANS_PER_HOUR", 1):
            self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
            r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        self.assertIn("which is the limit", r.get_data(as_text=True))
        post.assert_not_called()

    def make_plan(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        return int(r.request.path.split("/")[-1])

    def save(self, pid, idx, caption="My caption", **extra):
        data = {"caption": caption, "action": "save", "view": "full"}
        data.update(extra)
        return self.c.post(f"/plans/{pid}/posts/{idx}", data=data, headers={"X-Requested-With": "fetch"})

    def test_save_returns_saved_state_for_button(self):
        pid = self.make_plan()
        r = self.save(pid, 2, "My own caption")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"ok": True, "message": "Day 3 saved.", "saved": True,
                                        "posted": False, "saved_count": 1, "hidden": False,
                                        "hidden_count": 0})
        page = self.c.get(f"/plans/{pid}").get_data(as_text=True)
        self.assertIn("My own caption", page)
        self.assertIn("✓ Saved", page)                       # button shows Saved after reload too
        self.assertEqual(page.count("save-btn saved"), 1)           # exactly one button in Saved state
        self.assertEqual(page.count('class="card post'), 7)  # full plan still shows all 7

    def test_saved_plans_show_only_saved_posts(self):
        pid = self.make_plan()
        empty = self.c.get("/saved").get_data(as_text=True)
        self.assertIn("No saved posts yet", empty)          # generated but nothing saved yet
        self.save(pid, 1, "Keep me 1")
        self.save(pid, 4, "Keep me 4")
        lst = self.c.get("/saved").get_data(as_text=True)
        self.assertIn("Week of 2026-12-19 → 2026-12-25", lst)
        self.assertIn("2 saved posts", lst)
        view = self.c.get(f"/saved/{pid}").get_data(as_text=True)
        self.assertEqual(view.count('class="card post'), 2)
        self.assertIn("Keep me 1", view)
        self.assertIn("Keep me 4", view)
        self.assertNotIn("Caption 0", view)
        self.assertIn('name="posted"', view)                # Posted box only on the saved view
        self.assertNotIn('name="posted"', self.c.get(f"/plans/{pid}").get_data(as_text=True))
        self.assertIn("2/7 saved", self.c.get("/dashboard").get_data(as_text=True))

    def test_mark_posted_and_remove(self):
        pid = self.make_plan()
        self.save(pid, 1)
        r = self.save(pid, 1, "Edited", view="saved", posted="on")
        self.assertTrue(r.get_json()["posted"])
        self.assertIn("1 posted", self.c.get("/saved").get_data(as_text=True))
        r = self.c.post(f"/plans/{pid}/posts/1", data={"action": "unsave", "view": "saved"},
                        headers={"X-Requested-With": "fetch"})
        self.assertEqual(r.get_json()["saved"], False)
        self.assertEqual(r.get_json()["saved_count"], 0)
        self.assertIn("No saved posts yet", self.c.get("/saved").get_data(as_text=True))
        self.assertIn("Edited", self.c.get(f"/plans/{pid}").get_data(as_text=True))  # still in history

    def test_save_errors_and_no_js_fallback(self):
        pid = self.make_plan()
        r = self.save(pid, 2, "   ")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["message"], "Caption can't be empty.")
        r = self.c.post(f"/plans/{pid}/posts/2", data={"caption": "No JS", "action": "save"})
        self.assertEqual(r.status_code, 302)                 # plain form post still works
        self.assertEqual(self.c.post(f"/plans/{pid}/posts/9", data={"caption": "x"}).status_code, 404)


class TestRemovePosts(Base):
    def setUp(self):
        super().setUp()
        self.login()
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        self.pid = int(r.request.path.split("/")[-1])

    def post(self, idx, action, **extra):
        data = {"action": action, "caption": f"Caption {idx}", "view": "full"}
        data.update(extra)
        return self.c.post(f"/plans/{self.pid}/posts/{idx}", data=data, headers={"X-Requested-With": "fetch"})

    def test_remove_takes_post_out_of_plan_and_restore_brings_it_back(self):
        page = self.c.get(f"/plans/{self.pid}").get_data(as_text=True)
        self.assertEqual(page.count('value="hide"'), 7)           # Remove shows on every post
        self.post(1, "save")
        r = self.post(1, "hide")
        self.assertEqual(r.get_json()["hidden"], True)
        self.assertEqual(r.get_json()["saved_count"], 0)          # a removed post is no longer saved
        self.post(3, "hide")
        page = self.c.get(f"/plans/{self.pid}").get_data(as_text=True)
        self.assertEqual(page.count('class="card post'), 5)
        self.assertNotIn("Caption 1 ☕", page)
        self.assertIn('<span id="hidden-count">2</span> removed', page)
        self.assertIn("0/5 saved", self.c.get("/dashboard").get_data(as_text=True))
        self.c.post(f"/plans/{self.pid}/restore")
        page = self.c.get(f"/plans/{self.pid}").get_data(as_text=True)
        self.assertEqual(page.count('class="card post'), 7)
        self.assertIn('id="restore-form" hidden', page)

    def test_remove_on_saved_view_only_unsaves(self):
        self.post(2, "save")
        self.c.post(f"/plans/{self.pid}/posts/2", data={"action": "unsave", "view": "saved"},
                    headers={"X-Requested-With": "fetch"})
        page = self.c.get(f"/plans/{self.pid}").get_data(as_text=True)
        self.assertEqual(page.count('class="card post'), 7)       # still in the full plan


def fake_adk_modules(final_text, delay=0.0, call_tools=True, busy_models=()):
    """A small stand-in for google-adk so the agent path runs without the real package."""
    import asyncio
    import types as pytypes

    class Obj:
        def __init__(self, *a, **k):
            self.__dict__.update(k)

    class Agent(Obj):
        created = []

        def __init__(self, **k):
            super().__init__(**k)
            Agent.created.append(self)

    class Session:
        id = "s1"

    class InMemorySessionService:
        async def create_session(self, **k):
            return Session()

    class Event:
        def __init__(self, text):
            self.content = Obj(parts=[Obj(text=text, thought=False)])

        def is_final_response(self):
            return True

    class Runner:
        def __init__(self, agent, app_name, session_service):
            self.agent = agent

        async def run_async(self, user_id, session_id, new_message):
            if self.agent.model in busy_models:
                raise RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand.")
                yield  # makes this an async generator
            tools = {t.__name__: t for t in self.agent.tools}
            if call_tools:
                tools["get_weather_forecast"](city="Istanbul")
                tools["get_public_holidays"](country_code="TR", start_date="2026-12-19", days=7)
            if delay:
                await asyncio.sleep(delay)
            yield Event(final_text)

    mods = {}
    for name in ("google.adk", "google.adk.agents", "google.adk.runners", "google.adk.sessions",
                 "google.genai", "google.genai.types"):
        mods[name] = pytypes.ModuleType(name)
    mods["google.adk.agents"].Agent = Agent
    mods["google.adk.runners"].Runner = Runner
    mods["google.adk.sessions"].InMemorySessionService = InMemorySessionService
    t = mods["google.genai.types"]
    t.Content = t.Part = t.GenerateContentConfig = t.ThinkingConfig = Obj
    mods["google.genai"].types = t
    if "google" not in sys.modules:
        mods["google"] = pytypes.ModuleType("google")
    return mods, Agent


class TestADKAgent(Base):
    def setUp(self):
        super().setUp()
        os.environ["PLANNER_MODE"] = "adk"
        self.login()
        self.bid = self.make_business()

    def run_adk(self, mods):
        with mock.patch.dict(sys.modules, mods):
            return self.run_agent(self.bid, [])

    def test_agent_calls_both_tools_and_writes_plan(self):
        mods, Agent = fake_adk_modules(plan_json())
        r, post = self.run_adk(mods)
        page = r.get_data(as_text=True)
        self.assertIn("Written by an AI agent", page)
        self.assertEqual(page.count("called by the agent"), 2)
        self.assertIn("Google ADK agent: made 2 tool calls above", page)
        self.assertIn("light rain", page)                       # tool result shown
        self.assertEqual(page.count('class="card post'), 7)
        post.assert_not_called()                                # no direct Gemini call
        a = Agent.created[-1]
        self.assertEqual([t.__name__ for t in a.tools], ["get_weather_forecast", "get_public_holidays"])
        self.assertTrue(all(t.__doc__ for t in a.tools))       # docstrings become tool descriptions
        import inspect
        for t in a.tools:                                       # Gemini rejects default values
            self.assertTrue(all(p.default is inspect.Parameter.empty
                                for p in inspect.signature(t).parameters.values()))

    def test_agent_timeout_falls_back_with_real_data(self):
        os.environ["ADK_TIMEOUT"] = "0.2"
        try:
            mods, _ = fake_adk_modules(plan_json(), delay=2)
            r, _ = self.run_adk(mods)
        finally:
            os.environ.pop("ADK_TIMEOUT")
        page = r.get_data(as_text=True)
        self.assertIn("Built-in planner used", page)
        self.assertIn("did not finish in time", page)
        self.assertIn("Cosy close-up of salep", page)          # rules used the weather the agent fetched
        self.assertEqual(page.count("get_weather_forecast("), 1) # not fetched twice

    def test_agent_bad_output_falls_back(self):
        mods, _ = fake_adk_modules("sorry, no plan")
        r, _ = self.run_adk(mods)
        self.assertIn("Built-in planner used", r.get_data(as_text=True))

    def test_agent_without_tool_calls_fetches_data_for_fallback(self):
        mods, _ = fake_adk_modules("not json", call_tools=False)
        r, _ = self.run_adk(mods)
        page = r.get_data(as_text=True)
        self.assertIn("light rain", page)                       # app fetched the data itself

    def test_busy_model_retries_then_uses_backup_model(self):
        os.environ["GEMINI_FALLBACK_MODELS"] = "backup-flash"
        try:
            mods, Agent = fake_adk_modules(plan_json(), busy_models=("gemini-4-hydrogen",))
            with mock.patch("agent.time.sleep") as slept:
                r, _ = self.run_adk(mods)
        finally:
            os.environ.pop("GEMINI_FALLBACK_MODELS")
        page = r.get_data(as_text=True)
        self.assertIn("Written by an AI agent", page)
        self.assertEqual([a.model for a in Agent.created[-3:]],
                         ["gemini-4-hydrogen", "gemini-4-hydrogen", "backup-flash"])
        self.assertIn("Trying again with gemini-4-hydrogen", page)
        self.assertIn("Trying again with backup-flash", page)
        self.assertIn('adk_agent(model="backup-flash")', page)
        slept.assert_called_once_with(3)

    def test_busy_everywhere_falls_back_to_rules(self):
        mods, _ = fake_adk_modules(plan_json(), busy_models=("gemini-4-hydrogen",))
        with mock.patch("agent.time.sleep"):
            r, _ = self.run_adk(mods)
        page = r.get_data(as_text=True)
        self.assertIn("Built-in planner used", page)
        self.assertIn("high demand", page)
        self.assertIn("light rain", page)                    # app fetched the real data for the rules

    def test_adk_missing_uses_direct_pipeline(self):
        with mock.patch.dict(sys.modules, {"google.adk": None, "google.adk.agents": None}):
            r, post = self.run_agent(self.bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertIn("Google ADK is not available", page)
        self.assertIn("Written by AI", page)
        self.assertEqual(post.call_count, 1)


class TestAccount(Base):
    def test_rename_export_delete(self):
        self.login()
        bid = self.make_business()
        self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        self.c.post("/account/name", data={"display_name": "Camellia"})
        self.assertIn("Camellia", self.c.get("/account").get_data(as_text=True))
        data = json.loads(self.c.get("/account/export").get_data(as_text=True))
        self.assertEqual(data["account"]["email"], "owner@example.com")
        self.assertEqual(len(data["businesses"][0]["plans"][0]["posts"]), 7)
        r = self.c.post("/account/delete", data={"confirm_email": "wrong@example.com"}, follow_redirects=True)
        self.assertIn("type your email exactly", r.get_data(as_text=True))
        self.c.post("/account/delete", data={"confirm_email": "owner@example.com"})
        with webapp.app.app_context():
            d = webapp.db()
            for t in ("users", "businesses", "plans", "login_codes"):
                self.assertEqual(d.value(f"SELECT COUNT(*) AS n FROM {t}"), 0, t)
        self.assertEqual(self.c.get("/dashboard").status_code, 302)


class TestRules(unittest.TestCase):
    def test_rule_plan_uses_weather_holidays_offers(self):
        biz = {"name": "Mavi", "city": "Istanbul", "business_type": "café",
               "menu": "salep, iced latte", "offers": "2 for 1", "language": "English", "tone": "fun"}
        dates = ["2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03",
                 "2027-01-04", "2027-01-05", "2027-01-06"]
        weather = {"days": [{"date": d, "conditions": c, "max_c": t, "min_c": 1, "rain_chance_pct": p}
                            for d, c, t, p in zip(dates, ["rain", "clear sky", "clear sky", "overcast",
                                                          "clear sky", "clear sky", "clear sky"],
                                                  [8, 12, 30, 5, 15, 15, 15], [90, 0, 0, 0, 0, 0, 0])]}
        hol = {"holidays": [{"date": "2027-01-01", "name": "New Year's Day"}]}
        posts = agent.rule_plan(biz, dates, weather, hol)["posts"]
        self.assertIn("warm up", posts[0]["caption"])
        self.assertNotIn("iced", posts[0]["caption"])
        self.assertIn("New Year's Day", posts[1]["caption"])
        self.assertIn("iced latte", posts[2]["caption"])
        self.assertIn("Only 5°C", posts[3]["caption"])

    def test_holidays_cross_new_year(self):
        with mock.patch("tools.requests.get", side_effect=fake_get):
            res = tools.get_public_holidays("TR", "2026-12-28", 7)
        self.assertEqual([h["name"] for h in res["holidays"]], ["New Year's Day"])


class TestThinking(Base):
    def test_falls_back_if_model_rejects_thinking(self):
        self.login()
        bid = self.make_business()
        rejected = FakeResp({"error": {"message": "thinking_level is not supported"}}, status=400)
        r, post = self.run_agent(bid, [rejected, gemini_reply([{"text": plan_json()}])])
        self.assertIn("Written by AI", r.get_data(as_text=True))
        self.assertEqual(post.call_args_list[0].kwargs["json"]["generationConfig"]["thinkingConfig"],
                         {"thinkingLevel": "low"})
        self.assertNotIn("thinkingConfig", post.call_args_list[1].kwargs["json"]["generationConfig"])


class TestHealth(Base):
    def test_health(self):
        with mock.patch("agent.requests.post", return_value=gemini_reply([{"text": "OK"}])):
            data = self.c.get("/health?ai=1").get_json()
        self.assertTrue(data["ai_ok"])
        self.assertEqual(data["database"], "sqlite (temporary)")
        self.assertTrue(data["email_set"])


class TestPostgresSQL(unittest.TestCase):
    def test_placeholders_converted(self):
        import db
        with mock.patch.object(db, "IS_PG", True):
            self.assertEqual(db.DB._q("SELECT * FROM t WHERE a = ? AND b = ?"),
                             "SELECT * FROM t WHERE a = %s AND b = %s")

    def test_no_percent_signs_in_app_sql(self):
        # A literal % in SQL would break Postgres placeholders.
        with open(os.path.join(os.path.dirname(webapp.__file__), "app.py")) as f:
            src = f.read()
        for sql in re.findall(r'"""(.*?)"""', src, re.S):
            if "SELECT" in sql or "UPDATE" in sql or "INSERT" in sql:
                self.assertNotIn("%", sql)


if __name__ == "__main__":
    unittest.main()
