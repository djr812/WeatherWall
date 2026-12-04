"""SMTP email helper for WeatherWall self-service password reset links."""

from __future__ import annotations

import argparse
import html
import os
import smtplib
import socket
import ssl
import sys
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

_ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(_ENV_PATH)

BRISBANE_TZ = ZoneInfo("Australia/Brisbane")
DEFAULT_PUBLIC_BASE_URL = "https://weather.djrogers.net.au"
DEFAULT_SMTP_TIMEOUT = 15


def _clean_header(value: str | None) -> str:
    """Strip CR/LF characters to prevent email header injection."""
    if not value:
        return ""
    return value.replace("\r", " ").replace("\n", " ").strip()


def _extract_email_addr(header_value: str | None) -> str:
    """Return bare email address from 'Display Name <addr@domain>' or 'addr@domain'."""
    _, addr = parseaddr(_clean_header(header_value))
    return addr.strip()


def _get_smtp_config() -> dict[str, str | int | bool]:
    host = _clean_header(os.getenv("HOME_SMTP_HOST", ""))
    port_raw = _clean_header(os.getenv("HOME_SMTP_PORT", "465"))
    try:
        port = int(port_raw)
    except ValueError:
        port = 465

    security_raw = _clean_header(os.getenv("HOME_SMTP_SECURITY", "auto")).lower()
    if security_raw not in ("auto", "ssl", "starttls", "none"):
        security_raw = "auto"
    if security_raw == "auto":
        security = "ssl" if port == 465 else "starttls"
    else:
        security = security_raw

    user = _clean_header(os.getenv("HOME_SMTP_USER", ""))
    password = os.getenv("HOME_SMTP_PASS", "")

    from_header = _clean_header(os.getenv("HOME_SMTP_FROM", "")) or user
    from_addr = _extract_email_addr(from_header) or _extract_email_addr(user)

    reply_to_raw = _clean_header(os.getenv("HOME_SMTP_REPLY_TO", ""))
    reply_to = reply_to_raw or from_addr

    envelope_from_raw = _clean_header(os.getenv("HOME_SMTP_ENVELOPE_FROM", ""))
    envelope_from = _extract_email_addr(envelope_from_raw) or from_addr

    timeout_raw = _clean_header(os.getenv("HOME_SMTP_TIMEOUT", str(DEFAULT_SMTP_TIMEOUT)))
    try:
        timeout = max(5, min(60, int(timeout_raw)))
    except ValueError:
        timeout = DEFAULT_SMTP_TIMEOUT

    public_base_url = _clean_header(
        os.getenv("HOME_PUBLIC_BASE_URL", DEFAULT_PUBLIC_BASE_URL)
    ).rstrip("/")

    configured = bool(host and port and from_addr and (not user or password))

    return {
        "configured": configured,
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "from_header": from_header,
        "from_addr": from_addr,
        "reply_to": reply_to,
        "envelope_from": envelope_from,
        "timeout": timeout,
        "public_base_url": public_base_url,
    }


def is_smtp_configured() -> bool:
    """Return True if minimum SMTP settings are present in the environment."""
    return bool(_get_smtp_config()["configured"])


def get_smtp_status() -> dict[str, str | int | bool]:
    """Return a non-secret summary of current SMTP settings for diagnostics."""
    cfg = _get_smtp_config()
    return {
        "configured": bool(cfg["configured"]),
        "host": str(cfg["host"]),
        "port": int(cfg["port"]),
        "security": str(cfg["security"]),
        "has_auth": bool(cfg["user"] and cfg["password"]),
        "from_header": str(cfg["from_header"]),
        "reply_to": str(cfg["reply_to"]),
        "envelope_from": str(cfg["envelope_from"]),
        "timeout_sec": int(cfg["timeout"]),
        "public_base_url": str(cfg["public_base_url"]),
    }


