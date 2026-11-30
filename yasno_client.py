from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from config import KYIV_TZ

REGIONS_URL = "https://app.yasno.ua/api/blackout-service/public/shutdowns/addresses/v2/regions"
PLANNED_OUTAGES_URL = (
    "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/"
    "{region_id}/dsos/{dso_id}/planned-outages"
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
}

UNPUBLISHED_STATUSES = {"WaitingForSchedule", "Unknown", ""}


class YasnoApiError(RuntimeError):
    """Виняток, коли API YASNO повертає неочікувані дані або їх не вдається розпізнати."""


def normalize_slot_type(raw_type: str | None) -> str:
    """Нормалізувати тип слоту YASNO у 'definite', 'possible' або 'power_on'."""
    value = (raw_type or "").strip().lower()
    if value in {"definite", "definite_outage"}:
        return "definite"
    if value in {"possible", "possible_outage", "probable"}:
        return "possible"
    # Обробляє NotPlanned, NotPlaned, PowerOn тощо
    return "power_on"


@dataclass(frozen=True)
class TimeSlot:
    start_min: int
    end_min: int
    slot_type: str  # 'definite' | 'possible' | 'power_on'


def merge_slots(slots: list[TimeSlot]) -> list[TimeSlot]:
    """Відсортувати та об'єднати суміжні слоти однакового типу."""
    if not slots:
        return []
    ordered = sorted(
        (
            TimeSlot(
                start_min=max(0, min(1440, s.start_min)),
                end_min=max(0, min(1440, s.end_min)),
                slot_type=s.slot_type,
            )
            for s in slots
            if s.end_min > s.start_min
        ),
        key=lambda s: (s.start_min, s.end_min),
    )
    if not ordered:
        return []
    merged: list[TimeSlot] = [ordered[0]]
    for slot in ordered[1:]:
        prev = merged[-1]
        if slot.slot_type == prev.slot_type and slot.start_min <= prev.end_min:
            merged[-1] = TimeSlot(
                start_min=prev.start_min,
                end_min=max(prev.end_min, slot.end_min),
                slot_type=prev.slot_type,
            )
        else:
            merged.append(slot)
    return merged


@dataclass(frozen=True)
class DaySchedule:
    date_iso: str
    date_key: str  # YYYY-MM-DD in Europe/Kyiv
    status: str
    slots: list[TimeSlot]

    @property
    def is_published(self) -> bool:
        if self.status in UNPUBLISHED_STATUSES:
            return False
        return bool(self.slots) or self.status in {
            "ScheduleApplies",
            "EmergencyShutdowns",
            "NoOutages",
        }

    @property
    def is_emergency(self) -> bool:
        return self.status == "EmergencyShutdowns"

    def outage_intervals(self, include_possible: bool = False) -> list[tuple[int, int]]:
        target_types = {"definite", "possible"} if include_possible else {"definite"}
        merged = merge_slots(
            [TimeSlot(s.start_min, s.end_min, "definite") for s in self.slots if s.slot_type in target_types]
        )
        return [(s.start_min, s.end_min) for s in merged]

    def total_outage_minutes(self) -> int:
        return sum(end - start for start, end in self.outage_intervals())

    def total_light_minutes(self) -> int:
        return max(0, 1440 - self.total_outage_minutes())

    def fingerprint(self) -> dict[str, Any]:
        merged = merge_slots(self.slots)
        return {
            "status": self.status,
            "slots": [[s.start_min, s.end_min, s.slot_type] for s in merged],
        }


@dataclass(frozen=True)
class GroupSchedule:
    group: str
    region_name: str
    dso_name: str
    today: DaySchedule | None
    tomorrow: DaySchedule | None
    updated_on: str | None


def parse_date_key(date_str: str | None, fallback_dt: datetime | None = None) -> tuple[str, str]:
    """Повернути (date_iso, YYYY-MM-DD) у часовому поясі Києва."""
    if date_str:
        cleaned = date_str.strip()
        try:
            dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KYIV_TZ)
            else:
                dt = dt.astimezone(KYIV_TZ)
            return cleaned, dt.strftime("%Y-%m-%d")
        except ValueError:
            if len(cleaned) >= 10:
                return cleaned, cleaned[:10]
    ref = fallback_dt or datetime.now(KYIV_TZ)
    return ref.isoformat(), ref.strftime("%Y-%m-%d")


