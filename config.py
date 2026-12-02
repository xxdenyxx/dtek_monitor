from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

KYIV_TZ = ZoneInfo("Europe/Kyiv")


def _parse_optional_int(value: str | None) -> int | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return int(stripped)


def _parse_chat_ids(value: str | None) -> tuple[int, ...]:
    if not value:
        return ()
    result: list[int] = []
    for part in value.replace(";", ",").split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        cid = int(cleaned)
        if cid not in result:
            result.append(cid)
    return tuple(result)


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "так"}


@dataclass(frozen=True)
class Config:
    bot_token: str
    chat_ids: tuple[int, ...]
    region_name: str
    dso_name: str
    region_id: int | None
    dso_id: int | None
    group: str
    check_interval_minutes: int
    dtek_enabled: bool = True
    dtek_city: str = ""
    dtek_street: str = ""
    dtek_house: str = ""
    state_file: Path = Path("state.json")

    @property
    def chat_id(self) -> int | None:
        return self.chat_ids[0] if self.chat_ids else None

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> Config:
        load_dotenv(dotenv_path=env_path)

        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_ids = _parse_chat_ids(os.getenv("TELEGRAM_CHAT_ID"))
        region_name = os.getenv("YASNO_REGION", "Дніпро").strip() or "Дніпро"
        dso_name = os.getenv("YASNO_DSO", "ДнЕМ").strip() or "ДнЕМ"
        region_id = _parse_optional_int(os.getenv("YASNO_REGION_ID"))
        dso_id = _parse_optional_int(os.getenv("YASNO_DSO_ID"))
        group = os.getenv("YASNO_GROUP", "12.1").strip() or "12.1"

        interval_raw = os.getenv("CHECK_INTERVAL_MINUTES", "15").strip() or "15"
        check_interval_minutes = max(1, int(interval_raw))

        dtek_enabled = _parse_bool(os.getenv("DTEK_ENABLED"), default=True)
        dtek_city = os.getenv("DTEK_CITY", "").strip()
        dtek_street = os.getenv("DTEK_STREET", "").strip()
        dtek_house = os.getenv("DTEK_HOUSE", "").strip()

        state_file = Path(os.getenv("STATE_FILE", "state.json").strip() or "state.json")

        return cls(
            bot_token=bot_token,
            chat_ids=chat_ids,
            region_name=region_name,
            dso_name=dso_name,
            region_id=region_id,
            dso_id=dso_id,
            group=group,
            check_interval_minutes=check_interval_minutes,
            dtek_enabled=dtek_enabled,
            dtek_city=dtek_city,
            dtek_street=dtek_street,
            dtek_house=dtek_house,
            state_file=state_file,
        )
