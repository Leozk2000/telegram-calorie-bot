"""Behaviour tests for secret scrubbing and the webhook header.

These tests put a fake token, the fake Gemini key, or a bare line of the
fake service-account private key into the real error path. They fail if
redaction is removed.
"""

import logging
import sys
import threading
import traceback
from types import SimpleNamespace

import pytest
import requests

import main


def _private_key_body() -> str:
    for line in main.creds_dict["private_key"].splitlines():
        piece = line.strip()
        if piece and "PRIVATE KEY" not in piece:
            return piece
    raise AssertionError("configured private key has no body line")


def _leak_text() -> str:
    body = _private_key_body()
    return (
        f"HTTPSConnectionPool url /file/bot{main.TELEGRAM_TOKEN}/photos/file_1.jpg "
        f"?key={main.GEMINI_KEY} {body}"
    )


def _assert_secrets_absent(blob: str) -> None:
    body = _private_key_body()
    assert "BEGIN" not in body
    assert main.TELEGRAM_TOKEN not in blob
    assert main.TELEGRAM_TOKEN.split(":", 1)[1] not in blob
    assert main.GEMINI_KEY not in blob
    assert body not in blob


def _message() -> SimpleNamespace:
    return SimpleNamespace(
        from_user=SimpleNamespace(id=4242),
        chat=SimpleNamespace(id=4242),
        text="/total",
        content_type="text",
        photo=[SimpleNamespace(file_id="photo-file-id")],
    )


def _capture_replies(monkeypatch):
    replies = []

    def capture(message, text, **kwargs):
        replies.append(text)
        return SimpleNamespace()

    monkeypatch.setattr(main.bot, "reply_to", capture)
    return replies


@pytest.mark.parametrize(
    "handler_name",
    ["photo", "price", "delete", "refresh", "total", "graphdaily", "graphweekly"],
)
def test_handler_error_path_scrubs_secrets(handler_name, monkeypatch, capsys):
    leak = _leak_text()
    replies = _capture_replies(monkeypatch)
    message = _message()

    if handler_name == "photo":
        seen_urls = []

        def explode(url, timeout):
            seen_urls.append(url)
            raise requests.exceptions.ConnectionError(leak)

        monkeypatch.setattr(main.requests, "get", explode)
        monkeypatch.setattr(
            main.bot,
            "get_file",
            lambda file_id: SimpleNamespace(file_path="photos/file_1.jpg"),
        )
        main.handle_food_photo(message)
        friendly = main.PHOTO_ERROR_TEXT
        assert seen_urls
        assert all(main.TELEGRAM_TOKEN in url for url in seen_urls)
    elif handler_name == "price":
        message.text = "12.50"

        def update_cell(*args, **kwargs):
            raise RuntimeError(leak)

        monkeypatch.setattr(main, "sheet", SimpleNamespace(update_cell=update_cell))
        monkeypatch.setattr(main, "sheet_cache", [])
        main.handle_price_reply(message, 2)
        friendly = main.PRICE_ERROR_TEXT
    elif handler_name == "delete":
        message.text = "/delete"

        def delete_rows(row_number):
            raise RuntimeError(leak)

        monkeypatch.setattr(main, "sheet", SimpleNamespace(delete_rows=delete_rows))
        monkeypatch.setattr(
            main,
            "sheet_cache",
            [
                {
                    "Date": main.now_sgt().strftime("%Y-%m-%d %H:%M:%S"),
                    "Telegram_ID": "4242",
                    "Meal": "Rice",
                }
            ],
        )
        main.handle_delete_last_entry(message)
        friendly = main.DELETE_ERROR_TEXT
    elif handler_name == "refresh":
        def load_cache():
            raise RuntimeError(leak)

        monkeypatch.setattr(main, "load_cache", load_cache)
        main.handle_refresh_cache(message)
        friendly = main.REFRESH_ERROR_TEXT
    elif handler_name == "total":
        message.text = "/total"

        class Boom:
            def __iter__(self):
                raise RuntimeError(leak)

        monkeypatch.setattr(main, "sheet_cache", Boom())
        main.handle_daily_total(message)
        friendly = main.TOTAL_ERROR_TEXT
    elif handler_name == "graphdaily":
        message.text = "/graphdaily"

        class Boom:
            def __iter__(self):
                raise RuntimeError(leak)

        monkeypatch.setattr(main, "sheet_cache", Boom())
        main.handle_graph_daily(message)
        friendly = main.GRAPH_DAILY_ERROR_TEXT
    else:
        message.text = "/graphweekly"

        class Boom:
            def __iter__(self):
                raise RuntimeError(leak)

        monkeypatch.setattr(main, "sheet_cache", Boom())
        main.handle_graph_weekly(message)
        friendly = main.GRAPH_WEEKLY_ERROR_TEXT

    captured = capsys.readouterr()
    logs = captured.out + captured.err
    _assert_secrets_absent(logs)
    assert "[REDACTED]" in logs
    assert replies
    for text in replies:
        _assert_secrets_absent(text)
    assert replies[-1] == friendly


