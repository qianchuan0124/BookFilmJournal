from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

import math
import zlib

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from app.config import ROOT
from app.douban import cover_file_ok, fetch_cover

TILE_RATIO = 1.5
CELL_GAP = 0
POSTER_MARGIN = 0
TARGET_WIDTH = 2200
MIN_CELL_WIDTH = 140
MAX_CELL_WIDTH = 320
TILE_RADIUS = 0
HERO_RADIUS = 0
DIRECT_FIT_RATIO_THRESHOLD = 1.15
POSTER_MAX_WIDTH = 4000
POSTER_MAX_HEIGHT = 8000
POSTER_JPEG_QUALITY = 88
PLACEHOLDER_COLORS_DARK = ('#1b2230', '#202a35', '#2a2230', '#1f2a26', '#2a2720')
PLACEHOLDER_COLORS_LIGHT = ('#ece9e2', '#e6ebf0', '#ede7ee', '#e6eee9', '#f0ebe2')
FONT_CANDIDATES = (
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Light.ttc',
    'C:/Windows/Fonts/msyh.ttc',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
)


class PosterWallError(Exception):
    pass


def _local_cover(item) -> Optional[Path]:
    cover = getattr(item, 'cover', '') or ''
    if cover:
        path = Path(cover)
        if not path.is_absolute():
            path = ROOT / path
        if cover_file_ok(path):
            return path
    cover_url = getattr(item, 'cover_url', '') or ''
    if not cover_url:
        return None
    media_type = getattr(item, 'media_type', '') or 'image'
    subject_id = getattr(item, 'subject_id', '') or str(abs(hash(cover_url)))
    saved = fetch_cover(cover_url, media_type, subject_id)
    if not saved:
        return None
    path = Path(saved)
    return path if path.is_absolute() else ROOT / path


def _load_image(item, cache: Optional[dict[str, Optional[Image.Image]]] = None) -> Optional[Image.Image]:
    path = _local_cover(item)
    if not path:
        return None
    key = str(path)
    if cache is not None and key in cache:
        return cache[key]
    loaded: Optional[Image.Image] = None
    try:
        with Image.open(path) as image:
            loaded = image.convert('RGB')
    except (OSError, ValueError):
        loaded = None
    if cache is not None:
        cache[key] = loaded
    return loaded


@lru_cache(maxsize=32)
def _font(size: int):
    for candidate in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size=size)
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int,
               max_lines: int = 3) -> list[str]:
    text = (text or '').strip()
    if not text:
        return []
    lines: list[str] = []
    current = ''
    for ch in text:
        candidate = current + ch
        box = draw.textbbox((0, 0), candidate, font=font)
        if box[2] - box[0] <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = ch
            if len(lines) >= max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    elif current and lines:
        last = lines[-1]
        while last:
            candidate = last + '…'
            box = draw.textbbox((0, 0), candidate, font=font)
            if box[2] - box[0] <= max_width:
                lines[-1] = candidate
                break
            last = last[:-1]
    return lines


