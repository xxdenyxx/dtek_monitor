from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from PIL import Image

from config import KYIV_TZ
from dtek_client import AddressOutage, parse_dtek_fact_schedule, parse_dtek_house_response
from image_generator import render_schedule_image
from state import StateManager
from yasno_client import (
    DaySchedule,
    GroupSchedule,
    TimeSlot,
    parse_planned_outages_payload,
)


class YasnoParsingTests(unittest.TestCase):
    def test_parse_slots_and_statuses(self) -> None:
        payload = {
            "6.2": {
                "today": {
                    "date": "2026-11-21T00:00:00+02:00",
                    "status": "ScheduleApplies",
                    "slots": [
                        {"start": 0, "end": 180, "type": "NotPlanned"},
                        {"start": 180, "end": 390, "type": "Definite"},
                        {"start": 390, "end": 420, "type": "Definite"},
                        {"start": 420, "end": 1440, "type": "NotPlaned"},
                    ],
                },
                "tomorrow": {
                    "date": "2026-11-22T00:00:00+02:00",
                    "status": "WaitingForSchedule",
                    "slots": [],
                },
                "updatedOn": "2026-11-21T10:00:00+00:00",
            }
        }

        sched = parse_planned_outages_payload(payload, "6.2", "Дніпро", "ДнЕМ")
        self.assertIsNotNone(sched.today)
        assert sched.today is not None
        self.assertTrue(sched.today.is_published)
        self.assertFalse(sched.today.is_emergency)
        self.assertEqual(sched.today.date_key, "2026-11-21")
        # Merged contiguous Definite slots (180..390 + 390..420 -> 180..420)
        self.assertEqual(sched.today.outage_intervals(), [(180, 420)])
        self.assertEqual(sched.today.total_outage_minutes(), 240)
        self.assertEqual(sched.today.total_light_minutes(), 1200)

        self.assertIsNotNone(sched.tomorrow)
        assert sched.tomorrow is not None
        self.assertFalse(sched.tomorrow.is_published)

    def test_parse_emergency_shutdowns(self) -> None:
        payload = {
            "6.2": {
                "today": {
                    "date": "2026-11-21T00:00:00+02:00",
                    "status": "EmergencyShutdowns",
                    "slots": [],
                },
                "tomorrow": {
                    "date": "2026-11-22T00:00:00+02:00",
                    "status": "WaitingForSchedule",
                    "slots": [],
                },
            }
        }
        sched = parse_planned_outages_payload(payload, "6.2", "Дніпро", "ДнЕМ")
        assert sched.today is not None
        self.assertTrue(sched.today.is_published)
        self.assertTrue(sched.today.is_emergency)


class StateManagerTests(unittest.TestCase):
    def _make_day(self, date_key: str, status: str, outages: list[tuple[int, int]]) -> DaySchedule:
        slots: list[TimeSlot] = []
        cursor = 0
        for s, e in outages:
            if s > cursor:
                slots.append(TimeSlot(cursor, s, "power_on"))
            slots.append(TimeSlot(s, e, "definite"))
            cursor = e
        if cursor < 1440:
            slots.append(TimeSlot(cursor, 1440, "power_on"))
        return DaySchedule(
            date_iso=f"{date_key}T00:00:00+02:00",
            date_key=date_key,
            status=status,
            slots=slots,
        )

    def test_change_lifecycle_and_midnight_rollover(self) -> None:
        today_key = datetime.now(KYIV_TZ).strftime("%Y-%m-%d")
        # Use today_key and next day relative to current date so pruning never strips them
        from datetime import date, timedelta

        d0 = date.fromisoformat(today_key)
        d1 = d0 + timedelta(days=1)
        d2 = d0 + timedelta(days=2)
        k0, k1, k2 = d0.isoformat(), d1.isoformat(), d2.isoformat()

        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            sm = StateManager(state_path, default_chat_id=12345)

            # 1. Initial send
            s1 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=self._make_day(k0, "ScheduleApplies", [(180, 390), (840, 1080)]),
                tomorrow=DaySchedule(f"{k1}T00:00:00+02:00", k1, "WaitingForSchedule", []),
                updated_on=None,
            )
            res = sm.evaluate_changes(s1)
            self.assertTrue(res.should_notify)
            sm.commit_schedule(s1)

            # 2. No change -> silence
            res_same = sm.evaluate_changes(s1)
            self.assertFalse(res_same.should_notify)

            # 3. Today changes -> notify
            s2 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=self._make_day(k0, "ScheduleApplies", [(180, 420), (840, 1080)]),
                tomorrow=s1.tomorrow,
                updated_on=None,
            )
            res_today = sm.evaluate_changes(s2)
            self.assertTrue(res_today.should_notify)
            self.assertIn("сегодня", res_today.reason_title.lower())
            sm.commit_schedule(s2)

            # 4. Tomorrow appears -> notify
            s3 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=s2.today,
                tomorrow=self._make_day(k1, "ScheduleApplies", [(300, 540)]),
                updated_on=None,
            )
            res_tom_new = sm.evaluate_changes(s3)
            self.assertTrue(res_tom_new.should_notify)
            self.assertIn("завтра", res_tom_new.reason_title.lower())
            sm.commit_schedule(s3)

            # 5. Tomorrow changes -> notify
            s4 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=s3.today,
                tomorrow=self._make_day(k1, "ScheduleApplies", [(300, 540), (1020, 1200)]),
                updated_on=None,
            )
            res_tom_upd = sm.evaluate_changes(s4)
            self.assertTrue(res_tom_upd.should_notify)
            self.assertIn("изменился", res_tom_upd.reason_title.lower())
            sm.commit_schedule(s4)

            # 6. Midnight rollover: k1 becomes today with identical schedule, k2 is unpublished tomorrow -> NO spam
            s5 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=s4.tomorrow,
                tomorrow=DaySchedule(f"{k2}T00:00:00+02:00", k2, "WaitingForSchedule", []),
                updated_on=None,
            )
            res_rollover = sm.evaluate_changes(s5)
            self.assertFalse(res_rollover.should_notify)

            # 7. Emergency shutdown alert -> notify
            s6 = GroupSchedule(
                group="6.2",
                region_name="Дніпро",
                dso_name="ДнЕМ",
                today=DaySchedule(f"{k1}T00:00:00+02:00", k1, "EmergencyShutdowns", []),
                tomorrow=s5.tomorrow,
                updated_on=None,
            )
            res_emerg = sm.evaluate_changes(s6)
            self.assertTrue(res_emerg.should_notify)
            self.assertIn("экстрен", res_emerg.reason_title.lower())

            # Verify persistence reload
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["chat_ids"], [12345])
            self.assertTrue(raw["initial_sent"])


