from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config import KYIV_TZ
from dtek_client import AddressOutage
from yasno_client import DaySchedule, GroupSchedule

# Мінімалістична темна палітра
BG_COLOR = (15, 23, 42)          # #0F172A
CARD_BG = (30, 41, 59)           # #1E293B
CARD_BORDER = (51, 65, 85)       # #334155
SURFACE_ALT = (23, 33, 50)       # трохи темніша підкладка
TEXT_PRIMARY = (248, 250, 252)   # #F8FAFC
TEXT_SECONDARY = (203, 213, 225) # #CBD5E1
TEXT_MUTED = (148, 163, 184)     # #94A3B8

EMERALD = (16, 185, 129)         # #10B981
EMERALD_BG = (16, 62, 56)
EMERALD_BORDER = (22, 101, 84)

ROSE = (244, 63, 94)             # #F43F5E
ROSE_BG = (69, 26, 43)
ROSE_BORDER = (136, 36, 63)

AMBER = (245, 158, 11)           # #F59E0B
AMBER_BG = (66, 46, 20)
AMBER_BORDER = (120, 82, 26)

ACCENT_BLUE = (56, 189, 248)     # #38BDF8
GROUP_PILL_BG = (30, 58, 95)
GROUP_PILL_BORDER = (56, 139, 214)

WHITE = (255, 255, 255)
TICK_COLOR = (71, 85, 105)

WIDTH = 1200
PADDING_X = 48
CARD_RADIUS = 24
BAR_HEIGHT = 36

WEEKDAYS_UK = [
    "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд",
]
MONTHS_UK = [
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
]


def _find_font_path(candidates: list[str]) -> str | None:
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


