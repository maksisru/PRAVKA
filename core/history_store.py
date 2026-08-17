import sqlite3
import threading
from pathlib import Path
from datetime import datetime


class HistoryStore:
    """Persistent per-second spread history.

    History is keyed by symbol + LONG exchange + SHORT exchange, not only by
    card_id, so deleting/recreating a card does not erase its saved history.
    """
    def __init__(self, db_path: str = "db/arbitrage_history.db"):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self):
        con = sqlite3.connect(str(self.path), timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def _init_db(self):
        with self._connect() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS spread_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    card_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    long_exchange TEXT NOT NULL DEFAULT '',
                    short_exchange TEXT NOT NULL DEFAULT '',
                    ts REAL NOT NULL,
                    iso_time TEXT NOT NULL,
                    spread REAL NOT NULL,
                    long_bid REAL NOT NULL,
                    long_ask REAL NOT NULL,
                    short_bid REAL NOT NULL,
                    short_ask REAL NOT NULL,
                    status TEXT NOT NULL,
                    position_open INTEGER NOT NULL DEFAULT 0
                )
            """)

            # IMPORTANT: users may already have an older arbitrage_history.db.
            # CREATE TABLE IF NOT EXISTS does not modify an existing table, so
            # creating the new index would fail with:
            #   sqlite3.OperationalError: no such column: long_exchange
            # Migrate missing columns in-place and preserve all old rows.
            columns = {row[1] for row in con.execute("PRAGMA table_info(spread_history)").fetchall()}
            migrations = {
                "long_exchange": "TEXT NOT NULL DEFAULT ''",
                "short_exchange": "TEXT NOT NULL DEFAULT ''",
                "status": "TEXT NOT NULL DEFAULT 'WAITING'",
                "position_open": "INTEGER NOT NULL DEFAULT 0",
                "iso_time": "TEXT NOT NULL DEFAULT ''",
                "spread": "REAL NOT NULL DEFAULT 0",
                "long_bid": "REAL NOT NULL DEFAULT 0",
                "long_ask": "REAL NOT NULL DEFAULT 0",
                "short_bid": "REAL NOT NULL DEFAULT 0",
                "short_ask": "REAL NOT NULL DEFAULT 0",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    con.execute(f"ALTER TABLE spread_history ADD COLUMN {name} {definition}")

            # Backfill timestamp text for legacy rows where possible.
            con.execute("""
                UPDATE spread_history
                SET iso_time = datetime(ts, 'unixepoch')
                WHERE (iso_time IS NULL OR iso_time = '') AND ts IS NOT NULL
            """)

            con.execute("CREATE INDEX IF NOT EXISTS idx_history_key_ts ON spread_history(symbol,long_exchange,short_exchange,ts)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_history_card_ts ON spread_history(card_id,ts)")

    @staticmethod
    def _key(card):
        return (str(card.symbol), str(card.long_exchange).lower(), str(card.short_exchange).lower())

    def add_point(self, card, ts=None):
        now = datetime.now()
        ts = ts if ts is not None else now.timestamp()
        symbol, long_ex, short_ex = self._key(card)
        # Keep the signed spread exactly as used by the trading strategy.
        spread = float(card.current_spread_percent or 0)
        row = (
            card.card_id, symbol, long_ex, short_ex, float(ts), now.isoformat(timespec="seconds"),
            spread, float(card.long_bid or 0), float(card.long_ask or 0),
            float(card.short_bid or 0), float(card.short_ask or 0),
            card.status.value, 1 if card.position_open else 0,
        )
        with self._lock:
            with self._connect() as con:
                con.execute("""
                    INSERT INTO spread_history
                    (card_id,symbol,long_exchange,short_exchange,ts,iso_time,spread,long_bid,long_ask,short_bid,short_ask,status,position_open)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, row)
        card.spread_history.append({
            "ts": ts, "time": row[5], "spread": row[6],
            "long_bid": row[7], "long_ask": row[8],
            "short_bid": row[9], "short_ask": row[10],
            "status": row[11], "position_open": bool(row[12]),
        })
        return row

    def list_cards(self):
        with self._connect() as con:
            return con.execute("""
                SELECT symbol,long_exchange,short_exchange,MIN(ts),MAX(ts),COUNT(*)
                FROM spread_history GROUP BY symbol,long_exchange,short_exchange ORDER BY MAX(ts) DESC
            """).fetchall()

    def get_points(self, card_id, start_ts=None, end_ts=None, symbol=None, long_exchange=None, short_exchange=None):
        if symbol and long_exchange and short_exchange:
            sql = "SELECT ts,iso_time,spread,long_bid,long_ask,short_bid,short_ask,status,position_open FROM spread_history WHERE symbol=? AND long_exchange=? AND short_exchange=?"
            params = [str(symbol), str(long_exchange).lower(), str(short_exchange).lower()]
        else:
            sql = "SELECT ts,iso_time,spread,long_bid,long_ask,short_bid,short_ask,status,position_open FROM spread_history WHERE card_id=?"
            params = [card_id]
        if start_ts is not None:
            sql += " AND ts>=?"; params.append(float(start_ts))
        if end_ts is not None:
            sql += " AND ts<=?"; params.append(float(end_ts))
        sql += " ORDER BY ts ASC"
        with self._connect() as con:
            return con.execute(sql, params).fetchall()

    def clear_card(self, card_id, symbol=None, long_exchange=None, short_exchange=None):
        with self._lock:
            with self._connect() as con:
                if symbol and long_exchange and short_exchange:
                    con.execute("DELETE FROM spread_history WHERE symbol=? AND long_exchange=? AND short_exchange=?", (str(symbol), str(long_exchange).lower(), str(short_exchange).lower()))
                else:
                    con.execute("DELETE FROM spread_history WHERE card_id=?", (card_id,))
