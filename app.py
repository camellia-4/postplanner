"""PostPlanner: a Flask web app. It stores businesses and plans in SQLite."""
import json
import os
import re
import sqlite3
from datetime import datetime, timezone

from flask import Flask, abort, flash, g, redirect, render_template, request, url_for

from agent import generate_plan, ping

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", os.urandom(24))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(os.path.dirname(__file__), "planner.db"))

TONES = ["friendly", "fun", "elegant", "professional"]
LANGUAGES = ["English", "Turkish", "Arabic"]
LIMITS = {"name": (2, 60), "city": (2, 60), "business_type": (2, 40),
          "menu": (3, 600), "offers": (0, 300)}


# ---------- database ----------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS businesses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, city TEXT NOT NULL, country_code TEXT NOT NULL,
        business_type TEXT NOT NULL, menu TEXT NOT NULL, offers TEXT,
        tone TEXT NOT NULL, language TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL, summary TEXT,
        posts_json TEXT NOT NULL, tool_log_json TEXT NOT NULL);
    """)
    for col in ("source TEXT DEFAULT 'ai'", "ai_error TEXT"):  # upgrade older databases
        try:
            db.execute(f"ALTER TABLE plans ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    db.commit()
    db.close()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------- validation ----------
def validate_business(form) -> tuple[dict, list[str]]:
    data = {k: (form.get(k) or "").strip() for k in
            ("name", "city", "country_code", "business_type", "menu", "offers", "tone", "language")}
    errors = []
    labels = {"name": "Business name", "city": "City", "business_type": "Business type",
              "menu": "Menu highlights", "offers": "Current offers"}
    for field, (lo, hi) in LIMITS.items():
        n = len(data[field])
        if n < lo:
            errors.append(f"{labels[field]} is required." if n == 0
                          else f"{labels[field]} must be at least {lo} characters.")
        elif n > hi:
            errors.append(f"{labels[field]} must be at most {hi} characters (now {n}).")
    data["country_code"] = data["country_code"].upper()
    if not re.fullmatch(r"[A-Z]{2}", data["country_code"]):
        errors.append("Country code must be 2 letters, e.g. TR, US, DE.")
    if data["tone"] not in TONES:
        errors.append("Choose a tone from the list.")
    if data["language"] not in LANGUAGES:
        errors.append("Choose a caption language from the list.")
    return data, errors


# ---------- routes ----------
def list_businesses():
    return get_db().execute("""
        SELECT b.*, COUNT(p.id) AS plan_count FROM businesses b
        LEFT JOIN plans p ON p.business_id = b.id
        GROUP BY b.id ORDER BY b.id DESC""").fetchall()


@app.route("/")
def index():
    return render_template("index.html", businesses=list_businesses(), tones=TONES,
                           languages=LANGUAGES, form={})


@app.post("/businesses")
def create_business():
    data, errors = validate_business(request.form)
    if errors:
        return render_template("index.html", businesses=list_businesses(), tones=TONES,
                               languages=LANGUAGES, form=data, errors=errors), 400
    db = get_db()
    cur = db.execute("""INSERT INTO businesses
        (name, city, country_code, business_type, menu, offers, tone, language, created_at)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (data["name"], data["city"], data["country_code"], data["business_type"],
         data["menu"], data["offers"], data["tone"], data["language"], now()))
    db.commit()
    flash("Business saved. Now generate your first plan.", "ok")
    return redirect(url_for("business", bid=cur.lastrowid))


def load_business(bid):
    row = get_db().execute("SELECT * FROM businesses WHERE id = ?", (bid,)).fetchone()
    if row is None:
        abort(404)
    return row