def send_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
) -> tuple[bool, str]:
    """Send a plain-text (and optional HTML) email via configured SMTP relay."""
    cfg = _get_smtp_config()
    if not cfg["configured"]:
        return False, "SMTP is not configured in .env (HOME_SMTP_HOST/USER/PASS/FROM)."

    recipient = _extract_email_addr(to_email)
    if not recipient or "@" not in recipient:
        return False, "Invalid recipient email address."

    from_header = str(cfg["from_header"])
    from_addr = str(cfg["from_addr"])
    reply_to = str(cfg["reply_to"])
    envelope_from = str(cfg["envelope_from"])
    sender_domain = from_addr.split("@", 1)[1] if "@" in from_addr else "djrogers.net.au"

    msg = EmailMessage()
    msg["Subject"] = _clean_header(subject)
    msg["From"] = from_header
    msg["To"] = recipient
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender_domain)
    msg["Auto-Submitted"] = "auto-generated"
    msg["X-Auto-Response-Suppress"] = "OOF, AutoReply"

    msg.set_content(text_body, subtype="plain", charset="utf-8")
    if html_body:
        msg.add_alternative(html_body, subtype="html", charset="utf-8")

    host = str(cfg["host"])
    port = int(cfg["port"])
    security = str(cfg["security"])
    timeout = int(cfg["timeout"])
    user = str(cfg["user"])
    password = str(cfg["password"])
    ssl_ctx = ssl.create_default_context()

    try:
        if security == "ssl":
            with smtplib.SMTP_SSL(
                host=host,
                port=port,
                timeout=timeout,
                context=ssl_ctx,
            ) as smtp:
                smtp.ehlo()
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg, from_addr=envelope_from, to_addrs=[recipient])
        elif security == "starttls":
            with smtplib.SMTP(host=host, port=port, timeout=timeout) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl_ctx)
                smtp.ehlo()
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg, from_addr=envelope_from, to_addrs=[recipient])
        else:
            with smtplib.SMTP(host=host, port=port, timeout=timeout) as smtp:
                smtp.ehlo()
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg, from_addr=envelope_from, to_addrs=[recipient])
        return True, f"Sent via {host}:{port} ({security}) from {from_addr}"
    except smtplib.SMTPAuthenticationError as exc:
        return False, f"SMTP authentication failed ({exc.smtp_code}): check HOME_SMTP_USER and HOME_SMTP_PASS."
    except smtplib.SMTPSenderRefused as exc:
        hint = ""
        if user and envelope_from.lower() != _extract_email_addr(user).lower():
            hint = f" Hint: set HOME_SMTP_ENVELOPE_FROM={_extract_email_addr(user)} in .env to keep the alias in From/Reply-To."
        detail = exc.smtp_error.decode("utf-8", errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        return False, f"SMTP sender rejected ({exc.smtp_code}: {detail}).{hint}"
    except smtplib.SMTPRecipientsRefused as exc:
        return False, f"SMTP recipient rejected: {exc.recipients}"
    except (smtplib.SMTPException, ssl.SSLError, socket.timeout, TimeoutError, OSError) as exc:
        return False, f"SMTP delivery error: {exc}"


def send_password_reset_email(
    to_email: str,
    username: str,
    reset_url: str,
    ttl_min: int = 30,
    requested_by: str = "self",
    requested_ip: str | None = None,
) -> tuple[bool, str]:
    """Send a WeatherWall single-use password reset link email."""
    cfg = _get_smtp_config()
    now_str = datetime.now(BRISBANE_TZ).strftime("%d %b %Y %H:%M AEST")
    initiated_line = (
        "An administrator generated a password reset link for your WeatherWall account."
        if requested_by != "self"
        else "A password reset was requested for your WeatherWall account."
    )
    ip_note = f"\nRequested IP: {requested_ip}" if requested_ip and requested_ip != "unknown" else ""

    subject = "WeatherWall Password Reset Link"
    text_body = (
        f"Hi {username},\n\n"
        f"{initiated_line}\n\n"
        f"Use the single-use link below to choose a new password (valid for {ttl_min} minutes):\n"
        f"{reset_url}\n\n"
        f"Time: {now_str}{ip_note}\n\n"
        f"If you did not request this reset, you can safely ignore this email — "
        f"your current password will remain unchanged.\n\n"
        f"— WeatherWall ({cfg['public_base_url']})\n"
    )

    safe_user = html.escape(username)
    safe_url = html.escape(reset_url, quote=True)
    safe_init = html.escape(initiated_line)
    safe_now = html.escape(now_str)
    safe_ip_row = (
        f"<p style='margin:4px 0 0;font-size:12px;color:#94a3b8;'>Requested IP: {html.escape(requested_ip)}</p>"
        if requested_ip and requested_ip != "unknown"
        else ""
    )
    safe_site = html.escape(str(cfg["public_base_url"]))

    html_body = f"""\
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>WeatherWall Password Reset</title>
</head>
<body style="margin:0;padding:24px;background-color:#0b1220;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#e2e8f0;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;margin:0 auto;background-color:#111c33;border:1px solid #243451;border-radius:12px;overflow:hidden;">
    <tr>
      <td style="padding:24px 28px;border-bottom:1px solid #243451;">
        <div style="font-size:13px;letter-spacing:0.08em;text-transform:uppercase;color:#38bdf8;font-weight:700;">WeatherWall Home</div>
        <h1 style="margin:6px 0 0;font-size:20px;line-height:1.3;color:#f8fafc;">Reset your password</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px 28px;font-size:15px;line-height:1.6;color:#cbd5e1;">
        <p style="margin:0 0 14px;">Hi <strong style="color:#f8fafc;">{safe_user}</strong>,</p>
        <p style="margin:0 0 20px;">{safe_init}</p>
        <p style="margin:0 0 22px;">
          <a href="{safe_url}" style="display:inline-block;padding:12px 22px;background-color:#0284c7;color:#ffffff;text-decoration:none;font-weight:600;border-radius:8px;">
            Reset Password
          </a>
        </p>
        <p style="margin:0 0 8px;font-size:13px;color:#94a3b8;">
          This single-use link expires in <strong style="color:#e2e8f0;">{int(ttl_min)} minutes</strong>.
          If the button does not work, copy and paste this URL into your browser:
        </p>
        <p style="margin:0 0 20px;padding:10px 12px;background-color:#0b1220;border:1px solid #1e293b;border-radius:6px;word-break:break-all;font-size:12px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:#7dd3fc;">
          {safe_url}
        </p>
        <p style="margin:0;font-size:13px;color:#94a3b8;">
          If you did not request this reset, you can safely ignore this email — your password has not been changed.
        </p>
      </td>
    </tr>
    <tr>
      <td style="padding:16px 28px;background-color:#0e172a;border-top:1px solid #243451;">
        <p style="margin:0;font-size:12px;color:#94a3b8;">Sent {safe_now} &bull; {safe_site}</p>
        {safe_ip_row}
      </td>
    </tr>
  </table>
</body>
</html>
"""
    return send_email(to_email=to_email, subject=subject, text_body=text_body, html_body=html_body)


def send_test_email(to_email: str, use_reset_template: bool = False) -> tuple[bool, str]:
    """Send a diagnostic test email (or sample reset template) via CLI."""
    cfg = _get_smtp_config()
    if use_reset_template:
        sample_url = f"{cfg['public_base_url']}/home/reset-password?token=TEST_TOKEN_DO_NOT_USE"
        return send_password_reset_email(
            to_email=to_email,
            username="dave",
            reset_url=sample_url,
            ttl_min=30,
            requested_by="admin",
            requested_ip="127.0.0.1",
        )

    now_str = datetime.now(BRISBANE_TZ).strftime("%Y-%m-%d %H:%M:%S AEST")
    subject = "WeatherWall SMTP Test"
    text_body = (
        f"WeatherWall SMTP relay test succeeded.\n\n"
        f"Time: {now_str}\n"
        f"SMTP Host: {cfg['host']}:{cfg['port']} ({cfg['security']})\n"
        f"From Header: {cfg['from_header']}\n"
        f"Reply-To: {cfg['reply_to']}\n"
        f"Envelope From: {cfg['envelope_from']}\n"
        f"Public URL: {cfg['public_base_url']}\n"
    )
    return send_email(to_email=to_email, subject=subject, text_body=text_body)


def _main() -> int:
    parser = argparse.ArgumentParser(description="WeatherWall SMTP helper & relay test CLI")
    parser.add_argument("--check-config", action="store_true", help="Show sanitized SMTP configuration")
    parser.add_argument("--test-email", metavar="RECIPIENT", help="Send a live test email to RECIPIENT")
    parser.add_argument(
        "--reset-preview",
        action="store_true",
        help="With --test-email, send the full HTML password-reset template preview",
    )
    args = parser.parse_args()

    if not args.check_config and not args.test_email:
        parser.print_help()
        return 1

    if args.check_config:
        status = get_smtp_status()
        for k, v in status.items():
            print(f"{k}: {v}")

    if args.test_email:
        ok, detail = send_test_email(args.test_email, use_reset_template=args.reset_preview)
        print(f"{'OK' if ok else 'FAILED'}: {detail}")
        return 0 if ok else 2

    return 0


if __name__ == "__main__":
    sys.exit(_main())