def parse_day_schedule(raw_day: dict[str, Any] | None, fallback_dt: datetime | None = None) -> DaySchedule | None:
    if not isinstance(raw_day, dict):
        return None
    status = str(raw_day.get("status") or "").strip() or "Unknown"
    date_iso, date_key = parse_date_key(raw_day.get("date"), fallback_dt=fallback_dt)
    raw_slots = raw_day.get("slots") or []
    parsed_slots: list[TimeSlot] = []
    for item in raw_slots:
        if not isinstance(item, dict):
            continue
        try:
            start_min = int(item["start"])
            end_min = int(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        slot_type = normalize_slot_type(item.get("type"))
        parsed_slots.append(TimeSlot(start_min=start_min, end_min=end_min, slot_type=slot_type))
    return DaySchedule(
        date_iso=date_iso,
        date_key=date_key,
        status=status,
        slots=merge_slots(parsed_slots),
    )


def parse_planned_outages_payload(
    payload: dict[str, Any],
    group: str,
    region_name: str,
    dso_name: str,
) -> GroupSchedule:
    if not isinstance(payload, dict):
        raise YasnoApiError("Відповідь YASNO planned-outages не є JSON-об'єктом.")
    if group not in payload:
        available = ", ".join(sorted(str(k) for k in payload.keys())[:20])
        raise YasnoApiError(f"Групу '{group}' не знайдено у відповіді YASNO. Доступні: {available}")

    group_data = payload[group]
    if not isinstance(group_data, dict):
        raise YasnoApiError(f"Некоректні дані для групи '{group}'.")

    now_kyiv = datetime.now(KYIV_TZ)
    today = parse_day_schedule(group_data.get("today"), fallback_dt=now_kyiv)
    tomorrow = parse_day_schedule(group_data.get("tomorrow"))
    updated_on = group_data.get("updatedOn")
    return GroupSchedule(
        group=group,
        region_name=region_name,
        dso_name=dso_name,
        today=today,
        tomorrow=tomorrow,
        updated_on=str(updated_on) if updated_on else None,
    )


class YasnoClient:
    """Асинхронний клієнт до публічного API YASNO blackout-service."""

    def __init__(
        self,
        region_name: str = "Дніпро",
        dso_name: str = "ДнЕМ",
        group: str = "12.1",
        region_id: int | None = None,
        dso_id: int | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.region_name = region_name
        self.dso_name = dso_name
        self.group = group
        self._region_id = region_id
        self._dso_id = dso_id
        self._resolved_region_name = region_name
        self._resolved_dso_name = dso_name
        self._timeout = timeout

    @staticmethod
    def _match_text(candidate: str, query: str) -> bool:
        c = candidate.strip().lower()
        q = query.strip().lower()
        return c == q or q in c or c in q

    async def _resolve_ids(self, client: httpx.AsyncClient) -> tuple[int, int]:
        if self._region_id is not None and self._dso_id is not None:
            return self._region_id, self._dso_id

        resp = await client.get(REGIONS_URL)
        resp.raise_for_status()
        regions = resp.json()
        if not isinstance(regions, list):
            raise YasnoApiError("Неочікуваний формат списку регіонів YASNO.")

        matched_region: dict[str, Any] | None = None
        if self._region_id is not None:
            for r in regions:
                if isinstance(r, dict) and r.get("id") == self._region_id:
                    matched_region = r
                    break
        else:
            for r in regions:
                if not isinstance(r, dict):
                    continue
                name = str(r.get("value") or r.get("name") or "")
                if self._match_text(name, self.region_name):
                    matched_region = r
                    break

        if matched_region is None:
            available = ", ".join(
                str(r.get("value") or r.get("name") or r.get("id"))
                for r in regions
                if isinstance(r, dict)
            )
            raise YasnoApiError(
                f"Регіон '{self.region_name}' не знайдено в YASNO. Доступні: {available}"
            )

        self._region_id = int(matched_region["id"])
        self._resolved_region_name = str(
            matched_region.get("value") or matched_region.get("name") or self.region_name
        )

        dsos = matched_region.get("dsos") or []
        if not isinstance(dsos, list) or not dsos:
            raise YasnoApiError(f"Для регіону '{self._resolved_region_name}' не знайдено ОСР (DSO).")

        matched_dso: dict[str, Any] | None = None
        if self._dso_id is not None:
            for d in dsos:
                if isinstance(d, dict) and d.get("id") == self._dso_id:
                    matched_dso = d
                    break
        else:
            for d in dsos:
                if not isinstance(d, dict):
                    continue
                name = str(d.get("name") or d.get("value") or "")
                if self._match_text(name, self.dso_name):
                    matched_dso = d
                    break
            if matched_dso is None and len(dsos) == 1:
                matched_dso = dsos[0]
            elif matched_dso is None:
                matched_dso = dsos[0]

        if matched_dso is None:
            raise YasnoApiError(f"ОСР '{self.dso_name}' не знайдено для регіону '{self._resolved_region_name}'.")

        self._dso_id = int(matched_dso["id"])
        self._resolved_dso_name = str(
            matched_dso.get("name") or matched_dso.get("value") or self.dso_name
        )
        return self._region_id, self._dso_id

    async def fetch_schedule(self) -> GroupSchedule:
        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=self._timeout) as client:
            region_id, dso_id = await self._resolve_ids(client)
            url = PLANNED_OUTAGES_URL.format(region_id=region_id, dso_id=dso_id)
            resp = await client.get(url)
            resp.raise_for_status()
            payload = resp.json()

        return parse_planned_outages_payload(
            payload=payload,
            group=self.group,
            region_name=self._resolved_region_name,
            dso_name=self._resolved_dso_name,
        )
