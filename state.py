from __future__ import annotations

import html
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import KYIV_TZ
from dtek_client import AddressOutage
from yasno_client import DaySchedule, GroupSchedule


def format_minutes(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}"


def format_duration(minutes: int) -> str:
    h, m = divmod(max(0, minutes), 60)
    if h and m:
        return f"{h}ч {m}м"
    if h:
        return f"{h}ч"
    return f"{m}м"


def summarize_day_for_caption(label: str, day: DaySchedule | None) -> str:
    if day is None or not day.is_published:
        return f"• <b>{label}:</b> график ещё не опубликован"
    if day.is_emergency:
        return f"• <b>{label} ({day.date_key}):</b> ⚠️ экстренные отключения"
    intervals = day.outage_intervals()
    if not intervals:
        return f"• <b>{label} ({day.date_key}):</b> отключений не запланировано"
    parts = [f"{format_minutes(s)}–{format_minutes(e)}" for s, e in intervals]
    total = format_duration(day.total_outage_minutes())
    return f"• <b>{label} ({day.date_key}):</b> {', '.join(parts)} (всего {total})"


def summarize_address_outage_for_caption(address_outage: AddressOutage | None) -> str | None:
    if address_outage is None:
        return None
    addr = html.escape(address_outage.address_display)
    if not address_outage.is_outage:
        return f"• <b>Адрес ({addr}):</b> аварийных отключений нет"
    reason = html.escape(address_outage.sub_type or "Зафиксировано отключение по адресу")
    parts = [f"🚨 <b>Авария по адресу ({addr}):</b> {reason}"]
    if address_outage.start_date:
        parts.append(f"  Начало: {html.escape(address_outage.start_date)}")
    if address_outage.end_date:
        parts.append(f"  Ориентировочное включение: <b>{html.escape(address_outage.end_date)}</b>")
    return "\n".join(parts)


@dataclass(frozen=True)
class ChangeResult:
    should_notify: bool
    reason_title: str
    caption_lines: list[str]
    badge_text: str | None


