from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from config import KYIV_TZ
from yasno_client import DaySchedule, GroupSchedule, TimeSlot, merge_slots

SHUTDOWNS_URL = "https://www.dtek-dnem.com.ua/ua/shutdowns"
AJAX_URL = "https://www.dtek-dnem.com.ua/ua/ajax"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en;q=0.7",
}

CSRF_RE = re.compile(r'<meta\s+name="csrf-token"\s+content="([^"]+)"')
FACT_RE_SCRIPT = re.compile(r"DisconSchedule\.fact\s*=\s*(\{.*?\})\s*</script>", re.S)
FACT_RE_SEMI = re.compile(r"DisconSchedule\.fact\s*=\s*(\{.*?\})\s*;", re.S)


class DtekApiError(RuntimeError):
    """Виняток, коли запит до ДТЕК ДнЕМ не вдався або повернув неочікувані дані."""


@dataclass(frozen=True)
class AddressOutage:
    city: str
    street: str
    house: str
    is_outage: bool
    outage_type: str
    sub_type: str
    start_date: str
    end_date: str
    updated_at: str | None = None

    @property
    def address_display(self) -> str:
        return f"{self.city}, {self.street}, {self.house}"

    def fingerprint(self) -> dict[str, Any]:
        if not self.is_outage:
            return {"is_outage": False}
        return {
            "is_outage": True,
            "outage_type": self.outage_type,
            "sub_type": self.sub_type,
            "start_date": self.start_date,
            "end_date": self.end_date,
        }


def _is_scheduled_stabilization(sub_type: str) -> bool:
    """Повернути True, якщо це звичайне стабілізаційне відключення за графіком (не аварія)."""
    lowered = sub_type.strip().lower()
    if not lowered:
        return False
    if any(word in lowered for word in ("аварі", "екстрен", "без застосування", "ремонт")):
        return False
    return (
        "стабілізаційн" in lowered
        or "згідно графіку" in lowered
        or "згідно з графіком" in lowered
    )


def _dtek_hours_to_slots(hours_map: dict[str, Any]) -> list[TimeSlot]:
    """Перетворити мапу годин ДТЕК ('1'..'24' -> 'yes'|'no'|'first'|'second'|...) у список TimeSlot."""
    slots: list[TimeSlot] = []
    for hour in range(1, 25):
        state = str(hours_map.get(str(hour), "yes")).strip().lower()
        start = (hour - 1) * 60
        mid = start + 30
        end = hour * 60
        if state == "no":
            slots.append(TimeSlot(start, end, "definite"))
        elif state == "first":
            slots.append(TimeSlot(start, mid, "definite"))
            slots.append(TimeSlot(mid, end, "power_on"))
        elif state == "second":
            slots.append(TimeSlot(start, mid, "power_on"))
            slots.append(TimeSlot(mid, end, "definite"))
        elif state == "maybe":
            slots.append(TimeSlot(start, end, "possible"))
        elif state == "mfirst":
            slots.append(TimeSlot(start, mid, "possible"))
            slots.append(TimeSlot(mid, end, "power_on"))
        elif state == "msecond":
            slots.append(TimeSlot(start, mid, "power_on"))
            slots.append(TimeSlot(mid, end, "possible"))
        else:
            slots.append(TimeSlot(start, end, "power_on"))
    return merge_slots(slots)


def parse_dtek_fact_schedule(
    fact: dict[str, Any],
    group: str,
    region_name: str = "Дніпро",
    dso_name: str = "ДТЕК ДнЕМ",
) -> GroupSchedule:
    """Розібрати JSON DisconSchedule.fact від ДТЕК у GroupSchedule."""
    if not isinstance(fact, dict):
        raise DtekApiError("DisconSchedule.fact не є JSON-об'єктом.")

    data = fact.get("data")
    if not isinstance(data, dict) or not data:
        raise DtekApiError("У DisconSchedule.fact відсутні дані розкладу.")

    gpv_key = group if group.startswith("GPV") else f"GPV{group}"
    today_ts = fact.get("today")
    if isinstance(today_ts, (int, float)):
        today_dt = datetime.fromtimestamp(int(today_ts), tz=KYIV_TZ)
    else:
        today_dt = datetime.now(KYIV_TZ)
    today_date_key = today_dt.strftime("%Y-%m-%d")
    tomorrow_dt = today_dt + timedelta(days=1)
    tomorrow_date_key = tomorrow_dt.strftime("%Y-%m-%d")

    days_by_key: dict[str, DaySchedule] = {}
    for ts_str, groups_map in data.items():
        if not isinstance(groups_map, dict):
            continue
        hours_map = groups_map.get(gpv_key)
        if not isinstance(hours_map, dict):
            continue
        try:
            dt = datetime.fromtimestamp(int(ts_str), tz=KYIV_TZ)
        except (TypeError, ValueError):
            continue
        dkey = dt.strftime("%Y-%m-%d")
        slots = _dtek_hours_to_slots(hours_map)
        days_by_key[dkey] = DaySchedule(
            date_iso=dt.isoformat(),
            date_key=dkey,
            status="ScheduleApplies",
            slots=slots,
        )

    today_sched = days_by_key.get(today_date_key)
    if today_sched is None:
        today_sched = DaySchedule(
            date_iso=today_dt.isoformat(),
            date_key=today_date_key,
            status="WaitingForSchedule",
            slots=[],
        )

    tomorrow_sched = days_by_key.get(tomorrow_date_key)
    if tomorrow_sched is None:
        tomorrow_sched = DaySchedule(
            date_iso=tomorrow_dt.isoformat(),
            date_key=tomorrow_date_key,
            status="WaitingForSchedule",
            slots=[],
        )

    updated_on = str(fact.get("update") or "").strip() or None
    return GroupSchedule(
        group=group,
        region_name=region_name,
        dso_name=dso_name,
        today=today_sched,
        tomorrow=tomorrow_sched,
        updated_on=updated_on,
    )


