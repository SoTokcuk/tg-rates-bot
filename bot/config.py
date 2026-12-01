"""Настройки бота из .env / переменных окружения."""
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _parse_hhmm(value: str) -> tuple[int, int]:
    h, m = value.strip().split(":")
    return int(h), int(m)


@dataclass(frozen=True)
class Config:
    bot_token: str
    tz: ZoneInfo
    morning: tuple[int, int]
    evening: tuple[int, int]
    db_path: str
    fee_pct: float
    default_amount: float
    admin_id: int | None
    alert_check_minutes: int
    backfill_on_start: bool
    now_cache_ttl: int

    @property
    def morning_str(self) -> str:
        return f"{self.morning[0]:02d}:{self.morning[1]:02d}"

    @property
    def evening_str(self) -> str:
        return f"{self.evening[0]:02d}:{self.evening[1]:02d}"

    def is_admin(self, user_id: int | None) -> bool:
        return self.admin_id is None or user_id == self.admin_id


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "Не задан BOT_TOKEN. Скопируйте .env.example в .env и впишите токен от @BotFather."
        )
    admin = os.getenv("ADMIN_ID", "").strip()
    return Config(
        bot_token=token,
        tz=ZoneInfo(os.getenv("TZ", "Europe/Minsk")),
        morning=_parse_hhmm(os.getenv("MORNING_TIME", "10:05")),
        evening=_parse_hhmm(os.getenv("EVENING_TIME", "12:55")),
        db_path=os.getenv("DB_PATH", "rates.db"),
        fee_pct=float(os.getenv("FEE_PCT", "0")),
        default_amount=float(os.getenv("DEFAULT_AMOUNT", "1000")),
        admin_id=int(admin) if admin else None,
        alert_check_minutes=int(os.getenv("ALERT_CHECK_MINUTES", "30")),
        backfill_on_start=os.getenv("BACKFILL_ON_START", "1") == "1",
        now_cache_ttl=int(os.getenv("NOW_CACHE_TTL", "60")),
    )
