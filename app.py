"""PostPlanner: a Flask web app with email-code accounts.

Data lives in Postgres when DATABASE_URL is set (online) or SQLite (local/tests).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   session, url_for)

from agent import generate_plan, ping
from db import DB, IS_PG, init_db
from mailer import MailError, email_configured, send_login_code

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or "dev-only-insecure-key"
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),  # https only when online
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

TONES = ["friendly", "fun", "elegant", "professional"]
LANGUAGES = ["English", "Turkish", "Arabic"]
LIMITS = {"name": (2, 60), "city": (2, 60), "business_type": (2, 40),
          "menu": (3, 600), "offers": (0, 300)}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")
CODE_TTL = 10 * 60          # login code lifetime, seconds
CODE_MAX_TRIES = 5          # wrong guesses allowed per code
CODES_PER_15_MIN = 3        # codes one email can request per 15 minutes
PLANS_PER_HOUR = int(os.environ.get("PLANS_PER_HOUR", "10"))


def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ------------------------------------------------------------------ database per request
def db() -> DB:
    if "db" not in g:
        g.db = DB()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        if exc is not None:
            conn.rollback()
        conn.close()


# ------------------------------------------------------------------ security helpers
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = db().one("SELECT * FROM users WHERE id = ?", (uid,))
        if g.user is None:
            session.clear()
    if request.method == "POST" and not app.config.get("CSRF_DISABLED"):
        sent = request.form.get("csrf_token", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            return render_template("message.html", title="Page expired",
                                   text="This form was open too long or came from somewhere else. "
                                        "Go back, reload the page and try again."), 400


@app.context_processor
def inject_user():
    return {"user": g.get("user")}


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.user is None:
            flash("Log in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapper


def hash_code(email, code):
    return hmac.new(app.secret_key.encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()


def safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") else None


# ------------------------------------------------------------------ public pages
@app.get("/")
def home():
    if g.user:
        return redirect(url_for("dashboard"))
    return render_template("landing.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("dashboard"))
    nxt = safe_next(request.values.get("next"))
    if request.method == "GET":
        return render_template("login.html", email="", next=nxt)

    email = (request.form.get("email") or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        flash("Enter a valid email address, like name@example.com.", "error")
        return render_template("login.html", email=email, next=nxt), 400

    d, t = db(), int(time.time())
    recent = d.value("SELECT COUNT(*) AS n FROM login_codes WHERE email = ? AND created_ts > ?",
                     (email, t - 15 * 60))
    if recent >= CODES_PER_15_MIN:
        flash("Too many codes requested for this email. Wait 15 minutes and try again.", "error")
        return render_template("login.html", email=email, next=nxt), 429

    code = f"{secrets.randbelow(1_000_000):06d}"
    d.run("UPDATE login_codes SET used = 1 WHERE email = ? AND used = 0", (email,))
    d.insert("INSERT INTO login_codes (email, code_hash, created_ts, expires_ts) VALUES (?,?,?,?)",
             (email, hash_code(email, code), t, t + CODE_TTL))

    dev_show = os.environ.get("DEV_SHOW_CODES") == "1" and not os.environ.get("RENDER")
    if dev_show and not email_configured():
        d.commit()
        flash(f"Local test mode: your code is {code}", "info")
    else:
        try:
            send_login_code(email, code)
        except MailError as exc:
            d.rollback()
            flash(str(exc), "error")
            return render_template("login.html", email=email, next=nxt), 502
        d.commit()
        flash(f"We sent a 6-digit code to {email}. Check your inbox (and spam folder).", "ok")
    return redirect(url_for("verify", email=email, next=nxt))


@app.route("/verify", methods=["GET", "POST"])
def verify():
    email = (request.values.get("email") or "").strip().lower()
    nxt = safe_next(request.values.get("next"))
    if not EMAIL_RE.match(email):
        return redirect(url_for("login"))
    if request.method == "GET":
        return render_template("verify.html", email=email, next=nxt)

    code = re.sub(r"\D", "", request.form.get("code") or "")
    d, t = db(), int(time.time())
    row = d.one("SELECT * FROM login_codes WHERE email = ? AND used = 0 ORDER BY id DESC LIMIT 1",
                (email,))

    def fail(msg, status=400):
        flash(msg, "error")
        return render_template("verify.html", email=email, next=nxt), status

    if row is None or row["expires_ts"] < t:
        return fail("This code has expired. Request a new one.")
    if row["attempts"] >= CODE_MAX_TRIES:
        return fail("Too many wrong tries. Request a new code.", 429)
    if len(code) != 6 or not hmac.compare_digest(row["code_hash"], hash_code(email, code)):
        d.run("UPDATE login_codes SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
        d.commit()
        left = CODE_MAX_TRIES - row["attempts"] - 1
        return fail(f"That code isn't right. {left} {'try' if left == 1 else 'tries'} left."
                    if left > 0 else "Too many wrong tries. Request a new code.")

    d.run("UPDATE login_codes SET used = 1 WHERE id = ?", (row["id"],))
    user = d.one("SELECT id FROM users WHERE email = ?", (email,))
    if user:
        uid = user["id"]
        d.run("UPDATE users SET last_login_at = ? WHERE id = ?", (now_text(), uid))
        first = False
    else:
        uid = d.insert("INSERT INTO users (email, display_name, created_at, last_login_at) VALUES (?,?,?,?)",
                       (email, email.split("@")[0][:40], now_text(), now_text()))
        first = True
    d.commit()
    session.clear()
    session.permanent = True
    session["uid"] = uid
    flash("Welcome to PostPlanner! Start by adding your business." if first else "Welcome back!", "ok")
    return redirect(nxt or (url_for("businesses") if first else url_for("dashboard")))


@app.post("/logout")
def logout():
    session.clear()
    flash("You're logged out.", "ok")
    return redirect(url_for("home"))


# ------------------------------------------------------------------ business helpers
def validate_business(form):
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


def user_businesses():
    return db().all("""
        SELECT b.*, (SELECT COUNT(*) FROM plans p WHERE p.business_id = b.id) AS plan_count
        FROM businesses b WHERE b.user_id = ? ORDER BY b.id DESC""", (g.user["id"],))


def load_business(bid):
    row = db().one("SELECT * FROM businesses WHERE id = ? AND user_id = ?", (bid, g.user["id"]))
    if row is None:
        abort(404)
    return row


def load_plan(pid):
    row = db().one("""SELECT p.*, b.name AS business_name, b.id AS bid FROM plans p
                      JOIN businesses b ON b.id = p.business_id
                      WHERE p.id = ? AND b.user_id = ?""", (pid, g.user["id"]))
    if row is None:
        abort(404)
    return row


def plan_summary_rows(where_sql, params, limit=None):
    sql = f"""SELECT p.id, p.created_at, p.summary, p.posts_json, p.source,
                     b.name AS business_name, b.id AS bid
              FROM plans p JOIN businesses b ON b.id = p.business_id
              WHERE {where_sql} ORDER BY p.id DESC"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = []
    for p in db().all(sql, params):
        posts = json.loads(p["posts_json"])
        saved = [x for x in posts if x.get("saved")]
        rows.append({"id": p["id"], "created_at": p["created_at"], "summary": p["summary"],
                     "source": p["source"], "business_name": p["business_name"], "bid": p["bid"],
                     "first": posts[0]["date"], "last": posts[-1]["date"],
                     "total": sum(1 for x in posts if not x.get("hidden")),
                     "saved": len(saved), "posted": sum(1 for x in saved if x.get("posted"))})
    return rows


