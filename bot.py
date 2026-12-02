from __future__ import annotations

import asyncio
import html
import io
import logging
import sys
from datetime import datetime

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from config import KYIV_TZ, Config
from dtek_client import AddressOutage, DtekAddressClient
from image_generator import render_schedule_image
from state import (
    StateManager,
    format_duration,
    format_minutes,
    summarize_address_outage_for_caption,
    summarize_day_for_caption,
)
from yasno_client import GroupSchedule, YasnoClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("yasno_bot")


async def _fetch_all_data(
    yasno: YasnoClient,
    dtek: DtekAddressClient | None,
) -> tuple[GroupSchedule, AddressOutage | None]:
    """Основне джерело: ДТЕК ДнЕМ (графік + адреса). Резерв: YASNO, якщо ДТЕК недоступний."""
    if dtek is not None:
        try:
            return await dtek.fetch_schedule_and_address()
        except Exception:
            logger.warning(
                "ДТЕК ДнЕМ тимчасово недоступний — перемикаюся на резервне джерело YASNO",
                exc_info=True,
            )

    return await yasno.fetch_schedule(), None


def _build_caption(
    title: str,
    schedule: GroupSchedule,
    lines: list[str],
    address_outage: AddressOutage | None = None,
) -> str:
    safe_title = html.escape(title)
    safe_region = html.escape(schedule.region_name)
    safe_dso = html.escape(schedule.dso_name)
    safe_group = html.escape(schedule.group)
    if address_outage is not None:
        loc = f"📍 {html.escape(address_outage.address_display)} • Група <b>{safe_group}</b>"
    else:
        loc = f"📍 {safe_region} ({safe_dso}) • Група <b>{safe_group}</b>"
    header = f"<b>{safe_title}</b>\n{loc}"
    return f"{header}\n\n" + "\n".join(lines)


def _format_live_status_text(
    schedule: GroupSchedule,
    address_outage: AddressOutage | None = None,
) -> str:
    now_kyiv = datetime.now(KYIV_TZ)
    today = schedule.today
    lines = [
        f"⚡ <b>Статус відключень • Група {html.escape(schedule.group)}</b>",
    ]
    if address_outage is not None:
        lines.append(f"📍 {html.escape(address_outage.address_display)} ({html.escape(schedule.dso_name)})")
    else:
        lines.append(f"📍 {html.escape(schedule.region_name)} ({html.escape(schedule.dso_name)})")
    lines.append(f"🕒 Київський час: {now_kyiv.strftime('%d.%m.%Y %H:%M')}")
    lines.append("")

    if address_outage is not None and address_outage.is_outage:
        reason = html.escape(address_outage.sub_type or "Аварійне відключення")
        lines.append(f"🚨 <b>АВАРІЯ ЗА ВАШОЮ АДРЕСОЮ:</b> {reason}")
        if address_outage.start_date:
            lines.append(f"Початок: {html.escape(address_outage.start_date)}")
        if address_outage.end_date:
            lines.append(f"Орієнтовне увімкнення: <b>{html.escape(address_outage.end_date)}</b>")
        lines.append("")

    if today is None or not today.is_published:
        lines.append("⏳ Графік на сьогодні ще не опублікований.")
    elif today.is_emergency:
        lines.append("⚠️ Зараз діють <b>екстрені відключення</b>.")
    else:
        now_min = now_kyiv.hour * 60 + now_kyiv.minute
        intervals = today.outage_intervals()
        in_outage = False
        for start, end in intervals:
            if start <= now_min < end:
                in_outage = True
                rem = end - now_min
                end_str = "00:00" if end >= 1440 else format_minutes(end)
                lines.append(
                    f"🔴 <b>За графіком зараз відключення</b>\n"
                    f"Увімкнення: <b>{end_str}</b> (через {format_duration(rem)})"
                )
                break
        if not in_outage:
            next_start = next((s for s, _ in intervals if s > now_min), None)
            if next_start is not None:
                rem = next_start - now_min
                lines.append(
                    f"🟢 <b>За графіком зараз світло є</b>\n"
                    f"Наступне відключення: <b>{format_minutes(next_start)}</b> (через {format_duration(rem)})"
                )
            else:
                lines.append("🟢 <b>За графіком зараз світло є</b>\nВідключень до кінця дня не заплановано.")

    lines.append("")
    lines.append(summarize_day_for_caption("Сьогодні", schedule.today))
    lines.append(summarize_day_for_caption("Завтра", schedule.tomorrow))
    addr_summary = summarize_address_outage_for_caption(address_outage)
    if addr_summary and not (address_outage and address_outage.is_outage):
        lines.append(addr_summary)
    return "\n".join(lines)


