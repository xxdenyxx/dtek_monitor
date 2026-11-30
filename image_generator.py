from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config import KYIV_TZ
from dtek_client import AddressOutage
from yasno_client import DaySchedule, GroupSchedule

# Світла мінімалістична палітра (чистий білий + графіт + тепле світло + червоний акцент)
BG_COLOR = (255, 255, 255)          # #FFFFFF
SURFACE = (245, 245, 247)           # #F5F5F7 — спокійна нейтральна підкладка
BORDER = (228, 228, 232)            # #E4E4E8 — тонкі розділювачі
TICK_MAJOR = (113, 113, 122)        # #71717A
TICK_MINOR = (202, 202, 210)        # #CACAD2

INK_PRIMARY = (20, 20, 23)          # #141417 — основний текст
INK_SECONDARY = (88, 88, 96)        # #585860 — другорядний текст
INK_MUTED = (142, 142, 152)         # #8E8E98 — підписи шкали та футера

# Кольори графіка
LIGHT_FILL = (243, 221, 126)        # #F3DD7E — світло є (м'яке тепле світло)
LIGHT_BORDER = (222, 196, 98)       # #DEC462 — делікатний контур для легенди
LIGHT_TINT_BG = (253, 249, 234)     # #FDF9EA — фон статус-смуги, коли світло є
LIGHT_TINT_BORDER = (238, 224, 170) # #EEE0AA
LIGHT_ACCENT = (202, 148, 22)       # #CA9416 — вертикальний акцент статусу

OUTAGE_FILL = (36, 36, 42)          # #24242A — планове відключення (графіт)
POSSIBLE_FILL = (196, 196, 204)     # #C4C4CC — можливе відключення

ALERT_RED = (214, 57, 44)           # #D6392C — маркер «зараз», екстрені, аварії
ALERT_BG = (253, 243, 242)          # #FDF3F2
ALERT_BORDER = (243, 208, 204)      # #F3D0CC

WHITE = (255, 255, 255)

WIDTH = 1200
PADDING_X = 56
BAR_HEIGHT = 40

WEEKDAYS_UK = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]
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


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def _draw_text_centered_y(
    draw: ImageDraw.ImageDraw,
    x: int,
    center_y: float,
    text: str,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int],
) -> int:
    """Малює текст із вирівнюванням по єдиній базовій лінії шрифту."""
    ref_bbox = draw.textbbox((0, 0), "АБВ0", font=font)
    ref_h = ref_bbox[3] - ref_bbox[1]
    y = center_y - ref_h / 2 - ref_bbox[1]

    bbox = draw.textbbox((0, 0), text, font=font)
    draw.text((x - bbox[0], y), text, font=font, fill=fill)
    return bbox[2] - bbox[0]