# ------------------------------------------------------------------ signed-in pages
@app.get("/dashboard")
@login_required
def dashboard():
    bs = user_businesses()
    plans = plan_summary_rows("b.user_id = ?", (g.user["id"],))
    stats = {"businesses": len(bs), "plans": len(plans),
             "saved": sum(p["saved"] for p in plans), "posted": sum(p["posted"] for p in plans)}
    return render_template("dashboard.html", stats=stats, history=plans[:8],
                           more=len(plans) > 8, businesses=bs[:6])


@app.get("/businesses")
@login_required
def businesses():
    return render_template("businesses.html", businesses=user_businesses(), tones=TONES,
                           languages=LANGUAGES, form={})


@app.post("/businesses")
@login_required
def create_business():
    data, errors = validate_business(request.form)
    if errors:
        return render_template("businesses.html", businesses=user_businesses(), tones=TONES,
                               languages=LANGUAGES, form=data, errors=errors), 400
    d = db()
    bid = d.insert("""INSERT INTO businesses
        (user_id, name, city, country_code, business_type, menu, offers, tone, language, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (g.user["id"], data["name"], data["city"], data["country_code"], data["business_type"],
         data["menu"], data["offers"], data["tone"], data["language"], now_text()))
    d.commit()
    flash("Business saved. Now generate your first plan.", "ok")
    return redirect(url_for("business", bid=bid))


@app.get("/businesses/<int:bid>")
@login_required
def business(bid):
    b = load_business(bid)
    plans = plan_summary_rows("b.id = ? AND b.user_id = ?", (bid, g.user["id"]))
    return render_template("business.html", b=b, plans=plans, tones=TONES, languages=LANGUAGES,
                           form=b, errors=None)


@app.post("/businesses/<int:bid>/edit")
@login_required
def edit_business(bid):
    b = load_business(bid)
    data, errors = validate_business(request.form)
    if errors:
        plans = plan_summary_rows("b.id = ? AND b.user_id = ?", (bid, g.user["id"]))
        return render_template("business.html", b=b, plans=plans, tones=TONES, languages=LANGUAGES,
                               form=data, errors=errors, open_edit=True), 400
    d = db()
    d.run("""UPDATE businesses SET name=?, city=?, country_code=?, business_type=?, menu=?, offers=?,
             tone=?, language=? WHERE id = ? AND user_id = ?""",
          (data["name"], data["city"], data["country_code"], data["business_type"], data["menu"],
           data["offers"], data["tone"], data["language"], bid, g.user["id"]))
    d.commit()
    flash("Business updated.", "ok")
    return redirect(url_for("business", bid=bid))


@app.post("/businesses/<int:bid>/delete")
@login_required
def delete_business(bid):
    load_business(bid)
    d = db()
    d.run("DELETE FROM plans WHERE business_id = ?", (bid,))
    d.run("DELETE FROM businesses WHERE id = ? AND user_id = ?", (bid, g.user["id"]))
    d.commit()
    flash("Business deleted.", "ok")
    return redirect(url_for("businesses"))


@app.post("/businesses/<int:bid>/plans")
@login_required
def create_plan(bid):
    b = load_business(bid)
    d = db()
    recent = d.value("""SELECT COUNT(*) AS n FROM plans p JOIN businesses x ON x.id = p.business_id
                        WHERE x.user_id = ? AND p.created_ts > ?""",
                     (g.user["id"], int(time.time()) - 3600))
    if recent >= PLANS_PER_HOUR:
        flash(f"You've made {PLANS_PER_HOUR} plans in the last hour, which is the limit. "
              "Try again a bit later.", "error")
        return redirect(url_for("business", bid=bid))
    try:
        plan = generate_plan(b)
    except Exception:  # never show a stack trace to the user
        app.logger.exception("Unexpected planner failure")
        flash("Something unexpected went wrong while making the plan. Please try again.", "error")
        return redirect(url_for("business", bid=bid))
    pid = d.insert("""INSERT INTO plans (business_id, created_at, created_ts, summary, posts_json,
                      tool_log_json, source, ai_error) VALUES (?,?,?,?,?,?,?,?)""",
                   (bid, now_text(), int(time.time()), plan["summary"],
                    json.dumps(plan["posts"], ensure_ascii=False),
                    json.dumps(plan["tool_log"], ensure_ascii=False), plan["source"], plan["ai_error"]))
    d.commit()
    return redirect(url_for("plan_view", pid=pid))


@app.get("/plans")
@login_required
def plans():
    """Plan history: every plan ever generated, with all its posts."""
    return render_template("plans.html", plans=plan_summary_rows("b.user_id = ?", (g.user["id"],)))


@app.get("/plans/<int:pid>")
@login_required
def plan_view(pid):
    """The full plan (all 7 posts). Save the ones you like."""
    p = load_plan(pid)
    posts = json.loads(p["posts_json"])
    return render_template("plan.html", p=p, posts=posts, tool_log=json.loads(p["tool_log_json"]),
                           saved_count=sum(1 for x in posts if x.get("saved")),
                           hidden_count=sum(1 for x in posts if x.get("hidden")))


@app.post("/plans/<int:pid>/restore")
@login_required
def restore_posts(pid):
    """Bring back every post that was removed from this plan."""
    p = load_plan(pid)
    posts = json.loads(p["posts_json"])
    for x in posts:
        x["hidden"] = False
    d = db()
    d.run("UPDATE plans SET posts_json = ? WHERE id = ?", (json.dumps(posts, ensure_ascii=False), pid))
    d.commit()
    flash("Removed posts are back.", "ok")
    return redirect(url_for("plan_view", pid=pid))


@app.get("/saved")
@login_required
def saved():
    """Saved plans: only plans with at least one saved post, grouped by week."""
    rows = [r for r in plan_summary_rows("b.user_id = ?", (g.user["id"],)) if r["saved"]]
    weeks = {}
    for r in rows:
        weeks.setdefault((r["first"], r["last"]), []).append(r)
    groups = [{"first": k[0], "last": k[1], "plans": v}
              for k, v in sorted(weeks.items(), key=lambda kv: kv[0][0], reverse=True)]
    return render_template("saved.html", groups=groups)


@app.get("/saved/<int:pid>")
@login_required
def saved_view(pid):
    """One saved plan: shows only the posts that were saved."""
    p = load_plan(pid)
    posts = json.loads(p["posts_json"])
    items = [(i, x) for i, x in enumerate(posts) if x.get("saved")]
    return render_template("saved_plan.html", p=p, items=items, first=posts[0]["date"],
                           last=posts[-1]["date"])


def wants_json():
    return request.headers.get("X-Requested-With") == "fetch"


@app.post("/plans/<int:pid>/posts/<int:idx>")
@login_required
def update_post(pid, idx):
    """Save / update / remove one post. Answers JSON for the page's script, or redirects."""
    p = load_plan(pid)
    posts = json.loads(p["posts_json"])
    if not 0 <= idx < len(posts):
        abort(404)
    action = request.form.get("action", "save")
    view = request.form.get("view", "full")
    back = url_for("saved_view" if view == "saved" else "plan_view", pid=pid)

    def reply(ok, message, status=200):
        if wants_json():
            return jsonify(ok=ok, message=message, saved=bool(posts[idx].get("saved")),
                           posted=bool(posts[idx].get("posted")), hidden=bool(posts[idx].get("hidden")),
                           saved_count=sum(1 for x in posts if x.get("saved")),
                           hidden_count=sum(1 for x in posts if x.get("hidden"))), status
        flash(message, "ok" if ok else "error")
        return redirect(back + (f"#post-{idx}" if ok else ""))

    if action == "hide":  # "Remove" on the full plan: take a post you don't like out of the plan
        posts[idx].update(hidden=True, saved=False, posted=False)
        message = f"Day {idx + 1} removed from the plan."
    elif action == "unsave":  # "Remove" on the saved view: take it out of Saved plans only
        posts[idx]["saved"] = False
        posts[idx]["posted"] = False
        message = f"Day {idx + 1} removed from saved posts."
    else:
        caption = (request.form.get("caption") or "").strip()
        if not caption:
            return reply(False, "Caption can't be empty.", 400)
        if len(caption) > 2200:
            return reply(False, "Instagram captions are limited to 2200 characters.", 400)
        posts[idx]["caption"] = caption
        posts[idx]["saved"] = True
        posts[idx]["hidden"] = False
        if view == "saved":  # the Posted tick box lives on the saved view
            posts[idx]["posted"] = request.form.get("posted") == "on"
        message = f"Day {idx + 1} saved."
    d = db()
    d.run("UPDATE plans SET posts_json = ? WHERE id = ?", (json.dumps(posts, ensure_ascii=False), pid))
    d.commit()
    return reply(True, message)


@app.post("/plans/<int:pid>/delete")
@login_required
def delete_plan(pid):
    p = load_plan(pid)
    d = db()
    d.run("DELETE FROM plans WHERE id = ?", (pid,))
    d.commit()
    flash("Plan deleted.", "ok")
    return redirect(url_for("business", bid=p["bid"]))


# ------------------------------------------------------------------ account
@app.get("/account")
@login_required
def account():
    uid = g.user["id"]
    counts = {"businesses": db().value("SELECT COUNT(*) AS n FROM businesses WHERE user_id = ?", (uid,)),
              "plans": db().value("""SELECT COUNT(*) AS n FROM plans p JOIN businesses b
                                     ON b.id = p.business_id WHERE b.user_id = ?""", (uid,))}
    return render_template("account.html", counts=counts)


@app.post("/account/name")
@login_required
def update_name():
    name = (request.form.get("display_name") or "").strip()
    if not 1 <= len(name) <= 40:
        flash("Display name must be 1 to 40 characters.", "error")
    else:
        d = db()
        d.run("UPDATE users SET display_name = ? WHERE id = ?", (name, g.user["id"]))
        d.commit()
        flash("Name updated.", "ok")
    return redirect(url_for("account"))


@app.get("/account/export")
@login_required
def export_data():
    uid = g.user["id"]
    bs = db().all("SELECT * FROM businesses WHERE user_id = ? ORDER BY id", (uid,))
    for b in bs:
        b["plans"] = [{"created_at": p["created_at"], "summary": p["summary"], "source": p["source"],
                       "posts": json.loads(p["posts_json"])}
                      for p in db().all("SELECT * FROM plans WHERE business_id = ? ORDER BY id", (b["id"],))]
    out = {"exported_at": now_text(),
           "account": {k: g.user[k] for k in ("email", "display_name", "created_at")},
           "businesses": bs}
    return Response(json.dumps(out, ensure_ascii=False, indent=2), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=postplanner-data.json"})


@app.post("/account/delete")
@login_required
def delete_account():
    if (request.form.get("confirm_email") or "").strip().lower() != g.user["email"]:
        flash("To delete your account, type your email exactly.", "error")
        return redirect(url_for("account"))
    d, uid = db(), g.user["id"]
    d.run("DELETE FROM plans WHERE business_id IN (SELECT id FROM businesses WHERE user_id = ?)", (uid,))
    d.run("DELETE FROM businesses WHERE user_id = ?", (uid,))
    d.run("DELETE FROM login_codes WHERE email = ?", (g.user["email"],))
    d.run("DELETE FROM users WHERE id = ?", (uid,))
    d.commit()
    session.clear()
    flash("Your account and all its data were deleted.", "ok")
    return redirect(url_for("home"))


# ------------------------------------------------------------------ misc
@app.errorhandler(404)
def not_found(_e):
    return render_template("message.html", title="Not found",
                           text="That page doesn't exist, or it isn't yours."), 404


@app.get("/health")
def health():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen").strip()
    out = {"ok": True, "ai_key_set": bool(key), "model": model,
           "database": "postgres" if IS_PG else "sqlite (temporary)",
           "email_set": email_configured()}
    if request.args.get("ai") == "1" and key:
        out.update(ping(key, model))
    return out


init_db()

if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
