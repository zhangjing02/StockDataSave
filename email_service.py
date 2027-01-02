#!/usr/bin/env python3
"""Zero-dependency SMTP email OTP sender (Gmail App Password ready)."""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any, Dict

PURPOSE_LABELS: Dict[str, str] = {
    "register": "账户注册",
    "reset_password": "重置登录密码",
    "change_password": "修改账户密码",
}


def _smtp_settings() -> Dict[str, Any]:
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    host = os.environ.get("SMTP_HOST", "").strip() or ("smtp.gmail.com" if user else "")
    port_raw = os.environ.get("SMTP_PORT", "465").strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = 465
    sender = os.environ.get("SMTP_FROM", "").strip() or user
    use_tls_env = os.environ.get("SMTP_USE_TLS", "").strip().lower()
    if use_tls_env in ("1", "true", "yes"):
        use_tls = True
    elif use_tls_env in ("0", "false", "no"):
        use_tls = False
    else:
        use_tls = port == 465
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
        "use_ssl": use_tls,
    }


def is_email_configured() -> bool:
    cfg = _smtp_settings()
    return bool(cfg["host"] and cfg["user"] and cfg["password"])


def get_email_status() -> Dict[str, Any]:
    cfg = _smtp_settings()
    sender = cfg["sender"]
    masked = ""
    if sender and "@" in sender:
        local, dom = sender.split("@", 1)
        masked = f"{local[:2]}***@{dom}"
    return {
        "configured": is_email_configured(),
        "provider": "smtp" if is_email_configured() else "none",
        "host": cfg["host"] if is_email_configured() else "",
        "from_masked": masked,
    }


def send_otp_email(to_email: str, code: str, purpose: str, ttl_minutes: int = 10) -> Dict[str, Any]:
    cfg = _smtp_settings()
    if not (cfg["host"] and cfg["user"] and cfg["password"]):
        raise RuntimeError("邮箱发信服务尚未配置，请在 Cloud Run 添加 SMTP_USER 与 SMTP_PASS（Gmail 应用专用密码）")

    label = PURPOSE_LABELS.get(purpose, "身份验证")
    subject = f"[StockDataSave] {label}验证码：{code}"
    plain = (
        f"您好，\n\n"
        f"您正在进行 StockDataSave 量化平台的【{label}】操作。\n"
        f"本次邮箱验证码为：{code}\n\n"
        f"该验证码 {ttl_minutes} 分钟内有效，请勿泄露给他人。\n"
        f"如非本人操作，请忽略此邮件。\n"
    )
    html = (
        f"<div style=\"font-family:Arial,sans-serif;max-width:480px;padding:20px;"
        f"background:#0f172a;color:#f8fafc;border-radius:12px;border:1px solid #1e293b;\">"
        f"<h2 style=\"margin:0 0 12px;color:#00f5d4;font-size:18px;\">StockDataSave · {label}</h2>"
        f"<p style=\"color:#cbd5e1;font-size:14px;\">本次邮箱验证码为：</p>"
        f"<div style=\"font-size:30px;font-weight:700;letter-spacing:6px;color:#ffffff;"
        f"background:#1e293b;padding:14px 18px;border-radius:8px;text-align:center;margin:12px 0;\">{code}</div>"
        f"<p style=\"color:#94a3b8;font-size:12px;margin:12px 0 0;\">"
        f"有效期 {ttl_minutes} 分钟，仅限单次使用。如非本人操作，请忽略此邮件。</p></div>"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["sender"]
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    if cfg["use_ssl"]:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=15, context=context) as server:
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    else:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)

    return {"sent": True, "provider": "smtp", "to": to_email}