def _draw_tag(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.ImageFont,
    bg: tuple[int, int, int],
    text_color: tuple[int, int, int],
    border: tuple[int, int, int] | None = None,
    pad_x: int = 16,
    height: int = 38,
    radius: int = 8,
) -> int:
    tw = _text_width(draw, text, font)
    width = tw + pad_x * 2
    draw.rounded_rectangle(
        [x, y, x + width, y + height],
        radius=radius,
        fill=bg,
        outline=border,
        width=1 if border is not None else 0,
    )
    _draw_text_centered_y(draw, x + pad_x, y + height / 2, text, font, text_color)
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
        if _text_width(draw, candidate, font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _measure_address_alert_height(
    draw: ImageDraw.ImageDraw,
    address_outage: AddressOutage | None,
    width: int,
) -> int:
    if address_outage is None or not address_outage.is_outage:
        return 0
    inner_w = width - 48
    reason_text = (
        address_outage.sub_type
        or "Зафіксовано аварійне або позапланове відключення за вашою адресою."
    )
    reason_lines = _wrap_text(draw, reason_text, FONTS.regular(16), inner_w)
    has_times = bool(address_outage.start_date or address_outage.end_date)
    h = 20 + 28 + 8 + 24 + 8 + len(reason_lines) * 23 + 20
    if has_times:
        h += 12 + 24
    return h


def _draw_address_alert_card(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    address_outage: AddressOutage,
) -> int:
    pad_left = 24
    pad_right = 24
    inner_w = width - pad_left - pad_right
    card_h = _measure_address_alert_height(draw, address_outage, width)

    draw.rounded_rectangle(
        [x, y, x + width, y + card_h],
        radius=10,
        fill=ALERT_BG,
        outline=ALERT_BORDER,
        width=1,
    )
    # Акуратна вертикальна акцентна лінія ліворуч
    draw.rounded_rectangle(
        [x + 12, y + 16, x + 16, y + card_h - 16],
        radius=2,
        fill=ALERT_RED,
    )

    content_x = x + 30
    cy = y + 20 + 14
    _draw_text_centered_y(
        draw,
        content_x,
        cy,
        "Відключення за вашою адресою",
        FONTS.bold(19),
        INK_PRIMARY,
    )

    dtek_label = "ДТЕК ДнЕМ"
    dtek_font = FONTS.semibold(14)
    dw = _text_width(draw, dtek_label, dtek_font)
    _draw_text_centered_y(
        draw,
        x + width - pad_right - dw,
        cy,
        dtek_label,
        dtek_font,
        ALERT_RED,
    )

    cur_y = y + 20 + 28 + 8
    _draw_text_centered_y(
        draw,
        content_x,
        cur_y + 12,
        address_outage.address_display,
        FONTS.semibold(16),
        INK_PRIMARY,
    )
    cur_y += 24 + 8

    reason_text = (
        address_outage.sub_type
        or "Зафіксовано аварійне або позапланове відключення за вашою адресою."
    )
    reason_font = FONTS.regular(16)
    for line in _wrap_text(draw, reason_text, reason_font, inner_w):
        _draw_text_centered_y(draw, content_x, cur_y + 11, line, reason_font, INK_SECONDARY)
        cur_y += 23

    if address_outage.start_date or address_outage.end_date:
        cur_y += 12
        parts: list[tuple[str, str]] = []
        if address_outage.start_date:
            parts.append(("Початок: ", address_outage.start_date))
        if address_outage.end_date:
            parts.append(("Орієнтовне увімкнення: ", address_outage.end_date))

        tx = content_x
        label_font = FONTS.regular(15)
        val_font = FONTS.semibold(15)
        for idx, (lbl, val) in enumerate(parts):
            if idx > 0:
                sep_w = _draw_text_centered_y(draw, tx, cur_y + 12, "   |   ", label_font, INK_MUTED)
                tx += sep_w
            lw = _draw_text_centered_y(draw, tx, cur_y + 12, lbl, label_font, INK_SECONDARY)
            tx += lw
            vw = _draw_text_centered_y(draw, tx, cur_y + 12, val, val_font, INK_PRIMARY)
            tx += vw

    return card_h


def _compute_live_status(
    today: DaySchedule | None,
    now_kyiv: datetime,
    address_outage: AddressOutage | None = None,
) -> tuple[str, str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    """Повернути (заголовок_статусу, деталі, колір_акценту, фон, рамка)."""
    if address_outage is not None and address_outage.is_outage:
        detail = (
            f"орієнтовне увімкнення: {address_outage.end_date}"
            if address_outage.end_date
            else "за даними ДТЕК ДнЕМ"
        )
        return ("Аварійне відключення за адресою", detail, ALERT_RED, ALERT_BG, ALERT_BORDER)

    if today is None or not today.is_published:
        return (
            "Графік на сьогодні ще не опублікований",
            "очікуємо оновлення даних",
            INK_MUTED,
            SURFACE,
            BORDER,
        )

    if today.is_emergency:
        return (
            "Діють екстрені відключення",
            "плановий графік тимчасово не застосовується",
            ALERT_RED,
            ALERT_BG,
            ALERT_BORDER,
        )

    now_min = now_kyiv.hour * 60 + now_kyiv.minute
    intervals = today.outage_intervals()

    for start, end in intervals:
        if start <= now_min < end:
            rem = end - now_min
            if end >= 1440:
                return (
                    "Зараз без світла",
                    "за графіком до кінця доби (00:00)",
                    OUTAGE_FILL,
                    SURFACE,
                    BORDER,
                )
            return (
                "Зараз без світла",
                f"увімкнення о {_fmt_time(end)} (через {_fmt_dur(rem)})",
                OUTAGE_FILL,
                SURFACE,
                BORDER,
            )

    for start, _ in intervals:
        if start > now_min:
            rem = start - now_min
            return (
                "Зараз світло є",
                f"до відключення {_fmt_dur(rem)} (о {_fmt_time(start)})",
                LIGHT_ACCENT,
                LIGHT_TINT_BG,
                LIGHT_TINT_BORDER,
            )

    return (
        "Зараз світло є",
        "до кінця дня відключень не заплановано",
        LIGHT_ACCENT,
        LIGHT_TINT_BG,
        LIGHT_TINT_BORDER,
    )


def _layout_interval_tags(
    draw: ImageDraw.ImageDraw,
    intervals: list[tuple[int, int]],
    max_width: int,
    time_font: ImageFont.ImageFont,
    dur_font: ImageFont.ImageFont,
    gap_x: int = 10,
    pad_x: int = 14,
) -> list[list[tuple[str, str, int]]]:
    """Розкласти блоки інтервалів відключень по рядках із переносом."""
    if not intervals:
        label = "Відключень не заплановано"
        w = _text_width(draw, label, dur_font) + pad_x * 2
        return [[(label, "", w)]]

    rows: list[list[tuple[str, str, int]]] = [[]]
    cur_x = 0
    for start, end in intervals:
        time_str = f"{_fmt_time(start)}–{_fmt_time(end)}"
        dur_str = _fmt_dur(end - start)
        tw = _text_width(draw, time_str, time_font)
        dw = _text_width(draw, dur_str, dur_font)
        w = pad_x * 2 + tw + 10 + dw
        if rows[-1] and cur_x + w > max_width:
            rows.append([])
            cur_x = 0
        rows[-1].append((time_str, dur_str, w))
        cur_x += w + gap_x
    return rows


def _measure_day_section_height(
    draw: ImageDraw.ImageDraw,
    day: DaySchedule | None,
    width: int,
) -> int:
    if day is None or not day.is_published:
        return 22 + 30 + 22
    if day.is_emergency:
        return 24 + 30 + 14 + 46 + 24

    rows = _layout_interval_tags(
        draw,
        day.outage_intervals(),
        width,
        FONTS.semibold(15),
        FONTS.regular(14),
    )
    tags_h = len(rows) * 36 + max(0, len(rows) - 1) * 10
    # top_pad (24) + header (30) + gap (22) + bar (40) + ticks & labels (32) + gap (18) + tags + bottom_pad (26)
    return 24 + 30 + 22 + BAR_HEIGHT + 32 + 18 + tags_h + 26


def _draw_timeline_bar(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    day: DaySchedule,
    now_minute: int | None,
) -> None:
    bar_img = Image.new("RGBA", (width, BAR_HEIGHT), (0, 0, 0, 0))
    bar_draw = ImageDraw.Draw(bar_img)

    # Базовий шар — світло є
    bar_draw.rectangle([0, 0, width, BAR_HEIGHT], fill=(*LIGHT_FILL, 255))

    for slot in day.slots:
        if slot.slot_type == "power_on":
            continue
        sx = round(slot.start_min / 1440 * width)
        ex = round(slot.end_min / 1440 * width)
        if ex <= sx:
            continue
        color = OUTAGE_FILL if slot.slot_type == "definite" else POSSIBLE_FILL
        bar_draw.rectangle([sx, 0, ex, BAR_HEIGHT], fill=(*color, 255))

    # Чіткі білі поділки щогодини (по 2px) для легкого зчитування шкали
    for h in range(1, 24):
        hx = round(h / 24 * width)
        bar_draw.rectangle([hx - 1, 0, hx, BAR_HEIGHT], fill=(255, 255, 255, 255))

    # Заокруглені кути зовнішньої смуги
    mask = Image.new("L", (width, BAR_HEIGHT), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle([0, 0, width, BAR_HEIGHT], radius=6, fill=255)
    bar_img.putalpha(mask)
    img.paste(bar_img, (x, y), bar_img)

    # Поділки та підписи КОЖНОЇ години від 00 до 24
    major_font = FONTS.semibold(13)
    minor_font = FONTS.regular(13)

    for h in range(0, 25):
        hx = x + round(h / 24 * width)
        is_major = (h % 6 == 0)
        tick_h = 7 if is_major else 4
        tick_color = TICK_MAJOR if is_major else TICK_MINOR
        draw.line(
            [(hx, y + BAR_HEIGHT + 4), (hx, y + BAR_HEIGHT + 4 + tick_h)],
            fill=tick_color,
            width=1,
        )

        label = f"{h:02d}"
        font = major_font if is_major else minor_font
        color = INK_SECONDARY if is_major else INK_MUTED
        lw = _text_width(draw, label, font)

        if h == 0:
            lx = x
        elif h == 24:
            lx = x + width - lw
        else:
            lx = hx - lw // 2

        _draw_text_centered_y(draw, lx, y + BAR_HEIGHT + 23, label, font, color)

    # Маркер поточного часу з білим контуром для контрасту на будь-якому сегменті
    if now_minute is not None:
        nx = x + round(max(0, min(1440, now_minute)) / 1440 * width)
        # Біла підкладка-контур
        draw.line([(nx, y - 6), (nx, y + BAR_HEIGHT + 5)], fill=WHITE, width=5)
        draw.ellipse([nx - 6, y - 12, nx + 6, y], fill=WHITE)
        # Червоний маркер
        draw.line([(nx, y - 5), (nx, y + BAR_HEIGHT + 4)], fill=ALERT_RED, width=3)
        draw.ellipse([nx - 4, y - 10, nx + 4, y - 2], fill=ALERT_RED)


def _draw_summary_metrics_right(
    draw: ImageDraw.ImageDraw,
    right_x: int,
    center_y: float,
    outage_min: int,
    light_min: int,
) -> None:
    label_font = FONTS.regular(15)
    val_font = FONTS.semibold(15)

    items = [
        (OUTAGE_FILL, None, "Без світла: ", _fmt_dur(outage_min)),
        (LIGHT_FILL, LIGHT_BORDER, "Зі світлом: ", _fmt_dur(light_min)),
    ]

    # Порахуємо ширину блоку, щоб акуратно вирівняти по правому краю
    gap_between = 24
    swatch_size = 10
    swatch_gap = 8
    total_w = 0
    widths: list[tuple[int, int]] = []
    for _, _, lbl, val in items:
        lw = _text_width(draw, lbl, label_font)
        vw = _text_width(draw, val, val_font)
        widths.append((lw, vw))
        total_w += swatch_size + swatch_gap + lw + vw
    total_w += gap_between * (len(items) - 1)

    cx = right_x - total_w
    for idx, (fill_col, border_col, lbl, val) in enumerate(items):
        lw, vw = widths[idx]
        sy = int(center_y - swatch_size / 2)
        draw.rounded_rectangle(
            [cx, sy, cx + swatch_size, sy + swatch_size],
            radius=3,
            fill=fill_col,
            outline=border_col,
            width=1 if border_col else 0,
        )
        cx += swatch_size + swatch_gap
        _draw_text_centered_y(draw, cx, center_y, lbl, label_font, INK_SECONDARY)
        cx += lw
        _draw_text_centered_y(draw, cx, center_y, val, val_font, INK_PRIMARY)
        cx += vw + gap_between


def _draw_day_section(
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
    section_h = _measure_day_section_height(draw, day, width)
    date_key = day.date_key if day else fallback_date_key
    date_label = _fmt_date_uk(date_key)

    prefix_font = FONTS.bold(22)
    date_font = FONTS.regular(19)

    # Варіант 1: графік ще не опублікований
    if day is None or not day.is_published:
        cy = y + section_h / 2
        pw = _draw_text_centered_y(draw, x, cy, title_prefix, prefix_font, INK_SECONDARY)
        _draw_text_centered_y(draw, x + pw + 14, cy, date_label, date_font, INK_MUTED)

        note = "Графік ще не опублікований"
        note_font = FONTS.regular(15)
        nw = _text_width(draw, note, note_font)
        _draw_text_centered_y(draw, x + width - nw, cy, note, note_font, INK_MUTED)
        return section_h

    header_cy = y + 24 + 15
    pw = _draw_text_centered_y(draw, x, header_cy, title_prefix, prefix_font, INK_PRIMARY)
    _draw_text_centered_y(draw, x + pw + 14, header_cy, date_label, date_font, INK_SECONDARY)

    # Варіант 2: екстрені відключення
    if day.is_emergency:
        emerg_label = "Екстрені відключення"
        emerg_font = FONTS.semibold(15)
        ew = _text_width(draw, emerg_label, emerg_font)
        _draw_text_centered_y(draw, x + width - ew, header_cy, emerg_label, emerg_font, ALERT_RED)

        banner_y = y + 24 + 30 + 14
        draw.rounded_rectangle(
            [x, banner_y, x + width, banner_y + 46],
            radius=8,
            fill=ALERT_BG,
            outline=ALERT_BORDER,
            width=1,
        )
        _draw_text_centered_y(
            draw,
            x + 18,
            banner_y + 23,
            "Погодинні графіки тимчасово не діють. Очікуйте на стабілізацію енергосистеми.",
            FONTS.regular(15),
            INK_SECONDARY,
        )
        return section_h

    # Варіант 3: звичайний опублікований графік
    _draw_summary_metrics_right(
        draw,
        right_x=x + width,
        center_y=header_cy,
        outage_min=day.total_outage_minutes(),
        light_min=day.total_light_minutes(),
    )

    bar_y = y + 24 + 30 + 22
    _draw_timeline_bar(img, draw, x, bar_y, width, day, now_minute)

    tags_y = bar_y + BAR_HEIGHT + 32 + 18
    intervals = day.outage_intervals()
    time_font = FONTS.semibold(15)
    dur_font = FONTS.regular(14)
    rows = _layout_interval_tags(draw, intervals, width, time_font, dur_font)

    for row in rows:
        cx = x
        for primary, secondary, tag_w in row:
            bg = SURFACE if intervals else LIGHT_TINT_BG
            border = BORDER if intervals else LIGHT_TINT_BORDER
            draw.rounded_rectangle(
                [cx, tags_y, cx + tag_w, tags_y + 36],
                radius=8,
                fill=bg,
                outline=border,
                width=1,
            )
            if secondary:
                tw = _draw_text_centered_y(draw, cx + 14, tags_y + 18, primary, time_font, INK_PRIMARY)
                _draw_text_centered_y(draw, cx + 14 + tw + 10, tags_y + 18, secondary, dur_font, INK_MUTED)
            else:
                _draw_text_centered_y(draw, cx + 14, tags_y + 18, primary, dur_font, INK_SECONDARY)
            cx += tag_w + 10
        tags_y += 36 + 10

    return section_h


def render_schedule_image(
    schedule: GroupSchedule,
    badge_text: str | None = None,
    now_dt: datetime | None = None,
    address_outage: AddressOutage | None = None,
) -> bytes:
    """Згенерувати світлу мінімалістичну PNG-картку графіка та повернути байти PNG."""
    now_kyiv = (now_dt or datetime.now(KYIV_TZ)).astimezone(KYIV_TZ)
    today_date_key = schedule.today.date_key if schedule.today else now_kyiv.strftime("%Y-%m-%d")
    tomorrow_fallback_key = (date.fromisoformat(today_date_key) + timedelta(days=1)).strftime("%Y-%m-%d")

    inner_width = WIDTH - PADDING_X * 2

    probe_img = Image.new("RGB", (WIDTH, 200), BG_COLOR)
    probe_draw = ImageDraw.Draw(probe_img)

    header_h = 72
    status_strip_h = 52
    alert_h = _measure_address_alert_height(probe_draw, address_outage, inner_width)
    today_h = _measure_day_section_height(probe_draw, schedule.today, inner_width)
    tomorrow_h = _measure_day_section_height(probe_draw, schedule.tomorrow, inner_width)
    footer_h = 28

    total_height = (
        42  # верхній відступ
        + header_h
        + 22
        + status_strip_h
        + (16 + alert_h if alert_h > 0 else 0)
        + 24
        + 1  # розділювач перед «Сьогодні»
        + today_h
        + 1  # розділювач перед «Завтра»
        + tomorrow_h
        + 1  # розділювач перед футером
        + 18
        + footer_h
        + 32  # нижній відступ
    )

    img = Image.new("RGB", (WIDTH, total_height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    y = 42

    # 1. Заголовок
    title_font = FONTS.bold(34)
    subtitle_font = FONTS.regular(16)
    _draw_text_centered_y(draw, PADDING_X, y + 19, "Графік відключень", title_font, INK_PRIMARY)

    if address_outage is not None:
        subtitle = f"{address_outage.address_display}  /  {schedule.dso_name}"
    else:
        subtitle = f"Дніпропетровська обл.  /  YASNO ({schedule.dso_name})"
    _draw_text_centered_y(draw, PADDING_X, y + 54, subtitle, subtitle_font, INK_SECONDARY)

    # Права частина заголовка: строга чорна плашка групи + опційний бейдж
    group_font = FONTS.bold(17)
    group_label = f"Група {schedule.group}"
    group_w = _text_width(draw, group_label, group_font) + 32
    group_x = WIDTH - PADDING_X - group_w
    _draw_tag(
        draw,
        group_x,
        y + 6,
        group_label,
        group_font,
        bg=INK_PRIMARY,
        text_color=WHITE,
        pad_x=16,
        height=38,
        radius=8,
    )

    if badge_text:
        badge_font = FONTS.semibold(14)
        badge_w = _text_width(draw, badge_text, badge_font) + 28
        is_alert = any(k in badge_text.lower() for k in ("екстрен", "авар"))
        _draw_tag(
            draw,
            group_x - 10 - badge_w,
            y + 6,
            badge_text,
            badge_font,
            bg=ALERT_BG if is_alert else SURFACE,
            text_color=ALERT_RED if is_alert else INK_SECONDARY,
            border=ALERT_BORDER if is_alert else BORDER,
            pad_x=14,
            height=38,
            radius=8,
        )

    y += header_h + 22

    # 2. Смуга поточного статусу
    status_title, status_detail, accent_col, bg_col, border_col = _compute_live_status(
        schedule.today,
        now_kyiv,
        address_outage=address_outage,
    )
    draw.rounded_rectangle(
        [PADDING_X, y, WIDTH - PADDING_X, y + status_strip_h],
        radius=10,
        fill=bg_col,
        outline=border_col,
        width=1,
    )
    draw.rounded_rectangle(
        [PADDING_X + 12, y + 12, PADDING_X + 16, y + status_strip_h - 12],
        radius=2,
        fill=accent_col,
    )
    sy_center = y + status_strip_h / 2
    st_w = _draw_text_centered_y(
        draw,
        PADDING_X + 28,
        sy_center,
        status_title,
        FONTS.semibold(17),
        INK_PRIMARY,
    )
    if status_detail:
        _draw_text_centered_y(
            draw,
            PADDING_X + 28 + st_w,
            sy_center,
            f"  —  {status_detail}",
            FONTS.regular(16),
            INK_SECONDARY,
        )

    y += status_strip_h

    # 3. Опційна картка аварії за адресою
    if address_outage is not None and address_outage.is_outage:
        y += 16
        y += _draw_address_alert_card(
            draw=draw,
            x=PADDING_X,
            y=y,
            width=inner_width,
            address_outage=address_outage,
        )

    y += 24

    # 4. Секція «Сьогодні»
    draw.line([(PADDING_X, y), (WIDTH - PADDING_X, y)], fill=BORDER, width=1)
    y += 1
    now_minute = now_kyiv.hour * 60 + now_kyiv.minute
    y += _draw_day_section(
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

    # 5. Секція «Завтра»
    draw.line([(PADDING_X, y), (WIDTH - PADDING_X, y)], fill=BORDER, width=1)
    y += 1
    y += _draw_day_section(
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

    # 6. Нижній колонтитул
    draw.line([(PADDING_X, y), (WIDTH - PADDING_X, y)], fill=BORDER, width=1)
    y += 1 + 18

    footer_font = FONTS.regular(14)
    cy = y + footer_h / 2
    lx = PADDING_X

    has_possible = any(
        slot.slot_type not in ("power_on", "definite")
        for d in (schedule.today, schedule.tomorrow)
        if d is not None and d.is_published and not d.is_emergency
        for slot in d.slots
    )

    legend_items: list[tuple[tuple[int, int, int], tuple[int, int, int] | None, str]] = [
        (LIGHT_FILL, LIGHT_BORDER, "Світло є"),
        (OUTAGE_FILL, None, "Відключення"),
    ]
    if has_possible:
        legend_items.append((POSSIBLE_FILL, None, "Можливе"))

    for fill_col, border_col, label in legend_items:
        sy = int(cy - 6)
        draw.rounded_rectangle(
            [lx, sy, lx + 12, sy + 12],
            radius=3,
            fill=fill_col,
            outline=border_col,
            width=1 if border_col else 0,
        )
        lx += 18
        w = _draw_text_centered_y(draw, lx, cy, label, footer_font, INK_SECONDARY)
        lx += w + 22

    # Позначка поточного часу в легенді
    draw.line([(lx + 2, cy - 7), (lx + 2, cy + 7)], fill=ALERT_RED, width=3)
    lx += 11
    _draw_text_centered_y(draw, lx, cy, f"Зараз ({now_kyiv.strftime('%H:%M')})", footer_font, INK_SECONDARY)

    checked_str = f"Перевірено {now_kyiv.strftime('%d.%m.%Y о %H:%M')} (Київ)"
    cw = _text_width(draw, checked_str, footer_font)
    _draw_text_centered_y(draw, WIDTH - PADDING_X - cw, cy, checked_str, footer_font, INK_MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