def test_sys_excepthook_scrubs_secrets(capsys):
    assert sys.excepthook is main._redacting_excepthook
    try:
        raise RuntimeError(_leak_text())
    except RuntimeError as exc:
        sys.excepthook(type(exc), exc, exc.__traceback__)
    err = capsys.readouterr().err
    _assert_secrets_absent(err)
    assert "RuntimeError" in err
    assert "[REDACTED]" in err


def test_threading_excepthook_scrubs_secrets(capsys):
    assert threading.excepthook is main._redacting_threading_excepthook
    try:
        raise RuntimeError(_leak_text())
    except RuntimeError as exc:
        threading.excepthook(
            threading.ExceptHookArgs(
                (type(exc), exc, exc.__traceback__, threading.current_thread())
            )
        )
    err = capsys.readouterr().err
    _assert_secrets_absent(err)
    assert "RuntimeError" in err
    assert "[REDACTED]" in err


def test_flask_exception_log_scrubs_secrets(caplog):
    leak = _leak_text()

    def boom():
        raise RuntimeError(leak)

    endpoint = "test_boom_secret"
    main.app.add_url_rule("/_test_boom", endpoint, boom, methods=["GET"])
    previous = main.app.config.get("PROPAGATE_EXCEPTIONS")
    main.app.config["PROPAGATE_EXCEPTIONS"] = False
    caplog.set_level(logging.ERROR)
    try:
        response = main.app.test_client().get("/_test_boom")
    finally:
        main.app.config["PROPAGATE_EXCEPTIONS"] = previous
    assert response.status_code == 500
    assert "Exception on" in caplog.text
    _assert_secrets_absent(caplog.text)
    assert "[REDACTED]" in caplog.text


def test_werkzeug_log_from_test_client_request_scrubs_key(caplog):
    key = main.GEMINI_KEY
    caplog.set_level(logging.INFO, logger="werkzeug")
    response = main.app.test_client().get("/", query_string={"key": key})
    assert response.status_code == 200
    full_path = response.request.full_path
    assert key in full_path
    # The dev server logs this line on the werkzeug logger. Use the path the
    # test client actually requested so the key is in that line.
    logging.getLogger("werkzeug").info(
        '%s - - [%s] "%s %s %s" %s %s',
        response.request.remote_addr or "127.0.0.1",
        "10/Dec/2026 00:00:00",
        response.request.method,
        full_path,
        response.request.environ.get("SERVER_PROTOCOL", "HTTP/1.1"),
        response.status_code,
        "-",
    )
    assert key not in caplog.text
    assert "[REDACTED]" in caplog.text
    assert "GET" in caplog.text


def test_webhook_rejects_missing_or_wrong_secret_and_accepts_the_right_one(monkeypatch):
    assert main.TELEGRAM_TOKEN not in main.WEBHOOK_PATH
    assert main.WEBHOOK_SECRET_TOKEN not in main.WEBHOOK_PATH
    processed = []
    monkeypatch.setattr(main.bot, "process_new_updates", lambda updates: processed.append(updates))
    client = main.app.test_client()
    path = main.WEBHOOK_PATH
    missing = client.post(path, json={"update_id": 1})
    wrong = client.post(
        path,
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret-value"},
    )
    right = client.post(
        path,
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": main.WEBHOOK_SECRET_TOKEN},
    )
    assert missing.status_code == 403
    assert wrong.status_code == 403
    assert right.status_code == 200
    assert len(processed) == 1