def _placeholder_tile(width: int, height: int, item, theme: str = 'dark') -> Image.Image:
    title = str(getattr(item, 'title', '') or '').split(' / ')[0].strip()
    palette = PLACEHOLDER_COLORS_LIGHT if theme == 'light' else PLACEHOLDER_COLORS_DARK
    color = palette[zlib.crc32(title.encode('utf-8')) % len(palette)]
    tile = Image.new('RGB', (width, height), color)
    draw = ImageDraw.Draw(tile)
    pad_x = max(12, int(width * 0.1))
    max_w = max(20, width - pad_x * 2)
    title_font = _font(max(13, min(28, int(width * 0.095))))
    sub_font = _font(max(11, min(18, int(width * 0.068))))
    title_color = '#1f2937' if theme == 'light' else '#e6e2d8'
    muted_color = '#6b7280' if theme == 'light' else '#8d95a5'
    star_color = '#b07c20' if theme == 'light' else '#e5b45f'

    lines = _wrap_text(draw, title or '暂无封面', title_font, max_w, max_lines=3)
    rating = _rating_key(item)
    star_text = ('★' * rating + '☆' * (5 - rating)) if rating > 0 else ''
    caption = '暂无封面' if title else ''

    line_gap = max(4, int(width * 0.025))
    blocks: list[tuple[str, object, str, int]] = []
    for line in lines:
        box = draw.textbbox((0, 0), line, font=title_font)
        blocks.append((line, title_font, title_color, box[3] - box[1]))
    if star_text:
        box = draw.textbbox((0, 0), star_text, font=sub_font)
        blocks.append((star_text, sub_font, star_color, box[3] - box[1]))
    if caption:
        box = draw.textbbox((0, 0), caption, font=sub_font)
        blocks.append((caption, sub_font, muted_color, box[3] - box[1]))

    total_h = sum(b[3] for b in blocks) + line_gap * max(0, len(blocks) - 1)
    y = (height - total_h) / 2
    for text, font, fill, h in blocks:
        box = draw.textbbox((0, 0), text, font=font)
        tw = box[2] - box[0]
        draw.text(((width - tw) / 2, y - box[1]), text, fill=fill, font=font)
        y += h + line_gap
    return tile


def _rating_key(item) -> int:
    try:
        rating = int(getattr(item, 'rating', 0) or 0)
    except (TypeError, ValueError):
        rating = 0
    return max(0, min(5, rating))


def _hero_span(count: int) -> int:
    if count <= 6:
        return 1
    if count <= 15:
        return 2
    return 3


def _cell_width(cols: int) -> int:
    raw = (TARGET_WIDTH - 2 * POSTER_MARGIN - (cols - 1) * CELL_GAP) / cols
    return int(max(MIN_CELL_WIDTH, min(MAX_CELL_WIDTH, raw)))


