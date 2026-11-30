from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config import KYIV_TZ
from dtek_client import AddressOutage
from yasno_client import DaySchedule, GroupSchedule

_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")

# Світла мінімалістична палітра у стилі таблиці ДТЕК
BG_COLOR = (255, 255, 255)          # #FFFFFF
SURFACE = (245, 246, 248)           # #F5F6F8
BORDER = (224, 227, 232)            # #E0E3E8
GRID_BORDER = (198, 202, 210)       # #C6CAD2 — лінії сітки графіка
TICK_MAJOR = (100, 106, 118)        # #646A76
TICK_MINOR = (196, 200, 208)        # #C4C8D0

INK_PRIMARY = (23, 28, 38)          # #171C26
INK_SECONDARY = (88, 95, 108)       # #585F6C
INK_MUTED = (140, 147, 160)         # #8C93A0

# Кольори клітинок та символу блискавки (як на референсі)
CELL_LIGHT_BG = (255, 255, 255)     # #FFFFFF — світло є
CELL_OUTAGE_BG = (213, 216, 220)    # #D5D8DC — планове відключення
CELL_POSSIBLE_BG = (236, 238, 242)  # #ECEEF2 — можливе відключення

BOLT_OFF_NAVY = (27, 42, 65)        # #1B2A41 — перекреслена блискавка (немає світла)
BOLT_POSSIBLE_SLATE = (100, 116, 139)
BOLT_ON_YELLOW = (255, 214, 0)      # #FFD600 — активна половинка блискавки (світло є)
LIGHT_ACCENT = (234, 179, 8)        # #EAB308 — акцент статус-смуги, коли світло є

ALERT_RED = (214, 57, 44)           # #D6392C — маркер «зараз», екстрені, аварії
ALERT_BG = (253, 243, 242)          # #FDF3F2
ALERT_BORDER = (243, 208, 204)      # #F3D0CC

WHITE = (255, 255, 255)

# 24 клітинки по 46px = 1104px (рівна сітка без дробових пікселів)
WIDTH = 1200
CELL_W = 46
GRID_W = CELL_W * 24                # 1104
PADDING_X = (WIDTH - GRID_W) // 2   # 48
BAR_HEIGHT = 46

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


@lru_cache(maxsize=64)
def _render_bolt_icon(size: int, left_state: str, right_state: str) -> Image.Image:
    """
    Згенерувати згладжену (4x supersampling) іконку блискавки.
    left_state / right_state: "on" | "definite" | "possible".
    """
    scale = 4
    s = size * scale

    bolt_pts = [
        (0.36 * s, 0.12 * s),  # верх-ліво
        (0.62 * s, 0.12 * s),  # верх-право
        (0.52 * s, 0.43 * s),  # внутрішній правий злам
        (0.72 * s, 0.43 * s),  # зовнішній правий кут
        (0.39 * s, 0.89 * s),  # нижній кінчик
        (0.47 * s, 0.55 * s),  # внутрішній лівий злам
        (0.28 * s, 0.55 * s),  # зовнішній лівий кут
    ]
    slash_p0 = (0.17 * s, 0.17 * s)
    slash_p1 = (0.83 * s, 0.83 * s)
    knockout_w = max(4, round(0.115 * s))
    slash_w = max(2, round(0.058 * s))

    def _make_off_layer(color: tuple[int, int, int]) -> Image.Image:
        # Спочатку малюємо силует блискавки, потім вирізаємо діагональний зазор, потім лінію перекреслення
        bolt_mask = Image.new("L", (s, s), 0)
        bm_draw = ImageDraw.Draw(bolt_mask)
        bm_draw.polygon(bolt_pts, fill=255)
        bm_draw.line([slash_p0, slash_p1], fill=0, width=knockout_w)

        layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        solid = Image.new("RGBA", (s, s), (*color, 255))
        layer.paste(solid, (0, 0), bolt_mask)

        l_draw = ImageDraw.Draw(layer)
        l_draw.line([slash_p0, slash_p1], fill=(*color, 255), width=slash_w)
        return layer

    def _make_on_layer() -> Image.Image:
        layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        l_draw = ImageDraw.Draw(layer)
        l_draw.polygon(bolt_pts, fill=(*BOLT_ON_YELLOW, 255))
        return layer

    def _layer_for(state: str) -> Image.Image:
        if state == "on":
            return _make_on_layer()
        if state == "possible":
            return _make_off_layer(BOLT_POSSIBLE_SLATE)
        return _make_off_layer(BOLT_OFF_NAVY)

    if left_state == right_state:
        combined = _layer_for(left_state)
    else:
        combined = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        mid = s // 2
        left_layer = _layer_for(left_state)
        right_layer = _layer_for(right_state)
        combined.paste(left_layer.crop((0, 0, mid, s)), (0, 0))
        combined.paste(right_layer.crop((mid, 0, s, s)), (mid, 0))

    return combined.resize((size, size), resample=_LANCZOS)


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