def test_set_webhook_registers_secret_after_env_checks(monkeypatch):
    calls = []

    def init_sheet():
        calls.append("sheet")

    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com/")
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(main, "init_sheet", init_sheet)
    monkeypatch.setattr(main, "load_cache", lambda: None)
    monkeypatch.setattr(main, "run_flask", lambda port: calls.append(("port", port)))
    monkeypatch.setattr(main.bot, "remove_webhook", lambda: calls.append("remove"))
    monkeypatch.setattr(main.bot, "set_my_commands", lambda commands: None)

    def set_webhook(url, secret_token=None, **kwargs):
        calls.append(("webhook", url, secret_token))
        return True

    monkeypatch.setattr(main.bot, "set_webhook", set_webhook)
    main.serve()
    assert calls[0] == "sheet"
    webhook = next(item for item in calls if isinstance(item, tuple) and item[0] == "webhook")
    assert webhook[1] == "https://example.onrender.com/webhook"
    assert main.TELEGRAM_TOKEN not in webhook[1]
    assert webhook[2] == main.WEBHOOK_SECRET_TOKEN
    assert ("port", 10000) in calls


def test_env_checks_run_before_sheet_io(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "init_sheet", lambda: calls.append("sheet"))
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    with pytest.raises(main.ConfigError, match="RENDER_EXTERNAL_URL"):
        main.serve()
    assert calls == []

    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com")
    monkeypatch.setenv("PORT", "nope-SECRETPORT9f3a")
    with pytest.raises(main.ConfigError, match="PORT") as excinfo:
        main.serve()
    assert "SECRETPORT9f3a" not in str(excinfo.value)
    assert calls == []


def test_webhook_secret_override_and_path_stays_plain(monkeypatch):
    path, secret = main.derive_webhook_credentials(
        main.TELEGRAM_TOKEN, override="override_secret_value_ok"
    )
    assert path == "/webhook"
    assert secret == "override_secret_value_ok"
    assert main.TELEGRAM_TOKEN not in path
    derived_path, derived_secret = main.derive_webhook_credentials(main.TELEGRAM_TOKEN, override="  ")
    assert derived_path == "/webhook"
    assert derived_secret != main.TELEGRAM_TOKEN
    assert main.TELEGRAM_TOKEN not in derived_secret


def test_invalid_google_creds_omits_the_value():
    sentinel = "SENTINEL_CREDS_BODY_9f3a"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_google_creds(sentinel)
    assert sentinel not in str(excinfo.value)
    assert "GOOGLE_CREDS" in str(excinfo.value)


def test_odd_token_is_accepted_without_echoing_it(capsys):
    sentinel = "not-a-botfather-token-SENTINEL9f3a"
    assert main.validate_telegram_token(sentinel) == sentinel
    assert sentinel not in capsys.readouterr().out


def test_odd_gemini_key_is_accepted_without_echoing_it(capsys):
    sentinel = "SENTINEL9f3a key with spaces"
    assert main.validate_gemini_key(sentinel) == sentinel
    assert "SENTINEL9f3a" not in capsys.readouterr().out


def test_missing_port_defaults_and_bad_port_omits_the_value():
    assert main.validate_port(None) == 10000
    assert main.validate_port("   ") == 10000
    sentinel = "port-SENTINEL9f3a"
    with pytest.raises(main.ConfigError) as excinfo:
        main.validate_port(sentinel)
    assert sentinel not in str(excinfo.value)
    assert "PORT" in str(excinfo.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("calorie-bot.onrender.com", "https://calorie-bot.onrender.com/webhook"),
        ("calorie-bot.onrender.com/", "https://calorie-bot.onrender.com/webhook"),
        ("https://calorie-bot.onrender.com/", "https://calorie-bot.onrender.com/webhook"),
        ("  calorie-bot.onrender.com/  ", "https://calorie-bot.onrender.com/webhook"),
        ("HTTPS://Example.Test", "https://Example.Test/webhook"),
        ("[2001:db8::1]:443", "https://[2001:db8::1]:443/webhook"),
        ("host:443", "https://host:443/webhook"),
        ("user@SENTINEL.example", None),
        (":SENTINEL@example.test", None),
        ("user:SENTINEL@example.test", None),
        ("javascript:SENTINEL", None),
        ("https:example.test", None),
        ("https:/host", None),
        ("host:abc", None),
        ("host:99999", None),
        ("bad host.example", None),
        ("https://h/path", None),
        ("?q", None),
        ("#f", None),
        ("//host", None),
        ("http://SENTINEL.example", None),
        ("https://SENTINEL.example:abc", None),
        ("https://bad\x01host.example", None),
    ],
)
def test_render_external_url_table(raw, expected, capsys):
    if expected is None:
        with pytest.raises(main.ConfigError) as excinfo:
            main.validate_render_external_url(raw)
        message = str(excinfo.value)
        rendered = "".join(traceback.format_exception(excinfo.type, excinfo.value, excinfo.tb))
        assert raw not in message
        assert raw not in rendered
        assert "SENTINEL" not in message
        assert "SENTINEL" not in rendered
        assert excinfo.value.__cause__ is None
    else:
        assert main.validate_render_external_url(raw) == expected
    captured = capsys.readouterr()
    assert "SENTINEL" not in captured.out
    assert "SENTINEL" not in captured.err


