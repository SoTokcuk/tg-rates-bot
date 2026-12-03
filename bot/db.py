"""Хранение снимков, активов, подписчиков и алертов в SQLite.

Снимок — набор котировок (date, slot, asset). Схема версионируется через
PRAGMA user_version и набор миграций.
"""
from __future__ import annotations

from datetime import datetime, timezone

import aiosqlite

from .assets import CATALOG, DEFAULT_TRACKED

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    date     TEXT NOT NULL,            -- YYYY-MM-DD (по Минску)
    slot     TEXT NOT NULL,            -- morning | evening
    ts       TEXT NOT NULL,            -- фактическое время снимка ISO
    usd      REAL,                     -- USD/BYN
    eur      REAL,                     -- EUR/BYN
    btc_usd  REAL,                     -- BTC/USD
    btc_byn  REAL,                     -- BTC/BYN (удаляется миграцией v3)
    usd_src  TEXT,
    eur_src  TEXT,
    btc_src  TEXT,
    PRIMARY KEY (date, slot)
);
CREATE TABLE IF NOT EXISTS subscribers (
    chat_id    INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# миграции применяются последовательно; индекс = версия, на которую переходим
MIGRATIONS: list[str] = [
    BASE_SCHEMA,  # v1: базовая схема (идемпотентна для старых баз)
    """
    ALTER TABLE snapshots ADD COLUMN backfill INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE snapshots ADD COLUMN anomaly  INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE IF NOT EXISTS user_settings (
        user_id  INTEGER PRIMARY KEY,
        amount   REAL,
        preset   TEXT
    );
    CREATE TABLE IF NOT EXISTS alerts (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id  INTEGER NOT NULL,
        asset    TEXT NOT NULL,        -- usd | eur | btc
        op       TEXT NOT NULL,        -- '>' | '<'
        value    REAL NOT NULL,
        active   INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,  # v2
    """
    CREATE TABLE snapshots_new (
        date     TEXT NOT NULL,
        slot     TEXT NOT NULL,
        ts       TEXT NOT NULL,
        usd      REAL,
        eur      REAL,
        btc_usd  REAL,
        usd_src  TEXT,
        eur_src  TEXT,
        btc_src  TEXT,
        backfill INTEGER NOT NULL DEFAULT 0,
        anomaly  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (date, slot)
    );
    INSERT INTO snapshots_new
        (date, slot, ts, usd, eur, btc_usd, usd_src, eur_src, btc_src, backfill, anomaly)
        SELECT date, slot, ts, usd, eur, btc_usd, usd_src, eur_src, btc_src, backfill, anomaly
        FROM snapshots;
    DROP TABLE snapshots;
    ALTER TABLE snapshots_new RENAME TO snapshots;
    -- старые BTC-алерты заданы в BYN: отключаем, чтобы не сработали ложно
    UPDATE alerts SET active = 0 WHERE asset = 'btc';
    """,  # v3: убрана пара BTC/BYN
    "DROP TABLE IF EXISTS user_settings;",  # v4: расчёт прибыльности удалён
    """
    CREATE TABLE IF NOT EXISTS quotes (
        date     TEXT NOT NULL,
        slot     TEXT NOT NULL,            -- morning | evening
        asset    TEXT NOT NULL,            -- ключ из bot.assets
        value    REAL NOT NULL,
        src      TEXT,
        ts       TEXT NOT NULL,
        backfill INTEGER NOT NULL DEFAULT 0,
        anomaly  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (date, slot, asset)
    );
    CREATE INDEX IF NOT EXISTS idx_quotes_date ON quotes(date);
    CREATE INDEX IF NOT EXISTS idx_quotes_asset ON quotes(asset, date);
    CREATE TABLE IF NOT EXISTS tracked_assets (
        asset    TEXT PRIMARY KEY,
        added_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    INSERT OR IGNORE INTO tracked_assets (asset) VALUES ('usd'), ('eur'), ('btc_usd');
    INSERT OR IGNORE INTO quotes (date, slot, asset, value, src, ts, backfill, anomaly)
        SELECT date, slot, 'usd', usd, usd_src, ts, backfill, anomaly
        FROM snapshots WHERE usd IS NOT NULL;
    INSERT OR IGNORE INTO quotes (date, slot, asset, value, src, ts, backfill, anomaly)
        SELECT date, slot, 'eur', eur, eur_src, ts, backfill, anomaly
        FROM snapshots WHERE eur IS NOT NULL;
    INSERT OR IGNORE INTO quotes (date, slot, asset, value, src, ts, backfill, anomaly)
        SELECT date, slot, 'btc_usd', btc_usd, btc_src, ts, backfill, anomaly
        FROM snapshots WHERE btc_usd IS NOT NULL;
    """,  # v5: произвольные активы (quotes) + выбранные активы
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str):
        self.path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._migrate()

    async def _migrate(self) -> None:
        async with self.conn.execute("PRAGMA user_version") as cur:
            version = (await cur.fetchone())[0]
        for v in range(version, len(MIGRATIONS)):
            await self.conn.executescript(MIGRATIONS[v])
            await self.conn.execute(f"PRAGMA user_version = {v + 1}")
        await self.conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "Database не подключена"
        return self._conn

    # ---------- снимки ----------

    async def save_snapshot(self, date: str, slot: str, rates: dict,
                            backfill: int = 0,
                            ignore_existing: bool = False) -> bool:
        """Сохранить котировки снимка. False — если ignore_existing и всё уже было."""
        ts = rates.get("ts") or _now_iso()
        inserted = False
        for key in CATALOG:
            value = rates.get(key)
            if value is None:
                continue
            src = rates.get(f"{key}_src")
            anomaly = int(rates.get(f"{key}_anomaly", rates.get("anomaly", 0)) or 0)
            params = (date, slot, key, float(value), src, ts, backfill, anomaly)
            if ignore_existing:
                cur = await self.conn.execute(
                    """INSERT OR IGNORE INTO quotes
                       (date, slot, asset, value, src, ts, backfill, anomaly)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    params,
                )
            else:
                cur = await self.conn.execute(
                    """INSERT INTO quotes
                       (date, slot, asset, value, src, ts, backfill, anomaly)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(date, slot, asset) DO UPDATE SET
                         value=excluded.value, src=excluded.src, ts=excluded.ts,
                         backfill=excluded.backfill, anomaly=excluded.anomaly""",
                    params,
                )
            inserted = inserted or cur.rowcount > 0
        await self.conn.commit()
        return inserted

    def _rows_to_snapshot(self, rows: list[aiosqlite.Row]) -> dict | None:
        if not rows:
            return None
        out = {
            "date": rows[0]["date"],
            "slot": rows[0]["slot"],
            "ts": max(r["ts"] for r in rows),
            "backfill": max(int(r["backfill"] or 0) for r in rows),
            "anomaly": max(int(r["anomaly"] or 0) for r in rows),
        }
        for r in rows:
            out[r["asset"]] = r["value"]
            out[f"{r['asset']}_src"] = r["src"]
            out[f"{r['asset']}_anomaly"] = int(r["anomaly"] or 0)
        return out

    async def get_snapshot(self, date: str, slot: str) -> dict | None:
        async with self.conn.execute(
            """SELECT date, slot, asset, value, src, ts, backfill, anomaly
               FROM quotes WHERE date=? AND slot=? ORDER BY asset""",
            (date, slot),
        ) as cur:
            return self._rows_to_snapshot(await cur.fetchall())

    async def get_range(self, start_date: str) -> list[dict]:
        async with self.conn.execute(
            """SELECT date, slot, asset, value, src, ts, backfill, anomaly
               FROM quotes WHERE date >= ? ORDER BY date, slot, asset""",
            (start_date,),
        ) as cur:
            quotes = await cur.fetchall()
        grouped: dict[tuple[str, str], list[aiosqlite.Row]] = {}
        for r in quotes:
            grouped.setdefault((r["date"], r["slot"]), []).append(r)
        out = []
        for rows in grouped.values():
            snap = self._rows_to_snapshot(rows)
            if snap:
                out.append(snap)
        return out

    async def count_snapshots(self) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT date, slot FROM quotes)"
        ) as cur:
            return (await cur.fetchone())[0]

    async def last_snapshot(self) -> dict | None:
        async with self.conn.execute(
            "SELECT date, slot FROM quotes ORDER BY date DESC, slot DESC LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        return await self.get_snapshot(row["date"], row["slot"])

    # ---------- отслеживаемые активы ----------

    async def tracked_assets(self) -> list[str]:
        async with self.conn.execute("SELECT asset FROM tracked_assets") as cur:
            got = {r["asset"] for r in await cur.fetchall()}
        if not got:
            for key in DEFAULT_TRACKED:
                await self.conn.execute(
                    "INSERT OR IGNORE INTO tracked_assets (asset) VALUES (?)", (key,)
                )
            await self.conn.commit()
            got = set(DEFAULT_TRACKED)
        return [key for key in CATALOG if key in got]

    async def set_tracked(self, asset: str, enabled: bool) -> None:
        if enabled:
            await self.conn.execute(
                "INSERT OR IGNORE INTO tracked_assets (asset) VALUES (?)", (asset,)
            )
        else:
            await self.conn.execute(
                "DELETE FROM tracked_assets WHERE asset=?", (asset,)
            )
        await self.conn.commit()

    # ---------- подписчики ----------

    async def add_subscriber(self, chat_id: int) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO subscribers (chat_id) VALUES (?)", (chat_id,)
        )
        await self.conn.commit()

    async def remove_subscriber(self, chat_id: int) -> None:
        await self.conn.execute("DELETE FROM subscribers WHERE chat_id=?", (chat_id,))
        await self.conn.commit()

    async def subscribers(self) -> list[int]:
        async with self.conn.execute("SELECT chat_id FROM subscribers") as cur:
            return [r["chat_id"] for r in await cur.fetchall()]

    # ---------- алерты ----------

    async def add_alert(self, user_id: int, asset: str, op: str, value: float) -> int:
        cur = await self.conn.execute(
            "INSERT INTO alerts (user_id, asset, op, value) VALUES (?, ?, ?, ?)",
            (user_id, asset, op, value),
        )
        await self.conn.commit()
        return cur.lastrowid

    async def active_alerts(self) -> list[dict]:
        async with self.conn.execute("SELECT * FROM alerts WHERE active=1") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def user_alerts(self, user_id: int) -> list[dict]:
        async with self.conn.execute(
            "SELECT * FROM alerts WHERE user_id=? AND active=1 ORDER BY id", (user_id,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def deactivate_alert(self, alert_id: int, user_id: int | None = None) -> None:
        if user_id is None:
            await self.conn.execute("UPDATE alerts SET active=0 WHERE id=?", (alert_id,))
        else:
            await self.conn.execute(
                "UPDATE alerts SET active=0 WHERE id=? AND user_id=?", (alert_id, user_id)
            )
        await self.conn.commit()
