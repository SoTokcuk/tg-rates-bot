"""Тесты БД: миграции со старой схемы, снимки, алерты."""
import asyncio

import aiosqlite

from bot.db import Database, BASE_SCHEMA


def _run(coro):
    return asyncio.run(coro)


def test_migration_from_old_schema(tmp_path):
    path = str(tmp_path / "old.db")

    async def scenario():
        # старая база: базовая схема без backfill/anomaly, user_version=0
        conn = await aiosqlite.connect(path)
        await conn.executescript(BASE_SCHEMA)
        await conn.execute(
            "INSERT INTO snapshots (date, slot, ts, usd) VALUES ('2026-11-20','morning','t',3.0)")
        await conn.commit()
        await conn.close()

        db = Database(path)
        await db.connect()
        row = await db.get_snapshot("2026-11-20", "morning")
        assert row["usd"] == 3.0
        assert row["backfill"] == 0 and row["anomaly"] == 0
        # v3: пара BTC/BYN удалена из схемы
        assert "btc_byn" not in row
        # алерты работают
        aid = await db.add_alert(1, "usd", ">", 3.05)
        assert len(await db.active_alerts()) == 1
        await db.deactivate_alert(aid, user_id=1)
        assert await db.active_alerts() == []
        await db.close()

    _run(scenario())


def test_migration_v3_drops_btc_byn_and_disables_btc_alerts(tmp_path):
    path = str(tmp_path / "v2.db")

    async def scenario():
        # база версии 2: есть btc_byn и BTC-алерт с порогом в BYN
        conn = await aiosqlite.connect(path)
        await conn.executescript(BASE_SCHEMA)
        await conn.executescript("""
            ALTER TABLE snapshots ADD COLUMN backfill INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE snapshots ADD COLUMN anomaly  INTEGER NOT NULL DEFAULT 0;
            CREATE TABLE user_settings (user_id INTEGER PRIMARY KEY, amount REAL, preset TEXT);
            CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                asset TEXT NOT NULL, op TEXT NOT NULL, value REAL NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')));
            PRAGMA user_version = 2;
            INSERT INTO snapshots
                (date, slot, ts, usd, eur, btc_usd, btc_byn, usd_src, eur_src, btc_src)
            VALUES ('2026-11-20', 'morning', 't', 3.0, 3.3, 90000, 270000,
                    'bcse', 'bcse', 'bynex');
            INSERT INTO alerts (user_id, asset, op, value) VALUES (1, 'btc', '<', 170000);
            INSERT INTO alerts (user_id, asset, op, value) VALUES (1, 'usd', '>', 3.05);
        """)
        await conn.commit()
        await conn.close()

        db = Database(path)
        await db.connect()
        row = await db.get_snapshot("2026-11-20", "morning")
        assert "btc_byn" not in row
        assert row["btc_usd"] == 90000
        assert row["usd"] == 3.0
        assert [a["asset"] for a in await db.user_alerts(1)] == ["usd"]
        # v4: таблица настроек прибыльности удалена
        async with db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='user_settings'"
        ) as cur:
            assert await cur.fetchone() is None
        await db.close()

    _run(scenario())


def test_snapshot_upsert_and_ignore(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        rates = {"ts": "t", "usd": 3.0, "eur": 3.3, "btc_usd": 60000,
                 "usd_src": "bcse", "eur_src": "bcse", "btc_src": "bynex"}
        assert await db.save_snapshot("2026-11-20", "morning", rates) is True
        # ignore_existing не перезаписывает
        rates2 = {**rates, "usd": 9.9}
        assert await db.save_snapshot("2026-11-20", "morning", rates2, ignore_existing=True) is False
        assert (await db.get_snapshot("2026-11-20", "morning"))["usd"] == 3.0
        # обычный upsert перезаписывает
        await db.save_snapshot("2026-11-20", "morning", rates2)
        assert (await db.get_snapshot("2026-11-20", "morning"))["usd"] == 9.9
        assert await db.count_snapshots() == 1
        await db.close()

    _run(scenario())
