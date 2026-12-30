"""Leere-Seite-Erkennung: gelochtes leeres Blatt vs. schwach bedruckte Seite.

Ein leeres Blatt aus dem Einzug hat oft dunkle Scannerraender und zwei
Lochungen. Die zaehlten frueher als "Tinte", sodass die Seite selbst auf
hoechster Empfindlichkeit nie als leer galt. Randstreifen werden deshalb
abgeschnitten, bevor Tinte und Streuung gemessen werden.
"""

from __future__ import annotations

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

import blank  # noqa: E402


def _save(img: Image.Image, tmp_path) -> object:
    path = tmp_path / "page.jpg"
    img.convert("L").save(path, "JPEG", quality=90)
    return path


def test_empty_punched_page_is_blank(tmp_path):
    img = Image.new("L", (800, 1100), 255)
    draw = ImageDraw.Draw(img)
    # Dunkle Scannerkante an drei Seiten.
    draw.rectangle((0, 0, 14, 1099), fill=60)
    draw.rectangle((0, 0, 799, 12), fill=60)
    draw.rectangle((0, 1086, 799, 1099), fill=60)
    # Zwei Lochungen wie bei einem gelochten Ordnerblatt.
    draw.ellipse((40, 300, 70, 330), fill=50)
    draw.ellipse((40, 700, 70, 730), fill=50)
    path = _save(img, tmp_path)
    for level in (5, 10):
        res = blank.analyse(path, level)
        assert res["blank"] is True, (level, res)


def test_sparse_printed_page_is_not_blank(tmp_path):
    img = Image.new("L", (800, 1100), 255)
    draw = ImageDraw.Draw(img)
    # Wenige Textzeilen oben und unten (schwach bedruckte Rueckseite).
    for y in (80, 100, 120, 930, 950):
        draw.rectangle((80, y, 420, y + 6), fill=40)
        draw.rectangle((460, y, 640, y + 6), fill=40)
    path = _save(img, tmp_path)
    for level in (5, 10):
        res = blank.analyse(path, level)
        assert res["blank"] is False, (level, res)
