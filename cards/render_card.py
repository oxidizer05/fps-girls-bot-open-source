"""Карточки-обложки новостей FPS Girls (паспорт стиля v4 «grunge-bw»).

Владелец 22.10.2026: визуал делается в Magnific (сток или генерация, вырезка
фона), а вёрстка поверх должна быть одинаковой на всех карточках — поэтому она
живёт здесь, а не пишется заново каждое утро. Эталон — карточки брифа 21.10.2026.

Строку «IMG: FREEPIK / AI EDIT» на карточке НЕ пишем (правка владельца 22.10.2026).

Запуск:  python cards/render_card.py cards/spec.example.json
spec — объект карточки или список объектов, поля см. в cards/README.md.
"""

import io
import json
import math
import os
import random
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from rating import (BRAND, DIM, GREY, H, W, WHITE,  # noqa: E402
                    _font, _glitch, _hand_underline, _noise)

LEFT = 70                  # левое поле текста
TEXT_W = 590               # ширина текстовой колонки
HEAD_SIZE = 76
HEAD_LINE = 84
BG_TEXT = (52, 51, 50)     # бледный повтор темы справа на фоне
TARGET_KB = (300, 500)     # вес JPEG, который нормально ест бот


# ---------- фон ----------

def _background(rng, bg_text):
    base = Image.new("L", (W, H), 14)
    # повтор темы моноширинным справа, строки со сдвигом
    if bg_text:
        layer = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(layer)
        f = _font("mono", 21)
        unit = f" {bg_text.upper().strip(' /')} /"
        line = unit * 12
        for i, y in enumerate(range(4, H, 34)):
            x = 560 + (28 if i % 2 else 0) - int(d.textlength(unit, font=f) * ((i * 0.37) % 1))
            d.text((x, y), line, font=f, fill=BG_TEXT[0])
        # к левому краю тает, чтобы не мешать тексту
        fade = Image.linear_gradient("L").rotate(90, expand=True).resize((W, H))
        if fade.getpixel((W - 1, 0)) < fade.getpixel((0, 0)):
            fade = ImageOps.mirror(fade)  # справа светло, слева ноль
        fade = fade.point(lambda v: max(0, min(255, (v - 110) * 2)))
        layer = ImageChops.multiply(layer, fade)
        base = ImageChops.add(base, layer)
    grain = _noise((W, H), rng).point(lambda v: 128 + (v - 128) // 2)
    base = Image.blend(base, grain, 0.16)
    vignette = Image.radial_gradient("L").resize((W + 500, H + 500)).crop((250, 250, W + 250, H + 250))
    base = ImageChops.subtract(base, vignette.point(lambda v: v * 0.12))
    return base.convert("RGB")


def _crosses(d):
    for x, y in ((36, 37), (W - 36, 37), (36, H - 36), (W - 36, H - 36)):
        d.line((x - 9, y, x + 9, y), fill=WHITE, width=2)
        d.line((x, y - 9, x, y + 9), fill=WHITE, width=2)


# ---------- визуал справа ----------

def _bw(img):
    """Ч/б с жёстким контрастом и зерном — как на эталоне."""
    rgba = img.convert("RGBA")
    alpha = rgba.getchannel("A")
    g = ImageOps.autocontrast(rgba.convert("L"), cutoff=1)
    g = g.point(lambda v: int(255 * (v / 255) ** 1.15))
    return g, alpha


def _paste_cutout(img, path, rng, height=640, cx=1000):
    """Вырезанная фигура. Низом уходит за край кадра: силуэт не должен
    обрываться посреди карточки (правило владельца)."""
    src = Image.open(path)
    bbox = src.convert("RGBA").getchannel("A").getbbox()
    if bbox:
        src = src.crop(bbox)
    scale = height / src.height
    src = src.resize((max(1, int(src.width * scale)), height), Image.LANCZOS)
    if src.width > 560:  # широкая фигура — по ширине
        k = 560 / src.width
        src = src.resize((560, max(1, int(src.height * k))), Image.LANCZOS)
    g, alpha = _bw(src)
    grain = _noise(g.size, rng).point(lambda v: 128 + (v - 128) // 2)
    g = Image.blend(g, grain, 0.14)
    fig = Image.merge("RGBA", (g, g, g, alpha))
    x = cx - fig.width // 2
    y = H - fig.height + 30
    img.paste(fig, (x, y), fig)
    _bottom_glitch(img, rng, (x, H - 190, x + fig.width, H))


def _paste_photo(img, path, rng, width=600):
    """Полное фото справа во всю высоту, слева растворяется в фоне."""
    src = Image.open(path).convert("RGB")
    src = ImageOps.fit(src, (width, H), Image.LANCZOS, centering=(0.5, 0.35))
    g, _ = _bw(src)
    grain = _noise(g.size, rng).point(lambda v: 128 + (v - 128) // 2)
    g = Image.blend(g, grain, 0.14).convert("RGB")
    alpha = Image.new("L", (width, H), 255)
    da = ImageDraw.Draw(alpha)
    fade = 240
    for x in range(fade):
        da.line((x, 0, x, H), fill=int(255 * (x / fade) ** 1.6))
    img.paste(g, (W - width, 0), alpha)
    _bottom_glitch(img, rng, (W - width + 120, H - 190, W - 40, H))


def _bottom_glitch(img, rng, box, blocks=4):
    """Сорванные полосы и несколько битых блоков у нижнего края фигуры —
    сдержанно, как на эталоне 21.10: глитч прячет обрез, а не шумит."""
    x0, y0, x1, y1 = box
    _glitch(img, rng, 9, 26, (x0 + 60, y0 + 50, x1 - 30, y1), max_h=10)
    d = ImageDraw.Draw(img)
    for _ in range(blocks):
        w = rng.randint(24, 70)
        h = rng.choice((6, 8, 12))
        x = rng.randint(x0 + 100, max(x0 + 101, x1 - w - 60))
        y = rng.randint(y0 + 80, y1 - 40)
        d.rectangle((x, y, x + w, y + h), fill=(225, 223, 219))


def _paste_emotion(img, emotion, rng, cx=1000, cy=380, r=200):
    """Рисованный смайлик — запасной визуал, когда поставить нечего (ни фото,
    ни генерации). Для плохих новостей он не обязателен (правка владельца
    22.10.2026). Эмоция по настроению новости. Мелом, чуть кривой, с глитчем."""
    S = 3
    size = (2 * r + 80) * S
    layer = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(layer)
    c = size // 2

    def wobble_circle(rad, width):
        pts = []
        ph = rng.uniform(0, math.tau)
        for i in range(181):
            t = i / 180 * math.tau * 1.03
            rr = rad * (1 + 0.025 * math.sin(3 * t + ph)) + rng.uniform(-1.5, 1.5) * S
            pts.append((c + rr * math.cos(t), c + rr * math.sin(t)))
        d.line(pts, fill=235, width=width, joint="curve")

    def arc(y, w, bend, width):
        pts = []
        for i in range(41):
            t = i / 40
            x = c - w / 2 + t * w
            yy = y + bend * (1 - (2 * t - 1) ** 2) + rng.uniform(-1, 1) * S
            pts.append((x, yy))
        d.line(pts, fill=235, width=width, joint="curve")

    lw = 9 * S
    wobble_circle(r * S, lw)
    ey, ex, er = c - 55 * S, 70 * S, 15 * S
    if emotion == "shocked":
        for sx in (-1, 1):
            d.ellipse((c + sx * ex - er * 1.4, ey - er * 1.4, c + sx * ex + er * 1.4, ey + er * 1.4),
                      outline=235, width=lw)
        d.ellipse((c - 34 * S, c + 40 * S, c + 34 * S, c + 120 * S), outline=235, width=lw)
    else:
        for sx in (-1, 1):
            d.ellipse((c + sx * ex - er, ey - er, c + sx * ex + er, ey + er), fill=235)
        if emotion == "angry":
            for sx in (-1, 1):
                d.line((c + sx * (ex + 40 * S), ey - 50 * S, c + sx * (ex - 25 * S), ey - 25 * S),
                       fill=235, width=lw)
        bend = {"happy": 55 * S, "sad": -45 * S, "angry": -30 * S}.get(emotion, -45 * S)
        arc(c + 85 * S - (bend if bend > 0 else 0) * 0.3, 150 * S, bend, lw)
        if emotion == "sad":  # слеза
            tx, ty = c + ex + 6 * S, ey + 30 * S
            d.polygon([(tx, ty), (tx - 12 * S, ty + 34 * S), (tx + 12 * S, ty + 34 * S)], fill=235)
            d.ellipse((tx - 12 * S, ty + 22 * S, tx + 12 * S, ty + 46 * S), fill=235)
    layer = layer.resize((size // S, size // S), Image.LANCZOS)
    # меловая фактура: выбиваем часть штриха шумом
    chalk = _noise(layer.size, rng).filter(ImageFilter.GaussianBlur(0.8))
    chalk = chalk.point(lambda v: 0 if v > 168 else 255)
    layer = ImageChops.multiply(layer, chalk)
    rgb = Image.new("RGB", layer.size, WHITE)
    x, y = cx - layer.width // 2, cy - layer.height // 2
    img.paste(rgb, (x, y), layer)
    _glitch(img, rng, 6, 18, (x + 60, y + layer.height // 2, x + layer.width - 60, y + layer.height - 40),
            max_h=8)


# ---------- текст слева ----------

def _wrap(d, text, font, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        test = f"{cur} {w}".strip()
        if d.textlength(test, font=font) <= width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _headline_font(d, lines):
    """Заголовок крупно, но в колонку: длинное слово уменьшает кегль."""
    size = HEAD_SIZE
    while size > 48:
        f = _font("sans-bold", size)
        if all(d.textlength(l, font=f) <= TEXT_W for l in lines):
            return f, size
        size -= 4
    return _font("sans-bold", size), size


def render(spec):
    rng = random.Random(spec.get("seed") or spec.get("headline"))
    img = _background(rng, spec.get("bg_text") or spec.get("topic") or "")

    visual = spec.get("visual") or {}
    kind = visual.get("kind")
    if kind == "cutout":
        _paste_cutout(img, visual["path"], rng, height=visual.get("height", 640),
                      cx=visual.get("cx", 1000))
    elif kind == "photo":
        _paste_photo(img, visual["path"], rng)
    elif kind == "emotion":
        _paste_emotion(img, visual.get("emotion", "sad"), rng)

    d = ImageDraw.Draw(img)
    _crosses(d)

    mono_b, mono = _font("mono-bold", 19), _font("mono", 19)
    d.text((LEFT, 73), "FPS GIRLS", font=mono_b, fill=WHITE, anchor="lm")
    tag = " // ".join(x for x in (spec.get("game"), spec.get("topic")) if x).upper()
    d.text((LEFT, 101), tag, font=mono, fill=GREY, anchor="lm")

    head = spec["headline"]
    head_lines = head if isinstance(head, list) else [head]
    head_lines = [l.upper() for l in head_lines]
    hf, hsize = _headline_font(d, head_lines)
    line_h = int(HEAD_LINE * hsize / HEAD_SIZE)
    y = 186
    for line in head_lines:
        d.text((LEFT - 3, y), line, font=hf, fill=WHITE, anchor="lt")
        y += line_h
    last_w = d.textlength(head_lines[-1], font=hf)
    stroke = _hand_underline(int(last_w) + 14, rng, color=BRAND, thick=6)
    img.paste(stroke, (LEFT - 8, y - line_h + int(hsize * 0.78)), stroke)
    y += 24

    sub = spec.get("subline")
    if sub:
        sf = _font("sans", 25)
        for line in _wrap(d, sub, sf, TEXT_W - 40)[:2]:
            d.text((LEFT, y), line, font=sf, fill=GREY, anchor="lt")
            y += 34
        y += 18

    ff = _font("mono-bold", 19)
    for fact in (spec.get("facts") or [])[:3]:
        text = "> " + fact
        while d.textlength(text, font=ff) > TEXT_W and len(text) > 4:
            text = text[:-2] + "…"
        d.text((LEFT, y), text, font=ff, fill=WHITE, anchor="lt")
        y += 36

    # служебные строки снизу: дата, место/ивент, источники. Без строки IMG
    meta = [m for m in (spec.get("meta") or []) if m][:2]
    srcs = spec.get("sources") or []
    if srcs:
        meta.append("SRC: " + ", ".join(srcs).upper())
    yb = H - 59
    for line in reversed(meta):
        d.text((LEFT, yb), line.upper(), font=mono, fill=DIM, anchor="lm")
        yb -= 26
    return img


def save_jpeg(img, path):
    """JPEG 300-500 КБ: зерно раздувает файл, поэтому качество подбираем."""
    for q in (90, 86, 82, 78, 74, 70):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        if buf.tell() <= TARGET_KB[1] * 1024:
            break
    with open(path, "wb") as f:
        f.write(buf.getvalue())
    return buf.tell()


def main(spec_path):
    with open(spec_path, encoding="utf-8") as f:
        specs = json.load(f)
    if isinstance(specs, dict):
        specs = specs.get("cards") or [specs]
    base = os.path.dirname(os.path.abspath(spec_path))
    for spec in specs:
        v = spec.get("visual") or {}
        if v.get("path") and not os.path.isabs(v["path"]):
            v["path"] = os.path.join(base, v["path"])
        out = spec.get("out") or f"{spec.get('id', 'card')}.jpg"
        if not os.path.isabs(out):
            out = os.path.join(base, out)
        size = save_jpeg(render(spec), out)
        print(f"{out}: {size // 1024} КБ")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python cards/render_card.py <spec.json>")
    main(sys.argv[1])
