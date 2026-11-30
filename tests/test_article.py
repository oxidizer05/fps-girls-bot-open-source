"""Тесты формата статей: markdown → блоки rich message, футер, фолбэки,
разбор JSON-ответа Claude с отдельными новостями.

Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_article.py
"""
import json
import os
import sys

os.environ.setdefault("BOT_TOKEN", "test:token")
os.environ.setdefault("OPENAI_API_KEY", "test")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import article  # noqa: E402

MD = """## Что случилось

**Team Vitality** обыграла соперниц 2:1 в финале. Матч [смотреть тут](https://a.gg/vod).

- первая карта — Mirage
- вторая — Inferno

> Это первый трофей команды в сезоне.
"""

blocks = article.md_to_rich_blocks(MD)
kinds = [b["type"] for b in blocks]
assert "heading" in kinds and "paragraph" in kinds, kinds
assert "list" in kinds, kinds
assert "blockquote" in kinds, kinds

# заголовок капсом (в Telegram heading почти не отличается от абзаца)
head = next(b for b in blocks if b["type"] == "heading")
assert head["text"] == "ЧТО СЛУЧИЛОСЬ", head

# ссылка внутри абзаца стала inline-узлом url, а не осталась текстом
para = next(b for b in blocks if b["type"] == "paragraph"
            and any(isinstance(n, dict) and n.get("type") == "url" for n in b["text"]))
link = next(n for n in para["text"] if isinstance(n, dict) and n["type"] == "url")
assert link == {"type": "url", "text": "смотреть тут", "url": "https://a.gg/vod"}, link
# жирный текст тоже узлом
assert any(isinstance(n, dict) and n.get("type") == "bold"
           for b in blocks if b["type"] == "paragraph" for n in b["text"])

# список: элементы отдельными блоками
lst = next(b for b in blocks if b["type"] == "list")
assert len(lst["items"]) == 2, lst

# незакрытый ``` от модели не теряет текст
assert any(b["type"] == "pre" for b in article.md_to_rich_blocks("```\nкод без конца"))

# ── футер ────────────────────────────────────────────────────────────────────
footer = article.build_footer("https://a.gg/news", ["cs2", "tournament"], MD)
assert "[Источник](https://a.gg/news)" in footer, footer
assert "#news" in footer and "#cs2" in footer and "#tournament" in footer, footer

# теги из текста, если модель их не дала
auto = article.build_footer(None, [], "Финал VCT Game Changers по Valorant")
assert "#gamechangers" in auto and "#valorant" in auto, auto
assert "Источник" not in auto  # ссылки нет — строки тоже нет

# мусорные теги отбрасываются, дубли не плодятся
clean = article.build_footer(None, ["#CS2", "cs2", "!!!", "2026"], "cs2")
assert clean.count("#cs2") == 1, clean

# ── текстовые варианты ────────────────────────────────────────────────────────
html = article.md_to_html("## Итоги\n\n**Vitality** взяли [трофей](https://a.gg/t)")
assert "<b>Итоги</b>" in html and "<b>Vitality</b>" in html, html
assert '<a href="https://a.gg/t">трофей</a>' in html, html

# HTML экранируется: «<» из текста не должен ломать разметку
assert "&lt;" in article.md_to_html("счёт 1<2")

# для VK ссылки разворачиваются
vk = article.md_links_to_plain("см. [запись](https://a.gg/v) и **важное**")
assert vk == "см. запись (https://a.gg/v) и важное", vk

# ── сборка статьи целиком ─────────────────────────────────────────────────────
# порядок: заголовок → обложка → первый абзац открыто → «Подробнее» → футер
full = article.build_article_blocks("Финал сезона", MD, ["file_id_1"], footer)
kinds = [b["type"] for b in full]
assert kinds[:4] == ["heading", "photo", "paragraph", "details"], kinds
assert full[0] == {"type": "heading", "text": "Финал сезона", "size": 1}, full[0]
assert full[1]["photo"]["media"] == "file_id_1"
det = full[3]
assert det["summary"][0]["text"] == article.DETAILS_SUMMARY, det["summary"]
assert len(det["blocks"]) >= 2, det
# футер — СНАРУЖИ спойлера, иначе источник и теги не видны сразу
assert full[-1]["type"] == "paragraph"
flat = json.dumps(full, ensure_ascii=False)
assert "Источник" in flat and article.COMMUNITY_NAME in flat, flat[-400:]
assert "details" not in json.dumps(full[-2:], ensure_ascii=False)
json.dumps(full, ensure_ascii=False)  # структура должна быть сериализуемой

