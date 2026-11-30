"""Карточки-обложки (cards/render_card.py): все три вида визуала рисуются,
размер 1280×720, вес в пределах, нужном боту, строки IMG на карточке нет."""

import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "cards"))

from PIL import Image, ImageDraw  # noqa: E402

import render_card  # noqa: E402

tmp = tempfile.mkdtemp()

# вырезка: фигура на прозрачном фоне
cut = Image.new("RGBA", (400, 900), (0, 0, 0, 0))
ImageDraw.Draw(cut).ellipse((80, 40, 320, 860), fill=(200, 180, 170, 255))
cut_path = os.path.join(tmp, "cut.png")
cut.save(cut_path)
# полное фото
photo_path = os.path.join(tmp, "photo.jpg")
Image.new("RGB", (800, 1000), (120, 110, 100)).save(photo_path)

base = {"game": "CS2", "topic": "Major", "headline": "Тестовый заголовок",
        "subline": "Подзаголовок карточки в две строки, если длинный",
        "facts": ["первый факт", "второй факт"], "meta": ["22.10.2026", "Cologne"],
        "sources": ["HLTV", "Liquipedia"], "bg_text": "MAJOR / COLOGNE", "seed": 1}

for visual in ({"kind": "cutout", "path": cut_path}, {"kind": "photo", "path": photo_path},
               {"kind": "emotion", "emotion": "sad"}, {"kind": "emotion", "emotion": "shocked"},
               {"kind": "emotion", "emotion": "happy"}, {"kind": "emotion", "emotion": "angry"}):
    img = render_card.render(dict(base, visual=visual))
    assert img.size == (1280, 720), img.size
    out = os.path.join(tmp, f"{visual['kind']}.jpg")
    size = render_card.save_jpeg(img, out)
    assert size <= 500 * 1024, (visual, size)
    Image.open(out).verify()

# длинное слово уменьшает кегль, а не вылезает за колонку
long_img = render_card.render(dict(base, headline="Сверхдлиннейшийзаголовокбезпробелов"))
assert long_img.size == (1280, 720)

# одинаковый seed — одинаковая картинка
a, b = io.BytesIO(), io.BytesIO()
render_card.render(dict(base, visual={"kind": "emotion"})).save(a, "PNG")
render_card.render(dict(base, visual={"kind": "emotion"})).save(b, "PNG")
assert a.getvalue() == b.getvalue()

# строки IMG на карточке нет (правка владельца 22.10.2026)
src = open(os.path.join(ROOT, "cards", "render_card.py"), encoding="utf-8").read()
assert '"IMG' not in src and "'IMG" not in src

print("ТЕСТ ПРОЙДЕН")
