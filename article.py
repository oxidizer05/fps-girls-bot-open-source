"""Нативные статьи Telegram (sendRichMessage, Bot API 10.2) — сборка блоков.

Здесь только чистые функции без сети: markdown от Claude → блоки rich message,
футер (источник + хештеги) и текстовые варианты того же поста — HTML-фолбэк
для Telegram и плоский текст для VK. Отправку делает fps_girls_bot.py.

Портировано из krea2-news-bot (там этот формат проверен живьём).
"""

import html as html_mod
import os
import re

# подпись раскрывающегося блока и ссылка на сообщество в футере
DETAILS_SUMMARY = os.environ.get("DETAILS_SUMMARY", "📖 Подробнее")
# подпись блока с остальными работами подборки
OTHERS_SUMMARY = os.environ.get("OTHERS_SUMMARY", "🖼 Остальные работы")
# подпись блока со ссылками на каждую работу карусели (пресет "sources")
SOURCES_SUMMARY = os.environ.get("SOURCES_SUMMARY", "🔗 Источники")
# призыв под заголовком: без него читатель не понимает, что за первой
# картинкой в карусели есть ещё (просьба владельца 19.08.2026)
CAROUSEL_HINT = os.environ.get("CAROUSEL_HINT", "🎠 Листайте карусель")

# DeviantArt отдаёт заголовок со служебным хвостом — «LITTLE KEV FROM CS2
# by murfurry, visual art» (проверено живым прогоном 19.08.2026). В подписи
# нужно только само название работы, как его написал автор
TITLE_TAIL_RE = re.compile(
    r"\s+by\s+[^,]{1,60},\s*(?:visual|digital|traditional|literature|"
    r"photography|film|animation)\b.*$", re.I)


def clean_work_title(title, source=""):
    """Название работы «как в источнике», без служебных хвостов.

    Пустую строку возвращаем осознанно: пусть вызывающий подставит имя
    источника — это честнее, чем показывать слово «Pinterest» вместо
    названия (так делает актор, когда у пина названия нет)."""
    text = (title or "").strip()
    text = TITLE_TAIL_RE.sub("", text).strip()
    head = (source or "").split("/")[0].strip()
    if head and text.lower() == head.lower():
        return ""
    return text


def plural_ru(n, one, few, many):
    """Русское склонение после числа: «1 картинка», «2 картинки», «5 картинок».

    ЛОВУШКА: 11-14 всегда как «many», хотя оканчиваются на 1-4."""
    n = abs(int(n))
    if 11 <= n % 100 <= 14:
        return many
    last = n % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def carousel_hint_block(count):
    """Строка под заголовком: сколько работ в карусели и что её листают."""
    if not count or count < 2:
        return None          # одна картинка — листать нечего
    return {"type": "paragraph", "text": [
        {"type": "italic",
         "text": f"{CAROUSEL_HINT} — {count} "
                 f"{plural_ru(count, 'картинка', 'картинки', 'картинок')}"}]}
COMMUNITY_NAME = os.environ.get("COMMUNITY_NAME", "FPS Girls")
COMMUNITY_URL = os.environ.get("COMMUNITY_URL", "https://t.me/fpsgirlschannel")
FOOTER_SEP = os.environ.get("FOOTER_SEP", "·").strip()

INLINE_RE = re.compile(
    r"\[([^\]]+)\]\((https?://[^)\s]+)\)|\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`")

# хештеги под тему канала; ключ — что искать в тексте, значение — тег.
# Порядок важен: сначала конкретное (gamechangers), потом общее (valorant).
TAG_KEYWORDS = [
    (r"game\s*changers|gamechangers|#vctgc", "gamechangers"),
    (r"esl\s*impact", "eslimpact"),
    (r"rally\s*point", "rallypoint"),
    (r"athena\s*cup", "athenacup"),
    (r"valorant|валоран", "valorant"),
    (r"\bcs2\b|counter[\s-]*strike|\bкс2\b", "cs2"),
    (r"rainbow\s*six|\br6s?\b|siege|радуга", "r6"),
    (r"apex\s*legends|\bapex\b|апекс", "apex"),
    (r"tarkov\s*arena|tarkov|тарков", "tarkovarena"),
    (r"турнир|tournament|чемпионат|кубок|лига", "tournament"),
    (r"интервью|interview", "interview"),
    (r"стрим|stream|твич|twitch", "streamer"),
    (r"клатч|clutch|хайлайт|highlight|моменты", "clip"),
]