# короткую новость под спойлер не прячем — там нечего прятать
short = article.build_article_blocks("Коротко", "Одно предложение.", [], None)
assert not any(b["type"] == "details" for b in short), short

# вторая картинка уходит внутрь «Подробнее», а не остаётся сверху
two = article.build_article_blocks("Заголовок", MD, ["cover", "second"], footer)
inside = json.dumps(next(b for b in two if b["type"] == "details"), ensure_ascii=False)
assert "second" in inside, "остальные картинки должны быть под спойлером"

# без медиа и без футера тоже валидно
bare = article.build_article_blocks("", "просто текст")
assert bare and bare[0]["type"] == "paragraph", bare

# ── разбор JSON-ответа модели ─────────────────────────────────────────────────
import fps_girls_bot as bot  # noqa: E402

raw = """Вот новости:
```json
[{"title": "Финал", "body": "Текст статьи", "source_url": "https://a.gg/1",
  "tags": ["cs2", "tournament", "", "четвёртый", "пятый"]},
 {"title": "Без тела", "body": "   "},
 {"title": "Вторая", "body": "Ещё текст", "source_url": "", "tags": []}]
```
"""
items = bot._parse_articles_json(raw)
assert len(items) == 2, items          # пустое тело отброшено
assert items[0]["title"] == "Финал"
assert items[0]["source_url"] == "https://a.gg/1"
assert len(items[0]["tags"]) == 4      # не больше четырёх, пустые убраны
assert items[1]["tags"] == []

# не-JSON → пустой список (бот сделает дайджест)
assert bot._parse_articles_json("Извините, не смог") == []
assert bot._parse_articles_json("") == []
assert bot._parse_articles_json("[не, json]") == []

# обрезанный ответ (упёрлись в лимит токенов): спасаем дописанные новости,
# иначе одна обрубленная статья превращала всю выдачу в дайджест
truncated = ('[{"title": "Раз", "body": "Текст раз", "source_url": "https://a/1"},'
             ' {"title": "Два", "body": "Текст два", "source_url": "https://a/2"},'
             ' {"title": "Три", "body": "Текст тр')
saved = bot._parse_articles_json(truncated)
assert [x["title"] for x in saved] == ["Раз", "Два"], saved

# кавычки и фигурные скобки внутри текста не сбивают разбор
tricky = '[{"title": "Он сказал: \\"да {нет}\\"", "body": "Текст"}]'
assert bot._parse_articles_json(tricky)[0]["title"] == 'Он сказал: "да {нет}"'

# статья одним текстом для Discord и VK
flat = bot.article_flat_text({"title": "Финал", "body": "Текст [тут](https://a.gg/x)",
                              "source_url": "https://a.gg/1", "tags": ["cs2"]})
assert "**Финал**" in flat and "https://a.gg/1" in flat and "#cs2" in flat, flat


# ── ОБЁРТКА ``` ВОКРУГ ПОСТА (19.08.2026, сломало /art по CS2) ───────────────
# Claude отдал готовый пост обёрнутым в блок кода. Последствия были тройные:
# заголовком становилась строка «```», хвостовые теги переставали срезаться
# (последняя строка — фенс, а не теги → в посте ДВА набора тегов), а
# незакрытый фенс давал ПУСТОЙ pre-блок, на котором Telegram отвечал
# RICH_MESSAGE_CONTENT_REQUIRED — статья не уходила, и фолбэк терял все 8 артов.

fenced = ("```\n"
          "Свежая подборка артов по CS2 — 8 работ 🎨\n\n"
          "От минималистичных скинов до портретов агентов.\n\n"
          "Art #CS2 #FPSGirls\n"
          "```")
