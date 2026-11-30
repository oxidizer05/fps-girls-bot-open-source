"""Статистика канала: что удалось измерить и какие выводы это позволяет.

ЧЕСТНАЯ РАМКА (читать перед тем, как что-то тут «улучшать»):
Telegram Bot API НЕ отдаёт ботам просмотры постов — ни в Message, ни отдельным
методом (проверено по документации и живым запросом 18.08.2026). Просмотры
видит только владелец в самом Telegram. Боту доступны:
  • РЕАКЦИИ — апдейт message_reaction_count, бот должен быть админом канала
    и явно просить этот тип в allowed_updates. Для каналов они анонимные,
    приходят агрегированно и с задержкой до нескольких минут;
  • ЧИСЛО ПОДПИСЧИКОВ — getChatMemberCount, снимок на момент запроса.
Поэтому «статистика» здесь = реакции + рост подписчиков, и ничего больше.

ВТОРАЯ ЧЕСТНАЯ РАМКА — размер выборки. На канале ~114 подписчиков реакций на
пост единицы, поэтому вывод «19:00 лучше 13:00» на десятке постов будет шумом,
а не знанием. Отсюда пороги MIN_* ниже: пока данных мало, модуль обязан
говорить «мало данных», а не выдавать красивую, но выдуманную рекомендацию.
Не убирать эти пороги ради «чтобы уже показывало выводы».

Функции чистые: ни сети, ни файлов — на вход и выход обычные словари.
"""

import hashlib
import html
from datetime import datetime, timedelta

# сколько постов в слоте нужно, чтобы вообще показать среднее по нему
MIN_POSTS_PER_SLOT = 5
# сколько постов нужно, чтобы произносить слово «вывод»
MIN_POSTS_FOR_VERDICT = 12
# до этого числа постов вывод помечается предварительным
POSTS_FOR_CONFIDENCE = 30
# насколько лучший слот должен опережать худший, чтобы это не сошло за шум
MIN_RATIO = 1.5
MIN_DIFF = 1.0
# сколько постов держим в файле
KEEP_POSTS = 300

WEEKDAYS_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


# сколько id комментариев помним на пост (нужны только чтобы не посчитать
# один и тот же дважды после перезапуска)
KEEP_COMMENT_IDS = 200
# сколько веток «пост в обсуждениях → пост канала» держим
KEEP_THREADS = 300


def empty():
    return {"posts": {}, "subs": [], "threads": {}}


def record_post(data, message_id, when, title="", category="", has_media=False,
                draft_id=None):
    """Запоминает вышедший пост. Повторный вызов не затирает реакции."""
    posts = data.setdefault("posts", {})
    key = str(message_id)
    rec = posts.get(key) or {"reactions": {}, "total": 0}
    rec.update({
        "at": when.isoformat(),
        "hour": when.hour,
        "weekday": when.weekday(),
        "title": (title or "")[:80],
        "category": category or rec.get("category") or "",
        "has_media": bool(has_media),
    })
    if draft_id is not None:
        rec["draft_id"] = draft_id
    posts[key] = rec
    _trim(data)
    return rec


def record_reactions(data, message_id, reactions):
    """reactions: {'👍': 3, '🔥': 1} — АБСОЛЮТНЫЕ значения из апдейта,
    не приращения: Telegram присылает текущий срез целиком."""
    posts = data.setdefault("posts", {})
    key = str(message_id)
    rec = posts.get(key)
    if rec is None:
        # реакция на пост, которого мы не записывали (вышел до включения
        # статистики) — заводим запись без времени, она попадёт в общий счёт,
        # но не в разбивку по часам
        rec = {"reactions": {}, "total": 0}
        posts[key] = rec
    clean = {k: int(v) for k, v in (reactions or {}).items() if int(v) > 0}
    rec["reactions"] = clean
    rec["total"] = sum(clean.values())
    _trim(data)
    return rec