def _clean_tag(t):
    t = re.sub(r"[^0-9a-zа-яё_]+", "", (t or "").strip().lstrip("#").lower())
    return t if 2 <= len(t) <= 24 and not t.isdigit() else ""


def tags_from_text(text, limit=4):
    """Запасные хештеги, если Claude их не дал: по упоминаниям в тексте."""
    low = (text or "").lower()
    tags = []
    for pattern, tag in TAG_KEYWORDS:
        if tag not in tags and re.search(pattern, low):
            tags.append(tag)
    return tags[:limit]


def strip_code_fences(text):
    """Снимает ``` вокруг ВСЕГО поста.

    Claude иногда отдаёт готовый пост обёрнутым в блок кода. 19.08.2026 это
    сломало /art по CS2 сразу в трёх местах: заголовком статьи становилась
    строка «```», хвостовые хештеги переставали срезаться (последняя строка —
    фенс, а не теги, поэтому в посте оказывалось ДВА набора тегов), а
    незакрытый фенс давал ПУСТОЙ pre-блок — на нём Telegram отвечал
    `RICH_MESSAGE_CONTENT_REQUIRED`, статья не отправлялась вообще, и
    сработавший фолбэк выкинул все 8 найденных артов.

    Обёртку снимаем ТОЛЬКО когда фенс открывает весь текст: пост с примером
    кода внутри (фенс в середине) не трогаем."""
    t = (text or "").strip()
    if not t.startswith("```"):
        return text
    lines = t.split("\n")[1:]          # долой открывающий фенс (```markdown тоже)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[-1].strip().startswith("```"):
        lines.pop()                     # и закрывающий, если он есть
    return "\n".join(lines).strip()


def strip_tag_lines(text):
    """Убирает ХВОСТОВЫЕ строки-хештеги («ART #VALORANT #FPSGIRLS»).

    Нужно, когда те же теги соберёт футер: иначе в посте два набора подряд."""
    lines = (text or "").rstrip().split("\n")
    while lines:
        words = lines[-1].split()
        tags = [w for w in words if w.startswith("#")]
        # строка считается «теговой», если всё в ней — теги, кроме одного слова
        # («ART #VALORANT #FPSGIRLS» тоже сюда попадает)
        if words and tags and len(tags) >= len(words) - 1:
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()
        else:
            break
    return "\n".join(lines).strip()


def build_footer(source_url=None, tags=None, source_text="", limit=4,
                 category="news"):
    """Хвост статьи: строка «Источник · FPS Girls» и строка хештегов.

    source_url=None — только ссылка на сообщество: у подборки артов свой
    источник у КАЖДОЙ картинки, один общий «Источник» там врал бы.
    category — тег рубрики: news у новостей, art/cosplay/clip у подборок."""
    tags = [t for t in (_clean_tag(t) for t in (tags or [])) if t]
    if not tags:
        tags = tags_from_text(source_text)
    # тег рубрики есть у каждого поста — структура тегов сообщества
    # (см. crosspost.py): #News, #Art, #Cosplay, #Clip…
    category = _clean_tag(category)
    if category and category not in tags:
        tags = [category] + tags
    links = []
    if source_url:
        label = "Источник"
        if source_url.startswith("https://www.youtube.com/shorts/"):
            label = "Смотреть оригинал на YouTube"
        links.append(f"[{label}]({source_url})")
    if COMMUNITY_URL:
        links.append(f"[{COMMUNITY_NAME}]({COMMUNITY_URL})")
    parts = [f" {FOOTER_SEP} ".join(links)] if links else []
    seen, uniq = set(), []
    for t in tags:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    parts.append(" ".join("#" + t for t in uniq[:limit + 1]))
    return "\n\n".join(p for p in parts if p)


# ── inline-разметка ───────────────────────────────────────────────────────────

def inline_nodes(text):
    """Markdown-строка → inline-узлы rich message: строки для обычного текста,
    {type: bold|italic|code|url} для форматирования."""
    nodes, pos = [], 0
    for m in INLINE_RE.finditer(text):
        if m.start() > pos:
            nodes.append(text[pos:m.start()])
        if m.group(1):
            nodes.append({"type": "url", "text": m.group(1), "url": m.group(2)})
        elif m.group(3):
            nodes.append({"type": "bold", "text": m.group(3)})
        elif m.group(4):
            nodes.append({"type": "italic", "text": m.group(4)})
        elif m.group(5):
            nodes.append({"type": "code", "text": m.group(5)})
        pos = m.end()
    if pos < len(text):
        nodes.append(text[pos:])
    return nodes or [text]


