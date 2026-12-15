"""Advent window's candles count the week (outcome XMAS, criterion 33).

The plate shows the four candles lit (the fourth week, Christmas and up to Epiphany). Earlier in Advent the candles
not yet lit are drawn over the scene from src/scene_tuning/advent-window-unlit.png: the painting's own candle tops,
painted unlit, one patch per candle, left to right. One candle in the first week of Advent, two in the second,
three in the third, four from the fourth Sunday to 6 January; out of season the plate is shown as it is.

Pure data: the window turns the patches into textures (next_widgets.ScenePicture). The count follows the local date
(room_hours.local_date), so it is the same with motion on and off.
"""
import datetime as dt
import functools
from pathlib import Path

import room_hours

VIEW = 'room-advent-window'
CANDLES = 4
PATCHES = Path(__file__).parent / 'scene_tuning' / 'advent-window-unlit.png'


def lit(day=None):
    """How many Advent candles burn on a local date (4 outside Advent and Christmas)."""
    day = day or room_hours.local_date()
    for year in (day.year, day.year - 1):
        start = room_hours.advent_sunday(year)
        if start <= day <= dt.date(year + 1, 1, 6):
            return min(CANDLES, (day - start).days // 7 + 1)
    return CANDLES


def shows(assets):
    """Whether a scene's assets (still, poster or loop paths) are Advent window's own scene."""
    return any(Path(str(value)).name.startswith(VIEW) for value in (assets or {}).values() if value)


@functools.lru_cache(maxsize=1)
def _strip():
    """[(RGBA bytes, (width, height))] of the unlit candle patches, left to right; [] without the file."""
    try:
        from PIL import Image
        with Image.open(PATCHES) as image:
            image = image.convert('RGBA')
            width = image.width // CANDLES
            return [(image.crop((i * width, 0, (i + 1) * width, image.height)).tobytes(), (width, image.height))
                    for i in range(CANDLES)]
    except (OSError, ValueError, ImportError):
        return []


def patches(assets, day=None):
    """[(RGBA bytes, (width, height), (left, top, right, bottom) in painting units)] to draw over the scene for the
    candles not lit on this date; [] for any other scene, in the fourth week, or when the patches are missing."""
    if not shows(assets):
        return []
    import visual_scenes
    boxes = (visual_scenes.SCENES.get(VIEW) or {}).get('unlit_candles') or ()
    strip = _strip()
    count = lit(day)
    if len(boxes) != CANDLES or len(strip) != CANDLES:
        return []
    return [strip[i] + (tuple(boxes[i]),) for i in range(count, CANDLES)]
