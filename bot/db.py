"""Хранение снимков, подписчиков, настроек и алертов в SQLite.

Схема версионируется через PRAGMA user_version и набор миграций.
"""
from __future__ import annotations

import aiosqlite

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
]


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
                            backfill: int = 0, anomaly: int = 0,
                            ignore_existing: bool = False) -> bool:
        """Вернёт False, если снимок уже был и ignore_existing=True."""
        params = {"date": date, "slot": slot, "backfill": backfill,
                  "anomaly": anomaly, **rates}
        if ignore_existing:
            cur = await self.conn.execute(
                """INSERT OR IGNORE INTO snapshots
                   (date, slot, ts, usd, eur, btc_usd,
                    usd_src, eur_src, btc_src, backfill, anomaly)
                   VALUES (:date, :slot, :ts, :usd, :eur, :btc_usd,
                           :usd_src, :eur_src, :btc_src, :backfill, :anomaly)""",
                params,
            )
        else:
            cur = await self.conn.execute(
                """INSERT INTO snapshots
                   (date, slot, ts, usd, eur, btc_usd,
                    usd_src, eur_src, btc_src, backfill, anomaly)
                   VALUES (:date, :slot, :ts, :usd, :eur, :btc_usd,
                           :usd_src, :eur_src, :btc_src, :backfill, :anomaly)
                   ON CONFLICT(date, slot) DO UPDATE SET
                     ts=excluded.ts, usd=excluded.usd, eur=excluded.eur,
                     btc_usd=excluded.btc_usd,
                     usd_src=excluded.usd_src, eur_src=excluded.eur_src,
                     btc_src=excluded.btc_src, backfill=excluded.backfill,
                     anomaly=excluded.anomaly""",
                params,
            )
        await self.conn.commit()
        return cur.rowcount > 0

    async def get_snapshot(self, date: str, slot: str) -> dict | None:
        async with self.conn.execute(
            "SELECT * FROM snapshots WHERE date=? AND slot=?", (date, slot)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_range(self, start_date: str) -> list[dict]:
        async with self.conn.execute(
            "SELECT * FROM snapshots WHERE date >= ? ORDER BY date, slot",
            (start_date,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def count_snapshots(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM snapshots") as cur:
            return (await cur.fetchone())[0]

    async def last_snapshot(self) -> dict | None:
        async with self.conn.execute(
            "SELECT * FROM snapshots ORDER BY date DESC, slot DESC LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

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

    # ---------- настройки пользователя ----------

    async def get_settings(self, user_id: int) -> dict:
        async with self.conn.execute(
            "SELECT * FROM user_settings WHERE user_id=?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}

    async def set_settings(self, user_id: int, amount: float | None = None,
                           preset: str | None = None) -> None:
        await self.conn.execute(
            """INSERT INTO user_settings (user_id, amount, preset)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 amount=COALESCE(excluded.amount, amount),
                 preset=COALESCE(excluded.preset, preset)""",
            (user_id, amount, preset),
        )
        await self.conn.commit()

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