def plain(text):
    """Убирает markdown-разметку, оставляя видимый текст (для заголовков)."""
    return INLINE_RE.sub(
        lambda m: m.group(1) or m.group(3) or m.group(4) or m.group(5), text or "")


def md_links_to_plain(text):
    """«[текст](url)» → «текст (url)»: в постах VK скрытых ссылок не бывает."""
    def repl(m):
        if m.group(1):
            return f"{m.group(1)} ({m.group(2)})"
        return m.group(3) or m.group(4) or m.group(5) or m.group(0)
    return INLINE_RE.sub(repl, text or "")


_MD_WRAP = {"bold": ("**", "**"), "italic": ("*", "*"), "code": ("`", "`"),
            "underline": ("", ""), "strikethrough": ("", ""), "spoiler": ("", "")}


def entities_to_markdown(text, entities):
    """Обратная сборка: текст Telegram + entities → markdown.

    Нужна, когда владелец правит черновик руками в канале: Telegram отдаёт
    ссылки и выделения отдельным списком, а публикуем мы из markdown.
    Смещения entities — в UTF-16 (эмодзи = 2 единицы), поэтому режем utf-16-le."""
    if not text:
        return ""
    useful = [e for e in (entities or [])
              if e.get("type") in _MD_WRAP or e.get("type") in ("text_link", "pre")]
    if not useful:
        return text
    b = text.encode("utf-16-le")
    out, pos = [], 0
    for e in sorted(useful, key=lambda e: e.get("offset", 0)):
        off, ln = e["offset"] * 2, e["length"] * 2
        if off < pos:  # вложенные/перекрывающиеся выделения не разбираем
            continue
        chunk = b[off:off + ln].decode("utf-16-le")
        out.append(b[pos:off].decode("utf-16-le"))
        t = e["type"]
        if t == "text_link":
            out.append(f"[{chunk}]({e.get('url', '')})")
        elif t == "pre":
            out.append(f"```\n{chunk}\n```")
        else:
            left, right = _MD_WRAP[t]
            out.append(f"{left}{chunk}{right}")
        pos = off + ln
    out.append(b[pos:].decode("utf-16-le"))
    return "".join(out)


def _esc(text):
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline_html(text):
    return INLINE_RE.sub(
        lambda m: (f'<a href="{m.group(2)}">{_esc(m.group(1))}</a>' if m.group(1)
                   else f"<b>{_esc(m.group(3))}</b>" if m.group(3)
                   else f"<i>{_esc(m.group(4))}</i>" if m.group(4)
                   else f"<code>{_esc(m.group(5))}</code>"),
        _esc(text))


def md_to_html(md):
    """Фолбэк, если Telegram не принял статью: тот же текст обычным сообщением
    с HTML-разметкой (заголовки — жирным, списки — точками)."""
    out = []
    for line in (md or "").splitlines():
        s = line.strip()
        if not s:
            out.append("")
        elif s.startswith("#"):
            out.append(f"<b>{_esc(plain(s.lstrip('#').strip()))}</b>")
        elif s.startswith(("- ", "* ")):
            out.append("• " + _inline_html(s[2:].strip()))
        elif s.startswith("> "):
            out.append("<i>" + _inline_html(s[2:].strip()) + "</i>")
        else:
            out.append(_inline_html(s))
    return "\n".join(out).strip()


# ── блоки статьи ──────────────────────────────────────────────────────────────

def _rich_para(text):
    return {"type": "paragraph", "text": inline_nodes(text)}


def block_has_content(block):
    """Пустой блок Telegram не принимает — на пустом `pre` ВЕСЬ запрос падает
    с `RICH_MESSAGE_CONTENT_REQUIRED` (проверено живым запросом 19.08.2026:
    те же блоки без него уходят нормально). Такой блок рождался из незакрытого
    ``` в ответе Claude и ронял статью целиком."""
    kind = block.get("type")
    if kind in ("pre", "heading"):
        return bool((block.get("text") or "").strip())
    if kind == "paragraph":
        for node in block.get("text") or []:
            text = node if isinstance(node, str) else (node.get("text") or "")
            if text.strip():
                return True
        return False
    if kind == "list":
        return bool(block.get("items"))
    return True