clean = article.strip_code_fences(fenced)
assert not clean.startswith("```") and not clean.endswith("```"), clean
assert clean.startswith("Свежая подборка"), clean

# теперь и хвостовые теги срезаются (раньше мешал закрывающий фенс)
assert "#CS2" not in article.strip_tag_lines(clean)

# фенс с языком тоже снимается
assert article.strip_code_fences("```markdown\nтекст\n```") == "текст"
# незакрытая обёртка (модель забыла закрыть) — тоже
assert article.strip_code_fences("```\nтекст поста") == "текст поста"
# текст без обёртки не трогаем
assert article.strip_code_fences("обычный текст") == "обычный текст"
# ВАЖНО: пост с примером кода ВНУТРИ не калечим — фенс не в начале
inner = "Вот пример:\n\n```\ncode()\n```\n\nКонец."
assert article.strip_code_fences(inner) == inner

# ── пустые блоки не попадают в статью ────────────────────────────────────────
# именно пустой pre ронял ВЕСЬ запрос к Telegram

assert article.block_has_content({"type": "pre", "text": "код"}) is True
assert article.block_has_content({"type": "pre", "text": ""}) is False
assert article.block_has_content({"type": "pre", "text": "   "}) is False
assert article.block_has_content({"type": "heading", "text": ""}) is False
assert article.block_has_content({"type": "paragraph", "text": [""]}) is False
assert article.block_has_content({"type": "paragraph", "text": ["текст"]}) is True
assert article.block_has_content({"type": "paragraph",
                                  "text": [{"type": "bold", "text": "жирный"}]}) is True
# divider/photo контента не требуют — их не трогаем
assert article.block_has_content({"type": "divider"}) is True

# незакрытый ``` больше НЕ создаёт пустой pre-блок
blocks = article.md_to_rich_blocks("текст поста\n\n```\n")
assert all(article.block_has_content(b) for b in blocks), blocks
assert [b["type"] for b in blocks] == ["paragraph"], blocks

# и в собранной статье пустых блоков нет
built = article.build_article_blocks("Заголовок", "текст\n\n```\n", footer="#art")
assert all(article.block_has_content(b) for b in built), built


# ── ПРЕСЕТ «КАРУСЕЛЬ + ИСТОЧНИКИ» (19.08.2026, просьба владельца) ───────────
# Вся подборка одной каруселью, под ней короткий текст, а ссылки на каждую
# работу — в раскрывающемся «Источники». Прежние две вёрстки не тронуты.

gal_images = [
    {"type": "photo", "url": f"http://cdn/{i}.jpg",
     "caption": f'🎨 Работа {i}\n📌 <a href="https://da.com/art/{i}">DeviantArt</a>'}
    for i in (1, 2, 3)
]

blocks = article.build_gallery_blocks(
    "Свежие арты", "Короткий текст подборки.", gal_images,
    "[FPS Girls](https://t.me/fpsgirlschannel)\n\n#art #cs2", "sources")
kinds = [b.get("type") for b in blocks]
# порядок: заголовок → призыв («листайте, N работ») → карусель → текст →
# источники → разделитель → футер
assert kinds[0] == "heading", kinds
assert kinds[1] == "paragraph", kinds          # призыв под заголовком
assert kinds[2] == "slideshow", kinds
assert kinds.index("details") > kinds.index("slideshow"), kinds
assert kinds.index("details") < kinds.index("divider"), "источники ДО футера"
assert kinds[-1] == "paragraph" and "#art" in blocks[-1]["text"][0], blocks[-1]

# ВСЕ работы в ОДНОЙ карусели, а не «первая + остальные»
show = blocks[2]
assert len(show["blocks"]) == 3, show
assert all(b["type"] == "photo" for b in show["blocks"]), show

# спойлер «Источники»: только номер и НАЗВАНИЕ работы ссылкой на первоисточник
det = next(b for b in blocks if b["type"] == "details")
assert det["summary"][0]["text"] == article.SOURCES_SUMMARY
inner = det["blocks"][0]
# АБЗАЦ, а не блок-список: у списка Telegram всегда рисует точку «•» —
# флаг ordered он игнорирует, поле label на входе тоже (проверено двумя
# живыми запросами 19.08.2026). Точки владелец просил убрать
assert inner["type"] == "paragraph", inner
nodes = inner["text"]