def record_thread(data, group_message_id, channel_message_id):
    """Связка «пересланный в обсуждения пост → пост канала»: без неё
    непонятно, к какому посту относится комментарий."""
    threads = data.setdefault("threads", {})
    threads[str(group_message_id)] = int(channel_message_id)
    if len(threads) > KEEP_THREADS:
        for key in sorted(threads, key=int)[:len(threads) - KEEP_THREADS]:
            threads.pop(key, None)
    return threads


def record_comment(data, channel_message_id, comment_id):
    """Комментарий к посту. Считаем по id, а не счётчиком: апдейт может
    прийти повторно, и слепой +1 надул бы цифры."""
    posts = data.setdefault("posts", {})
    rec = posts.setdefault(str(channel_message_id), {"reactions": {}, "total": 0})
    ids = rec.setdefault("comment_ids", [])
    if comment_id not in ids:
        ids.append(comment_id)
        del ids[:-KEEP_COMMENT_IDS]
    rec["comments"] = len(ids)
    return rec


def record_subscribers(data, day, count):
    """Снимок числа подписчиков за день (по одному на дату)."""
    subs = data.setdefault("subs", [])
    key = day.isoformat() if hasattr(day, "isoformat") else str(day)
    for row in subs:
        if row[0] == key:
            row[1] = int(count)
            break
    else:
        subs.append([key, int(count)])
    subs.sort(key=lambda r: r[0])
    del subs[:-400]
    return subs


def _trim(data):
    posts = data.get("posts") or {}
    if len(posts) <= KEEP_POSTS:
        return
    # выкидываем самые старые по времени выхода; записи без времени
    # (реакции на неизвестный пост) уходят первыми
    order = sorted(posts.items(), key=lambda kv: kv[1].get("at") or "")
    for key, _ in order[:len(posts) - KEEP_POSTS]:
        posts.pop(key, None)


def dated_posts(data):
    """Посты, у которых известно время выхода (только их можно группировать)."""
    return [p for p in (data.get("posts") or {}).values() if p.get("at")]


def group_by(data, field):
    """{значение: {'posts': n, 'reactions': сумма, 'comments': сумма, 'avg': …}}"""
    out = {}
    for p in dated_posts(data):
        key = p.get(field)
        if key is None:
            continue
        cell = out.setdefault(key, {"posts": 0, "reactions": 0, "comments": 0})
        cell["posts"] += 1
        cell["reactions"] += int(p.get("total") or 0)
        cell["comments"] += int(p.get("comments") or 0)
    for cell in out.values():
        cell["avg"] = round(cell["reactions"] / cell["posts"], 2)
        cell["avg_comments"] = round(cell["comments"] / cell["posts"], 2)
    return out


def top_posts(data, n=5):
    return sorted(dated_posts(data), key=lambda p: -(p.get("total") or 0))[:n]


def subscriber_change(data, days=7):
    """(сейчас, изменение за N дней) или (None, None), если данных нет."""
    subs = data.get("subs") or []
    if not subs:
        return None, None
    now = subs[-1][1]
    if len(subs) < 2:
        return now, None
    cutoff = (datetime.fromisoformat(subs[-1][0]) - timedelta(days=days)).date()
    older = [row for row in subs if datetime.fromisoformat(row[0]).date() <= cutoff]
    base = older[-1][1] if older else subs[0][1]
    return now, now - base


