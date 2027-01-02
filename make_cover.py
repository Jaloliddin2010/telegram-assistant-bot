"""Pillow cover image generator for the '30 KUN: AI ENGINEER' challenge.

Renders two glowing pixel-art lines into the empty dark right area of
`base_template.jpg` without overlapping the left developer workspace or the
bottom-right `@Jumanazarov_Coder` logo, and saves `output/day_{kun}.jpg`.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable, Optional, Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageFont

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_TEMPLATE_PATH = BASE_DIR / "base_template.jpg"
DEFAULT_TEMPLATE_2_PATH = BASE_DIR / "base_template_2.jpg"
DEFAULT_FONTS_DIR = BASE_DIR / "fonts"
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"

PREFERRED_FONTS = (
    "PressStart2P-Regular.ttf",
    "Silkscreen-Bold.ttf",
    "Silkscreen-Regular.ttf",
)

LINE_1_TEXT = "30 KUN: AI ENGINEER"
LINE_1_COLOR = "#FFFFFF"
LINE_2_COLOR = "#FF7A00"
STROKE_COLOR = "#000000"
STROKE_WIDTH = 3
LINE_1_GLOW_RADIUS = 6
LINE_2_GLOW_RADIUS = 10

TEMPLATE_2_PILL_COLOR = "#FFFFFF"
TEMPLATE_2_TITLE_COLOR = "#162032"
TEMPLATE_2_TOPIC_COLOR = "#F26B1D"

_UNSUPPORTED_CHAR_FALLBACKS = {
    "Ğ": "G'",
    "ğ": "g'",
    "Ş": "SH",
    "ş": "sh",
    "Ö": "O'",
    "ö": "o'",
    "Ç": "CH",
    "ç": "ch",
    "ʼ": "'",
    "ʻ": "'",
    "’": "'",
    "‘": "'",
    "—": "-",
    "–": "-",
}


class FontNotFoundError(FileNotFoundError):
    """Raised when no .ttf retro pixel-art font is available in `fonts/`."""


def get_font_download_instructions(fonts_dir: Path = DEFAULT_FONTS_DIR) -> str:
    """Return exact terminal commands to download free pixel-art fonts into `fonts/`."""
    return (
        f"Xatolik: '{fonts_dir}' papkasida birorta ham .ttf pixel-art shrift topilmadi.\n\n"
        "Quyidagi bepul Google Fonts buyruqlari orqali shriftni yuklab oling (PowerShell):\n"
        f'  New-Item -ItemType Directory -Force "{fonts_dir}" | Out-Null\n'
        '  Invoke-WebRequest -Uri "https://github.com/google/fonts/raw/main/ofl/pressstart2p/PressStart2P-Regular.ttf" '
        f'-OutFile "{fonts_dir / "PressStart2P-Regular.ttf"}"\n'
        "Yoki Silkscreen shrifti:\n"
        '  Invoke-WebRequest -Uri "https://github.com/google/fonts/raw/main/ofl/silkscreen/Silkscreen-Bold.ttf" '
        f'-OutFile "{fonts_dir / "Silkscreen-Bold.ttf"}"\n'
    )


def resolve_pixel_font(fonts_dir: Path = DEFAULT_FONTS_DIR) -> Path:
    """Find a preferred retro pixel-art .ttf font inside `fonts/`."""
    if not fonts_dir.exists():
        raise FontNotFoundError(get_font_download_instructions(fonts_dir))

    for name in PREFERRED_FONTS:
        candidate = fonts_dir / name
        if candidate.is_file():
            return candidate

    ttf_files = sorted(fonts_dir.glob("*.ttf"))
    if ttf_files:
        return ttf_files[0]

    raise FontNotFoundError(get_font_download_instructions(fonts_dir))


def _sanitize_text_for_font(text: str, font: ImageFont.FreeTypeFont) -> str:
    """Replace only glyphs missing in the chosen pixel font to avoid tofu boxes."""
    try:
        replacement_mask = list(font.getmask("\ufffd"))
    except Exception:
        replacement_mask = []

    out_chars: list[str] = []
    for ch in text:
        if ch in {"\n", "\r", "\t", " "}:
            out_chars.append(ch)
            continue
        is_missing = False
        if replacement_mask:
            try:
                is_missing = list(font.getmask(ch)) == replacement_mask
            except Exception:
                is_missing = True
        if is_missing and ch in _UNSUPPORTED_CHAR_FALLBACKS:
            out_chars.append(_UNSUPPORTED_CHAR_FALLBACKS[ch])
        else:
            out_chars.append(ch)
    return "".join(out_chars)


def _measure_multiline_box(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[str],
    font: ImageFont.FreeTypeFont,
    *,
    stroke_width: int,
    line_spacing: int,
) -> tuple[int, int, list[tuple[int, int]]]:
    """Return total (width, height) and per-line (width, height) for a text block."""
    dims: list[tuple[int, int]] = []
    max_w = 0
    total_h = 0
    for idx, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_width)
        lw = max(0, bbox[2] - bbox[0])
        lh = max(1, bbox[3] - bbox[1])
        dims.append((lw, lh))
        max_w = max(max_w, lw)
        total_h += lh
        if idx > 0:
            total_h += line_spacing
    return max_w, total_h, dims


def _wrap_words_balanced(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    *,
    stroke_width: int,
) -> Optional[list[str]]:
    """Wrap text cleanly inside `max_width`, balancing width when it fits on 2 lines."""
    words = text.split()
    if not words:
        return [""]

    single = " ".join(words)
    single_bbox = draw.textbbox((0, 0), single, font=font, stroke_width=stroke_width)
    if (single_bbox[2] - single_bbox[0]) <= max_width:
        return [single]

    # Try balanced 2-line splits first to avoid orphan 1-word second lines
    if len(words) >= 3:
        best_split: Optional[tuple[int, list[str]]] = None
        for idx in range(1, len(words)):
            left = " ".join(words[:idx])
            right = " ".join(words[idx:])
            lb = draw.textbbox((0, 0), left, font=font, stroke_width=stroke_width)
            rb = draw.textbbox((0, 0), right, font=font, stroke_width=stroke_width)
            lw = lb[2] - lb[0]
            rw = rb[2] - rb[0]
            if lw <= max_width and rw <= max_width:
                diff = abs(lw - rw)
                if best_split is None or diff < best_split[0]:
                    best_split = (diff, [left, right])
        if best_split is not None:
            return best_split[1]

    lines: list[str] = []
    current = words[0]
    first_bbox = draw.textbbox((0, 0), current, font=font, stroke_width=stroke_width)
    if (first_bbox[2] - first_bbox[0]) > max_width:
        return None

    for word in words[1:]:
        trial = f"{current} {word}"
        trial_bbox = draw.textbbox((0, 0), trial, font=font, stroke_width=stroke_width)
        if (trial_bbox[2] - trial_bbox[0]) <= max_width:
            current = trial
        else:
            lines.append(current)
            word_bbox = draw.textbbox((0, 0), word, font=font, stroke_width=stroke_width)
            if (word_bbox[2] - word_bbox[0]) > max_width:
                return None
            current = word
    lines.append(current)
    return lines


def _fit_single_line(
    draw: ImageDraw.ImageDraw,
    raw_text: str,
    font_path: Path,
    max_width: int,
    *,
    max_size: int = 38,
    min_size: int = 12,
    stroke_width: int = STROKE_WIDTH,
) -> tuple[ImageFont.FreeTypeFont, str, int, int]:
    """Scale down font size until a single line fits inside `max_width`."""
    for size in range(max_size, min_size - 1, -2):
        font = ImageFont.truetype(str(font_path), size=size)
        rendered = _sanitize_text_for_font(raw_text, font)
        bbox = draw.textbbox((0, 0), rendered, font=font, stroke_width=stroke_width)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        if w <= max_width:
            return font, rendered, w, h

    font = ImageFont.truetype(str(font_path), size=min_size)
    rendered = _sanitize_text_for_font(raw_text, font)
    bbox = draw.textbbox((0, 0), rendered, font=font, stroke_width=stroke_width)
    return font, rendered, bbox[2] - bbox[0], bbox[3] - bbox[1]


def _fit_topic_block(
    draw: ImageDraw.ImageDraw,
    raw_text: str,
    font_path: Path,
    max_width: int,
    max_height: int,
    *,
    max_size: int = 32,
    min_size: int = 12,
    stroke_width: int = STROKE_WIDTH,
) -> tuple[ImageFont.FreeTypeFont, list[str], int, int, int]:
    """Fit Line 2 with auto-scaling and clean wrapping inside the safe dark box."""
    best_fallback: Optional[tuple[ImageFont.FreeTypeFont, list[str], int, int, int]] = None

    for size in range(max_size, min_size - 1, -2):
        font = ImageFont.truetype(str(font_path), size=size)
        rendered = _sanitize_text_for_font(raw_text, font)
        line_spacing = max(8, size // 3)
        wrapped = _wrap_words_balanced(
            draw,
            rendered,
            font,
            max_width,
            stroke_width=stroke_width,
        )
        if wrapped is None or len(wrapped) > 4:
            continue
        w, h, _ = _measure_multiline_box(
            draw,
            wrapped,
            font,
            stroke_width=stroke_width,
            line_spacing=line_spacing,
        )
        if w <= max_width and h <= max_height:
            return font, wrapped, w, h, line_spacing
        if best_fallback is None:
            best_fallback = (font, wrapped, w, h, line_spacing)

    if best_fallback is not None:
        return best_fallback

    font = ImageFont.truetype(str(font_path), size=min_size)
    rendered = _sanitize_text_for_font(raw_text, font)
    line_spacing = max(6, min_size // 3)
    wrapped = _wrap_words_balanced(draw, rendered, font, max_width, stroke_width=stroke_width) or [rendered]
    w, h, _ = _measure_multiline_box(draw, wrapped, font, stroke_width=stroke_width, line_spacing=line_spacing)
    return font, wrapped, w, h, line_spacing


def _draw_centered_glow_line(
    canvas: Image.Image,
    text: str,
    *,
    center_x: int,
    top_y: int,
    font: ImageFont.FreeTypeFont,
    text_color: str,
    glow_rgba: tuple[int, int, int, int],
    glow_radius: int,
    stroke_width: int = STROKE_WIDTH,
    stroke_color: str = STROKE_COLOR,
) -> int:
    """Draw one horizontally centered line with Gaussian neon glow and black stroke."""
    probe = ImageDraw.Draw(canvas)
    bbox = probe.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    line_w = max(0, bbox[2] - bbox[0])
    line_h = max(1, bbox[3] - bbox[1])
    x = center_x - (line_w // 2) - bbox[0]
    y = top_y - bbox[1]

    glow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_layer)
    glow_draw.text(
        (x, y),
        text,
        font=font,
        fill=glow_rgba,
        stroke_width=stroke_width + 2,
        stroke_fill=glow_rgba,
    )
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=glow_radius))
    canvas.alpha_composite(glow_layer)

    text_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    text_draw = ImageDraw.Draw(text_layer)
    text_draw.text(
        (x, y),
        text,
        font=font,
        fill=text_color,
        stroke_width=stroke_width,
        stroke_fill=stroke_color,
    )
    canvas.alpha_composite(text_layer)
    return line_h


def should_use_template_2(day: int) -> bool:
    """Alternate templates every 2 days: 1-2 dark (T1), 3-4 light 3D (T2), etc."""
    return ((day - 1) // 2) % 2 == 1


def _draw_centered_shadow_line(
    canvas: Image.Image,
    text: str,
    *,
    center_x: int,
    top_y: int,
    font: ImageFont.FreeTypeFont,
    text_color: str,
    shadow_rgba: tuple[int, int, int, int],
    shadow_offset: tuple[int, int] = (2, 3),
    shadow_radius: int = 3,
    stroke_width: int = 0,
    stroke_color: str = "#000000",
) -> int:
    """Draw one horizontally centered line with a clean subtle drop shadow."""
    probe = ImageDraw.Draw(canvas)
    bbox = probe.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    line_w = max(0, bbox[2] - bbox[0])
    line_h = max(1, bbox[3] - bbox[1])
    x = center_x - (line_w // 2) - bbox[0]
    y = top_y - bbox[1]

    if shadow_rgba[3] > 0:
        shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_draw.text(
            (x + shadow_offset[0], y + shadow_offset[1]),
            text,
            font=font,
            fill=shadow_rgba,
            stroke_width=stroke_width,
            stroke_fill=shadow_rgba,
        )
        if shadow_radius > 0:
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=shadow_radius))
        canvas.alpha_composite(shadow_layer)

    text_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    text_draw = ImageDraw.Draw(text_layer)
    text_draw.text(
        (x, y),
        text,
        font=font,
        fill=text_color,
        stroke_width=stroke_width,
        stroke_fill=stroke_color if stroke_width > 0 else text_color,
    )
    canvas.alpha_composite(text_layer)
    return line_h


def _render_template_1(
    canvas: Image.Image,
    day: int,
    clean_topic: str,
    font_path: Path,
) -> None:
    """Render pixel-art + neon glow text on the dark `base_template.jpg` canvas."""
    w, h = canvas.size
    # Safe right dark region clearing the dual monitors/desk on left (<=695/801px)
    # and the bottom-right @Jumanazarov_Coder neon badge (y>=674px on 1344x756)
    box_left = int(w * 0.525)
    box_right = int(w * 0.968)
    box_top = int(h * 0.14)
    box_bottom = int(h * 0.62)
    safe_width = max(120, box_right - box_left)
    safe_height = max(120, box_bottom - box_top)
    center_x = (box_left + box_right) // 2

    probe = ImageDraw.Draw(canvas)
    max_line1_size = max(16, int(round(h * 0.045)))  # ~34px on 756p
    line1_font, line1_text, _, line1_h = _fit_single_line(
        probe,
        LINE_1_TEXT,
        font_path,
        safe_width,
        max_size=max_line1_size,
        min_size=12,
    )

    block_gap = max(24, int(round(h * 0.045)))
    raw_line2 = f"{day}-KUN: {clean_topic.upper()}"
    max_line2_size = max(14, int(round(h * 0.040)))  # ~30px on 756p
    remaining_h = max(60, safe_height - line1_h - block_gap)
    line2_font, line2_lines, _, line2_total_h, line2_spacing = _fit_topic_block(
        probe,
        raw_line2,
        font_path,
        safe_width,
        remaining_h,
        max_size=max_line2_size,
        min_size=12,
    )

    total_block_h = line1_h + block_gap + line2_total_h
    start_y = box_top + max(0, (safe_height - total_block_h) // 2)

    _draw_centered_glow_line(
        canvas,
        line1_text,
        center_x=center_x,
        top_y=start_y,
        font=line1_font,
        text_color=LINE_1_COLOR,
        glow_rgba=(255, 255, 255, 190),
        glow_radius=LINE_1_GLOW_RADIUS,
    )

    cursor_y = start_y + line1_h + block_gap
    for subline in line2_lines:
        drawn_h = _draw_centered_glow_line(
            canvas,
            subline,
            center_x=center_x,
            top_y=cursor_y,
            font=line2_font,
            text_color=LINE_2_COLOR,
            glow_rgba=(255, 122, 0, 225),
            glow_radius=LINE_2_GLOW_RADIUS,
        )
        cursor_y += drawn_h + line2_spacing


def _render_template_2(
    canvas: Image.Image,
    day: int,
    clean_topic: str,
    font_path: Path,
) -> None:
    """Render 3D light style: '{day:02d}-KUN' inside orange pill, 2 lines inside white window."""
    w, h = canvas.size
    probe = ImageDraw.Draw(canvas)

    # 1. Upper orange 3D pill interior (x=347..665, y=146..249 on 1344x756)
    pill_left = int(w * 0.260)
    pill_right = int(w * 0.494)
    pill_top = int(h * 0.195)
    pill_bottom = int(h * 0.326)
    pill_w = max(80, pill_right - pill_left)
    pill_h = max(40, pill_bottom - pill_top)
    pill_cx = (pill_left + pill_right) // 2

    pill_text = f"{day:02d}-KUN"
    pill_font, pill_rendered, _, pill_line_h = _fit_single_line(
        probe,
        pill_text,
        font_path,
        int(pill_w * 0.86),
        max_size=max(20, int(round(h * 0.056))),
        min_size=14,
        stroke_width=0,
    )
    pill_top_y = pill_top + max(0, (pill_h - pill_line_h) // 2)
    _draw_centered_shadow_line(
        canvas,
        pill_rendered,
        center_x=pill_cx,
        top_y=pill_top_y,
        font=pill_font,
        text_color=TEMPLATE_2_PILL_COLOR,
        shadow_rgba=(120, 45, 5, 110),
        shadow_offset=(2, 2),
        shadow_radius=3,
        stroke_width=0,
    )

    # 2. Left white window safe box (clears corner icons, gears x>=725, snake x>=765, robot)
    win_left = int(w * 0.165)
    win_right = int(w * 0.522)
    win_top = int(h * 0.388)
    win_bottom = int(h * 0.706)
    win_w = max(120, win_right - win_left)
    win_h = max(100, win_bottom - win_top)
    win_cx = (win_left + win_right) // 2

    title_font, title_rendered, _, title_h = _fit_single_line(
        probe,
        LINE_1_TEXT,
        font_path,
        win_w,
        max_size=max(16, int(round(h * 0.042))),
        min_size=12,
        stroke_width=0,
    )

    block_gap = max(20, int(round(h * 0.036)))
    raw_topic_line = f"MAVZU: {clean_topic.upper()}"
    remaining_h = max(50, win_h - title_h - block_gap)
    topic_font, topic_lines, _, topic_total_h, topic_spacing = _fit_topic_block(
        probe,
        raw_topic_line,
        font_path,
        win_w,
        remaining_h,
        max_size=max(14, int(round(h * 0.037))),
        min_size=12,
        stroke_width=0,
    )

    total_block_h = title_h + block_gap + topic_total_h
    start_y = win_top + max(0, (win_h - total_block_h) // 2)

    _draw_centered_shadow_line(
        canvas,
        title_rendered,
        center_x=win_cx,
        top_y=start_y,
        font=title_font,
        text_color=TEMPLATE_2_TITLE_COLOR,
        shadow_rgba=(22, 32, 50, 55),
        shadow_offset=(2, 3),
        shadow_radius=3,
        stroke_width=0,
    )

    cursor_y = start_y + title_h + block_gap
    for subline in topic_lines:
        drawn_h = _draw_centered_shadow_line(
            canvas,
            subline,
            center_x=win_cx,
            top_y=cursor_y,
            font=topic_font,
            text_color=TEMPLATE_2_TOPIC_COLOR,
            shadow_rgba=(22, 32, 50, 35),
            shadow_offset=(1, 2),
            shadow_radius=2,
            stroke_width=0,
        )
        cursor_y += drawn_h + topic_spacing


def make_cover(
    day: int,
    topic: str,
    *,
    template_path: Path = DEFAULT_TEMPLATE_PATH,
    template2_path: Path = DEFAULT_TEMPLATE_2_PATH,
    fonts_dir: Path = DEFAULT_FONTS_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    output_path: Optional[Path] = None,
) -> Path:
    """Generate `output/day_{day}.jpg` alternating 2-day dark/light templates."""
    if day < 1:
        raise ValueError("day musbat butun son bo'lishi kerak (>= 1).")
    clean_topic = re.sub(r"\s+", " ", str(topic or "").strip())
    if not clean_topic:
        raise ValueError("topic bo'sh bo'lmasligi kerak.")

    use_t2 = should_use_template_2(day)
    chosen_template = template2_path if use_t2 else template_path
    if not chosen_template.is_file():
        raise FileNotFoundError(f"Shablon rasm topilmadi: {chosen_template}")

    font_path = resolve_pixel_font(fonts_dir)

    with Image.open(chosen_template) as base_img:
        canvas = base_img.convert("RGBA")

    if use_t2:
        _render_template_2(canvas, day, clean_topic, font_path)
    else:
        _render_template_1(canvas, day, clean_topic, font_path)

    target = output_path or (output_dir / f"day_{day}.jpg")
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(target, format="JPEG", quality=95, subsampling=0)
    return target


def generate_demo_covers(
    days: Iterable[int] = (1, 2, 3, 4),
    *,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> list[Path]:
    """Generate cover images for the given day numbers using `challenge_config` topics."""
    from challenge_config import CHALLENGE_DAYS

    generated: list[Path] = []
    for day_num in days:
        item = CHALLENGE_DAYS.get(day_num)
        topic = item.cover_topic if item else f"DAY {day_num} AI ENGINEER"
        generated.append(make_cover(day_num, topic, output_dir=output_dir))
    return generated


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate alternating dark/light cover images for 30 KUN: AI ENGINEER.")
    parser.add_argument("--day", type=int, help="Challenge day number (1-30).")
    parser.add_argument("--topic", type=str, help="Topic text for the cover.")
    parser.add_argument(
        "--demo-1-3",
        action="store_true",
        help="Generate test covers for Days 1-3 in output/day_1..3.jpg.",
    )
    parser.add_argument(
        "--demo-1-4",
        action="store_true",
        help="Generate test covers for Days 1-4 in output/day_1..4.jpg.",
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args(argv)

    try:
        if args.demo_1_4:
            paths = generate_demo_covers((1, 2, 3, 4), output_dir=args.output_dir)
            for p in paths:
                print(f"Yaratildi: {p}")
            return 0

        if args.demo_1_3:
            paths = generate_demo_covers((1, 2, 3), output_dir=args.output_dir)
            for p in paths:
                print(f"Yaratildi: {p}")
            return 0

        if args.day is None or not args.topic:
            parser.error("--day va --topic ni bering yoki --demo-1-4 flagidan foydalaning.")

        out = make_cover(args.day, args.topic, output_dir=args.output_dir)
        print(f"Yaratildi: {out}")
        return 0
    except FontNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Xatolik: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