def test_webhook_registered_log_line_is_exact(monkeypatch, capsys):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "example.onrender.com/")
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(main, "init_sheet", lambda: None)
    monkeypatch.setattr(main, "load_cache", lambda: None)
    monkeypatch.setattr(main, "run_flask", lambda port: None)
    monkeypatch.setattr(main.bot, "remove_webhook", lambda: None)
    monkeypatch.setattr(main.bot, "set_my_commands", lambda commands: None)
    seen = {}

    def set_webhook(url, secret_token=None, **kwargs):
        seen["url"] = url
        return True

    monkeypatch.setattr(main.bot, "set_webhook", set_webhook)
    main.serve()
    assert seen["url"] == "https://example.onrender.com/webhook"
    assert "✅ Webhook registered at https://example.onrender.com/webhook" in capsys.readouterr().out.splitlines()


def test_bad_port_valueerror_does_not_reach_serve_output(monkeypatch, capsys):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://SENTINEL.example:abc")
    monkeypatch.setattr(main, "init_sheet", lambda: (_ for _ in ()).throw(AssertionError("network")))
    with pytest.raises(main.ConfigError) as excinfo:
        main.serve()
    rendered = "".join(traceback.format_exception(excinfo.type, excinfo.value, excinfo.tb))
    printed = f"❌ {excinfo.value}"
    assert excinfo.value.__cause__ is None
    assert "SENTINEL" not in printed
    assert "abc" not in printed
    assert "SENTINEL" not in rendered
    assert "could not be cast" not in rendered
    captured = capsys.readouterr()
    assert "SENTINEL" not in captured.out
    assert "SENTINEL" not in captured.err
    assert "abc" not in captured.out
    assert "abc" not in captured.err


def test_render_url_userinfo_is_rejected_before_io_and_not_printed(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(main, "init_sheet", lambda: calls.append("sheet"))
    monkeypatch.setattr(main, "load_cache", lambda: None)
    monkeypatch.setattr(main, "run_flask", lambda port: None)
    monkeypatch.setattr(main.bot, "remove_webhook", lambda: None)
    monkeypatch.setattr(main.bot, "set_webhook", lambda *args, **kwargs: True)
    monkeypatch.setattr(main.bot, "set_my_commands", lambda commands: None)
    monkeypatch.setenv(
        "RENDER_EXTERNAL_URL",
        "https://user:SENTINEL9f3aPASSWORD@example.test",
    )
    with pytest.raises(main.ConfigError) as excinfo:
        main.serve()
    assert calls == []
    assert "SENTINEL" not in str(excinfo.value)
    captured = capsys.readouterr()
    assert "SENTINEL" not in captured.out
    assert "SENTINEL" not in captured.err


def test_missing_env_names_the_variable(monkeypatch):
    monkeypatch.delenv("NOT_A_REAL_SECRET", raising=False)
    with pytest.raises(main.ConfigError) as excinfo:
        main.require_env("NOT_A_REAL_SECRET")
    message = str(excinfo.value)
    assert "NOT_A_REAL_SECRET" in message
    assert "missing" in message.lower() or "empty" in message.lower()


def test_bare_private_key_line_is_redacted_by_literal_match():
    body = _private_key_body()
    redacted = main.redact_secrets(f"parser said {body}")
    assert body not in redacted
    assert "[REDACTED]" in redacted
