"""Fetch completed IBKR account analytics without a running TWS session."""

import sys

from sqlcipher3 import dbapi2 as sqlite3

from app.flex.analytics_flex import run_analytics_flex_sync
from app.flex.flex_import import FlexValidationError, safe_flex_error
from app.storage.database import Database
from app.platform.diagnostics import configure_diagnostics


def main(database_path=None):
    db = Database(database_path)
    log = configure_diagnostics(db.path, "sync-analytics")
    try:
        db.set_metadata("ibkr_analytics_sync_status", "running")
        log.info("Analytics history sync started")
        account_id = db.setting("ib_account_id")
        query_id = db.setting("analytics_flex_query_id")
        try:
            result = run_analytics_flex_sync(db, account_id, query_id)
        except sqlite3.OperationalError as exc:
            error_code = getattr(exc, "sqlite_errorcode", 0)
            if (error_code & 0xff) != sqlite3.SQLITE_READONLY:
                raise
            log.warning("Analytics history write was rejected as read-only; reopening the portfolio and retrying")
            db.reopen_existing()
            if db.setting("ib_account_id") != account_id or db.setting("analytics_flex_query_id") != query_id:
                raise FlexValidationError("The portfolio's Analytics Flex settings changed during sync. Try syncing again.") from None
            db.set_metadata("ibkr_analytics_sync_status", "running")
            result = run_analytics_flex_sync(db, account_id, query_id)
        db.set_metadata("ibkr_analytics_sync_status", "complete")
        db.set_metadata("ibkr_analytics_sync_error", "")
        log.info("Analytics history sync complete: %s", result)
        return 0
    except Exception as exc:
        message = safe_flex_error(exc)
        log.error("Analytics history sync failed: %s: %s", type(exc).__name__, message)
        db.set_metadata("ibkr_analytics_sync_status", "failed")
        db.set_metadata("ibkr_analytics_sync_error", message)
        if sys.stderr is not None:
            print(f"IBKR Analytics history sync failed: {message}", file=sys.stderr)
        return 1
    finally:
        db.conn.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) == 2 else None))