class FontSet:
    def __init__(self) -> None:
        regular_path = _find_font_path([
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
        ])
        semibold_path = _find_font_path([
            r"C:\Windows\Fonts\seguisb.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        ])
        bold_path = _find_font_path([
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        ])

        self._regular_path = regular_path
        self._semibold_path = semibold_path or bold_path or regular_path
        self._bold_path = bold_path or semibold_path or regular_path

    def _load(self, path: str | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        if path:
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                pass
        return ImageFont.load_default()

    def regular(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        return self._load(self._regular_path, size)

    def semibold(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        return self._load(self._semibold_path, size)

    def bold(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        return self._load(self._bold_path, size)


FONTS = FontSet()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _draw_text_centered_y(
    draw: ImageDraw.ImageDraw,
    x: int,
    center_y: float,
    text: str,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    y = center_y - h / 2 - bbox[1]
    draw.text((x - bbox[0], y), text, font=font, fill=fill)
    return w


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.ImageFont,
    bg: tuple[int, int, int],
    border: tuple[int, int, int],
    text_color: tuple[int, int, int],
    pad_x: int = 16,
    height: int = 36,
    dot_color: tuple[int, int, int] | None = None,
) -> int:
    tw, _ = _text_size(draw, text, font)
    dot_extra = 16 if dot_color is not None else 0
    width = tw + pad_x * 2 + dot_extra
    draw.rounded_rectangle(
        [x, y, x + width, y + height],
        radius=height // 2,
        fill=bg,
        outline=border,
        width=1,
    )
    text_x = x + pad_x
    if dot_color is not None:
        r = 4
        cx = x + pad_x + r
        cy = y + height // 2
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=dot_color)
        text_x += dot_extra
    _draw_text_centered_y(draw, text_x, y + height / 2, text, font, text_color)
    return width


def _fmt_time(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}"


def _fmt_dur(minutes: int) -> str:
    h, m = divmod(max(0, minutes), 60)
    if h and m:
        return f"{h}г {m}хв"
    if h:
        return f"{h}г"
    return f"{m}хв"


def _fmt_date_uk(date_key: str) -> str:
    try:
        d = date.fromisoformat(date_key)
    except ValueError:
        return date_key
    wd = WEEKDAYS_UK[d.weekday()]
    mon = MONTHS_UK[d.month - 1]
    return f"{wd}, {d.day} {mon}"


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        w, _ = _text_size(draw, candidate, font)
        if w <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _measure_address_alert_height(
    draw: ImageDraw.ImageDraw,
    address_outage: AddressOutage | None,
    inner_width: int,
) -> int:
    if address_outage is None or not address_outage.is_outage:
        return 0
    reason_text = address_outage.sub_type or "Зафіксовано аварійне або позапланове відключення за вашою адресою."
    reason_lines = _wrap_text(draw, reason_text, FONTS.regular(17), inner_width)
    has_times = bool(address_outage.start_date or address_outage.end_date)
    # верхній відступ (22) + заголовок (34) + інтервал (10) + адреса (24) + інтервал (10) + рядки причини (по 24) + опційні плашки часу + нижній відступ (22)
    h = 22 + 34 + 10 + 24 + 10 + len(reason_lines) * 24 + 22
    if has_times:
        h += 16 + 34
    return h


def _draw_address_alert_card(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    address_outage: AddressOutage,
) -> int:
    pad = 28
    inner_w = width - pad * 2
    card_h = _measure_address_alert_height(draw, address_outage, inner_w)

    draw.rounded_rectangle(
        [x, y, x + width, y + card_h],
        radius=CARD_RADIUS,
        fill=ROSE_BG,
        outline=ROSE_BORDER,
        width=2,
    )

    cy = y + 22 + 17
    draw.ellipse([x + pad, cy - 6, x + pad + 12, cy + 6], fill=ROSE)
    _draw_text_centered_y(
        draw,
        x + pad + 22,
        cy,
        "Відключення за вашою адресою",
        FONTS.bold(22),
        TEXT_PRIMARY,
    )

    dtek_label = "ДТЕК ДнЕМ"
    dtek_font = FONTS.semibold(15)
    dw, _ = _text_size(draw, dtek_label, dtek_font)
    _draw_pill(
        draw,
        x + width - pad - (dw + 28),
        y + 22,
        dtek_label,
        dtek_font,
        SURFACE_ALT,
        ROSE_BORDER,
        TEXT_PRIMARY,
        pad_x=14,
        height=32,
    )

    cur_y = y + 22 + 34 + 10
    draw.text((x + pad, cur_y), address_outage.address_display, font=FONTS.semibold(18), fill=TEXT_PRIMARY)
    cur_y += 24 + 10

    reason_text = address_outage.sub_type or "Зафіксовано аварійне або позапланове відключення за вашою адресою."
    reason_font = FONTS.regular(17)
    for line in _wrap_text(draw, reason_text, reason_font, inner_w):
        draw.text((x + pad, cur_y), line, font=reason_font, fill=TEXT_SECONDARY)
        cur_y += 24

    if address_outage.start_date or address_outage.end_date:
        cur_y += 12
        px = x + pad
        pill_font = FONTS.semibold(15)
        if address_outage.start_date:
            w = _draw_pill(
                draw,
                px,
                cur_y,
                f"Початок: {address_outage.start_date}",
                pill_font,
                SURFACE_ALT,
                ROSE_BORDER,
                TEXT_SECONDARY,
                pad_x=14,
                height=34,
            )
            px += w + 12
        if address_outage.end_date:
            _draw_pill(
                draw,
                px,
                cur_y,
                f"Увімкнення (орієнт.): {address_outage.end_date}",
                pill_font,
                SURFACE_ALT,
                AMBER_BORDER,
                TEXT_PRIMARY,
                pad_x=14,
                height=34,
                dot_color=AMBER,
            )

    return card_h


def _compute_live_status(
    today: DaySchedule | None,
    now_kyiv: datetime,
    address_outage: AddressOutage | None = None,
) -> tuple[str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    """Повернути (текст_статусу, колір_крапки, колір_фону, колір_рамки)."""
    if address_outage is not None and address_outage.is_outage:
        if address_outage.end_date:
            return (
                f"Аварія за адресою  •  орієнтовне увімкнення: {address_outage.end_date}",
                ROSE,
                ROSE_BG,
                ROSE_BORDER,
            )
        return (
            "Зафіксовано аварійне відключення за вашою адресою (ДТЕК ДнЕМ)",
            ROSE,
            ROSE_BG,
            ROSE_BORDER,
        )
    if today is None or not today.is_published:
        return (
            "Графік на сьогодні ще не опублікований — очікуємо даних",
            AMBER,
            AMBER_BG,
            AMBER_BORDER,
        )
    if today.is_emergency:
        return (
            "Зараз діють екстрені відключення — плановий графік тимчасово не застосовується",
            ROSE,
            ROSE_BG,
            ROSE_BORDER,
        )

    now_min = now_kyiv.hour * 60 + now_kyiv.minute
    intervals = today.outage_intervals()

    for start, end in intervals:
        if start <= now_min < end:
            rem = end - now_min
            if end >= 1440:
                return (
                    "Зараз відключення  •  за графіком до кінця доби (00:00)",
                    ROSE,
                    ROSE_BG,
                    ROSE_BORDER,
                )
            return (
                f"Зараз відключення  •  увімкнення о {_fmt_time(end)} (через {_fmt_dur(rem)})",
                ROSE,
                ROSE_BG,
                ROSE_BORDER,
            )

    # Світло зараз є; шукаємо найближче відключення
    for start, _ in intervals:
        if start > now_min:
            rem = start - now_min
            return (
                f"Зараз світло є  •  до відключення {_fmt_dur(rem)} (о {_fmt_time(start)})",
                EMERALD,
                EMERALD_BG,
                EMERALD_BORDER,
            )

    return (
        "Зараз світло є  •  до кінця дня відключень не заплановано",
        EMERALD,
        EMERALD_BG,
        EMERALD_BORDER,
    )


def _layout_chips(
    draw: ImageDraw.ImageDraw,
    intervals: list[tuple[int, int]],
    max_width: int,
    chip_font: ImageFont.ImageFont,
    gap_x: int = 12,
    gap_y: int = 10,
    chip_height: int = 38,
) -> list[list[tuple[str, int]]]:
    """Розкласти плашки інтервалів відключень по рядках із переносом."""
    if not intervals:
        label = "Відключень не заплановано"
        tw, _ = _text_size(draw, label, chip_font)
        return [[(label, tw + 32 + 16)]]

    rows: list[list[tuple[str, int]]] = [[]]
    cur_x = 0
    for start, end in intervals:
        label = f"{_fmt_time(start)} – {_fmt_time(end)}  •  {_fmt_dur(end - start)}"
        tw, _ = _text_size(draw, label, chip_font)
        w = tw + 30 + 14  # pad_x * 2 + dot
        if rows[-1] and cur_x + w > max_width:
            rows.append([])
            cur_x = 0
        rows[-1].append((label, w))
        cur_x += w + gap_x
    return rows


def _measure_day_card_height(
    draw: ImageDraw.ImageDraw,
    day: DaySchedule | None,
    inner_width: int,
    chip_font: ImageFont.ImageFont,
) -> int:
    if day is None or not day.is_published:
        return 84
    if day.is_emergency:
        return 146

    chip_rows = _layout_chips(draw, day.outage_intervals(), inner_width, chip_font)
    chips_h = len(chip_rows) * 38 + max(0, len(chip_rows) - 1) * 10
    # Top padding (24) + header row (38) + gap (22) + bar (36) + ticks & labels (32) + gap (18) + chips + bottom padding (24)
    return 24 + 38 + 22 + BAR_HEIGHT + 32 + 18 + chips_h + 24


def _draw_timeline_bar(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    day: DaySchedule,
    now_minute: int | None,
) -> None:
    # Render bar onto an RGBA layer with rounded mask for razor-sharp corners
    bar_img = Image.new("RGBA", (width, BAR_HEIGHT), (0, 0, 0, 0))
    bar_draw = ImageDraw.Draw(bar_img)

    # Base color = power on
    bar_draw.rectangle([0, 0, width, BAR_HEIGHT], fill=(*EMERALD, 255))

    for slot in day.slots:
        if slot.slot_type == "power_on":
            continue
        sx = round(slot.start_min / 1440 * width)
        ex = round(slot.end_min / 1440 * width)
        if ex <= sx:
            continue
        color = ROSE if slot.slot_type == "definite" else AMBER
        bar_draw.rectangle([sx, 0, ex, BAR_HEIGHT], fill=(*color, 255))

    # Subtle vertical hour dividers inside the bar
    for h in range(1, 24):
        hx = round(h / 24 * width)
        bar_draw.line([(hx, 0), (hx, BAR_HEIGHT)], fill=(15, 23, 42, 70), width=1)

    mask = Image.new("L", (width, BAR_HEIGHT), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle([0, 0, width, BAR_HEIGHT], radius=10, fill=255)
    bar_img.putalpha(mask)
    img.paste(bar_img, (x, y), bar_img)

    # Hour ticks and labels below bar
    label_font = FONTS.regular(14)
    for h in range(0, 25, 2):
        hx = x + round(h / 24 * width)
        tick_h = 7 if h % 6 == 0 else 4
        draw.line([(hx, y + BAR_HEIGHT + 3), (hx, y + BAR_HEIGHT + 3 + tick_h)], fill=TICK_COLOR, width=1)
        label = f"{h:02d}"
        lw, _ = _text_size(draw, label, label_font)
        if h == 0:
            lx = x
        elif h == 24:
            lx = x + width - lw
        else:
            lx = hx - lw // 2
        draw.text((lx, y + BAR_HEIGHT + 12), label, font=label_font, fill=TEXT_MUTED)

    # "Now" needle
    if now_minute is not None:
        nx = x + round(max(0, min(1440, now_minute)) / 1440 * width)
        draw.line([(nx, y - 6), (nx, y + BAR_HEIGHT + 6)], fill=WHITE, width=3)
        draw.ellipse([nx - 5, y - 10, nx + 5, y], fill=WHITE)


def _draw_day_card(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    title_prefix: str,
    day: DaySchedule | None,
    fallback_date_key: str,
    now_minute: int | None,
) -> int:
    pad = 28
    inner_w = width - pad * 2
    chip_font = FONTS.semibold(16)
    card_h = _measure_day_card_height(draw, day, inner_w, chip_font)

    draw.rounded_rectangle(
        [x, y, x + width, y + card_h],
        radius=CARD_RADIUS,
        fill=CARD_BG,
        outline=CARD_BORDER,
        width=1,
    )

    date_key = day.date_key if day else fallback_date_key
    title_font = FONTS.bold(22)
    summary_font = FONTS.semibold(15)
    title_text = f"{title_prefix}  •  {_fmt_date_uk(date_key)}"

    if day is None or not day.is_published:
        _draw_text_centered_y(draw, x + pad, y + card_h / 2, title_text, title_font, TEXT_SECONDARY)
        pill_text = "Графік ще не опублікований"
        pw, _ = _text_size(draw, pill_text, summary_font)
        _draw_pill(
            draw,
            x + width - pad - (pw + 32 + 16),
            y + (card_h - 34) // 2,
            pill_text,
            summary_font,
            SURFACE_ALT,
            CARD_BORDER,
            TEXT_MUTED,
            pad_x=16,
            height=34,
            dot_color=AMBER,
        )
        return card_h

    header_cy = y + 24 + 18
    _draw_text_centered_y(draw, x + pad, header_cy, title_text, title_font, TEXT_PRIMARY)

    if day.is_emergency:
        emerg_label = "Екстрені відключення"
        ew, _ = _text_size(draw, emerg_label, summary_font)
        emerg_pill_w = ew + 28 + 14
        _draw_pill(
            draw,
            x + width - pad - emerg_pill_w,
            y + 24,
            emerg_label,
            summary_font,
            ROSE_BG,
            ROSE_BORDER,
            TEXT_PRIMARY,
            pad_x=14,
            height=34,
            dot_color=ROSE,
        )
        banner_y = y + 76
        draw.rounded_rectangle(
            [x + pad, banner_y, x + width - pad, banner_y + 46],
            radius=12,
            fill=SURFACE_ALT,
            outline=ROSE_BORDER,
            width=1,
        )
        _draw_text_centered_y(
            draw,
            x + pad + 16,
            banner_y + 23,
            "Погодинні графіки тимчасово не діють. Очікуйте на стабілізацію енергосистеми.",
            FONTS.regular(16),
            TEXT_SECONDARY,
        )
        return card_h

    outage_min = day.total_outage_minutes()
    light_min = day.total_light_minutes()

    light_text = f"Зі світлом: {_fmt_dur(light_min)}"
    outage_text = f"Без світла: {_fmt_dur(outage_min)}"
    lw, _ = _text_size(draw, light_text, summary_font)
    ow, _ = _text_size(draw, outage_text, summary_font)
    light_pill_w = lw + 28 + 14
    outage_pill_w = ow + 28 + 14

    right_x = x + width - pad
    _draw_pill(
        draw,
        right_x - light_pill_w,
        y + 24,
        light_text,
        summary_font,
        EMERALD_BG,
        EMERALD_BORDER,
        TEXT_PRIMARY,
        pad_x=14,
        height=34,
        dot_color=EMERALD,
    )
    _draw_pill(
        draw,
        right_x - light_pill_w - 10 - outage_pill_w,
        y + 24,
        outage_text,
        summary_font,
        ROSE_BG if outage_min > 0 else SURFACE_ALT,
        ROSE_BORDER if outage_min > 0 else CARD_BORDER,
        TEXT_PRIMARY if outage_min > 0 else TEXT_MUTED,
        pad_x=14,
        height=34,
        dot_color=ROSE if outage_min > 0 else TEXT_MUTED,
    )

    bar_y = y + 24 + 38 + 22
    _draw_timeline_bar(img, draw, x + pad, bar_y, inner_w, day, now_minute)

    chips_y = bar_y + BAR_HEIGHT + 32 + 18
    intervals = day.outage_intervals()
    rows = _layout_chips(draw, intervals, inner_w, chip_font)

    for row in rows:
        cx = x + pad
        for label, _ in row:
            if not intervals:
                w = _draw_pill(
                    draw,
                    cx,
                    chips_y,
                    label,
                    chip_font,
                    EMERALD_BG,
                    EMERALD_BORDER,
                    TEXT_PRIMARY,
                    pad_x=16,
                    height=38,
                    dot_color=EMERALD,
                )
            else:
                w = _draw_pill(
                    draw,
                    cx,
                    chips_y,
                    label,
                    chip_font,
                    SURFACE_ALT,
                    ROSE_BORDER,
                    TEXT_PRIMARY,
                    pad_x=15,
                    height=38,
                    dot_color=ROSE,
                )
            cx += w + 12
        chips_y += 38 + 10

    return card_h


def render_schedule_image(
    schedule: GroupSchedule,
    badge_text: str | None = None,
    now_dt: datetime | None = None,
    address_outage: AddressOutage | None = None,
) -> bytes:
    """Згенерувати мінімалістичну темну PNG-картку графіка та повернути байти PNG."""
    now_kyiv = (now_dt or datetime.now(KYIV_TZ)).astimezone(KYIV_TZ)
    today_date_key = schedule.today.date_key if schedule.today else now_kyiv.strftime("%Y-%m-%d")
    tomorrow_fallback_key = (date.fromisoformat(today_date_key) + timedelta(days=1)).strftime("%Y-%m-%d")

    inner_width = WIDTH - PADDING_X * 2
    card_inner_w = inner_width - 56

    # Тимчасове зображення для точного розрахунку розмірів тексту
    probe_img = Image.new("RGB", (WIDTH, 200), BG_COLOR)
    probe_draw = ImageDraw.Draw(probe_img)
    chip_font = FONTS.semibold(16)

    header_h = 84
    status_strip_h = 54
    alert_h = _measure_address_alert_height(probe_draw, address_outage, card_inner_w)
    today_h = _measure_day_card_height(probe_draw, schedule.today, card_inner_w, chip_font)
    tomorrow_h = _measure_day_card_height(probe_draw, schedule.tomorrow, card_inner_w, chip_font)
    footer_h = 34

    total_height = (
        36  # верхній відступ
        + header_h
        + 18
        + status_strip_h
        + (18 + alert_h if alert_h > 0 else 0)
        + 20
        + today_h
        + 18
        + tomorrow_h
        + 22
        + footer_h
        + 28  # нижній відступ
    )

    img = Image.new("RGB", (WIDTH, total_height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    y = 36
    # Заголовок
    title_font = FONTS.bold(38)
    subtitle_font = FONTS.regular(19)
    draw.text((PADDING_X, y), "Графік відключень", font=title_font, fill=TEXT_PRIMARY)
    if address_outage is not None:
        subtitle = f"{address_outage.address_display}  •  {schedule.dso_name}"
    else:
        subtitle = f"Дніпропетровська обл.  •  YASNO ({schedule.dso_name})"
    draw.text((PADDING_X, y + 50), subtitle, font=subtitle_font, fill=TEXT_MUTED)

    # Плашки праворуч у заголовку
    pill_font = FONTS.bold(19)
    group_label = f"Група {schedule.group}"
    gw, _ = _text_size(draw, group_label, pill_font)
    group_pill_w = gw + 36
    group_x = WIDTH - PADDING_X - group_pill_w
    _draw_pill(
        draw,
        group_x,
        y + 8,
        group_label,
        pill_font,
        GROUP_PILL_BG,
        GROUP_PILL_BORDER,
        TEXT_PRIMARY,
        pad_x=18,
        height=42,
    )

    if badge_text:
        badge_font = FONTS.semibold(15)
        bw, _ = _text_size(draw, badge_text, badge_font)
        badge_w = bw + 28 + 14
        is_alert = any(k in badge_text.lower() for k in ("екстрен", "авар"))
        _draw_pill(
            draw,
            group_x - 12 - badge_w,
            y + 12,
            badge_text,
            badge_font,
            ROSE_BG if is_alert else EMERALD_BG,
            ROSE_BORDER if is_alert else EMERALD_BORDER,
            TEXT_PRIMARY,
            pad_x=14,
            height=34,
            dot_color=ROSE if is_alert else ACCENT_BLUE,
        )

    y += header_h + 18

    # Рядок поточного статусу
    status_text, dot_col, bg_col, border_col = _compute_live_status(
        schedule.today,
        now_kyiv,
        address_outage=address_outage,
    )
    draw.rounded_rectangle(
        [PADDING_X, y, WIDTH - PADDING_X, y + status_strip_h],
        radius=16,
        fill=bg_col,
        outline=border_col,
        width=1,
    )
    draw.ellipse([PADDING_X + 20, y + 21, PADDING_X + 32, y + 33], fill=dot_col)
    _draw_text_centered_y(
        draw,
        PADDING_X + 44,
        y + status_strip_h / 2,
        status_text,
        FONTS.semibold(18),
        TEXT_PRIMARY,
    )

    y += status_strip_h

    if address_outage is not None and address_outage.is_outage:
        y += 18
        y += _draw_address_alert_card(
            draw=draw,
            x=PADDING_X,
            y=y,
            width=inner_width,
            address_outage=address_outage,
        )

    y += 20

    # Картка «Сьогодні»
    now_minute = now_kyiv.hour * 60 + now_kyiv.minute
    y += _draw_day_card(
        img=img,
        draw=draw,
        x=PADDING_X,
        y=y,
        width=inner_width,
        title_prefix="Сьогодні",
        day=schedule.today,
        fallback_date_key=today_date_key,
        now_minute=now_minute,
    )

    y += 18

    # Картка «Завтра»
    y += _draw_day_card(
        img=img,
        draw=draw,
        x=PADDING_X,
        y=y,
        width=inner_width,
        title_prefix="Завтра",
        day=schedule.tomorrow,
        fallback_date_key=tomorrow_fallback_key,
        now_minute=None,
    )

    y += 22

    # Нижній колонтитул: легенда ліворуч, час перевірки праворуч
    footer_font = FONTS.regular(15)
    cy = y + footer_h / 2
    lx = PADDING_X

    for color, label in [(EMERALD, "Світло є"), (ROSE, "Відключення")]:
        draw.ellipse([lx, cy - 5, lx + 10, cy + 5], fill=color)
        lx += 16
        w = _draw_text_centered_y(draw, lx, cy, label, footer_font, TEXT_MUTED)
        lx += w + 24

    # Позначка поточного часу
    draw.line([(lx + 2, cy - 8), (lx + 2, cy + 8)], fill=WHITE, width=3)
    lx += 10
    _draw_text_centered_y(draw, lx, cy, f"Зараз ({now_kyiv.strftime('%H:%M')})", footer_font, TEXT_MUTED)

    checked_str = f"Перевірено: {now_kyiv.strftime('%d.%m.%Y о %H:%M')} (Київ)"
    cw, _ = _text_size(draw, checked_str, footer_font)
    _draw_text_centered_y(draw, WIDTH - PADDING_X - cw, cy, checked_str, footer_font, TEXT_MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