async def _send_schedule_photo(
    bot,
    chat_id: int,
    schedule: GroupSchedule,
    title: str,
    lines: list[str],
    badge_text: str | None = None,
    address_outage: AddressOutage | None = None,
) -> None:
    png_bytes = await asyncio.to_thread(
        render_schedule_image,
        schedule,
        badge_text,
        None,
        address_outage,
    )
    caption = _build_caption(title, schedule, lines, address_outage=address_outage)
    photo_buf = io.BytesIO(png_bytes)
    photo_buf.name = f"schedule_{schedule.group}.png"
    await bot.send_photo(
        chat_id=chat_id,
        photo=photo_buf,
        caption=caption,
        parse_mode=ParseMode.HTML,
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat_id = update.effective_chat.id
    state: StateManager = context.bot_data["state"]
    yasno: YasnoClient = context.bot_data["yasno"]
    dtek: DtekAddressClient | None = context.bot_data["dtek"]
    config: Config = context.bot_data["config"]

    newly_added = state.register_chat(chat_id)
    if newly_added:
        logger.info("Зареєстровано новий чат: %s", chat_id)

    await update.message.reply_text(
        f"⏳ Отримую актуальний графік для групи {config.group} та перевіряю статус..."
    )

    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception as exc:
        logger.exception("Помилка при отриманні графіка за командою /start")
        await update.message.reply_text(
            f"❌ Не вдалося отримати дані: {exc}\n"
            f"Автоматична перевірка продовжить працювати кожні {config.check_interval_minutes} хв."
        )
        return

    lines = [
        summarize_day_for_caption("Сьогодні", schedule.today),
        summarize_day_for_caption("Завтра", schedule.tomorrow),
    ]
    addr_line = summarize_address_outage_for_caption(address_outage)
    if addr_line:
        lines.append(addr_line)
    lines.extend([
        "",
        f"🔔 Автоперевірка кожні {config.check_interval_minutes} хв. "
        "Надішлю нову картинку, якщо графік зміниться, з'явиться на завтра або станеться аварія за адресою.",
    ])

    badge = "Аварія за адресою" if (address_outage and address_outage.is_outage) else "Актуальний графік"
    await _send_schedule_photo(
        bot=context.bot,
        chat_id=chat_id,
        schedule=schedule,
        title=f"⚡ Графік відключень • Група {schedule.group}",
        lines=lines,
        badge_text=badge,
        address_outage=address_outage,
    )

    if not state.initial_sent:
        state.commit_schedule(schedule, address_outage=address_outage)


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    chat_id = update.effective_chat.id
    state: StateManager = context.bot_data["state"]
    yasno: YasnoClient = context.bot_data["yasno"]
    dtek: DtekAddressClient | None = context.bot_data["dtek"]

    state.register_chat(chat_id)
    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception as exc:
        logger.exception("Помилка при отриманні графіка за командою /now|/schedule")
        await update.message.reply_text(f"❌ Не вдалося отримати дані: {exc}")
        return

    lines = [
        summarize_day_for_caption("Сьогодні", schedule.today),
        summarize_day_for_caption("Завтра", schedule.tomorrow),
    ]
    addr_line = summarize_address_outage_for_caption(address_outage)
    if addr_line:
        lines.append(addr_line)

    badge = "Аварія за адресою" if (address_outage and address_outage.is_outage) else None
    await _send_schedule_photo(
        bot=context.bot,
        chat_id=chat_id,
        schedule=schedule,
        title=f"⚡ Актуальний графік • Група {schedule.group}",
        lines=lines,
        badge_text=badge,
        address_outage=address_outage,
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat is None or update.message is None:
        return
    state: StateManager = context.bot_data["state"]
    yasno: YasnoClient = context.bot_data["yasno"]
    dtek: DtekAddressClient | None = context.bot_data["dtek"]
    state.register_chat(update.effective_chat.id)

    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception as exc:
        logger.exception("Помилка при отриманні статусу за командою /status")
        await update.message.reply_text(f"❌ Не вдалося отримати дані: {exc}")
        return

    await update.message.reply_text(
        _format_live_status_text(schedule, address_outage=address_outage),
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    config: Config = context.bot_data["config"]
    has_addr = config.dtek_enabled and config.dtek_city and config.dtek_street and config.dtek_house
    addr_info = (
        f"\nАдреса (ДТЕК ДнЕМ): {html.escape(config.dtek_city)}, "
        f"{html.escape(config.dtek_street)}, {html.escape(config.dtek_house)}"
        if has_addr
        else ""
    )
    text = (
        f"<b>Бот моніторингу відключень ДТЕК ДнЕМ / YASNO</b>\n"
        f"Регіон: {html.escape(config.region_name)} ({html.escape(config.dso_name)}) • Група <b>{html.escape(config.group)}</b>"
        f"{addr_info}\n\n"
        "<b>Команди:</b>\n"
        "/start — підписатися на оновлення та отримати графік картинкою\n"
        "/now або /schedule — отримати свіжу картинку графіка та статус за адресою\n"
        "/status — короткий текстовий статус (чи є світло зараз + аварії за адресою)\n"
        "/help — показати цю довідку\n\n"
        f"Автоперевірка виконується кожні {config.check_interval_minutes} хв."
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def check_schedule_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    state: StateManager = context.bot_data["state"]
    yasno: YasnoClient = context.bot_data["yasno"]
    dtek: DtekAddressClient | None = context.bot_data["dtek"]

    if not state.chat_ids:
        logger.info("Немає зареєстрованих chat_id. Очікую /start від користувача або TELEGRAM_CHAT_ID у .env.")
        return

    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception:
        logger.exception("Помилка під час перевірки графіка")
        return

    change = state.evaluate_changes(schedule, address_outage=address_outage)
    if not change.should_notify:
        logger.info("Перевірка завершена: змін немає (група %s).", schedule.group)
        return

    logger.info("Виявлено оновлення: %s", change.reason_title)
    png_bytes = await asyncio.to_thread(
        render_schedule_image,
        schedule,
        change.badge_text,
        None,
        address_outage,
    )
    caption = _build_caption(
        change.reason_title,
        schedule,
        change.caption_lines,
        address_outage=address_outage,
    )

    delivered_any = False
    for chat_id in list(state.chat_ids):
        try:
            photo_buf = io.BytesIO(png_bytes)
            photo_buf.name = f"schedule_{schedule.group}.png"
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=photo_buf,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
            delivered_any = True
            logger.info("Графік надіслано в чат %s", chat_id)
        except Exception:
            logger.exception("Не вдалося надіслати графік у чат %s", chat_id)

    if delivered_any:
        state.commit_schedule(schedule, address_outage=address_outage)


def main() -> None:
    config = Config.from_env()
    if not config.bot_token:
        print(
            "Помилка: не задано TELEGRAM_BOT_TOKEN.\n"
            "Скопіюйте .env.example у .env та впишіть токен бота від @BotFather.",
            file=sys.stderr,
        )
        sys.exit(1)

    state = StateManager(config.state_file, default_chat_ids=config.chat_ids)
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

    application = Application.builder().token(config.bot_token).build()
    application.bot_data["config"] = config
    application.bot_data["state"] = state
    application.bot_data["yasno"] = yasno
    application.bot_data["dtek"] = dtek

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("now", cmd_schedule))
    application.add_handler(CommandHandler("schedule", cmd_schedule))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("help", cmd_help))

    if application.job_queue is None:
        print(
            "Помилка: JobQueue недоступний. Встановіть залежності: pip install -r requirements.txt",
            file=sys.stderr,
        )
        sys.exit(1)

    application.job_queue.run_repeating(
        check_schedule_job,
        interval=config.check_interval_minutes * 60,
        first=3,
        name="yasno_schedule_monitor",
    )

    has_addr = dtek is not None and config.dtek_city and config.dtek_street and config.dtek_house
    logger.info(
        "Бот запущено. Регіон: %s (%s), Група: %s, Адреса ДТЕК: %s, Інтервал: %d хв.",
        config.region_name,
        config.dso_name,
        config.group,
        f"{config.dtek_city}, {config.dtek_street}, {config.dtek_house}" if has_addr else "не задано",
        config.check_interval_minutes,
    )
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