def best_hours(data):
    """Вывод про лучшее время или объяснение, почему выводов пока нет.
    Возвращает (вердикт|None, пояснение)."""
    posts = dated_posts(data)
    if len(posts) < MIN_POSTS_FOR_VERDICT:
        return None, (f"Постов с реакциями пока {len(posts)}, для выводов нужно "
                      f"хотя бы {MIN_POSTS_FOR_VERDICT}. Копим дальше.")
    by_hour = {h: c for h, c in group_by(data, "hour").items()
               if c["posts"] >= MIN_POSTS_PER_SLOT}
    if len(by_hour) < 2:
        return None, (f"Нужно минимум по {MIN_POSTS_PER_SLOT} постов хотя бы "
                      "в двух разных часах — пока такого нет.")
    ranked = sorted(by_hour.items(), key=lambda kv: -kv[1]["avg"])
    best_h, best = ranked[0]
    worst_h, worst = ranked[-1]
    diff = best["avg"] - worst["avg"]
    ratio = best["avg"] / worst["avg"] if worst["avg"] else float("inf")
    if diff < MIN_DIFF or ratio < MIN_RATIO:
        return None, ("Разница между часами в пределах случайной "
                      f"({best_h}:00 — {best['avg']}, {worst_h}:00 — "
                      f"{worst['avg']} реакций на пост). Пока нельзя сказать, "
                      "что какой-то час лучше.")
    hedge = ("" if len(posts) >= POSTS_FOR_CONFIDENCE
             else " (предварительно — постов ещё немного)")
    return (f"{best_h}:00 собирает больше всего: {best['avg']} реакций на пост "
            f"против {worst['avg']} в {worst_h}:00{hedge}."), ""


def format_report(data, subscribers_now=None):
    """Текстовый отчёт для владельца (HTML для Telegram)."""
    posts = dated_posts(data)
    total_reactions = sum(int(p.get("total") or 0) for p in posts)
    lines = ["📊 <b>Статистика канала</b>", ""]

    now, change = subscriber_change(data)
    now = subscribers_now if subscribers_now is not None else now
    if now is not None:
        arrow = ""
        if change is not None:
            arrow = (f" ({'+' if change > 0 else ''}{change} за неделю)"
                     if change else " (за неделю без изменений)")
        lines.append(f"👥 Подписчиков: <b>{now}</b>{arrow}")
    if not posts:
        lines += ["", "Постов пока не записано. Статистика считается с момента, "
                      "как её включили — прошлые посты в неё не попадут."]
        return "\n".join(lines)

    total_comments = sum(int(p.get("comments") or 0) for p in posts)
    tail = f", комментариев: <b>{total_comments}</b>" if total_comments else ""
    lines.append(f"📝 Постов учтено: <b>{len(posts)}</b>, "
                 f"реакций всего: <b>{total_reactions}</b>{tail}")

    lines += ["", "<b>По часам выхода</b> (среднее реакций на пост)"]
    hours = group_by(data, "hour")
    for hour in sorted(hours):
        cell = hours[hour]
        mark = "" if cell["posts"] >= MIN_POSTS_PER_SLOT else " · мало данных"
        com = f", 💬 {cell['avg_comments']}" if cell["comments"] else ""
        lines.append(f"  {hour:02d}:00 — {cell['avg']}{com} "
                     f"({cell['posts']} постов){mark}")

    days = group_by(data, "weekday")
    if days:
        lines += ["", "<b>По дням недели</b>"]
        for wd in sorted(days):
            cell = days[wd]
            lines.append(f"  {WEEKDAYS_SHORT[wd]} — {cell['avg']} "
                         f"({cell['posts']})")

    cats = {k: v for k, v in group_by(data, "category").items() if k}
    if cats:
        lines += ["", "<b>По рубрикам</b>"]
        for name, cell in sorted(cats.items(), key=lambda kv: -kv[1]["avg"]):
            lines.append(f"  {name} — {cell['avg']} ({cell['posts']})")

    best = top_posts(data, 3)
    if best and (best[0].get("total") or 0) > 0:
        lines += ["", "<b>Лучшие посты</b>"]
        for p in best:
            if not p.get("total"):
                continue
            emojis = " ".join(f"{e}{n}" for e, n in
                              sorted(p.get("reactions", {}).items(),
                                     key=lambda kv: -kv[1])[:3])
            when = p.get("at", "")[:16].replace("T", " ")
            com = f" 💬{p['comments']}" if p.get("comments") else ""
            lines.append(f"  {p['total']} — {p.get('title', '')[:45]} "
                         f"[{when}] {emojis}{com}")

    verdict, why = best_hours(data)
    lines += ["", "<b>Вывод</b>"]
    lines.append("  " + (verdict or why))
    lines += ["", "<i>Считаются только реакции и подписчики: просмотры постов "
                  "Telegram ботам не отдаёт, их видно лишь в приложении.</i>"]
    return "\n".join(lines)


