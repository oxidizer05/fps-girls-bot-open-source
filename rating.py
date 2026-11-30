"""Еженедельный пост «Рейтинг FPS Girls: итоги недели».

16.10.2026 владелец убрал из заголовков слово «женский»: аудитория канала —
девушки 16–24, им это слово ничего не добавляет. На карточке — «FPS GIRLS»
фирменным фиолетовым и «РЕЙТИНГ» белым.

16.10.2026 владелец показал пост смежного CS-сообщества (таблица рейтинга
картинкой + «у такой-то сегодня +235 Elo и возвращение к 3К» + ссылка на их
сайт) и попросил делать так же раз в неделю, в субботу вечером.

Данные — world.json сайта fpsgirls.com (рейтинг девушек хаба FPS Girls на FACEIT по CS2,
его раз в сутки собирает GitHub Actions в репозитории oxidizer05/fps-site).
Каждый день — отдельный коммит, поэтому снимок недельной давности берётся из
истории репозитория, и динамику видно уже с первого выпуска.

Здесь только чистые функции: подсчёт итогов, текст поста и картинка. Сеть,
расписание и черновики — в fps_girls_bot.py.
"""

import html
import io
import math
import os
import random

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from article import plural_ru

SITE_URL = "https://fpsgirls.com/leaderboard.html"
INTERVIEW_URL = "https://fpsgirls.com/interview.html"
MILESTONES = (3000, 2500, 2000)

FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "fonts")

# Палитра карточки (16.10.2026, правка владельца по референсу «castlecore + CS»):
# чёрный фон с зерном и кольчугой, монохром, один фирменный акцент #CE61DF.
# Страну и уровень FACEIT из таблицы убрали — отвлекали.
BLACK = 6
WHITE = (238, 236, 232)
GREY = (150, 148, 144)
DIM = (92, 90, 88)
BRAND = (206, 97, 223)


def weekly_stats(now_rows, old_rows=None):
    """Итоги недели по двум снимкам. old_rows=None — истории нет, без динамики."""
    prev = {r["playerId"]: r for r in (old_rows or []) if r.get("playerId")}
    rows = []
    for r in now_rows or []:
        if r.get("elo") is None:
            continue
        p = prev.get(r.get("playerId"))
        old_elo = p.get("elo") if p else None
        rows.append(dict(r, delta=(r["elo"] - old_elo) if old_elo is not None else None,
                         prev_elo=old_elo, prev_rank=p.get("rank") if p else None))
    gainers = sorted((r for r in rows if (r["delta"] or 0) > 0), key=lambda r: -r["delta"])
    milestones = []
    for r in rows:
        if r["prev_elo"] is None:
            continue
        hit = next((m for m in MILESTONES if r["prev_elo"] < m <= r["elo"]), None)
        if hit:
            milestones.append((r, hit))
    milestones.sort(key=lambda x: (-x[1], -x[0]["elo"]))
    return {
        "rows": rows,
        "gainers": gainers,
        "new": [r for r in rows if prev and r.get("playerId") not in prev],
        "milestones": milestones,
        "countries": len({r.get("country") for r in rows if r.get("country")}),
        "has_history": bool(prev),
    }


def _b(name):
    return f"<b>{html.escape(name)}</b>"


def _place(n):
    return f"{n}-е место"


def _players(stats):
    n, c = len(stats["rows"]), stats["countries"]
    return (f"{n} {plural_ru(n, 'игрок', 'игрока', 'игроков')} из {c} "
            f"{plural_ru(c, 'страны', 'стран', 'стран')}")


