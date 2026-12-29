"""mail.send against a real mail server (the home server: Gmail): TLS by port or SMTP_SECURITY, login when SMTP_USER is
set, plain for mailpit. smtplib is replaced; no network. Run from the repo root:
    python -m pytest -q tests/test_mail_smtp.py        (needs backend/requirements.txt + pytest)
"""
import smtplib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import config, mail  # noqa: E402


class FakeSMTP:
    """Records what mail.send does with the connection."""
    opened: list["FakeSMTP"] = []
    fail_login = False

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls = host, port, []
        self.kind = "plain"
        FakeSMTP.opened.append(self)

    def starttls(self):
        self.calls.append("starttls")

    def login(self, user, password):
        if FakeSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.calls.append(("send", msg["To"]))

    def close(self):
        self.calls.append("close")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeSSL(FakeSMTP):
    def __init__(self, host, port, timeout=None):
        super().__init__(host, port, timeout)
        self.kind = "ssl"


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.opened, FakeSMTP.fail_login = [], False
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSSL)
    monkeypatch.setattr(config, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(config, "SMTP_USER", "")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "")
    monkeypatch.setattr(config, "SMTP_SECURITY", "")
    return monkeypatch


def sent(port, smtp, **cfg):
    smtp.setattr(config, "SMTP_PORT", port)
    for k, v in cfg.items():
        smtp.setattr(config, k, v)
    status = mail.send("lan@example.com", "Invite", "Hello")
    [conn] = FakeSMTP.opened
    return status, conn


def test_mailpit_is_plain_and_anonymous(smtp):
    status, conn = sent(1025, smtp)
    assert status == "sent" and conn.kind == "plain"
    assert conn.calls == [("send", "lan@example.com"), "close"]


def test_port_587_starts_tls_then_logs_in(smtp):
    status, conn = sent(587, smtp, SMTP_USER="hr@example.com", SMTP_PASSWORD="app-pass")
    assert status == "sent" and conn.kind == "plain"
    assert conn.calls == ["starttls", ("login", "hr@example.com", "app-pass"), ("send", "lan@example.com"), "close"]


def test_port_465_is_ssl_from_the_start(smtp):
    status, conn = sent(465, smtp, SMTP_USER="hr@example.com", SMTP_PASSWORD="app-pass")
    assert conn.kind == "ssl" and "starttls" not in conn.calls
    assert ("login", "hr@example.com", "app-pass") in conn.calls


def test_smtp_security_overrides_the_port(smtp):
    _, conn = sent(2525, smtp, SMTP_SECURITY="starttls")
    assert conn.calls[0] == "starttls"


def test_a_failed_login_is_a_failed_status_and_closes_the_connection(smtp):
    FakeSMTP.fail_login = True
    status, conn = sent(587, smtp, SMTP_USER="hr@example.com", SMTP_PASSWORD="wrong")
    assert status.startswith("failed:") and "535" in status
    assert conn.calls[-1] == "close" and not any(c[0] == "send" for c in conn.calls if isinstance(c, tuple))