urls = [n["url"] for n in nodes if isinstance(n, dict)]
assert urls == ["https://da.com/art/1", "https://da.com/art/2",
                "https://da.com/art/3"], urls
# ссылка ведёт на первоисточник, а её ТЕКСТ — название работы
labels = [n["text"] for n in nodes if isinstance(n, dict)]
assert labels == ["Работа 1", "Работа 2", "Работа 3"], labels

# нумерация — своя, в тексте
plain_nodes = [n for n in nodes if isinstance(n, str)]
assert plain_nodes[0] == "1. ", plain_nodes
assert "\n2. " in plain_nodes and "\n3. " in plain_nodes, plain_nodes
# служебного «— DeviantArt», маркера 📌 и эмодзи категории быть не должно
flat = "".join(n if isinstance(n, str) else n["text"] for n in nodes)
assert "DeviantArt" not in flat, flat
assert "📌" not in flat and "🎨" not in flat, flat

# запасные случаи: без названия берём имя источника, без ссылки — просто текст
only_source = article.sources_block(
    [{"caption": '🎨 \n📌 <a href="https://a.gg/1">ArtStation</a>'}])
assert only_source["blocks"][0]["text"][1]["text"] == "ArtStation", only_source
no_link = article.sources_block([{"caption": "🎨 Работа без ссылки\n📌 Pinterest"}])
assert no_link["blocks"][0]["text"] == ["1. ", "Работа без ссылки"], no_link

# без картинок блок источников не появляется
assert article.sources_block([]) is None
assert article.sources_block(None) is None
# картинка без подписи не даёт пустой пункт
assert article.sources_block([{"type": "photo", "url": "http://a/1.jpg"}]) is None

# СТАРЫЕ вёрстки не изменились
old_carousel = article.build_gallery_blocks(
    "Арты", "текст", gal_images, "#art", "carousel")
assert [b.get("type") for b in old_carousel] == \
    ["heading", "slideshow", "paragraph", "divider", "paragraph"], \
    [b.get("type") for b in old_carousel]
assert not any(b.get("type") == "details" for b in old_carousel), "у carousel нет спойлера"

old_separate = article.build_gallery_blocks(
    "Арты", "текст", gal_images, "#art", "separate")
sep_kinds = [b.get("type") for b in old_separate]
assert sep_kinds[1] == "photo", sep_kinds       # первая работа отдельно
det_sep = next(b for b in old_separate if b["type"] == "details")
assert det_sep["summary"][0]["text"] == article.OTHERS_SUMMARY, det_sep
assert len(det_sep["blocks"]) == 2, "остальные две работы под спойлером"

# ── нумерованные списки от Claude сохраняют номера ──────────────────────────
# тот же корень: Telegram не применяет ordered, и раньше номера ПРОПАДАЛИ

lst = next(b for b in article.md_to_rich_blocks("1. Первое\n2. Второе")
           if b.get("type") == "list")
assert lst["items"][0]["blocks"][0]["text"] == ["1. Первое"], lst
assert lst["items"][1]["blocks"][0]["text"] == ["2. Второе"], lst
# маркированные списки по-прежнему без номеров
bul = next(b for b in article.md_to_rich_blocks("- раз\n- два")
           if b.get("type") == "list")
assert bul["items"][0]["blocks"][0]["text"] == ["раз"], bul


# ── НАЗВАНИЯ РАБОТ И ПРИЗЫВ ПОД ЗАГОЛОВКОМ (19.08.2026) ────────────────────
# Владелец: в списке должно быть РЕАЛЬНОЕ название работы из источника,
# а под заголовком — призыв с верным количеством работ в карусели.
# Все примеры ниже — подписи из ЖИВОГО прогона /art cs2 19.08.2026.

# DeviantArt приклеивает служебный хвост — в названии он не нужен
assert article.clean_work_title(
    "LITTLE KEV FROM CS2 by murfurry, visual art") == "LITTLE KEV FROM CS2"