def md_to_rich_blocks(md):
    """Упрощённый markdown → блоки InputRichBlock для sendRichMessage."""
    blocks, para, lst, code = [], [], None, None

    def flush_para():
        if para:
            blocks.append(_rich_para(" ".join(para)))
            para.clear()

    def flush_list():
        nonlocal lst
        if lst:
            blocks.append(lst)
            lst = None

    for line in (md or "").splitlines():
        s = line.strip()
        if code is not None:
            if s.startswith("```"):
                blocks.append({"type": "pre", "text": "\n".join(code)})
                code = None
            else:
                code.append(line)
            continue
        if s.startswith("```"):
            flush_para(); flush_list()
            code = []
        elif not s:
            flush_para(); flush_list()
        elif s.startswith("#"):
            flush_para(); flush_list()
            level = len(s) - len(s.lstrip("#"))
            # капсом: в Telegram heading почти не отличается от абзаца
            blocks.append({"type": "heading",
                           "text": plain(s.lstrip("#").strip()).upper(),
                           "size": min(max(level, 1), 3)})
        elif s in ("---", "***", "___"):
            flush_para(); flush_list()
            blocks.append({"type": "divider"})
        elif s.startswith(("- ", "* ")):
            flush_para()
            if not lst or lst.get("ordered"):
                flush_list()
                lst = {"type": "list", "items": []}
            lst["items"].append({"blocks": [_rich_para(s[2:].strip())]})
        elif re.match(r"^\d+[.)]\s", s):
            flush_para()
            if not lst or not lst.get("ordered"):
                flush_list()
                lst = {"type": "list", "ordered": True, "items": []}
            # номер ОСТАВЛЯЕМ в тексте: Telegram флаг `ordered` не применяет
            # (проверено живым запросом 19.08.2026 — всегда рисует «•»), и
            # раньше нумерация Claude просто пропадала из поста
            lst["items"].append({"blocks": [_rich_para(s)]})
        elif s.startswith("> "):
            flush_para(); flush_list()
            blocks.append({"type": "blockquote", "blocks": [_rich_para(s[2:])]})
        else:
            flush_list()
            para.append(s)
    if code is not None:  # незакрытый ``` от модели
        blocks.append({"type": "pre", "text": "\n".join(code)})
    flush_para(); flush_list()
    return [b for b in blocks if block_has_content(b)]


CAPTION_LINK_RE = re.compile(r'<a href="([^"]+)"[^>]*>(.*?)</a>', re.S)


def caption_nodes(text):
    """Подпись фотографии (наш же HTML вида «📌 <a href=…>DeviantArt</a>»)
    → inline-узлы для статьи. Ссылка остаётся кликабельной."""
    text = text or ""
    nodes, pos = [], 0
    for m in CAPTION_LINK_RE.finditer(text):
        if m.start() > pos:
            nodes.append(html_mod.unescape(text[pos:m.start()]))
        nodes.append({"type": "url", "text": html_mod.unescape(m.group(2)),
                      "url": m.group(1)})
        pos = m.end()
    if pos < len(text):
        nodes.append(html_mod.unescape(text[pos:]))
    return [n for n in nodes if n != ""]


def media_block(item):
    """item: строка (ссылка/file_id фото) или {'type': 'photo'|'video', 'url': ...}.
    Ключ 'caption' (наш HTML подписи) становится подписью под картинкой.

    Формат подписи проверен живым запросом 24.07.2026: API требует ОБЪЕКТ
    {"text": строка или узлы}; вариант {"blocks": …} принимается, но подпись
    молча теряется."""
    if isinstance(item, dict):
        t = item.get("type") or "photo"
        ref = item.get("_ref") or item.get("url") or item.get("media")
        caption = item.get("caption")
    else:
        t, ref, caption = "photo", item, None
    if t not in ("photo", "video", "animation"):
        t = "photo"
    block = {"type": t, t: {"type": t, "media": ref}}
    nodes = caption_nodes(caption) if caption else []
    if nodes:
        block["caption"] = {"text": nodes}
    return block