def _large_candidates(cols: int, rows: int, hero_span: int) -> list[tuple[int, int]]:
    if hero_span < 3 or rows < 5 or cols < 5:
        return []
    hero_row = max(0, (rows - hero_span) // 2)
    hero_col = max(0, (cols - hero_span) // 2)
    # 优先在中心 3x3 hero 四周对称放置 4 个 2x2 大格，确保 TOP 2–5 全部比普通格大一档。
    preferred: list[tuple[int, int]] = []
    top_r = max(0, hero_row - 2)
    bot_r = min(rows - 2, hero_row + hero_span)
    left_c = max(0, hero_col - 2)
    right_c = min(cols - 2, hero_col + hero_span)
    for row, col in (
        (top_r, left_c),
        (top_r, right_c),
        (bot_r, left_c),
        (bot_r, right_c),
    ):
        if 0 <= row <= rows - 2 and 0 <= col <= cols - 2:
            preferred.append((row, col))
    # 若某侧紧贴 hero 导致放不下，再补充围绕 hero 的常规候选位置
    extra = [
        (row, col)
        for row in range(0, rows - 1)
        for col in range(0, cols - 1)
        if (row, col) not in preferred
    ]
    return preferred + extra


def _slots(cols: int, rows: int, hero_span: int = 3) -> list[tuple[int, int, str]]:
    owners: dict[tuple[int, int], tuple[int, int]] = {}
    slots: list[tuple[int, int, str]] = []
    if hero_span >= 2 and rows >= hero_span and cols >= hero_span:
        hero_row = max(0, (rows - hero_span) // 2)
        hero_col = max(0, (cols - hero_span) // 2)
        for dr in range(hero_span):
            for dc in range(hero_span):
                owners[(hero_row + dr, hero_col + dc)] = (hero_row, hero_col)
        slots.append((hero_row, hero_col, f'hero{hero_span}'))
    for row, col in _large_candidates(cols, rows, hero_span):
        if sum(1 for _, _, k in slots if k == 'large') >= 4:
            break
        cells = [(row + dr, col + dc) for dr in (0, 1) for dc in (0, 1)]
        if any(cell in owners for cell in cells):
            continue
        for cell in cells:
            owners[cell] = (row, col)
        slots.append((row, col, 'large'))
    for row in range(rows):
        for col in range(cols):
            if (row, col) not in owners:
                slots.append((row, col, 'small'))
    return slots


def _fit_rows(count: int, cols: int, hero_span: int) -> int:
    min_rows = hero_span if hero_span >= 2 else 1
    rows = max(min_rows, math.ceil(count / cols))
    limit = count + 24
    while rows < limit and len(_slots(cols, rows, hero_span)) < count:
        rows += 1
    while rows > min_rows and len(_slots(cols, rows - 1, hero_span)) >= count:
        rows -= 1
    return rows


def _columns(count: int, hero_span: int) -> int:
    max_cols = 20 if count > 180 else 16
    min_cols = 7 if hero_span >= 3 else max(4, hero_span + 1)
    best = None
    for cols in range(min_cols, max_cols + 1):
        if cols > count:
            break
        rows = _fit_rows(count, cols, hero_span)
        built = _slots(cols, rows, hero_span)
        slot_count = len(built)
        if slot_count < count:
            continue
        large_count = sum(1 for _, _, k in built if k == 'large')
        surplus = slot_count - count
        cell_width = _cell_width(cols)
        cell_height = cell_width * TILE_RATIO
        width = 2 * POSTER_MARGIN + cols * cell_width + (cols - 1) * CELL_GAP
        height = 2 * POSTER_MARGIN + rows * cell_height + (rows - 1) * CELL_GAP
        aspect = width / height
        missing_top5_penalty = max(0, 4 - large_count) * 10.0 if hero_span >= 3 else 0.0
        score = abs(aspect - 0.85) * 2.0 + surplus * 0.08 + missing_top5_penalty
        if best is None or score < best[0]:
            best = (score, cols)
    return best[1] if best else max(min_cols, min(count, max_cols))


def _slot_center(rect: tuple[int, int, int, int]) -> tuple[float, float]:
    return (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0


def _mosaic_layout(items: list):
    ordered = list(items)
    count = len(ordered)
    if count <= 6:
        return _grid_fallback(ordered)
    hero_span = _hero_span(count)
    cols = _columns(count, hero_span)
    rows = _fit_rows(count, cols, hero_span)
    cell_width = _cell_width(cols)
    cell_height = int(round(cell_width * TILE_RATIO))
    width = POSTER_MARGIN * 2 + cols * cell_width + (cols - 1) * CELL_GAP
    height = POSTER_MARGIN * 2 + rows * cell_height + (rows - 1) * CELL_GAP
    center_x, center_y = width / 2.0, height / 2.0
    slots = []
    for row, col, kind in _slots(cols, rows, hero_span):
        x0 = POSTER_MARGIN + col * (cell_width + CELL_GAP)
        y0 = POSTER_MARGIN + row * (cell_height + CELL_GAP)
        if kind.startswith('hero'):
            span = int(kind[4:])
            w = cell_width * span + CELL_GAP * (span - 1)
            h = cell_height * span + CELL_GAP * (span - 1)
            role = 'hero'
        elif kind == 'large':
            w = cell_width * 2 + CELL_GAP
            h = cell_height * 2 + CELL_GAP
            role = 'large'
        else:
            w, h = cell_width, cell_height
            role = 'small'
        rect = (x0, y0, x0 + w, y0 + h)
        distance = (x0 + w / 2.0 - center_x) ** 2 + (y0 + h / 2.0 - center_y) ** 2
        slots.append((distance, -w * h, rect, role))

    hero_slots = [slot for slot in slots if slot[3] == 'hero'][:1]
    large_slots = sorted(
        (slot for slot in slots if slot[3] == 'large'),
        key=lambda slot: (slot[0], slot[1]),
    )
    small_slots = sorted(
        (slot for slot in slots if slot[3] == 'small'),
        key=lambda slot: (slot[0], slot[1]),
    )
    ordered_slots = hero_slots + large_slots + small_slots
    assigned = list(zip(ordered_slots[:count], ordered))
    extras = ordered_slots[count:]

    usage: dict[int, int] = {}
    placed_centers: dict[int, list[tuple[float, float]]] = {}
    for slot, item in assigned:
        key = id(item)
        usage[key] = usage.get(key, 0) + 1
        placed_centers.setdefault(key, []).append(_slot_center(slot[2]))

    if extras and assigned:
        # 最小安全距离：避免同一部作品紧挨着重复出现，让重复项尽量分散在画布对角。
        min_safe_dist_sq = (max(cell_width, cell_height) * 2.5) ** 2
        for slot in extras:
            cx, cy = _slot_center(slot[2])

            def _min_dist_to_same(pair) -> float:
                centers = placed_centers.get(id(pair[1])) or [_slot_center(pair[0][2])]
                return min((px - cx) ** 2 + (py - cy) ** 2 for px, py in centers)

            _, nearest_item = min(
                assigned,
                key=lambda pair: (_slot_center(pair[0][2])[0] - cx) ** 2
                + (_slot_center(pair[0][2])[1] - cy) ** 2,
            )
            rating = _rating_key(nearest_item)
            same_rating_far = [
                pair for pair in assigned
                if _rating_key(pair[1]) == rating
                and usage.get(id(pair[1]), 0) < 2
                and _min_dist_to_same(pair) >= min_safe_dist_sq
            ]
            if same_rating_far:
                pool = same_rating_far
            else:
                any_far = [
                    pair for pair in assigned
                    if usage.get(id(pair[1]), 0) < 2
                    and _min_dist_to_same(pair) >= min_safe_dist_sq
                ]
                if any_far:
                    pool = any_far
                else:
                    unused = [pair for pair in assigned if usage.get(id(pair[1]), 0) < 2]
                    pool = unused if unused else assigned

            _, source_item = max(pool, key=_min_dist_to_same)
            key = id(source_item)
            usage[key] = usage.get(key, 0) + 1
            placed_centers.setdefault(key, []).append((cx, cy))
            assigned.append((slot, source_item))

    layout = [(slot[2], item, slot[3]) for slot, item in assigned]
    return layout, (width, height)


def _grid_fallback(items: list):
    count = len(items)
    cols = min(count, max(1, math.ceil(math.sqrt(count * 1.5))))
    tile_width = 520 if count <= 4 else 380
    tile_height = int(round(tile_width * TILE_RATIO))
    rows = math.ceil(count / cols)
    width = POSTER_MARGIN * 2 + cols * tile_width + (cols - 1) * CELL_GAP
    height = POSTER_MARGIN * 2 + rows * tile_height + (rows - 1) * CELL_GAP
    layout = []
    for index, item in enumerate(items):
        row, col = divmod(index, cols)
        row_count = min(cols, count - row * cols)
        row_width = row_count * tile_width + (row_count - 1) * CELL_GAP
        x0 = (width - row_width) // 2 + col * (tile_width + CELL_GAP)
        y0 = POSTER_MARGIN + row * (tile_height + CELL_GAP)
        role = 'hero' if index == 0 and count > 1 else 'small'
        layout.append(((x0, y0, x0 + tile_width, y0 + tile_height), item, role))
    return layout, (width, height)


@lru_cache(maxsize=64)
def _rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    # 2x 超采样抗锯齿圆角，边缘比直接 1x 绘制更顺滑。
    scale = 2
    mask = Image.new('L', (width * scale, height * scale), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, width * scale - 1, height * scale - 1),
        radius=radius * scale,
        fill=255,
    )
    return mask.resize((width, height), Image.LANCZOS)


def _render_tile(image: Image.Image, tile_width: int, tile_height: int,
                 theme: str) -> Image.Image:
    img_ratio = image.width / max(1, image.height)
    tile_ratio = tile_width / max(1, tile_height)
    ratio_diff = max(img_ratio / tile_ratio, tile_ratio / img_ratio)
    if ratio_diff <= DIRECT_FIT_RATIO_THRESHOLD:
        return ImageOps.fit(
            image, (tile_width, tile_height), method=Image.LANCZOS,
            centering=(0.5, 0.5),
        )
    # 宽高比差距较大时：先缩到 1/4 做柔和模糊衬底，再把清晰原图等比居中叠放。
    small_w = max(24, tile_width // 4)
    small_h = max(24, tile_height // 4)
    bg = ImageOps.fit(
        image, (small_w, small_h), method=Image.BILINEAR, centering=(0.5, 0.5),
    )
    blur_radius = max(3, min(small_w, small_h) // 12)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    bg = bg.resize((tile_width, tile_height), Image.BILINEAR)
    backdrop = '#ffffff' if theme == 'light' else '#0f131b'
    strength = 0.68 if theme == 'light' else 0.45
    tile = Image.blend(bg, Image.new('RGB', tile_size := (tile_width, tile_height), backdrop), strength)
    scaled = ImageOps.contain(image, tile_size, method=Image.LANCZOS)
    tile.paste(
        scaled,
        ((tile_width - scaled.width) // 2, (tile_height - scaled.height) // 2),
    )
    return tile


def _apply_tile_border(canvas: Image.Image, rect: tuple[int, int, int, int],
                       radius: int, role: str, theme: str) -> None:
    if role != 'hero':
        return
    x0, y0, x1, y1 = rect
    draw = ImageDraw.Draw(canvas, 'RGBA')
    stroke = (176, 124, 32, 220) if theme == 'light' else (229, 180, 95, 220)
    if radius > 0:
        draw.rounded_rectangle(
            (x0, y0, x1 - 1, y1 - 1),
            radius=radius,
            outline=stroke,
            width=3,
        )
    else:
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=stroke, width=3)


def generate_poster_wall(items: Iterable, output_path: Path,
                         theme: str = 'dark') -> dict:
    item_list = list(items)
    if not item_list:
        raise PosterWallError('没有可用于生成海报墙的条目。')
    layout, (width, height) = _mosaic_layout(item_list)
    canvas_color = '#f8f7f3' if theme == 'light' else '#0f131b'
    canvas = Image.new('RGB', (width, height), canvas_color)
    image_cache: dict[str, Optional[Image.Image]] = {}
    used_items: set[int] = set()
    # 先画 small/large，最后画 hero，确保主视觉卡片与描边始终完整清晰。
    draw_order = sorted(
        layout,
        key=lambda entry: 2 if entry[2] == 'hero' else (1 if entry[2] == 'large' else 0),
    )
    for rect, item, role in draw_order:
        x0, y0, x1, y1 = rect
        tile_width = max(1, x1 - x0)
        tile_height = max(1, y1 - y0)
        image = _load_image(item, image_cache)
        if image is not None:
            used_items.add(id(item))
            tile = _render_tile(image, tile_width, tile_height, theme)
        else:
            tile = _placeholder_tile(tile_width, tile_height, item, theme)
        radius = HERO_RADIUS if role == 'hero' else TILE_RADIUS
        if radius > 0:
            canvas.paste(tile, (x0, y0), _rounded_mask(tile_width, tile_height, radius))
        else:
            canvas.paste(tile, (x0, y0))
        _apply_tile_border(canvas, rect, radius, role, theme)

    if not used_items:
        raise PosterWallError('没有可用的封面图片，无法生成海报墙。')
    canvas.thumbnail((POSTER_MAX_WIDTH, POSTER_MAX_HEIGHT), Image.LANCZOS)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(
        output_path,
        format='JPEG',
        quality=POSTER_JPEG_QUALITY,
        optimize=True,
        progressive=True,
        subsampling=0,
    )
    return {
        'path': str(output_path),
        'used': len(used_items),
        'total': len(item_list),
        'width': canvas.width,
        'height': canvas.height,
    }
