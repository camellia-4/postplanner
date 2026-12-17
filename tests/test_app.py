"""Automated tests. External services (Gemini, Open-Meteo, Nager.Date) are MOCKED
here, so these tests check the app's own logic, not the live APIs.

Run:  python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATABASE_PATH"] = tempfile.mktemp(suffix=".db")

import app as webapp  # noqa: E402
import tools  # noqa: E402

START = date(2026, 12, 19)
DAYS = [f"2026-12-{d}" for d in range(19, 26)]


class FakeResp:
    def __init__(self, data=None, status=200):
        self._data, self.status_code = data, status
        self.ok = 200 <= status < 300
        self.content = b"" if data is None else json.dumps(data).encode()

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            import requests
            raise requests.HTTPError(str(self.status_code))


def fake_get(url, params=None, timeout=None):
    """Mock of the two free APIs."""
    if "geocoding-api" in url:
        if params["name"].lower() == "xqzzy":
            return FakeResp({"generationtime_ms": 0.5})  # real API: no 'results' key
        return FakeResp({"results": [{"name": "Istanbul", "country": "Türkiye",
                                      "latitude": 41.01, "longitude": 28.95}]})
    if "api.open-meteo.com" in url:
        return FakeResp({"daily": {"time": DAYS, "weather_code": [61, 3, 0, 1, 63, 2, 0],
                                   "temperature_2m_max": [9.4, 11, 13, 12, 8, 10, 12],
                                   "temperature_2m_min": [4, 5, 6, 6, 3, 4, 5],
                                   "precipitation_probability_max": [80, 20, 0, 5, 90, 30, 0]}})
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


TOOL_CALLS = [{"functionCall": {"name": "get_weather_forecast", "args": {"city": "Istanbul"}}},
              {"functionCall": {"name": "get_public_holidays",
                                "args": {"country_code": "TR", "start_date": "2026-12-19", "days": 7}}}]


class Base(unittest.TestCase):
    def setUp(self):
        webapp.app.config["TESTING"] = True
        self.c = webapp.app.test_client()
        os.environ["GEMINI_API_KEY"] = "test-key"
        with webapp.app.app_context():
            db = webapp.get_db()
            db.execute("DELETE FROM plans"); db.execute("DELETE FROM businesses"); db.commit()

    def make_business(self, city="Istanbul"):
        r = self.c.post("/businesses", data={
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


class TestValidation(Base):
    def test_bad_input_rejected(self):
        r = self.c.post("/businesses", data={"name": "", "city": "I", "country_code": "TUR",
                                             "business_type": "café", "menu": "x" * 700,
                                             "tone": "angry", "language": "French"})
        self.assertEqual(r.status_code, 400)
        page = r.get_data(as_text=True)
        for msg in ["Business name is required", "City must be at least 2",
                    "Country code must be 2 letters", "at most 600 characters",
                    "Choose a tone", "Choose a caption language"]:
            self.assertIn(msg, page)

    def test_valid_business_saved(self):
        bid = self.make_business()
        page = self.c.get(f"/businesses/{bid}").get_data(as_text=True)
        self.assertIn("Mavi Café", page)
        self.assertIn("TR", page)  # country code upper-cased


class TestAgentFlow(Base):
    def test_success_data_fetched_then_one_ai_call(self):
        bid = self.make_business()
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(post.call_count, 1)                 # exactly one AI request
        self.assertIn("Written by AI", page)
        self.assertIn("3 steps", page)
        self.assertIn("light rain", page)                    # real weather shown
        self.assertIn("No public holidays in TR", page)
        self.assertEqual(page.count('class="card post'), 7)
        self.assertIn("#istanbulcafe", page)
        self.assertIn(">Reel<", page)
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("2026-12-19: light rain, 4-9°C, rain 80%", prompt)   # real data reaches the AI
        cfg = post.call_args.kwargs["json"]["generationConfig"]
        self.assertEqual(cfg["responseMimeType"], "application/json")
        with webapp.app.app_context():
            row = webapp.get_db().execute("SELECT source FROM plans").fetchone()
            self.assertEqual(row["source"], "ai")

    def test_failure_unknown_city_still_plans_honestly(self):
        bid = self.make_business(city="Xqzzy")
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertIn("was not found by the weather service", page)
        self.assertIn("badge bad", page)
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("unavailable: City 'Xqzzy' was not found", prompt)
        self.assertEqual(page.count('class="card post'), 7)

    def test_ai_timeout_falls_back_to_rules(self):
        import requests
        bid = self.make_business()
        r, _ = self.run_agent(bid, requests.Timeout())
        page = r.get_data(as_text=True)
        self.assertIn("Built-in planner used", page)
        self.assertIn("did not answer within 80 seconds", page)
        self.assertEqual(page.count('class="card post'), 7)
        self.assertIn("Cosy close-up", page)       # rainy-day rule used real forecast

    def test_bad_json_falls_back_to_rules(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json(n=5)}])])
        page = r.get_data(as_text=True)
        self.assertIn("Built-in planner used", page)
        self.assertIn("expected 7", page)

    def test_missing_key_falls_back(self):
        os.environ.pop("GEMINI_API_KEY")
        bid = self.make_business()
        r, post = self.run_agent(bid, [])
        self.assertIn("GEMINI_API_KEY is not set", r.get_data(as_text=True))
        post.assert_not_called()

    def test_rate_limit_falls_back(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [FakeResp({"error": {}}, status=429)])
        page = r.get_data(as_text=True)
        self.assertIn("free AI quota is used up", page)
        self.assertEqual(page.count('class="card post'), 7)


class TestRules(unittest.TestCase):
    def test_rule_plan_uses_weather_holidays_offers(self):
        import agent
        biz = {"name": "Mavi", "city": "Istanbul", "business_type": "café",
               "menu": "salep, iced latte", "offers": "2 for 1", "language": "English", "tone": "fun"}
        dates = ["2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03",
                 "2027-01-04", "2027-01-05", "2027-01-06"]
        weather = {"days": [{"date": d, "conditions": c, "max_c": t, "min_c": 1, "rain_chance_pct": p}
                            for d, c, t, p in zip(dates, ["rain", "clear sky", "clear sky", "overcast",
                                                          "clear sky", "clear sky", "clear sky"],
                                                  [8, 12, 30, 5, 15, 15, 15], [90, 0, 0, 0, 0, 0, 0])]}
        hol = {"holidays": [{"date": "2027-01-01", "name": "New Year's Day"}]}
        plan = agent.rule_plan(biz, dates, weather, hol)
        posts = plan["posts"]
        self.assertEqual(len(posts), 7)
        self.assertIn("warm up", posts[0]["caption"])          # rain
        self.assertNotIn("iced", posts[0]["caption"])          # no iced drink on a rainy day
        self.assertIn("iced latte", posts[2]["caption"])       # cold drink on the hot day
        self.assertIn("New Year's Day", posts[1]["caption"])   # holiday beats offer
        self.assertIn("Cool down", posts[2]["caption"])        # 30°C
        self.assertIn("Only 5°C", posts[3]["caption"])         # cold
        self.assertIn("New Year's Day", plan["summary"])
        no_weather = agent.rule_plan(biz, dates, {"error": "x"}, {"holidays": []})
        self.assertIn("unavailable", no_weather["summary"])
        self.assertIn("2 for 1", no_weather["posts"][1]["caption"])


class TestThinking(Base):
    def test_low_thinking_sent(self):
        import agent
        agent._thinking_supported = True
        bid = self.make_business()
        _, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        cfg = post.call_args_list[0].kwargs["json"]["generationConfig"]
        self.assertEqual(cfg["thinkingConfig"], {"thinkingLevel": "low"})

    def test_falls_back_if_model_rejects_thinking(self):
        import agent
        agent._thinking_supported = True
        bid = self.make_business()
        rejected = FakeResp({"error": {"message": "thinking_level is not supported"}}, status=400)
        rejected.text = "thinking_level is not supported"
        r, post = self.run_agent(bid, [rejected, gemini_reply([{"text": plan_json()}])])
        self.assertIn("Written by AI", r.get_data(as_text=True))
        self.assertNotIn("thinkingConfig", post.call_args_list[1].kwargs["json"]["generationConfig"])
        agent._thinking_supported = True


class TestHealth(Base):
    def test_health_ai_ping(self):
        with mock.patch("agent.requests.post", return_value=gemini_reply([{"text": "OK"}])):
            data = self.c.get("/health?ai=1").get_json()
        self.assertTrue(data["ai_ok"])
        self.assertEqual(data["reply"], "OK")


class TestEditing(Base):
    def test_edit_caption_and_mark_posted(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply([{"text": plan_json()}])])
        pid = int(r.request.path.split("/")[-1])
        self.c.post(f"/plans/{pid}/posts/2", data={"caption": "My own caption", "posted": "on"})
        page = self.c.get(f"/plans/{pid}").get_data(as_text=True)
        self.assertIn("My own caption", page)
        self.assertIn("card post done", page)
        r = self.c.post(f"/plans/{pid}/posts/2", data={"caption": "  "}, follow_redirects=True)
        self.assertIn("caption can&#39;t be empty", r.get_data(as_text=True))
        self.assertEqual(self.c.post(f"/plans/{pid}/posts/9", data={"caption": "x"}).status_code, 404)


class TestTools(unittest.TestCase):
    def test_holidays_cross_new_year(self):
        with mock.patch("tools.requests.get", side_effect=fake_get):
            res = tools.get_public_holidays("TR", "2026-12-28", 7)
        self.assertEqual([h["name"] for h in res["holidays"]], ["New Year's Day"])

    def test_holidays_bad_inputs(self):
        self.assertIn("error", tools.get_public_holidays("TUR", "2026-12-28"))
        self.assertIn("error", tools.get_public_holidays("TR", "28/12/2026"))

    def test_weather_timeout(self):
        import requests
        with mock.patch("tools.requests.get", side_effect=requests.Timeout):
            self.assertEqual(tools.get_weather_forecast("Istanbul"),
                             {"error": "The weather service timed out."})


if __name__ == "__main__":
    unittest.main()