class StateManager:
    def __init__(self, path: Path, default_chat_id: int | None = None) -> None:
        self.path = path
        self.chat_ids: list[int] = []
        self.initial_sent: bool = False
        self.days: dict[str, dict[str, Any]] = {}
        self.address_outage: dict[str, Any] | None = None
        self._load()
        if default_chat_id is not None and default_chat_id not in self.chat_ids:
            self.chat_ids.append(default_chat_id)
            self._save()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        raw_chats = raw.get("chat_ids") or []
        self.chat_ids = [
            int(c) for c in raw_chats if isinstance(c, (int, str)) and str(c).lstrip("-").isdigit()
        ]
        self.initial_sent = bool(raw.get("initial_sent", False))
        raw_days = raw.get("days")
        if isinstance(raw_days, dict):
            self.days = raw_days
        raw_addr = raw.get("address_outage")
        if isinstance(raw_addr, dict):
            self.address_outage = raw_addr

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "chat_ids": self.chat_ids,
            "initial_sent": self.initial_sent,
            "days": self.days,
            "address_outage": self.address_outage,
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=".state_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass

    def register_chat(self, chat_id: int) -> bool:
        """Add chat_id if missing. Returns True if newly added."""
        if chat_id in self.chat_ids:
            return False
        self.chat_ids.append(chat_id)
        self._save()
        return True

    @staticmethod
    def _day_snapshot(day: DaySchedule) -> dict[str, Any]:
        return {
            "published": day.is_published,
            "fingerprint": day.fingerprint(),
        }

    def evaluate_changes(
        self,
        schedule: GroupSchedule,
        address_outage: AddressOutage | None = None,
    ) -> ChangeResult:
        caption_lines = [
            summarize_day_for_caption("Сегодня", schedule.today),
            summarize_day_for_caption("Завтра", schedule.tomorrow),
        ]
        addr_line = summarize_address_outage_for_caption(address_outage)
        if addr_line:
            caption_lines.append(addr_line)

        if not self.initial_sent:
            badge = "Авария по адресу" if (address_outage and address_outage.is_outage) else "Актуальный график"
            return ChangeResult(
                should_notify=True,
                reason_title=f"⚡ График отключений • Группа {schedule.group}",
                caption_lines=caption_lines,
                badge_text=badge,
            )

        events: list[str] = []
        badge: str | None = None

        # 1. Check DTEK address-level local emergency / repair outage
        if address_outage is not None:
            curr_addr = address_outage.fingerprint()
            prev_addr = self.address_outage
            prev_active = bool(prev_addr.get("is_outage")) if isinstance(prev_addr, dict) else False
            if address_outage.is_outage and not prev_active:
                events.append("🚨 Зафиксирована авария по вашему адресу")
                badge = "Авария по адресу"
            elif address_outage.is_outage and prev_active and prev_addr != curr_addr:
                events.append("🔄 Обновилась информация об аварии по адресу")
                badge = "Авария по адресу"
            elif not address_outage.is_outage and prev_active:
                events.append("✅ Авария по вашему адресу завершена")
                badge = "Авария завершена"

        # 2. Check today's YASNO group schedule
        today = schedule.today
        if today is not None:
            prev_today = self.days.get(today.date_key)
            curr_snap = self._day_snapshot(today)
            if prev_today is None:
                if today.is_published:
                    if today.is_emergency:
                        events.append("⚠️ Введены экстренные отключения на сегодня")
                        if badge is None:
                            badge = "Экстренные отключения"
                    else:
                        events.append("🔄 Появился график на сегодня")
                        if badge is None:
                            badge = "Обновлено"
            elif prev_today != curr_snap:
                if today.is_emergency and prev_today.get("fingerprint", {}).get("status") != "EmergencyShutdowns":
                    events.append("⚠️ Введены экстренные отключения на сегодня")
                    if badge is None:
                        badge = "Экстренные отключения"
                elif not prev_today.get("published") and today.is_published:
                    events.append("🔄 Появился график на сегодня")
                    if badge is None:
                        badge = "Обновлено"
                else:
                    events.append("🔄 График на сегодня обновился")
                    if badge is None:
                        badge = "Обновлено"

        # 3. Check tomorrow's YASNO group schedule
        tomorrow = schedule.tomorrow
        if tomorrow is not None and tomorrow.is_published:
            prev_tomorrow = self.days.get(tomorrow.date_key)
            curr_tomorrow_snap = self._day_snapshot(tomorrow)
            if prev_tomorrow is None or not prev_tomorrow.get("published"):
                events.append("📅 Появился график на завтра")
                if badge is None:
                    badge = "График на завтра"
            elif prev_tomorrow != curr_tomorrow_snap:
                events.append("🔄 График на завтра изменился")
                if badge is None:
                    badge = "Завтра изменено"

        if not events:
            return ChangeResult(
                should_notify=False,
                reason_title="",
                caption_lines=caption_lines,
                badge_text=None,
            )

        return ChangeResult(
            should_notify=True,
            reason_title=" / ".join(events),
            caption_lines=caption_lines,
            badge_text=badge,
        )

    def commit_schedule(
        self,
        schedule: GroupSchedule,
        address_outage: AddressOutage | None = None,
    ) -> None:
        self.initial_sent = True
        if schedule.today is not None:
            self.days[schedule.today.date_key] = self._day_snapshot(schedule.today)
        if schedule.tomorrow is not None:
            self.days[schedule.tomorrow.date_key] = self._day_snapshot(schedule.tomorrow)
        if address_outage is not None:
            self.address_outage = address_outage.fingerprint()

        cutoff = (datetime.now(KYIV_TZ).date() - timedelta(days=2)).strftime("%Y-%m-%d")
        self.days = {k: v for k, v in self.days.items() if k >= cutoff}
        self._save()