class ImageGeneratorTests(unittest.TestCase):
    def test_render_synthetic_rich_and_emergency(self) -> None:
        now_dt = datetime(2026, 11, 21, 14, 25, tzinfo=KYIV_TZ)
        today_rich = DaySchedule(
            date_iso="2026-11-21T00:00:00+02:00",
            date_key="2026-11-21",
            status="ScheduleApplies",
            slots=[
                TimeSlot(0, 150, "power_on"),
                TimeSlot(150, 390, "definite"),
                TimeSlot(390, 720, "power_on"),
                TimeSlot(720, 930, "definite"),
                TimeSlot(930, 1140, "power_on"),
                TimeSlot(1140, 1320, "definite"),
                TimeSlot(1320, 1440, "power_on"),
            ],
        )
        tomorrow_rich = DaySchedule(
            date_iso="2026-11-22T00:00:00+02:00",
            date_key="2026-11-22",
            status="ScheduleApplies",
            slots=[
                TimeSlot(0, 480, "power_on"),
                TimeSlot(480, 690, "definite"),
                TimeSlot(690, 1080, "power_on"),
                TimeSlot(1080, 1290, "definite"),
                TimeSlot(1290, 1440, "power_on"),
            ],
        )
        sched_rich = GroupSchedule("6.2", "Дніпро", "ДнЕМ", today_rich, tomorrow_rich, None)
        png1 = render_schedule_image(sched_rich, badge_text="Обновлено", now_dt=now_dt)
        im1 = Image.open(io.BytesIO(png1))
        self.assertEqual(im1.format, "PNG")
        self.assertEqual(im1.width, 1200)

        sched_emerg = GroupSchedule(
            "6.2",
            "Дніпро",
            "ДнЕМ",
            DaySchedule("2026-11-21T00:00:00+02:00", "2026-11-21", "EmergencyShutdowns", []),
            DaySchedule("2026-11-22T00:00:00+02:00", "2026-11-22", "WaitingForSchedule", []),
            None,
        )
        png2 = render_schedule_image(sched_emerg, badge_text="Экстренные отключения", now_dt=now_dt)
        im2 = Image.open(io.BytesIO(png2))
        self.assertEqual(im2.format, "PNG")
        self.assertEqual(im2.width, 1200)

        local_outage = AddressOutage(
            city="м. Дніпро",
            street="вул. Центральна",
            house="1",
            is_outage=True,
            outage_type="2",
            sub_type="Аварійне відключення (пошкодження на лінії 6 кВ)",
            start_date="13:40 21.11.2026",
            end_date="17:30 21.11.2026",
            updated_at="14:20 21.11.2026",
        )
        png3 = render_schedule_image(
            sched_rich,
            badge_text="Авария по адресу",
            now_dt=now_dt,
            address_outage=local_outage,
        )
        im3 = Image.open(io.BytesIO(png3))
        self.assertEqual(im3.format, "PNG")
        self.assertEqual(im3.width, 1200)
        self.assertGreater(im3.height, im1.height)


