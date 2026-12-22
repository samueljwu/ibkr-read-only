"""Sync failures remain visible in local logs even without a console."""

import logging
from shutil import copyfile
from types import SimpleNamespace

import pytest

from app.flex.flex_import import FlexEnvironmentError, FlexServiceError, FlexValidationError
from app.storage.database import Database
from app.ui import MainWindow
from scripts import sync_analytics, sync_cash, sync_trades


@pytest.mark.parametrize("module,runner,source,log_name", [
    (sync_trades, "run_flex_sync", "flex", "sync-trades"),
    (sync_analytics, "run_analytics_flex_sync", "analytics", "sync-analytics"),
    (sync_cash, "run_cash_flex_sync", "cash", "sync-cash"),
])
def test_tls_failure_message_matches_across_sync_workers(
        tmp_path, monkeypatch, capsys, module, runner, source, log_name):
    message = "IBKR Flex TLS certificate verification failed. Check this Python installation's certificates."

    def fail(*_args, **_kwargs):
        raise FlexEnvironmentError(message)

    monkeypatch.setattr(module, runner, fail)
    path = tmp_path / "portfolio.sqlite3"
    assert module.main(path) == 1
    db = Database(path)
    try:
        assert db.metadata(f"ibkr_{source}_sync_status") == "failed"
        assert db.metadata(f"ibkr_{source}_sync_error") == message
        assert message in capsys.readouterr().err
        assert message in (tmp_path / "logs" / f"{log_name}.log").read_text()
    finally:
        db.conn.close()




@pytest.mark.parametrize("module,runner,source", [
    (sync_analytics, "run_analytics_flex_sync", "analytics"),
    (sync_cash, "run_cash_flex_sync", "cash"),
])
@pytest.mark.parametrize("kind", ["service", "unexpected", "validation"])
def test_worker_persists_only_safe_error_context(tmp_path, monkeypatch, capsys, module, runner, source, kind):
    token = "synthetic-credential"
    untrusted = f"https://example.invalid/?t={token}&private=other"
    error = (FlexServiceError(1025, untrusted, "GetStatement") if kind == "service" else
             RuntimeError(untrusted) if kind == "unexpected" else
             FlexValidationError("Cash Flex query needs a USD Cash Report row"))

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(module, runner, fail)
    path = tmp_path / "portfolio.sqlite3"
    assert module.main(path) == 1
    db = Database(path)
    try:
        message = db.metadata(f"ibkr_{source}_sync_error")
        assert db.metadata(f"ibkr_{source}_sync_status") == "failed"
        output = capsys.readouterr().err + (tmp_path / "logs" / f"sync-{source}.log").read_text()
        assert token not in message + output and "https://" not in message + output
        assert "private=other" not in message + output
        if kind == "service":
            assert "1025" in message and "GetStatement" in message
        elif kind == "validation":
            assert "USD Cash Report row" in message
        else:
            assert message.startswith("Flex import failed;")
    finally:
        db.conn.close()


@pytest.mark.parametrize("status,exit_code,expected_status", [
    ("running", None, "running"),
    ("running", -11, "failed"),
    ("starting", 0, "failed"),
    ("failed", 1, "failed"),
    ("complete", 0, "complete"),
])
def test_analytics_worker_exit_clears_stale_running_status(
        tmp_path, caplog, status, exit_code, expected_status):
    db = Database(tmp_path / "portfolio.sqlite3")
    process = SimpleNamespace(poll=lambda: exit_code)
    window = SimpleNamespace(db=db, log=logging.getLogger(__name__), _analytics_process=process)
    previous_error = "Broker reported an error." if status == "failed" else ""
    try:
        db.set_metadata("ibkr_analytics_sync_status", status)
        db.set_metadata("ibkr_analytics_sync_error", previous_error)
        with caplog.at_level(logging.INFO):
            assert MainWindow._record_analytics_sync_exit(window) == (exit_code is not None)
        assert window._analytics_process is (process if exit_code is None else None)
        assert db.metadata("ibkr_analytics_sync_status") == expected_status
        if expected_status != status:
            assert f"exited with code {exit_code}" in db.metadata("ibkr_analytics_sync_error")
            assert f"exited with code {exit_code}" in caplog.text
        else:
            assert db.metadata("ibkr_analytics_sync_error") == previous_error
    finally:
        db.conn.close()


def test_analytics_worker_retries_a_readonly_write_with_a_fresh_connection(tmp_path, monkeypatch):
    path = tmp_path / "portfolio.sqlite3"
    attempts = []

    def run(db, _account, _query):
        attempts.append(db.conn)
        if len(attempts) == 1:
            replacement = tmp_path / "replacement.sqlite3"
            copyfile(path, replacement)
            replacement.replace(path)
        db.set_metadata("ibkr_analytics_sync_completed", "2026-01-08T12:00:00")
        return {"windows": 1, "valuations": 3}

    monkeypatch.setattr(sync_analytics, "run_analytics_flex_sync", run)
    assert sync_analytics.main(path) == 0
    assert len(attempts) == 2 and attempts[0] is not attempts[1]
    db = Database(path)
    try:
        assert db.metadata("ibkr_analytics_sync_completed") == "2026-01-08T12:00:00"
        assert db.metadata("ibkr_analytics_sync_status") == "complete"
        assert db.metadata("ibkr_analytics_sync_error") == ""
    finally:
        db.conn.close()