# ── Откуда приходят подписчики (петля роста, 28.10.2026) ─────────────────────
# Бот-админ канала получает апдейт chat_member при каждом входе и выходе, и во
# входе есть invite_link — ссылка, по которой человек пришёл. У каждого опыта
# петли роста своя именная ссылка (/link vk-pin-1), поэтому по имени видно,
# какой опыт привёл людей. Кто вошёл по публичному адресу @fpsgirlschannel,
# приходит «без ссылки». Прошлое Telegram не отдаст: учёт идёт с момента
# включения.
# Людей не храним: вместо id — короткий отпечаток. По нему человека не узнать,
# но повтор апдейта от нового входа отличить можно. Наружу (в репозиторий
# петли) уходят только суммы — growth_export.

NO_LINK = "без ссылки"
BEFORE = "до учёта"            # ушёл тот, кто подписался до включения учёта
RETENTION_DAYS = 7             # «остался» = не ушёл в первые 7 дней
KEEP_MEMBERS = 5000
KEEP_LINK_DAYS = 180


def member_key(user_id):
    return hashlib.sha256(f"fpsgirls:{user_id}".encode()).hexdigest()[:12]


def link_label(invite_link, via_folder=False):
    """Имя источника по апдейту chat_member."""
    if via_folder:
        return "папка"
    if not invite_link:
        return NO_LINK
    name = (invite_link.get("name") or "").strip()
    if name:
        return name
    if invite_link.get("is_primary"):
        return "основная ссылка"
    return "ссылка без имени"


def _count_day(data, when, label, idx):
    days = data.setdefault("link_days", {})
    cell = days.setdefault(when.date().isoformat(), {}).setdefault(label, [0, 0])
    cell[idx] += 1
    for key in sorted(days)[:-KEEP_LINK_DAYS]:
        days.pop(key, None)


def record_join(data, key, label, when):
    """Вход в канал. Повтор того же апдейта ничего не меняет; вход после
    выхода — новый вход (и новая ссылка, если пришёл по другой)."""
    data.setdefault("tracking_since", when.date().isoformat())
    members = data.setdefault("members", {})
    rec = members.get(key)
    if rec and rec.get("joined") and not rec.get("left"):
        return rec
    rec = {"link": label, "joined": when.isoformat()}
    members[key] = rec
    _count_day(data, when, label, 0)
    _trim_members(data)
    return rec


def record_leave(data, key, when):
    """Выход из канала. Записывается на ту ссылку, по которой человек пришёл."""
    data.setdefault("tracking_since", when.date().isoformat())
    members = data.setdefault("members", {})
    rec = members.get(key)
    if rec is None:
        rec = {"link": BEFORE}
        members[key] = rec
    if rec.get("left"):
        return rec
    rec["left"] = when.isoformat()
    _count_day(data, when, rec.get("link") or NO_LINK, 1)
    _trim_members(data)
    return rec


def _trim_members(data):
    members = data.get("members") or {}
    if len(members) <= KEEP_MEMBERS:
        return
    # первыми уходят давно ушедшие, затем самые старые входы
    order = sorted(members.items(),
                   key=lambda kv: (not kv[1].get("left"),
                                   kv[1].get("left") or kv[1].get("joined") or ""))
    for key, _ in order[:len(members) - KEEP_MEMBERS]:
        members.pop(key, None)


def record_invite_link(data, name, url, when):
    links = data.setdefault("invite_links", {})
    links[name] = {"url": url, "created": when.isoformat(timespec="minutes")}
    return links[name]


