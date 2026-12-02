from __future__ import annotations

import asyncio
import io
import logging
import os
import sys

from telegram import Bot
from telegram.constants import ParseMode

from bot import _build_caption, _fetch_all_data
from config import Config
from dtek_client import DtekAddressClient
from image_generator import render_schedule_image
from state import StateManager
from yasno_client import YasnoClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("yasno_run_once")


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on", "так"}


async def run_once() -> int:
    config = Config.from_env()
    if not config.bot_token:
        logger.error("Не задано TELEGRAM_BOT_TOKEN.")
        return 1

    state = StateManager(config.state_file, default_chat_ids=config.chat_ids)
    if not state.chat_ids:
        logger.error("Не задано TELEGRAM_CHAT_ID (обов'язковий для запуску через GitHub Actions / cron).")
        return 1

    yasno = YasnoClient(
        region_name=config.region_name,
        dso_name=config.dso_name,
        group=config.group,
        region_id=config.region_id,
        dso_id=config.dso_id,
    )
    dtek = (
        DtekAddressClient(
            city=config.dtek_city,
            street=config.dtek_street,
            house=config.dtek_house,
            group=config.group,
            region_name=config.region_name,
        )
        if config.dtek_enabled
        else None
    )

    schedule, address_outage = await _fetch_all_data(yasno, dtek)
    change = state.evaluate_changes(schedule, address_outage=address_outage)
    force_send = _is_truthy(os.getenv("FORCE_SEND"))

    if not change.should_notify and not force_send:
        logger.info("Змін немає (група %s). Повідомлення не надсилається.", schedule.group)
        return 0

    title = change.reason_title or f"⚡ Актуальний графік • Група {schedule.group}"
    badge = change.badge_text or (
        "Аварія за адресою" if (address_outage and address_outage.is_outage) else "Актуальний графік"
    )
    png_bytes = render_schedule_image(
        schedule,
        badge_text=badge,
        address_outage=address_outage,
    )
    caption = _build_caption(
        title,
        schedule,
        change.caption_lines,
        address_outage=address_outage,
    )

    delivered_any = False
    async with Bot(token=config.bot_token) as bot:
        for chat_id in list(state.chat_ids):
            try:
                photo_buf = io.BytesIO(png_bytes)
                photo_buf.name = f"schedule_{schedule.group}.png"
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo_buf,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
                delivered_any = True
                logger.info("Графік надіслано в чат %s (%s)", chat_id, title)
            except Exception:
                logger.exception("Не вдалося надіслати графік у чат %s", chat_id)

    if delivered_any:
        state.commit_schedule(schedule, address_outage=address_outage)
        return 0

    return 1


def main() -> None:
    sys.exit(asyncio.run(run_once()))


if __name__ == "__main__":
    main()