def parse_dtek_house_response(
    payload: dict[str, Any],
    city: str,
    street: str,
    house: str,
) -> AddressOutage:
    if not isinstance(payload, dict) or not payload.get("result"):
        raise DtekApiError(f"ДТЕК повернув неуспішну відповідь для адреси {city}, {street}, {house}.")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise DtekApiError("У відповіді ДТЕК відсутній словник будинків 'data'.")

    house_key = house.strip()
    house_info = data.get(house_key)
    if house_info is None:
        lowered = house_key.lower()
        for k, v in data.items():
            if str(k).strip().lower() == lowered:
                house_info = v
                break

    if not isinstance(house_info, dict):
        sample = ", ".join(list(data.keys())[:10])
        raise DtekApiError(
            f"Будинок '{house}' не знайдено за адресою {city}, {street}. Приклади будинків: {sample}"
        )

    outage_type = str(house_info.get("type") or "").strip()
    sub_type = str(house_info.get("sub_type") or "").strip()
    start_date = str(house_info.get("start_date") or "").strip()
    end_date = str(house_info.get("end_date") or "").strip()
    updated_at = str(payload.get("updateTimestamp") or "").strip() or None

    is_outage = bool(sub_type or outage_type) and not _is_scheduled_stabilization(sub_type)

    return AddressOutage(
        city=city,
        street=street,
        house=house_key,
        is_outage=is_outage,
        outage_type=outage_type,
        sub_type=sub_type,
        start_date=start_date,
        end_date=end_date,
        updated_at=updated_at,
    )


def _extract_fact_json(html_text: str) -> dict[str, Any]:
    match = FACT_RE_SCRIPT.search(html_text) or FACT_RE_SEMI.search(html_text)
    if not match:
        raise DtekApiError("Не вдалося знайти DisconSchedule.fact на сторінці ДТЕК.")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise DtekApiError(f"Помилка розбору DisconSchedule.fact: {exc}") from exc


class DtekAddressClient:
    """Асинхронний клієнт ДТЕК ДнЕМ (dtek-dnem.com.ua): графік + аварії за адресою."""

    def __init__(
        self,
        city: str,
        street: str,
        house: str,
        group: str = "12.1",
        region_name: str = "Дніпро",
        timeout: float = 20.0,
    ) -> None:
        self.city = city.strip()
        self.street = street.strip()
        self.house = house.strip()
        self.group = group.strip()
        self.region_name = region_name.strip()
        self._timeout = timeout

    async def fetch_schedule_and_address(self) -> tuple[GroupSchedule, AddressOutage | None]:
        """Отримати графік групи (сьогодні/завтра) і, якщо задано адресу, статус аварій за адресою."""
        async with httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=self._timeout,
            follow_redirects=True,
        ) as client:
            page_resp = await client.get(SHUTDOWNS_URL)
            page_resp.raise_for_status()
            html_text = page_resp.text

            fact = _extract_fact_json(html_text)
            schedule = parse_dtek_fact_schedule(
                fact=fact,
                group=self.group,
                region_name=self.region_name,
                dso_name="ДТЕК ДнЕМ",
            )

            if not (self.city and self.street and self.house):
                return schedule, None

            match = CSRF_RE.search(html_text)
            if not match:
                raise DtekApiError("Не вдалося отримати CSRF-токен зі сторінки ДТЕК.")
            csrf_token = match.group(1)

            ajax_resp = await client.post(
                AJAX_URL,
                headers={
                    "X-CSRF-Token": csrf_token,
                    "X-Requested-With": "XMLHttpRequest",
                    "Origin": "https://www.dtek-dnem.com.ua",
                    "Referer": SHUTDOWNS_URL,
                },
                data={
                    "method": "getHomeNum",
                    "data[0][name]": "city",
                    "data[0][value]": self.city,
                    "data[1][name]": "street",
                    "data[1][value]": self.street,
                },
            )
            ajax_resp.raise_for_status()
            payload = ajax_resp.json()

        address_outage = parse_dtek_house_response(
            payload=payload,
            city=self.city,
            street=self.street,
            house=self.house,
        )
        return schedule, address_outage

    async def fetch_address_outage(self) -> AddressOutage | None:
        _, address_outage = await self.fetch_schedule_and_address()
        return address_outage