def link_summary(data, now):
    """{источник: {joined, left, stayed, joined_7d, mature, mature_stayed,
    retention}}. retention — доля оставшихся среди тех, кто пришёл больше
    RETENTION_DAYS дней назад; None, пока таких нет."""
    cutoff = now - timedelta(days=RETENTION_DAYS)
    out = {}
    for rec in (data.get("members") or {}).values():
        cell = out.setdefault(rec.get("link") or NO_LINK, {
            "joined": 0, "left": 0, "stayed": 0, "joined_7d": 0,
            "mature": 0, "mature_stayed": 0})
        left = rec.get("left")
        if left:
            cell["left"] += 1
        if not rec.get("joined"):
            continue
        joined = datetime.fromisoformat(rec["joined"])
        cell["joined"] += 1
        if not left:
            cell["stayed"] += 1
        if joined > cutoff:
            cell["joined_7d"] += 1
        else:
            cell["mature"] += 1
            if not left or (datetime.fromisoformat(left) - joined
                            >= timedelta(days=RETENTION_DAYS)):
                cell["mature_stayed"] += 1
    for cell in out.values():
        cell["retention"] = (round(cell["mature_stayed"] / cell["mature"], 2)
                             if cell["mature"] else None)
    return out


def growth_export(data, now):
    """Сводка для агента петли роста. Только суммы — никаких отпечатков
    людей: файл уходит в репозиторий на GitHub."""
    days = data.get("link_days") or {}
    return {
        "updated": now.isoformat(timespec="minutes"),
        "tracking_since": data.get("tracking_since"),
        "subscribers": (data.get("subs") or [])[-90:],
        "links": link_summary(data, now),
        "days": {d: days[d] for d in sorted(days)[-60:]},
        "invite_links": data.get("invite_links") or {},
        "about": ("subscribers: [дата, подписчиков] раз в сутки. links: по "
                  "источникам — joined пришли, left ушли, stayed сейчас в "
                  "канале, joined_7d пришли за 7 дней, retention доля "
                  f"не ушедших за первые {RETENTION_DAYS} дней (null — рано). "
                  "days: {дата: {источник: [пришли, ушли]}}."),
    }


def format_links_report(data, now):
    """Отчёт /links для владельца (HTML)."""
    lines = ["🔗 <b>Откуда приходят подписчики</b>"]
    since = data.get("tracking_since")
    summary = link_summary(data, now)
    if not summary:
        lines += ["", "С момента включения учёта никто не подписывался и не "
                      "отписывался. Прошлое Telegram задним числом не отдаёт.",
                  "", "Создать именную ссылку для опыта: <code>/link vk-pin-1</code>"]
        return "\n".join(lines)
    lines.append(f"<i>учёт с {since}</i>" if since else "")
    lines.append("")
    ranked = sorted(summary.items(), key=lambda kv: (-kv[1]["joined"], kv[0]))
    for name, c in ranked:
        if not c["joined"]:
            lines.append(f"• {html.escape(name)} — ушли {c['left']}")
            continue
        parts = [f"пришли {c['joined']}", f"ушли {c['left']}",
                 f"остались {c['stayed']}"]
        if c["joined_7d"]:
            parts.append(f"за 7 дней +{c['joined_7d']}")
        if c["retention"] is not None:
            parts.append(f"удержание {round(c['retention'] * 100)}%")
        lines.append(f"• <b>{html.escape(name)}</b> — " + ", ".join(parts))
    links = data.get("invite_links") or {}
    if links:
        lines += ["", "<b>Именные ссылки</b>"]
        for name, info in sorted(links.items()):
            lines.append(f"  {html.escape(name)} — {html.escape(info.get('url', ''))}")
    lines += ["", f"<i>Удержание — сколько из пришедших не ушли за первые "
                  f"{RETENTION_DAYS} дней. Новая ссылка: /link имя</i>"]
    return "\n".join(lines)