class DtekAddressTests(unittest.TestCase):
    def test_parse_dtek_fact_schedule_half_hours(self) -> None:
        # 2026-11-22 00:00:00+02:00 = 1795298400
        hours = {str(h): "yes" for h in range(1, 25)}
        hours["18"] = "second"  # 17:30 - 18:00
        hours["19"] = "no"      # 18:00 - 19:00
        hours["20"] = "first"   # 19:00 - 19:30
        fact = {
            "today": 1795298400,
            "update": "21.11.2026 23:32",
            "data": {
                "1795298400": {"GPV6.2": hours},
            },
        }
        sched = parse_dtek_fact_schedule(fact, group="6.2")
        self.assertIsNotNone(sched.today)
        assert sched.today is not None
        self.assertEqual(sched.today.date_key, "2026-11-22")
        self.assertTrue(sched.today.is_published)
        # 17:30 (1050) to 19:30 (1170) merged into one continuous interval
        self.assertEqual(sched.today.outage_intervals(), [(1050, 1170)])
        self.assertEqual(sched.today.total_outage_minutes(), 120)
        self.assertIsNotNone(sched.tomorrow)
        assert sched.tomorrow is not None
        self.assertFalse(sched.tomorrow.is_published)

    def test_parse_dtek_house_normal_and_outage(self) -> None:
        normal_payload = {
            "result": True,
            "updateTimestamp": "00:03 22.11.2026",
            "data": {
                "1": {
                    "sub_type": "",
                    "start_date": "",
                    "end_date": "",
                    "type": "",
                    "sub_type_reason": ["GPV12.1"],
                }
            },
        }
        a1 = parse_dtek_house_response(normal_payload, "м. Дніпро", "вул. Центральна", "1")
        self.assertFalse(a1.is_outage)
        self.assertEqual(a1.address_display, "м. Дніпро, вул. Центральна, 1")

        outage_payload = {
            "result": True,
            "updateTimestamp": "14:20 22.11.2026",
            "data": {
                "1": {
                    "sub_type": "Аварійне відключення",
                    "start_date": "14:10 22.11.2026",
                    "end_date": "18:00 22.11.2026",
                    "type": "2",
                    "sub_type_reason": ["GPV12.1"],
                }
            },
        }
        a2 = parse_dtek_house_response(outage_payload, "м. Дніпро", "вул. Центральна", "1")
        self.assertTrue(a2.is_outage)
        self.assertEqual(a2.end_date, "18:00 22.11.2026")

    def test_state_manager_address_outage_alerts(self) -> None:
        today_key = datetime.now(KYIV_TZ).strftime("%Y-%m-%d")
        sched = GroupSchedule(
            group="12.1",
            region_name="Дніпро",
            dso_name="ДнЕМ",
            today=DaySchedule(f"{today_key}T00:00:00+02:00", today_key, "ScheduleApplies", [TimeSlot(0, 1440, "power_on")]),
            tomorrow=None,
            updated_on=None,
        )
        ok_addr = AddressOutage("м. Дніпро", "вул. Центральна", "1", False, "", "", "", "")
        bad_addr_1 = AddressOutage(
            "м. Дніпро", "вул. Центральна", "1", True, "2", "Аварійне відключення", "14:10", "17:00"
        )
        bad_addr_2 = AddressOutage(
            "м. Дніпро", "вул. Центральна", "1", True, "2", "Аварійне відключення", "14:10", "19:00"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            sm = StateManager(Path(tmpdir) / "state.json", default_chat_id=1)
            sm.commit_schedule(sched, address_outage=ok_addr)

            # No change
            self.assertFalse(sm.evaluate_changes(sched, address_outage=ok_addr).should_notify)

            # Local outage starts -> notify
            r1 = sm.evaluate_changes(sched, address_outage=bad_addr_1)
            self.assertTrue(r1.should_notify)
            self.assertIn("авария", r1.reason_title.lower())
            sm.commit_schedule(sched, address_outage=bad_addr_1)

            # Same outage -> silence
            self.assertFalse(sm.evaluate_changes(sched, address_outage=bad_addr_1).should_notify)

            # Estimated end_date changed -> notify
            r2 = sm.evaluate_changes(sched, address_outage=bad_addr_2)
            self.assertTrue(r2.should_notify)
            self.assertIn("обновилась", r2.reason_title.lower())
            sm.commit_schedule(sched, address_outage=bad_addr_2)

            # Outage ended -> notify
            r3 = sm.evaluate_changes(sched, address_outage=ok_addr)
            self.assertTrue(r3.should_notify)
            self.assertIn("завершена", r3.reason_title.lower())


if __name__ == "__main__":
    unittest.main()