def slideshow_block(images):
    """Карусель: несколько фото ОДНИМ блоком, который листается.

    Формат подсмотрен в живом посте владельца (канал черновиков, 24.07.2026):
    {"type": "slideshow", "blocks": [{"type": "photo", ...}, ...]}.
    Раскладывать те же картинки поштучно нельзя — в статье они встают
    столбиком и не листаются."""
    blocks = [media_block(i) for i in images]
    if len(blocks) < 2:
        return blocks[0] if blocks else None
    return {"type": "slideshow", "blocks": blocks}


def _footer_blocks(footer):
    """Футер отдельными абзацами: строка «#тег» не должна стать заголовком."""
    blocks = []
    for part in (footer or "").split("\n\n"):
        lines = [l.strip() for l in part.splitlines() if l.strip()]
        if lines:
            blocks.append(_rich_para("\n".join(lines)))
    return blocks


def _interleave_images(body, media_blocks):
    """Раскидывает медиа по телу статьи: перед заголовками разделов, начиная
    со второго; остаток добавляет в конец."""
    imgs = list(media_blocks)
    out, first_heading = [], True
    for b in body:
        if b.get("type") == "heading" and imgs:
            if not first_heading:
                out.append(imgs.pop(0))
            first_heading = False
        out.append(b)
    out.extend(imgs)
    return out


def caption_parts(caption):
    """Подпись «🎨 Название\n📌 <a href=…>DeviantArt</a>» → (название, ссылка,
    имя источника). Название — первая строка без эмодзи категории."""
    text = caption or ""
    m = CAPTION_LINK_RE.search(text)
    url = m.group(1) if m else ""
    source_name = html_mod.unescape(strip_html(m.group(2))) if m else ""
    first = CAPTION_LINK_RE.sub("", text.split("\n", 1)[0])
    title = html_mod.unescape(strip_html(first))
    title = re.sub(r"^[^\w\d]+\s*", "", title).strip(" —-–·").strip()
    return title, url, source_name


def strip_html(text):
    return re.sub(r"<[^>]+>", "", text or "")


def sources_block(images):
    """Раскрывающийся список ссылок на КАЖДУЮ работу карусели.

    Вид (просьба владельца 19.08.2026): только номер и НАЗВАНИЕ работы
    ссылкой на первоисточник — без маркеров-точек и без служебного «— DeviantArt».

    ПОЧЕМУ АБЗАЦ, А НЕ БЛОК-СПИСОК: Telegram у списка всегда рисует точку —
    флаг `ordered` он игнорирует, поле `label` на входе тоже (проверено двумя
    живыми запросами 19.08.2026, в ответе неизменно `"label": "•"`). Убрать
    точки можно только не используя блок списка вовсе, поэтому строки
    складываем в ОДИН абзац через перенос строки, а номер пишем сами."""
    nodes = []
    for i, img in enumerate(images or [], 1):
        title, url, source_name = caption_parts((img or {}).get("caption"))
        # название «как в источнике», без служебного хвоста DeviantArt;
        # если названия нет — честно показываем источник и автора
        label = clean_work_title(title, source_name) or source_name
        if not label:
            continue
        nodes.append(("\n" if nodes else "") + f"{i}. ")
        nodes.append({"type": "url", "text": label, "url": url} if url else label)
    if not nodes:
        return None
    return {
        "type": "details",
        "summary": [{"type": "bold", "text": SOURCES_SUMMARY}],
        "blocks": [{"type": "paragraph", "text": nodes}],
    }