def post_text(stats, days=7):
    """(заголовок, HTML-текст поста). Текст — без «Источника»: ссылка на наш
    сайт стоит в самом посте, как у соседей."""
    rows = stats["rows"]
    if not rows:
        return "", ""
    period = "за неделю" if days >= 6 else ("за сутки" if days <= 1 else f"за {days} дн.")
    gainers = stats["gainers"]
    hero = gainers[0] if gainers else None
    top = rows[0]
    if hero:
        if hero.get("prev_rank") and hero["prev_rank"] > hero["rank"]:
            climb = f", с {hero['prev_rank']}-го на {hero['rank']}-е место в рейтинге"
        else:
            climb = f", {_place(hero['rank'])} в рейтинге"
        lines = [f"🎯 Героиня недели — {_b(hero['nickname'])}: +{hero['delta']} Elo "
                 f"{period}, теперь {hero['elo']}{climb}! 🔥"]
        rest = gainers[1:3]
        if rest:
            lines.append("📈 Следом: " + ", ".join(
                f"{_b(r['nickname'])} (+{r['delta']}, теперь {r['elo']})" for r in rest) + ".")
    else:
        lines = [f"Рейтинг FPS Girls на FACEIT по CS2: {_players(stats)}."]
    ms = stats["milestones"]
    if ms:
        by_mark = {}
        for r, mark in ms:
            by_mark.setdefault(mark, []).append(r["nickname"])
        parts = []
        for mark in sorted(by_mark, reverse=True):
            names = by_mark[mark]
            shown = ", ".join(_b(n) for n in names[:3])
            more = f" и ещё {len(names) - 3}" if len(names) > 3 else ""
            parts.append(f"{mark}: {shown}{more}")
        lines.append("🏁 Новые рубежи — " + "; ".join(parts) + ".")
    if stats["new"]:
        names = [r["nickname"] for r in stats["new"]]
        lines.append(f"🆕 В рейтинге впервые: {', '.join(_b(n) for n in names[:3])}"
                     + (f" и ещё {len(names) - 3}" if len(names) > 3 else "") + ".")
    lines.append(f"👑 Первое место у {_b(top['nickname'])} — {top['elo']} Elo.")
    text = "\n\n".join(lines) + (
        f"\n\n📊 Весь рейтинг — {_players(stats)} — "
        f"на нашем сайте: <a href=\"{SITE_URL}\">fpsgirls.com/leaderboard</a>\n\n"
        + ("🎙 Героиня недели может попасть на интервью к Саше на Twitch: "
           f"<a href=\"{INTERVIEW_URL}\">fpsgirls.com/interview</a>\n\n" if hero else "")
        + "А вы уже в рейтинге? Пишите ник в комментах 👇\n\n#CS2 #FACEIT")
    return "Рейтинг FPS Girls: итоги недели", text




# ── картинка ─────────────────────────────────────────────────────────────────
# Фон рисуется кодом, без чужих картинок: кольчуга (кольца рядами со сдвигом),
# зерно плёнки, развёртка, глитч-полосы и царапины. Случайность — от даты
# снимка, поэтому одна и та же неделя всегда даёт одну и ту же карточку.

W, H = 1280, 720
FONT_FILES = {
    "mono": "IBMPlexMono-Medium.ttf",
    "mono-bold": "IBMPlexMono-SemiBold.ttf",
    "serif": "CormorantGaramond-Bold.ttf",
    "sans": "Montserrat-SemiBold.ttf",
    "sans-bold": "Montserrat-ExtraBold.ttf",
}


def _font(kind, size):
    return ImageFont.truetype(os.path.join(FONTS_DIR, FONT_FILES[kind]), size)