assert article.clean_work_title(
    "You Won't Be Lonely Forever ( CS2 Fanart ) by megsrule, visual art") == \
    "You Won't Be Lonely Forever ( CS2 Fanart )"
# нормальные названия не калечим
assert article.clean_work_title("csgo cat pp") == "csgo cat pp"
assert article.clean_work_title("Denji and Pochita") == "Denji and Pochita"
# «by» в самом названии не должно срезаться — хвост требует запятой и типа работы
assert article.clean_work_title("Made by hand") == "Made by hand"
# актор подставляет имя источника вместо названия — это НЕ название
assert article.clean_work_title("Pinterest", "Pinterest / @pzluo8923") == ""
assert article.clean_work_title("", "DeviantArt") == ""

real_images = [
    {"type": "photo", "url": "http://c/1.jpg",
     "caption": '🎨 LITTLE KEV FROM CS2 by murfurry, visual art\n'
                '📌 <a href="https://da.com/murfurry/art/1">DeviantArt</a>'},
    {"type": "photo", "url": "http://c/2.jpg",
     "caption": '🎨 Pinterest\n'
                '📌 <a href="https://pin.com/pin/1">Pinterest / @pzluo8923</a>'},
    {"type": "photo", "url": "http://c/3.jpg",
     "caption": '🎨 csgo cat pp\n'
                '📌 <a href="https://pin.com/pin/2">Pinterest / @fernandapouza</a>'},
]
src_blk = article.sources_block(real_images)
labels = [n["text"] for n in src_blk["blocks"][0]["text"] if isinstance(n, dict)]
assert labels[0] == "LITTLE KEV FROM CS2", labels          # хвост срезан
assert labels[1] == "Pinterest / @pzluo8923", labels       # названия нет → автор
assert labels[2] == "csgo cat pp", labels                  # настоящее название

# ── призыв под заголовком: количество и склонение ──────────────────────────

forms = ("картинка", "картинки", "картинок")
assert article.plural_ru(1, *forms) == "картинка"
assert article.plural_ru(2, *forms) == "картинки"
assert article.plural_ru(4, *forms) == "картинки"
assert article.plural_ru(5, *forms) == "картинок"
assert article.plural_ru(10, *forms) == "картинок"
# ловушка русского счёта: 11-14 всегда «картинок», хотя оканчиваются на 1-4
assert article.plural_ru(11, *forms) == "картинок"
assert article.plural_ru(14, *forms) == "картинок"
assert article.plural_ru(21, *forms) == "картинка"
assert article.plural_ru(22, *forms) == "картинки"

hint = article.carousel_hint_block(10)
assert hint["text"][0]["text"] == "🎠 Листайте карусель — 10 картинок", hint
assert article.carousel_hint_block(3)["text"][0]["text"].endswith("3 картинки")
assert article.carousel_hint_block(21)["text"][0]["text"].endswith("21 картинка")
# одна картинка — карусели нет, листать нечего
assert article.carousel_hint_block(1) is None
assert article.carousel_hint_block(0) is None

# призыв стоит СРАЗУ под заголовком и ДО карусели: иначе читатель не поймёт,
# что за первой картинкой есть ещё
gal = article.build_gallery_blocks("Свежие арты", "текст", real_images, "#art",
                                   "sources")
kinds = [b["type"] for b in gal]
assert kinds[0] == "heading" and kinds[1] == "paragraph" and kinds[2] == "slideshow", kinds
assert "3 картинки" in gal[1]["text"][0]["text"], gal[1]
# количество в призыве совпадает с числом фото в карусели
assert len(gal[2]["blocks"]) == 3, gal[2]

# у ПРЕЖНИХ вёрсток призыва нет — владелец просил их не менять
for old_mode in ("carousel", "separate"):
    old_blocks = article.build_gallery_blocks("Арты", "текст", real_images,
                                              "#art", old_mode)
    flat = str(old_blocks)
    assert "Листайте карусель" not in flat, (old_mode, flat[:200])

print("ТЕСТ ПРОЙДЕН")
