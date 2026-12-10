"""Safety checks: secrets stay out of chats and logs, and bad env fails closed."""

import logging
import os
from types import SimpleNamespace

import pytest
import requests

import main


def _secret_part(token: str) -> str:
    return token.split(":", 1)[1]


def test_photo_download_error_hides_token_from_chat_and_logs(capsys, monkeypatch):
    token = main.TELEGRAM_TOKEN
    secret = _secret_part(token)
    assert token == os.environ["TELEGRAM_TOKEN"]
    assert len(secret) >= 20

    seen_urls = []

    def explode(url, timeout):
        seen_urls.append(url)
        raise requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded "
            f"with url: /file/bot{token}/photos/file_1.jpg (Caused by NameResolutionError("
            "\"HTTPSConnection(host='api.telegram.org', port=443): Failed to resolve "
            "'api.telegram.org' ([Errno -2] Name or service not known)\"))"
        )

    monkeypatch.setattr(main.requests, "get", explode)

    replies = []

    def capture_reply(message, text, **kwargs):
        replies.append(text)

    monkeypatch.setattr(main.bot, "reply_to", capture_reply)
    monkeypatch.setattr(
        main.bot,
        "get_file",
        lambda file_id: SimpleNamespace(file_path="photos/file_1.jpg"),
    )

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=4242),
        photo=[SimpleNamespace(file_id="photo-file-id")],
        chat=SimpleNamespace(id=4242),
    )

    main.handle_food_photo(message)

    captured = capsys.readouterr()
    logs = captured.out + captured.err

    assert seen_urls, "download should have called requests.get"
    assert all(token in url for url in seen_urls)
    assert all(url.startswith("https://api.telegram.org/file/bot") for url in seen_urls)

    assert token not in logs
    assert secret not in logs
    assert main.GEMINI_KEY not in logs
    assert "Download attempt" in logs
    assert "Max retries exceeded" in logs
    assert "file_1.jpg" in logs
    assert "[REDACTED]" in logs
    assert "Execution crash" in logs

    assert replies
    for text in replies:
        assert token not in text
        assert secret not in text
        assert "Max retries" not in text
        assert "Reason" not in text
        assert "api.telegram.org" not in text
    assert replies[-1] == main.PHOTO_ERROR_TEXT


def test_werkzeug_access_log_redacts_webhook_token(caplog):
    token = main.TELEGRAM_TOKEN
    secret = _secret_part(token)
    caplog.set_level(logging.INFO, logger="werkzeug")
    logging.getLogger("werkzeug").info(
        '%s - - [%s] "%s" %s %s',
        "10.0.0.1",
        "10/Dec/2026 00:00:00",
        f"POST /webhook/{token} HTTP/1.1",
        200,
        "-",
    )
    assert token not in caplog.text
    assert secret not in caplog.text
    assert "POST" in caplog.text
    assert "[REDACTED]" in caplog.text


def test_invalid_google_creds_omits_the_value():
    sentinel = "SENTINEL_CREDS_BODY_9f3a"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_google_creds(sentinel)
    assert sentinel not in str(excinfo.value)
    assert "GOOGLE_CREDS" in str(excinfo.value)


def test_malformed_token_omits_the_value():
    sentinel = "sentinel-token-value-9f3a"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_telegram_token(sentinel)
    assert sentinel not in str(excinfo.value)
    assert "TELEGRAM_TOKEN" in str(excinfo.value)


def test_malformed_gemini_key_omits_the_value():
    sentinel = "SENTINEL9f3a key"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_gemini_key(sentinel)
    assert "SENTINEL9f3a" not in str(excinfo.value)


def test_malformed_port_omits_the_value():
    sentinel = "port-SENTINEL9f3a"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_port(sentinel)
    assert sentinel not in str(excinfo.value)
    assert "PORT" in str(excinfo.value)


def test_missing_port_and_render_url_fail_fast():
    with pytest.raises(main.ConfigError) as port_error:
        main.validate_port("   ")
    assert "PORT" in str(port_error.value)

    with pytest.raises(main.ConfigError) as url_error:
        main.validate_render_external_url(None)
    assert "RENDER_EXTERNAL_URL" in str(url_error.value)


def test_render_url_with_credentials_omits_the_value():
    sentinel = "SENTINEL9f3a-password"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_render_external_url(f"https://user:{sentinel}@example.onrender.com")
    assert sentinel not in str(excinfo.value)


def test_valid_port_and_render_url():
    assert main.validate_port("10000") == 10000
    assert (
        main.validate_render_external_url("https://calorie-bot.onrender.com")
        == "https://calorie-bot.onrender.com"
    )


def test_missing_env_names_the_variable(monkeypatch):
    monkeypatch.delenv("NOT_A_REAL_SECRET", raising=False)
    with pytest.raises(main.ConfigError) as excinfo:
        main.require_env("NOT_A_REAL_SECRET")
    message = str(excinfo.value)
    assert "NOT_A_REAL_SECRET" in message
    assert "missing" in message.lower() or "empty" in message.lower()
