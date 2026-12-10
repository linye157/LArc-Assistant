"""Verify the game's double-arrow presentation mode without touching game decisions."""
from functools import lru_cache

from PIL import Image, ImageChops, ImageStat

from .data import DATA
from .vision import HOME_PAGES, ReadError, crop

_CONTROL = (177 / 649, 1110 / 1153, 290 / 649, 1137 / 1153)
_MODES = ("off", "single", "double")


@lru_cache(maxsize=3)
def _reference(mode):
    with Image.open(DATA / "presentation" / (mode + ".png")) as source:
        return source.convert("RGB")


def skip_mode(frame):
    actual = crop(frame, _CONTROL).convert("RGB").resize(_reference("off").size)
    scores = sorted((sum(ImageStat.Stat(ImageChops.difference(actual, _reference(mode))).mean) / 765,
                     mode) for mode in _MODES)
    error, mode = scores[0]
    return mode if error <= .047 and scores[1][0] - error >= .017 else None


def verify_fast_presentation(runner, home):
    """Only cycle the verified home toggle, waiting for the exact next state."""
    image, _ = home
    mode = skip_mode(image)
    if mode is None:
        raise ReadError("未核实演出跳过的当前档位，未点击")
    while mode != "double":
        expected = _MODES[_MODES.index(mode) + 1]
        runner._check()
        runner.window.click((round(image.width * 223 / 649), round(image.height * 1122 / 1153)))
        for _ in range(12):
            runner._wait(.35)
            image, _ = runner._take(HOME_PAGES, timeout=3)
            visible = skip_mode(image)
            if visible == expected:
                mode = visible
                break
            if visible not in {None, mode}:
                raise ReadError("演出跳过档位与预期不一致，未继续点击")
        else:
            raise ReadError("未核实演出跳过切换，未重按")
    runner.report("log", "已核实演出跳过：双箭头")