def build_gallery_blocks(title, md_body, images, footer, mode):
    """Подборка картинок. Три вёрстки:

    mode="carousel" — все работы ОДНОГО автора: карусель, под ней текст,
    разделитель и футер с одной ссылкой «Источник · FPS Girls».
    mode="separate" — источников много: первая работа отдельной картинкой со
    своей подписью-ссылкой, ОСТАЛЬНЫЕ под раскрывающимся «Остальные работы»
    (каждая со своей подписью), футер без «Источника» — он у всех разный.
    Обе подсмотрены в постах владельца (личка с ботом, 24.07.2026).
    mode="sources" — просьба владельца 19.08.2026: ВСЕ работы одной каруселью,
    под ней короткий текст, а ссылки на каждую — в раскрывающемся «Источники».
    Годится и когда авторов много: карусель не рвётся на «первая + остальные»."""
    images = list(images or [])
    head = [{"type": "heading", "text": plain(title), "size": 1}] if title else []
    body = md_to_rich_blocks(md_body)
    tail = ([{"type": "divider"}] if footer else []) + _footer_blocks(footer)
    if mode == "carousel":
        show = slideshow_block(images)
        return head + ([show] if show else []) + body + tail
    if mode == "sources":
        show = slideshow_block(images)
        links = sources_block(images)
        # призыв идёт СРАЗУ под заголовком и ДО карусели: иначе читатель
        # видит первую картинку и не догадывается пролистать остальные
        hint = carousel_hint_block(len(images))
        return (head + ([hint] if hint else []) + ([show] if show else [])
                + body + ([links] if links else []) + tail)
    first = [media_block(images[0])] if images else []
    others = [media_block(i) for i in images[1:]]
    hidden = [{
        "type": "details",
        "summary": [{"type": "bold", "text": OTHERS_SUMMARY}],
        "blocks": others,
    }] if others else []
    return head + first + body + hidden + tail


CLIPS_HEADING = "🎬 СМОТРИ В TELEGRAM"


def clip_blocks(clips):
    """Секция реальных видео (не ссылок) в конце дайджеста: разделитель,
    заголовок и по одному video-блоку на клип со своей подписью.

    clip["ref"] — это то, что попадёт в поле media видео-блока: либо
    "attach://<имя>" при первой отправке ЗАГРУЖЕННЫМ файлом (см. media_block),
    либо готовый file_id при повторной публикации того же черновика — Telegram
    отдаёт его в ответе на первую отправку, повторно грузить файл не нужно."""
    clips = [c for c in (clips or []) if c.get("ref")]
    if not clips:
        return []
    out = [{"type": "divider"},
          {"type": "heading", "text": CLIPS_HEADING, "size": 2}]
    for c in clips:
        out.append(media_block({"type": "video", "_ref": c["ref"],
                                "caption": c.get("caption")}))
    return out


def build_article_blocks(title, md_body, images=(), footer=None, gallery=False,
                         video_clips=(), fold=True):
    """Структура статьи: заголовок → обложка (фото/видео) → первый абзац
    открытым текстом → остальное под спойлером «Подробнее» (там же остальные
    картинки) → секция реальных видео-клипов (если есть) → футер. Футер
    всегда СНАРУЖИ спойлера, чтобы ссылка на источник и хештеги были видны
    сразу.

    gallery — вёрстка подборки: "carousel" (один автор) или "separate"
    (источников много). Подробности — в build_gallery_blocks.
    video_clips — реальные видео дайджеста (см. clip_blocks); НЕ смешивается
    с gallery — та вёрстка для подборок картинок, эта для видео-дайджеста."""
    images = list(images or [])
    if gallery and images:
        mode = "carousel" if gallery is True else gallery
        return build_gallery_blocks(title, md_body, images, footer, mode)
    body = md_to_rich_blocks(md_body)
    if len(images) > 1:
        body = _interleave_images(body, [media_block(i) for i in images[1:]])
    head = [{"type": "heading", "text": plain(title), "size": 1}] if title else []
    cover = [media_block(images[0])] if images else []
    clips = clip_blocks(video_clips)
    tail = _footer_blocks(footer)
    intro_idx = next((i for i, b in enumerate(body)
                      if b.get("type") == "paragraph"), None)
    # fold=False — свой пост целиком открыт (шаблоны 3–4), "ends" — первый и
    # последний абзацы видны, середина под «Подробнее» (шаблон 5)
    if intro_idx is not None and fold:
        rest = body[:intro_idx] + body[intro_idx + 1:]
        outro = []
        if fold == "ends" and len(rest) >= 2 and rest[-1].get("type") == "paragraph":
            # шаблон 5 своего поста: последний абзац (вопрос читателям) тоже виден
            outro, rest = [rest[-1]], rest[:-1]
        # если под спойлером почти нечего прятать — оставляем всё открытым;
        # в шаблоне 5 владелец сам просил спойлер — прячем и один абзац
        if len(rest) >= 2 or (fold == "ends" and rest):
            return head + cover + [body[intro_idx], {
                "type": "details",
                "summary": [{"type": "bold", "text": DETAILS_SUMMARY}],
                "blocks": rest,
            }] + outro + clips + tail
    return head + cover + body + clips + tail
