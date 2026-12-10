from __future__ import annotations

import argparse
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.security import issue_scoped_token


def build_link() -> str:
    if not settings.public_base_url:
        raise RuntimeError("PUBLIC_BASE_URL 未配置，无法生成完整的登录链接。")
    ticket = issue_scoped_token("login", settings.download_secret, settings.login_ticket_ttl_seconds)
    if not ticket:
        raise RuntimeError("DOWNLOAD_SECRET / ACCESS_TOKEN 未配置，无法签发登录票据。")
    return f"{settings.public_base_url}/#access={ticket}"


def build_message(link: str) -> EmailMessage:
    minutes = max(1, settings.login_ticket_ttl_seconds // 60)
    message = EmailMessage()
    message["Subject"] = "靠谱的不靠谱工坊 登录链接"
    message["From"] = settings.smtp_from
    message["To"] = settings.access_email_to
    message.set_content(
        "\n".join(
            [
                "这是靠谱的不靠谱工坊 的临时登录链接。",
                "",
                link,
                "",
                f"链接 {minutes} 分钟内有效，只能使用一次。",
                "如果这不是你本人的操作，请忽略本邮件。",
                "",
                "— 靠谱的不靠谱工坊",
            ]
        )
    )
    return message


def send(message: EmailMessage) -> None:
    if not settings.smtp_host or not settings.smtp_user or not settings.smtp_password:
        raise RuntimeError("SMTP_HOST / SMTP_USER / SMTP_PASSWORD 未配置。")
    if settings.smtp_ssl:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context) as server:
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
        return
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
        server.ehlo()
        if settings.smtp_starttls:
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
        server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(message)


def main() -> int:
    parser = argparse.ArgumentParser(description="发送靠谱的不靠谱工坊 一次性登录链接")
    parser.add_argument("--dry-run", action="store_true", help="只打印链接，不连接 SMTP")
    args = parser.parse_args()

    if not settings.access_email_to:
        print("ACCESS_EMAIL_TO 未配置。", file=sys.stderr)
        return 2
    try:
        link = build_link()
        if args.dry_run:
            print(link)
            return 0
        send(build_message(link))
    except Exception as exc:  # noqa: BLE001
        print(f"发送失败：{exc}", file=sys.stderr)
        return 1
    print("登录链接已发送。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())