def _half_hour_state(day: DaySchedule, start_min: int, end_min: int) -> str:
    """Визначити домінуючий стан на проміжку [start_min, end_min)."""
    definite_min = 0
    possible_min = 0
    for slot in day.slots:
        if slot.slot_type == "power_on":
            continue
        ov = min(end_min, slot.end_min) - max(start_min, slot.start_min)
        if ov <= 0:
            continue
        if slot.slot_type == "definite":
            definite_min += ov
        else:
            possible_min += ov

    threshold = (end_min - start_min) / 2
    if definite_min >= threshold:
        return "definite"
    if definite_min + possible_min >= threshold:
        return "possible"
    return "on"


def _has_half_hour_cells(days: tuple[DaySchedule | None, ...]) -> bool:
    for d in days:
        if d is None or not d.is_published or d.is_emergency:
            continue
        for h in range(24):
            left = _half_hour_state(d, h * 60, h * 60 + 30)
            right = _half_hour_state(d, h * 60 + 30, (h + 1) * 60)
            if (left == "on") != (right == "on"):
                return True
    return False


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
    pad_right = 24
    inner_w = width - 48
    card_h = _measure_address_alert_height(draw, address_outage, width)

    draw.rounded_rectangle(
        [x, y, x + width, y + card_h],
        radius=10,
        fill=ALERT_BG,
        outline=ALERT_BORDER,
        width=1,
    )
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
                    BOLT_OFF_NAVY,
                    SURFACE,
                    BORDER,
                )
            return (
                "Зараз без світла",
                f"увімкнення о {_fmt_time(end)} (через {_fmt_dur(rem)})",
                BOLT_OFF_NAVY,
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
                BG_COLOR,
                BORDER,
            )

    return (
        "Зараз світло є",
        "до кінця дня відключень не заплановано",
        LIGHT_ACCENT,
        BG_COLOR,
        BORDER,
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
    # top_pad (24) + header (30) + gap (20) + bar (46) + ticks & labels (32) + gap (18) + tags + bottom_pad (26)
    return 24 + 30 + 20 + BAR_HEIGHT + 32 + 18 + tags_h + 26


def _draw_timeline_grid(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    day: DaySchedule,
    now_minute: int | None,
) -> None:
    # 1. Базове біле тло всієї смуги (світло є)
    draw.rectangle([x, y, x + width, y + BAR_HEIGHT], fill=CELL_LIGHT_BG)

    # 2. Заливка слотів відключень із точною відповідністю хвилинам
    for slot in day.slots:
        if slot.slot_type == "power_on":
            continue
        sx = x + round(slot.start_min / 1440 * width)
        ex = x + round(slot.end_min / 1440 * width)
        if ex <= sx:
            continue
        fill_col = CELL_OUTAGE_BG if slot.slot_type == "definite" else CELL_POSSIBLE_BG
        draw.rectangle([sx, y, ex, y + BAR_HEIGHT], fill=fill_col)

    # 3. Тонкі вертикальні лінії сітки між годинами та зовнішня рамка
    for h in range(1, 24):
        hx = x + h * CELL_W
        draw.line([(hx, y), (hx, y + BAR_HEIGHT)], fill=GRID_BORDER, width=1)

    draw.rectangle([x, y, x + width, y + BAR_HEIGHT], outline=GRID_BORDER, width=1)

    # 4. Символи блискавки всередині кожної клітинки відключення / півгодини
    icon_size = 28
    for h in range(24):
        left_st = _half_hour_state(day, h * 60, h * 60 + 30)
        right_st = _half_hour_state(day, h * 60 + 30, (h + 1) * 60)
        if left_st == "on" and right_st == "on":
            continue
        icon = _render_bolt_icon(icon_size, left_st, right_st)
        mid_x = x + h * CELL_W + CELL_W // 2
        ix = mid_x - icon_size // 2
        iy = y + (BAR_HEIGHT - icon_size) // 2
        img.paste(icon, (ix, iy), icon)

    # 5. Поділки та підписи КОЖНОЇ години від 00 до 24
    major_font = FONTS.semibold(13)
    minor_font = FONTS.regular(13)

    for h in range(0, 25):
        hx = x + h * CELL_W
        is_major = (h % 6 == 0)
        tick_h = 6 if is_major else 4
        tick_color = TICK_MAJOR if is_major else TICK_MINOR
        draw.line(
            [(hx, y + BAR_HEIGHT + 3), (hx, y + BAR_HEIGHT + 3 + tick_h)],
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

        _draw_text_centered_y(draw, lx, y + BAR_HEIGHT + 22, label, font, color)

    # 6. Маркер поточного часу
    if now_minute is not None:
        nx = x + round(max(0, min(1440, now_minute)) / 1440 * width)
        draw.line([(nx, y - 6), (nx, y + BAR_HEIGHT + 5)], fill=WHITE, width=5)
        draw.ellipse([nx - 5, y - 11, nx + 5, y - 1], fill=WHITE)
        draw.line([(nx, y - 5), (nx, y + BAR_HEIGHT + 4)], fill=ALERT_RED, width=2)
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
        (CELL_OUTAGE_BG, GRID_BORDER, "Без світла: ", _fmt_dur(outage_min)),
        (CELL_LIGHT_BG, GRID_BORDER, "Зі світлом: ", _fmt_dur(light_min)),
    ]

    gap_between = 24
    swatch_size = 12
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
        draw.rectangle(
            [cx, sy, cx + swatch_size, sy + swatch_size],
            fill=fill_col,
            outline=border_col,
            width=1,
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

    _draw_summary_metrics_right(
        draw,
        right_x=x + width,
        center_y=header_cy,
        outage_min=day.total_outage_minutes(),
        light_min=day.total_light_minutes(),
    )

    bar_y = y + 24 + 30 + 20
    _draw_timeline_grid(img, draw, x, bar_y, width, day, now_minute)

    tags_y = bar_y + BAR_HEIGHT + 32 + 18
    intervals = day.outage_intervals()
    time_font = FONTS.semibold(15)
    dur_font = FONTS.regular(14)
    rows = _layout_interval_tags(draw, intervals, width, time_font, dur_font)

    for row in rows:
        cx = x
        for primary, secondary, tag_w in row:
            draw.rounded_rectangle(
                [cx, tags_y, cx + tag_w, tags_y + 36],
                radius=6,
                fill=SURFACE if intervals else BG_COLOR,
                outline=BORDER,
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


def _draw_legend_cell(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    center_y: float,
    left_state: str,
    right_state: str,
    box_size: int = 20,
) -> None:
    y0 = int(center_y - box_size / 2)
    mid_x = x + box_size // 2

    def _bg(st: str) -> tuple[int, int, int]:
        if st == "definite":
            return CELL_OUTAGE_BG
        if st == "possible":
            return CELL_POSSIBLE_BG
        return CELL_LIGHT_BG

    draw.rectangle([x, y0, mid_x, y0 + box_size], fill=_bg(left_state))
    draw.rectangle([mid_x, y0, x + box_size, y0 + box_size], fill=_bg(right_state))
    draw.rectangle([x, y0, x + box_size, y0 + box_size], outline=GRID_BORDER, width=1)

    if left_state != "on" or right_state != "on":
        icon_size = 14
        icon = _render_bolt_icon(icon_size, left_state, right_state)
        ix = mid_x - icon_size // 2
        iy = y0 + (box_size - icon_size) // 2
        img.paste(icon, (ix, iy), icon)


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

    inner_width = GRID_W

    probe_img = Image.new("RGB", (WIDTH, 200), BG_COLOR)
    probe_draw = ImageDraw.Draw(probe_img)

    header_h = 72
    status_strip_h = 52
    alert_h = _measure_address_alert_height(probe_draw, address_outage, inner_width)
    today_h = _measure_day_section_height(probe_draw, schedule.today, inner_width)
    tomorrow_h = _measure_day_section_height(probe_draw, schedule.tomorrow, inner_width)
    footer_h = 28

    total_height = (
        40
        + header_h
        + 20
        + status_strip_h
        + (16 + alert_h if alert_h > 0 else 0)
        + 22
        + 1
        + today_h
        + 1
        + tomorrow_h
        + 1
        + 18
        + footer_h
        + 30
    )

    img = Image.new("RGB", (WIDTH, total_height), BG_COLOR)
    draw = ImageDraw.Draw(img)

    y = 40

    # 1. Заголовок
    title_font = FONTS.bold(34)
    subtitle_font = FONTS.regular(16)
    _draw_text_centered_y(draw, PADDING_X, y + 19, "Графік відключень", title_font, INK_PRIMARY)

    if address_outage is not None:
        subtitle = f"{address_outage.address_display}  /  {schedule.dso_name}"
    else:
        subtitle = f"Дніпропетровська обл.  /  YASNO ({schedule.dso_name})"
    _draw_text_centered_y(draw, PADDING_X, y + 54, subtitle, subtitle_font, INK_SECONDARY)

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
        bg=BOLT_OFF_NAVY,
        text_color=WHITE,
        pad_x=16,
        height=38,
        radius=6,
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
            radius=6,
        )

    y += header_h + 20

    # 2. Смуга поточного статусу
    status_title, status_detail, accent_col, bg_col, border_col = _compute_live_status(
        schedule.today,
        now_kyiv,
        address_outage=address_outage,
    )
    draw.rounded_rectangle(
        [PADDING_X, y, WIDTH - PADDING_X, y + status_strip_h],
        radius=8,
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

    y += 22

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

    # 6. Нижній колонтитул з мініатюрами клітинок
    draw.line([(PADDING_X, y), (WIDTH - PADDING_X, y)], fill=BORDER, width=1)
    y += 1 + 18

    footer_font = FONTS.regular(14)
    cy = y + footer_h / 2
    lx = PADDING_X

    days_tuple = (schedule.today, schedule.tomorrow)
    has_half = _has_half_hour_cells(days_tuple)
    has_possible = any(
        slot.slot_type not in ("power_on", "definite")
        for d in days_tuple
        if d is not None and d.is_published and not d.is_emergency
        for slot in d.slots
    )

    legend_cells: list[tuple[str, str, str]] = [
        ("on", "on", "Світло є"),
        ("definite", "definite", "Відключення"),
    ]
    if has_half:
        legend_cells.append(("definite", "on", "30 хв"))
    if has_possible:
        legend_cells.append(("possible", "possible", "Можливе"))

    for l_st, r_st, label in legend_cells:
        _draw_legend_cell(img, draw, lx, cy, l_st, r_st, box_size=20)
        lx += 27
        w = _draw_text_centered_y(draw, lx, cy, label, footer_font, INK_SECONDARY)
        lx += w + 20

    draw.line([(lx + 2, cy - 7), (lx + 2, cy + 7)], fill=ALERT_RED, width=2)
    lx += 10
    _draw_text_centered_y(draw, lx, cy, f"Зараз ({now_kyiv.strftime('%H:%M')})", footer_font, INK_SECONDARY)

    checked_str = f"Перевірено {now_kyiv.strftime('%d.%m.%Y о %H:%M')} (Київ)"
    cw = _text_width(draw, checked_str, footer_font)
    _draw_text_centered_y(draw, WIDTH - PADDING_X - cw, cy, checked_str, footer_font, INK_MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
