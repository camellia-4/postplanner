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
    def test_success_two_tools_called_and_plan_saved(self):
        bid = self.make_business()
        r, post = self.run_agent(bid, [gemini_reply(TOOL_CALLS), gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("2 tool calls", page)
        self.assertIn("get_weather_forecast", page)
        self.assertIn("light rain", page)          # real weather data shown
        self.assertIn("No public holidays in TR", page)
        self.assertEqual(page.count('class="card post'), 7)
        self.assertIn("#istanbulcafe", page)       # hashtag normalised
        self.assertIn(">Reel<", page)              # format normalised
        # Second Gemini call must carry the tool results back to the model.
        sent = post.call_args_list[1].kwargs["json"]["contents"]
        self.assertIn("functionResponse", json.dumps(sent))
        with webapp.app.app_context():
            self.assertEqual(webapp.get_db().execute("SELECT COUNT(*) FROM plans").fetchone()[0], 1)

    def test_failure_unknown_city_still_plans_honestly(self):
        bid = self.make_business(city="Xqzzy")
        calls = [{"functionCall": {"name": "get_weather_forecast", "args": {"city": "Xqzzy"}}},
                 TOOL_CALLS[1]]
        r, _ = self.run_agent(bid, [gemini_reply(calls), gemini_reply([{"text": plan_json()}])])
        page = r.get_data(as_text=True)
        self.assertIn("was not found by the weather service", page)
        self.assertIn("badge bad", page)
        self.assertEqual(page.count('class="card post'), 7)

    def test_reminds_model_when_it_skips_tools(self):
        bid = self.make_business()
        r, post = self.run_agent(bid, [gemini_reply([{"text": plan_json()}]),
                                       gemini_reply(TOOL_CALLS),
                                       gemini_reply([{"text": plan_json()}])])
        self.assertEqual(post.call_count, 3)
        self.assertIn("2 tool calls", r.get_data(as_text=True))

    def test_bad_json_twice_gives_clear_error(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply(TOOL_CALLS), gemini_reply([{"text": "not json"}]),
                                    gemini_reply([{"text": plan_json(n=5)}])])
        self.assertIn("not in the expected format", r.get_data(as_text=True))

    def test_missing_key(self):
        os.environ.pop("GEMINI_API_KEY")
        bid = self.make_business()
        r, post = self.run_agent(bid, [])
        self.assertIn("GEMINI_API_KEY is not set", r.get_data(as_text=True))
        post.assert_not_called()

    def test_rate_limit(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [FakeResp({"error": {}}, status=429)])
        self.assertIn("free AI quota is used up", r.get_data(as_text=True))


class TestEditing(Base):
    def test_edit_caption_and_mark_posted(self):
        bid = self.make_business()
        r, _ = self.run_agent(bid, [gemini_reply(TOOL_CALLS), gemini_reply([{"text": plan_json()}])])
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
