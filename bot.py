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
    """Primary: DTEK Dnipro (schedule + exact address). Fallback: YASNO if DTEK fails."""
    if dtek is not None:
        try:
            return await dtek.fetch_schedule_and_address()
        except Exception:
            logger.warning(
                "ДТЕК ДнЕМ временно недоступен — переключаюсь на резервный источник YASNO",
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
        loc = f"📍 {html.escape(address_outage.address_display)} • Группа <b>{safe_group}</b>"
    else:
        loc = f"📍 {safe_region} ({safe_dso}) • Группа <b>{safe_group}</b>"
    header = f"<b>{safe_title}</b>\n{loc}"
    return f"{header}\n\n" + "\n".join(lines)


def _format_live_status_text(
    schedule: GroupSchedule,
    address_outage: AddressOutage | None = None,
) -> str:
    now_kyiv = datetime.now(KYIV_TZ)
    today = schedule.today
    lines = [
        f"⚡ <b>Статус отключений • Группа {html.escape(schedule.group)}</b>",
    ]
    if address_outage is not None:
        lines.append(f"📍 {html.escape(address_outage.address_display)} (ДТЕК {html.escape(schedule.dso_name)})")
    else:
        lines.append(f"📍 {html.escape(schedule.region_name)} ({html.escape(schedule.dso_name)})")
    lines.append(f"🕒 Киевское время: {now_kyiv.strftime('%d.%m.%Y %H:%M')}")
    lines.append("")

    if address_outage is not None and address_outage.is_outage:
        reason = html.escape(address_outage.sub_type or "Аварийное отключение")
        lines.append(f"🚨 <b>АВАРИЯ ПО ВАШЕМУ АДРЕСУ:</b> {reason}")
        if address_outage.start_date:
            lines.append(f"Начало: {html.escape(address_outage.start_date)}")
        if address_outage.end_date:
            lines.append(f"Ориентировочное включение: <b>{html.escape(address_outage.end_date)}</b>")
        lines.append("")

    if today is None or not today.is_published:
        lines.append("⏳ График на сегодня ещё не опубликован.")
    elif today.is_emergency:
        lines.append("⚠️ Сейчас действуют <b>экстренные отключения</b>.")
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
                    f"🔴 <b>По графику сейчас отключение</b>\n"
                    f"Включение: <b>{end_str}</b> (через {format_duration(rem)})"
                )
                break
        if not in_outage:
            next_start = next((s for s, _ in intervals if s > now_min), None)
            if next_start is not None:
                rem = next_start - now_min
                lines.append(
                    f"🟢 <b>По графику сейчас свет есть</b>\n"
                    f"Следующее отключение: <b>{format_minutes(next_start)}</b> (через {format_duration(rem)})"
                )
            else:
                lines.append("🟢 <b>По графику сейчас свет есть</b>\nОтключений до конца дня не запланировано.")

    lines.append("")
    lines.append(summarize_day_for_caption("Сегодня", schedule.today))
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
        logger.info("Зарегистрирован новый чат: %s", chat_id)

    await update.message.reply_text(
        f"⏳ Получаю актуальный график YASNO (группа {config.group}) и проверяю статус по адресу..."
    )

    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception as exc:
        logger.exception("Ошибка при получении графика по команде /start")
        await update.message.reply_text(
            f"❌ Не удалось получить данные от YASNO: {exc}\n"
            f"Автоматическая проверка продолжит работать каждые {config.check_interval_minutes} мин."
        )
        return

    lines = [
        summarize_day_for_caption("Сегодня", schedule.today),
        summarize_day_for_caption("Завтра", schedule.tomorrow),
    ]
    addr_line = summarize_address_outage_for_caption(address_outage)
    if addr_line:
        lines.append(addr_line)
    lines.extend([
        "",
        f"🔔 Автопроверка каждые {config.check_interval_minutes} мин. "
        "Пришлю новую картинку, если график изменится, появится на завтра или случится авария по адресу.",
    ])

    badge = "Авария по адресу" if (address_outage and address_outage.is_outage) else "Актуальный график"
    await _send_schedule_photo(
        bot=context.bot,
        chat_id=chat_id,
        schedule=schedule,
        title=f"⚡ График отключений • Группа {schedule.group}",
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
        logger.exception("Ошибка при получении графика по команде /now|/schedule")
        await update.message.reply_text(f"❌ Не удалось получить данные от YASNO: {exc}")
        return

    lines = [
        summarize_day_for_caption("Сегодня", schedule.today),
        summarize_day_for_caption("Завтра", schedule.tomorrow),
    ]
    addr_line = summarize_address_outage_for_caption(address_outage)
    if addr_line:
        lines.append(addr_line)

    badge = "Авария по адресу" if (address_outage and address_outage.is_outage) else None
    await _send_schedule_photo(
        bot=context.bot,
        chat_id=chat_id,
        schedule=schedule,
        title=f"⚡ Актуальный график • Группа {schedule.group}",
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
        logger.exception("Ошибка при получении статуса по команде /status")
        await update.message.reply_text(f"❌ Не удалось получить данные от YASNO: {exc}")
        return

    await update.message.reply_text(
        _format_live_status_text(schedule, address_outage=address_outage),
        parse_mode=ParseMode.HTML,
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    config: Config = context.bot_data["config"]
    addr_info = (
        f"\nАдрес (ДТЕК ДнЕМ): {html.escape(config.dtek_city)}, "
        f"{html.escape(config.dtek_street)}, {html.escape(config.dtek_house)}"
        if config.dtek_enabled
        else ""
    )
    text = (
        f"<b>Бот мониторинга отключений YASNO + ДТЕК ДнЕМ</b>\n"
        f"Регион: {html.escape(config.region_name)} ({html.escape(config.dso_name)}) • Группа <b>{html.escape(config.group)}</b>"
        f"{addr_info}\n\n"
        "<b>Команды:</b>\n"
        "/start — подписаться на обновления и получить график картинкой\n"
        "/now или /schedule — получить свежую картинку графика и статус по адресу\n"
        "/status — краткий текстовый статус (свет сейчас + аварии по адресу)\n"
        "/help — показать эту справку\n\n"
        f"Автопроверка выполняется каждые {config.check_interval_minutes} мин."
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def check_schedule_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    state: StateManager = context.bot_data["state"]
    yasno: YasnoClient = context.bot_data["yasno"]
    dtek: DtekAddressClient | None = context.bot_data["dtek"]

    if not state.chat_ids:
        logger.info("Нет зарегистрированных chat_id. Ожидаю /start от пользователя или TELEGRAM_CHAT_ID в .env.")
        return

    try:
        schedule, address_outage = await _fetch_all_data(yasno, dtek)
    except Exception:
        logger.exception("Ошибка при проверке YASNO API")
        return

    change = state.evaluate_changes(schedule, address_outage=address_outage)
    if not change.should_notify:
        logger.info("Проверка YASNO + ДТЕК: изменений нет (группа %s).", schedule.group)
        return

    logger.info("Обнаружено обновление: %s", change.reason_title)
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
            logger.info("График отправлен в чат %s", chat_id)
        except Exception:
            logger.exception("Не удалось отправить график в чат %s", chat_id)

    if delivered_any:
        state.commit_schedule(schedule, address_outage=address_outage)


def main() -> None:
    config = Config.from_env()
    if not config.bot_token:
        print(
            "Ошибка: не задан TELEGRAM_BOT_TOKEN.\n"
            "Скопируйте .env.example в .env и впишите токен бота, полученный от @BotFather.",
            file=sys.stderr,
        )
        sys.exit(1)

    state = StateManager(config.state_file, default_chat_id=config.chat_id)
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
            "Ошибка: JobQueue недоступен. Установите зависимости: pip install -r requirements.txt",
            file=sys.stderr,
        )
        sys.exit(1)

    application.job_queue.run_repeating(
        check_schedule_job,
        interval=config.check_interval_minutes * 60,
        first=3,
        name="yasno_schedule_monitor",
    )

    logger.info(
        "Бот запущен. Регион: %s (%s), Группа: %s, Адрес ДТЕК: %s, Интервал: %d мин.",
        config.region_name,
        config.dso_name,
        config.group,
        f"{config.dtek_city}, {config.dtek_street}, {config.dtek_house}" if dtek else "выкл",
        config.check_interval_minutes,
    )
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
