"""Sends the login code by email through Brevo's HTTPS API.

(Render's free plan blocks normal SMTP email ports, so we use an HTTPS API.)

Settings (environment variables):
  BREVO_API_KEY   - from Brevo > SMTP & API > API keys
  MAIL_FROM       - the sender email you verified in Brevo (e.g. your Gmail)
  MAIL_FROM_NAME  - optional, default "PostPlanner"
  DEV_SHOW_CODES  - local testing only: "1" shows the code on screen instead of emailing it
"""
import os

import requests


class MailError(Exception):
    pass


def email_configured() -> bool:
    return bool(os.environ.get("BREVO_API_KEY") and os.environ.get("MAIL_FROM"))


def send_login_code(to_email: str, code: str) -> None:
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    sender = os.environ.get("MAIL_FROM", "").strip()
    if not api_key or not sender:
        raise MailError("Email sending isn't set up on the server yet (BREVO_API_KEY / MAIL_FROM).")
    html = f"""
    <div style="font-family:Arial,sans-serif;max-width:420px;margin:auto;padding:24px;
                background:#FFF7F2;border-radius:12px;color:#2B1B17">
      <h2 style="color:#FF5A5F;margin:0 0 8px">PostPlanner</h2>
      <p>Your login code is:</p>
      <p style="font-size:32px;letter-spacing:8px;font-weight:bold;margin:12px 0">{code}</p>
      <p style="color:#8F7A72;font-size:13px">It expires in 10 minutes. If you didn't ask for it,
      you can ignore this email.</p>
    </div>"""
    try:
        r = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key, "accept": "application/json",
                     "content-type": "application/json"},
            json={
                "sender": {"name": os.environ.get("MAIL_FROM_NAME", "PostPlanner"), "email": sender},
                "to": [{"email": to_email}],
                "subject": f"Your PostPlanner code: {code}",
                "htmlContent": html,
                "textContent": f"Your PostPlanner login code is {code}. It expires in 10 minutes.",
            },
            timeout=15,
        )
    except requests.RequestException:
        raise MailError("Couldn't reach the email service. Try again in a moment.")
    if not r.ok:
        try:
            detail = str(r.json().get("message", ""))[:200]
        except ValueError:
            detail = ""
        print(f"[mailer] Brevo HTTP {r.status_code}: {detail}", flush=True)  # visible in Render logs
        if r.status_code in (401, 403):
            raise MailError("The email service refused the request"
                            + (f" (Brevo says: {detail})" if detail else "") + ". Check the Brevo settings.")
        raise MailError(f"The email service returned an error (HTTP {r.status_code}). Try again.")