@app.get("/businesses/<int:bid>")
def business(bid):
    b = load_business(bid)
    plans = get_db().execute(
        "SELECT id, created_at, summary, posts_json, source FROM plans WHERE business_id = ? ORDER BY id DESC",
        (bid,)).fetchall()
    plan_rows = []
    for p in plans:
        posts = json.loads(p["posts_json"])
        plan_rows.append({"id": p["id"], "source": p["source"], "created_at": p["created_at"], "summary": p["summary"],
                          "first": posts[0]["date"], "last": posts[-1]["date"],
                          "posted": sum(1 for x in posts if x.get("posted"))})
    return render_template("business.html", b=b, plans=plan_rows)


@app.post("/businesses/<int:bid>/delete")
def delete_business(bid):
    load_business(bid)
    db = get_db()
    db.execute("DELETE FROM businesses WHERE id = ?", (bid,))
    db.commit()
    flash("Business deleted.", "ok")
    return redirect(url_for("index"))


@app.post("/businesses/<int:bid>/plans")
def create_plan(bid):
    b = dict(load_business(bid))
    try:
        plan = generate_plan(b)
    except Exception:  # never show a stack trace to the user
        app.logger.exception("Unexpected agent failure")
        flash("Something unexpected went wrong while making the plan. Please try again.", "error")
        return redirect(url_for("business", bid=bid))
    db = get_db()
    cur = db.execute(
        "INSERT INTO plans (business_id, created_at, summary, posts_json, tool_log_json, source, ai_error)"
        " VALUES (?,?,?,?,?,?,?)",
        (bid, now(), plan["summary"], json.dumps(plan["posts"], ensure_ascii=False),
         json.dumps(plan["tool_log"], ensure_ascii=False), plan["source"], plan["ai_error"]))
    db.commit()
    return redirect(url_for("plan_view", pid=cur.lastrowid))


def load_plan(pid):
    row = get_db().execute(
        "SELECT p.*, b.name AS business_name, b.id AS bid FROM plans p "
        "JOIN businesses b ON b.id = p.business_id WHERE p.id = ?", (pid,)).fetchone()
    if row is None:
        abort(404)
    return row


@app.get("/plans/<int:pid>")
def plan_view(pid):
    p = load_plan(pid)
    return render_template("plan.html", p=p, posts=json.loads(p["posts_json"]),
                           tool_log=json.loads(p["tool_log_json"]))


@app.post("/plans/<int:pid>/posts/<int:idx>")
def update_post(pid, idx):
    p = load_plan(pid)
    posts = json.loads(p["posts_json"])
    if not 0 <= idx < len(posts):
        abort(404)
    caption = (request.form.get("caption") or "").strip()
    if not caption:
        flash(f"Day {idx + 1}: caption can't be empty.", "error")
    elif len(caption) > 2200:
        flash(f"Day {idx + 1}: Instagram captions are limited to 2200 characters.", "error")
    else:
        posts[idx]["caption"] = caption
        posts[idx]["posted"] = request.form.get("posted") == "on"
        db = get_db()
        db.execute("UPDATE plans SET posts_json = ? WHERE id = ?",
                   (json.dumps(posts, ensure_ascii=False), pid))
        db.commit()
        flash(f"Day {idx + 1} saved.", "ok")
    return redirect(url_for("plan_view", pid=pid) + f"#post-{idx}")


@app.post("/plans/<int:pid>/delete")
def delete_plan(pid):
    p = load_plan(pid)
    db = get_db()
    db.execute("DELETE FROM plans WHERE id = ?", (pid,))
    db.commit()
    flash("Plan deleted.", "ok")
    return redirect(url_for("business", bid=p["bid"]))


@app.errorhandler(404)
def not_found(_e):
    return render_template("message.html", title="Not found",
                           text="That page doesn't exist (it may have been deleted)."), 404


@app.get("/health")
def health():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()
    out = {"ok": True, "ai_key_set": bool(key), "model": model}
    if request.args.get("ai") == "1" and key:  # /health?ai=1 runs a tiny AI speed test
        out.update(ping(key, model))
    return out


init_db()

if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