def _fit(draw, text, font, width):
    """Обрезает ник с «…», если он не влезает в колонку."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _chainmail(rng):
    """Кольчуга: кольца рядами со сдвигом на полкольца, ярче к центру справа —
    там, где на референсе фигура в доспехе."""
    mail = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(mail)
    rw, rh, sx, sy = 20, 15, 15, 10
    for row, y in enumerate(range(-rh, H + rh, sy)):
        off = (sx // 2) if row % 2 else 0
        for x in range(-rw + off, W + rw, sx):
            shade = 34 + rng.randint(-10, 10)
            d.ellipse((x, y, x + rw, y + rh), outline=shade, width=2)
    # маска-пятно: кольчуга видна вокруг правой части и тает к краям
    spot = Image.radial_gradient("L").resize((1100, 1100)).point(lambda v: max(0, 255 - v * 1.15))
    mask = Image.new("L", (W, H), 0)
    mask.paste(spot, (1040 - 550, 380 - 550))
    return ImageChops.multiply(mail, mask).filter(ImageFilter.GaussianBlur(0.6))


def _glitch(img, rng, strips, max_shift, box=None, max_h=14):
    """Сдвигает горизонтальные полоски картинки — эффект сорванной развёртки.
    max_h — толщина полосок: на главных цифрах только тонкие, иначе не прочесть."""
    x0, y0, x1, y1 = box or (0, 0, img.width, img.height)
    for _ in range(strips):
        h = rng.randint(2, max(2, max_h))
        y = rng.randint(y0, max(y0, y1 - h))
        shift = rng.randint(-max_shift, max_shift)
        strip = img.crop((x0, y, x1, y + h))
        img.paste(strip, (x0 + shift, y))
    return img


def _noise(size, rng):
    """Равномерный шум от rng: в отличие от Image.effect_noise он повторяем —
    одна и та же неделя всегда даёт одну и ту же карточку."""
    return Image.frombytes("L", size, rng.randbytes(size[0] * size[1]))


def _worn(layer, rng, holes=0.08):
    """Потёртости на тексте: выбиваем из альфы слоя пятна (размытый шум,
    обрезанный по порогу) — так краска «стёрта», а не рассыпана пикселями."""
    noise = _noise(layer.size, rng).filter(ImageFilter.GaussianBlur(1.6))
    noise = noise.point(lambda v: min(255, max(0, (v - 128) * 7 + 128)))
    cut = noise.point(lambda v: 0 if v > 255 * (1 - holes) else 255)
    r, g, b, a = layer.split()
    return Image.merge("RGBA", (r, g, b, ImageChops.multiply(a, cut)))


def _text_layer(text, font, fill=WHITE):
    box = font.getbbox(text)
    layer = Image.new("RGBA", (box[2] + 8, box[3] + 8), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((4, 4), text, font=font, fill=fill + (255,))
    return layer


def _background(rng):
    base = Image.new("L", (W, H), BLACK)
    base = ImageChops.add(base, _chainmail(rng))
    # огромное блёклое слово через весь кадр, как «BLA…GHT» на референсе
    ghost = Image.new("L", (W, H), 0)
    gf = _font("serif", 260)
    ImageDraw.Draw(ghost).text((W // 2, H // 2 + 10), "FACEIT", font=gf, fill=17, anchor="mm")
    ghost = _glitch(ghost, rng, 18, 70, (0, H // 2 - 130, W, H // 2 + 150))
    base = ImageChops.add(base, ghost)
    # развёртка: каждая третья строка темнее
    lines = Image.new("L", (W, H), 255)
    dl = ImageDraw.Draw(lines)
    for y in range(0, H, 3):
        dl.line((0, y, W, y), fill=215)
    base = ImageChops.multiply(base, lines)
    # царапины
    ds = ImageDraw.Draw(base)
    for _ in range(9):
        x = rng.randint(0, W)
        ds.line((x, rng.randint(0, H // 2), x + rng.randint(-6, 6), rng.randint(H // 2, H)),
                fill=rng.randint(30, 60), width=1)
    # зерно плёнки и виньетка
    grain = _noise((W, H), rng).point(lambda v: 128 + (v - 128) // 3)
    base = Image.blend(base, grain, 0.10)
    vignette = Image.radial_gradient("L").resize((W + 400, H + 400)).crop((200, 200, W + 200, H + 200))
    base = ImageChops.subtract(base, vignette.point(lambda v: v * 0.22))
    return _glitch(base.convert("RGB"), rng, 10, 40)


def _crosshairs(d):
    for x, y in ((28, 28), (W - 28, 28), (28, H - 28), (W - 28, H - 28)):
        d.line((x - 9, y, x + 9, y), fill=WHITE, width=2)
        d.line((x, y - 9, x, y + 9), fill=WHITE, width=2)


def _corner_frame(d, box, size=18, color=GREY):
    """Рамка одними уголками — как прицел, а не плашка."""
    x0, y0, x1, y1 = box
    for (x, y, dx, dy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        d.line((x, y, x + dx * size, y), fill=color, width=2)
        d.line((x, y, x, y + dy * size), fill=color, width=2)


PORTRAIT_W = 560


def _paste_portrait(img, face):
    """Портрет справа во всю высоту: слева растворяется в фоне, снизу и сверху
    притемнён — там текст."""
    x0 = W - PORTRAIT_W
    alpha = Image.new("L", (PORTRAIT_W, H), 255)
    da = ImageDraw.Draw(alpha)
    fade = 200
    for x in range(fade):
        da.line((x, 0, x, H), fill=int(255 * (x / fade) ** 1.6))
    img.paste(face, (x0, 0), alpha)
    shade = Image.new("L", (PORTRAIT_W, H), 0)
    ds = ImageDraw.Draw(shade)
    for y in range(H):
        top = max(0, 1 - y / 150) * 170                      # верх: строки «ТОП-10…»
        bottom = min(1, max(0, (y - 300) / 160)) ** 0.8 * 228  # низ: «+304» и ник
        ds.line((0, y, PORTRAIT_W, y), fill=int(max(top, bottom)))
    black = Image.new("RGB", (PORTRAIT_W, H), (0, 0, 0))
    img.paste(black, (x0, 0), shade)


def _hero_over_portrait(img, d, hero, rng, language='ru'):
    """Цифры героини поверх портрета + рамка прицела вокруг лица."""
    cx = W - PORTRAIT_W // 2 + 30
    mono, mono_b = _font("mono", 15), _font("mono-bold", 15)
    # прицел: уголки вокруг лица и подпись цели
    fx0, fy0, fx1, fy1 = cx - 115, 140, cx + 115, 350
    _corner_frame(d, (fx0, fy0, fx1, fy1), size=22, color=WHITE)
    d.line((cx - 8, (fy0 + fy1) // 2, cx + 8, (fy0 + fy1) // 2), fill=WHITE, width=1)
    d.line((cx, (fy0 + fy1) // 2 - 8, cx, (fy0 + fy1) // 2 + 8), fill=WHITE, width=1)
    d.text((fx0, fy1 + 22), f"TARGET // {hero['nickname'].upper()}"[:30], font=mono_b,
           fill=WHITE, anchor="ls")
    d.text((cx, 410), "PLAYER OF THE WEEK" if language == 'en' else "ГЕРОИНЯ НЕДЕЛИ", font=mono_b, fill=GREY, anchor="mm")
    big = _worn(_text_layer(f"+{hero['delta']}", _font("serif", 130)), rng, 0.10)
    big = _glitch(big, rng, 4, 7, max_h=4)  # цифра должна читаться
    img.paste(big, (cx - big.width // 2, 408), big)
    stroke = _hand_underline(120, rng, thick=7)
    img.paste(stroke, (cx - 68, 545), stroke)
    nick_font = _font("sans-bold", 34)
    d.text((cx, 598), _fit(d, hero["nickname"], nick_font, 420), font=nick_font,
           fill=WHITE, anchor="mm")
    if hero.get("prev_rank") and hero["prev_rank"] > hero["rank"]:
        where = f"#{hero['prev_rank']} → #{hero['rank']}"
    else:
        where = f"#{hero['rank']}"
    context = "IN THE FPS GIRLS RANKING" if language == 'en' else "В РЕЙТИНГЕ FPS GIRLS"
    d.text((cx, 632), f"{hero['elo']} ELO · {where} {context}", font=mono, fill=GREY, anchor="mm")


def _hand_underline(width, rng, color=BRAND, thick=9):
    """Подчёркивание «от руки» (правка владельца 16.10.2026: ровная полоска под
    FPS GIRLS смотрелась чужеродно): мазок маркером с лёгкой волной и наклоном,
    сужается к концам, в конце — хвостик вверх. Рисуется втрое крупнее и
    уменьшается — так края мазка гладкие."""
    S = 3
    w, h = (width + 30) * S, 46 * S
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    tilt = rng.uniform(-5, 3)
    phase = rng.uniform(0, math.tau)
    n = max(40, width // 2)
    pts = []
    for i in range(n + 1):
        t = i / n
        y = 24 + math.sin(t * 3.4 + phase) * 3.0 + tilt * t + rng.uniform(-0.35, 0.35)
        if t > 0.86:  # хвостик вверх, как когда отрывают маркер
            y -= ((t - 0.86) / 0.14) ** 1.6 * 9
        pts.append(((8 + t * width) * S, y * S))
    for i in range(n):
        t = i / n
        r = thick * S / 2 * (0.45 + 0.55 * math.sin(math.pi * min(1.0, 0.08 + t * 0.95)))
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        d.line((x0, y0, x1, y1), fill=color + (255,), width=max(1, int(r * 2)))
        d.ellipse((x1 - r, y1 - r, x1 + r, y1 + r), fill=color + (255,))
    return layer.resize((w // S, h // S), Image.LANCZOS)


def render_card(stats, period_label, limit=10, seed=None, portrait=None, language='ru'):
    """PNG 1280×720: слева топ-10 с динамикой за неделю, справа — героиня недели.
    Если героиня вне показанного топа, под ним — её отдельная строка.
    portrait — байты аватарки героини: тогда справа во всю высоту её
    глитч-портрет, без него — рамка с цифрами."""
    if language not in ('ru', 'en'):
        raise ValueError('Unsupported rating card language')
    en = language == 'en'
    rows = stats["rows"]
    rng = random.Random(seed if seed is not None else f"{period_label}|{len(rows)}")
    img = _background(rng)
    hero = stats["gainers"][0] if stats["gainers"] else None
    face = glitch_portrait(portrait, (PORTRAIT_W, H), rng) if (portrait and hero) else None
    if face:
        _paste_portrait(img, face)
    d = ImageDraw.Draw(img)
    mono = _font("mono", 15)
    mono_b = _font("mono-bold", 15)
    _crosshairs(d)

    # шапка: техническая строка, потёртый заголовок, период
    d.text((60, 52), "FACEIT // CS2 // WEEKLY RECAP" if en else "FACEIT // CS2 // ИТОГИ НЕДЕЛИ", font=mono_b, fill=GREY)
    # «FPS GIRLS» фирменным фиолетовым, «РЕЙТИНГ» белым (правка владельца 16.10.2026)
    f_title = _font("serif", 70)
    brand = _glitch(_worn(_text_layer("FPS GIRLS", f_title, fill=BRAND), rng, 0.08), rng, 2, 6)
    # Localized glyphs must not change the random effects on the shared visual.
    word_rng = random.Random()
    word_rng.setstate(rng.getstate())
    word = _glitch(_worn(_text_layer("RANKING" if en else "РЕЙТИНГ", f_title), word_rng, 0.08), word_rng, 2, 6)
    img.paste(brand, (54, 66), brand)
    img.paste(word, (54 + brand.width + 6, 66), word)
    stroke = _hand_underline(brand.width - 16, rng)
    img.paste(stroke, (50, 132), stroke)
    d.text((60, 166), period_label.upper(), font=mono, fill=GREY)
    n, c = len(rows), stats["countries"]
    meta = ([f"TOP {min(limit, n)} OF {n}", f"{c} {'COUNTRY' if c == 1 else 'COUNTRIES'}", "SRC: FACEIT"] if en else
            [f"ТОП-{min(limit, n)} ИЗ {n}", f"{c} {plural_ru(c, 'СТРАНА', 'СТРАНЫ', 'СТРАН')}", "SRC: FACEIT"])
    for i, line in enumerate(meta):
        d.text((W - 60, 52 + i * 20), line, font=mono, fill=GREY, anchor="ra")

    # таблица
    x0, top = 60, 204
    cols = {"rank": x0, "name": x0 + 52, "elo": x0 + 470, "delta": x0 + 590}
    for key, label in (("rank", "#"), ("name", "PLAYER" if en else "ИГРОК"), ("elo", "ELO"), ("delta", "WEEK" if en else "НЕДЕЛЯ")):
        d.text((cols[key], top), label, font=mono_b, fill=DIM)
    f_row, f_rank = _font("sans", 22), _font("mono-bold", 20)
    shown = rows[:limit]
    extra_hero = hero if hero and not any(r.get("playerId") == hero.get("playerId") for r in shown) else None
    # Reserve space for the actual rank below all ten leaders and above the footer.
    row_h, y = (35 if extra_hero else 40), top + 26
    table_rows = [(r, False) for r in shown]
    if extra_hero:
        table_rows.append((extra_hero, True))
    for r, is_extra in table_rows:
        if is_extra:
            d.text((cols["rank"], y + 10), "…", font=mono_b, fill=GREY, anchor="lm")
            y += 24
            d.rectangle((x0 - 8, y, x0 + 708, y + row_h - 1), fill=(39, 29, 42))
            d.line((x0 - 8, y, x0 - 8, y + row_h - 1), fill=BRAND, width=3)
        cy = y + row_h // 2
        is_hero = hero is not None and r.get("playerId") == hero.get("playerId")
        d.text((cols["rank"], cy), f"{r['rank']:02d}", font=f_rank,
               fill=BRAND if is_extra else (WHITE if r["rank"] <= 3 else GREY), anchor="lm")
        d.text((cols["name"], cy), _fit(d, r["nickname"], f_row, 390), font=f_row,
               fill=BRAND if is_hero else WHITE, anchor="lm")
        d.text((cols["elo"], cy), str(r["elo"]), font=f_row, fill=WHITE, anchor="lm")
        delta = r.get("delta")
        dx = cols["delta"]
        if delta is None:
            label, color = ("NEW" if stats["has_history"] else "—"), GREY
        elif delta > 0:
            label, color = f"+{delta}", WHITE
            d.polygon(((dx, cy + 5), (dx + 12, cy + 5), (dx + 6, cy - 6)), fill=WHITE)
        elif delta < 0:
            label, color = str(delta), DIM
            d.polygon(((dx, cy - 5), (dx + 12, cy - 5), (dx + 6, cy + 6)), fill=DIM)
        else:
            label, color = "0", DIM
        d.text((dx + 20, cy), label, font=_font("mono-bold", 19), fill=color, anchor="lm")
        for x in range(x0, x0 + 700, 6):  # пунктир между строками
            d.point((x, y + row_h - 1), fill=(48, 47, 46))
        y += row_h

    # героиня недели (или лидер, если динамики нет)
    box = (840, 214, 1220, 640)
    cx = (box[0] + box[2]) // 2
    if face:
        _hero_over_portrait(img, d, hero, rng, language=language)
    elif hero:
        _corner_frame(d, box)
        d.text((cx, box[1] + 34), "PLAYER OF THE WEEK" if en else "ГЕРОИНЯ НЕДЕЛИ", font=mono_b, fill=GREY, anchor="mm")
        big = _worn(_text_layer(f"+{hero['delta']}", _font("serif", 150)), rng, 0.10)
        big = _glitch(big, rng, 4, 7, max_h=4)  # цифра должна читаться
        img.paste(big, (cx - big.width // 2, box[1] + 28), big)
        stroke = _hand_underline(120, rng, thick=7)
        img.paste(stroke, (cx - 68, box[1] + 226), stroke)
        d.text((cx, box[1] + 272), "ELO THIS WEEK" if en else "ELO ЗА НЕДЕЛЮ", font=mono, fill=GREY, anchor="mm")
        nick_font = _font("sans-bold", 36)
        d.text((cx, box[1] + 330), _fit(d, hero["nickname"], nick_font, 330), font=nick_font,
               fill=WHITE, anchor="mm")
        context = "IN THE FPS GIRLS RANKING" if en else "В РЕЙТИНГЕ FPS GIRLS"
        if hero.get("prev_rank") and hero["prev_rank"] > hero["rank"]:
            where = f"#{hero['prev_rank']} → #{hero['rank']} {context}"
        else:
            where = f"#{hero['rank']} {context}"
        d.text((cx, box[1] + 374), f"{'NOW' if en else 'ТЕПЕРЬ'} {hero['elo']} ELO", font=mono, fill=GREY, anchor="mm")
        d.text((cx, box[1] + 396), where, font=mono, fill=GREY, anchor="mm")
    else:
        _corner_frame(d, box)
        lead = rows[0]
        d.text((cx, box[1] + 34), "FIRST PLACE" if en else "ПЕРВОЕ МЕСТО", font=mono_b, fill=GREY, anchor="mm")
        big = _worn(_text_layer(str(lead["elo"]), _font("serif", 130)), rng, 0.05)
        img.paste(big, (cx - big.width // 2, box[1] + 70), big)
        nick_font = _font("sans-bold", 36)
        d.text((cx, box[1] + 330), _fit(d, lead["nickname"], nick_font, 330), font=nick_font,
               fill=WHITE, anchor="mm")

    # подвал
    d.text((60, H - 52), "FPSGIRLS.COM/LEADERBOARD", font=mono_b, fill=WHITE, anchor="lm")
    d.text((W - 60, H - 52), "FEMALE PLAY STYLE", font=mono, fill=GREY, anchor="rm")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ── глитч-портрет героини недели ─────────────────────────────────────────────
# 16.10.2026, по примеру владельца («и кринжово, и крипово — молодёжи нравится»):
# пережатое видео, лицо «плавится» вертикальными потёками, внизу — крупные
# квадраты битого кадра, сорванные полосы и разъехавшиеся цвета. Источник —
# аватарка FACEIT (world.json сайта, поле avatar).

def glitch_portrait(data, size, rng):
    """Байты картинки → RGB-портрет size=(ш, в) в глитч-стиле. None — не картинка."""
    from PIL import ImageEnhance, ImageOps, UnidentifiedImageError
    try:
        src = Image.open(io.BytesIO(data))
        src.load()
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    w, h = size
    im = ImageOps.fit(src.convert("RGB"), size, Image.LANCZOS, centering=(0.5, 0.38))
    # пережатый кадр: вниз-вверх и дважды жёсткий JPEG — кольца и блоки на краях
    im = im.resize((w // 3, h // 3), Image.BILINEAR).resize(size, Image.BICUBIC)
    im = im.filter(ImageFilter.EDGE_ENHANCE_MORE)
    for q in (9, 6):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q)
        im = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    # лицо «плавится»: с середины кадра столбики пикселей тянутся вниз
    melt_top = int(h * rng.uniform(0.44, 0.52))
    x = 0
    while x < w:
        step = rng.randint(3, 18)
        if rng.random() < 0.7:
            y0 = melt_top + rng.randint(-40, 60)
            y1 = min(h, y0 + rng.randint(h // 6, h // 2))
            if y1 - y0 > 4:
                strip = im.crop((x, y0, min(w, x + step), y0 + 1)).resize((min(step, w - x), y1 - y0))
                im.paste(strip, (x, y0))
        x += step
    # битый кадр — внизу; на лице только мелкие квадраты сбоку, лицо видно
    for _ in range(rng.randint(5, 9)):
        on_face = rng.random() < 0.2
        if on_face:
            bw, bh = rng.randint(w // 10, w // 6), rng.randint(h // 20, h // 12)
            bx = rng.choice((rng.randint(0, w // 5), rng.randint(w * 3 // 5, w - bw)))
            by = rng.randint(int(h * 0.25), int(h * 0.55))
        else:
            bw, bh = rng.randint(w // 6, w // 2), rng.randint(h // 14, h // 6)
            bx = rng.randint(0, w - bw)
            by = rng.randint(int(h * 0.68), h - bh)
        block = rng.choice((16, 24, 32))
        part = im.crop((bx, by, bx + bw, by + bh))
        part = part.resize((max(1, bw // block), max(1, bh // block)), Image.BILINEAR).resize((bw, bh), Image.NEAREST)
        im.paste(part, (bx, by))
    # сорванные строки развёртки — немного: главное тут «плавление» и блоки
    im = _glitch(im, rng, 6, 30)
    # разъехавшиеся цвета: красный влево, синий вправо
    r, g, b = im.split()
    shift = rng.randint(4, 9)
    im = Image.merge("RGB", (ImageChops.offset(r, -shift, 0), g, ImageChops.offset(b, shift, 0)))
    # блёклый цвет, как у старой записи с камеры
    im = ImageEnhance.Color(im).enhance(0.55)
    im = ImageEnhance.Contrast(im).enhance(1.15)
    return im
