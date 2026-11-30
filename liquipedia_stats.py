"""Statistics explicitly present in public API-rendered tables, not derived scores."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import math
import re

import liquipedia_db as lpdb
import liquipedia_source as lp


TOURNAMENTS = {
    'cs2': ('CS2', 'https://liquipedia.net/counterstrike/CyberClash/Women'),
    'valorant': ('VALORANT', 'https://liquipedia.net/valorant/VCT/2026/Game_Changers_Championship'),
    'r6': ('Rainbow Six · архив 2025', 'https://liquipedia.net/rainbowsix/Circuito_Feminino/2025'),
    'apex': ('Apex Legends', 'https://liquipedia.net/apexlegends/Lulu%27s_Throwdown_3.0'),
}
LICENSE = 'CC BY-SA 3.0 — https://creativecommons.org/licenses/by-sa/3.0/'

def money(value):
    return (value if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value < 1e12 else None)


def clean(value, limit=180):
    return str(value).replace('\n', ' ').replace('\r', ' ')[:limit] if isinstance(value, str) else ''


def normalize(item):
    """Allowlist; match scores and participant lists cannot leak through nested rows."""
    standings = []
    for row in (item.get('standings') or [])[:200]:
        if not isinstance(row, dict):
            continue
        place, name = clean(row.get('place'), 30), clean(row.get('participant'))
        if not name or not re.fullmatch(r'\d+(?:\s*[-–]\s*\d+)?', place):
            continue
        standings.append({'place': place, 'participant': name, 'usdPrize': money(row.get('usdPrize'))})
    results = []
    for row in (item.get('results') or [])[:200]:
        if not isinstance(row, dict):
            continue
        name = clean(row.get('tournament'))
        if not name:
            continue
        results.append({'date': clean(row.get('date'), 40), 'tournament': name,
                        'place': clean(row.get('place'), 40), 'prizeUsd': money(row.get('prizeUsd'))})
    expected = item.get('teamCount')
    expected = expected if isinstance(expected, int) and 0 < expected <= 200 else None
    distinct = len({r['participant'].casefold() for r in standings})
    coverage = ('complete' if expected and distinct == expected and len(standings) == expected
                else 'partial' if standings else 'unavailable')
    return {'standings': standings, 'results': results,
            'totalWinningsUsd': money(item.get('totalWinningsUsd')),
            'standingsCoverage': coverage, 'expectedTeams': expected,
            'statisticsSource': 'public-api-rendered-tables'}


def amount(value):
    return '$' + format(value, ',.2f').rstrip('0').rstrip('.') if value is not None else 'не указано'


def render(record, at, stale=False):
    if record.get('statisticsSource') == 'liquipedia-db':
        return render_tournament(record, at, stale)
    moment = datetime.fromtimestamp(at, timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')
    lines = ['Liquipedia — статистика доступной страницы', record.get('name') or record['pageTitle'],
             'Получено: ' + moment]
    if record.get('lastEditedAt'):
        lines.append('Правка исходной страницы: ' + clean(record['lastEditedAt'], 60))
    if stale:
        lines.append('Обновление не удалось: показана сохранённая копия.')
    if record.get('totalWinningsUsd') is not None:
        lines.append('Суммарные призовые по странице: ' + amount(record['totalWinningsUsd']))
    table = record.get('standings') or []
    if table:
        lines += ['', 'Места и выплаты:']
        lines += ['%s. %s — %s' % (r['place'], r['participant'], amount(r['usdPrize'])) for r in table[:40]]
        expected = record.get('expectedTeams')
        lines.append('Строк таблицы: %d%s.' % (len(table), '; заявлено команд: %d' % expected if expected else ''))
        if record.get('standingsCoverage') != 'complete':
            lines.append('Полнота таблицы не подтверждена; отсутствующие места не достраиваются.')
        pool = money(record.get('prizePoolUsd'))
        if pool is not None and all(r['usdPrize'] is not None for r in table):
            total = sum(r['usdPrize'] for r in table)
            lines.append('Сумма выплат таблицы: %s; призовой фонд: %s.' % (amount(total), amount(pool)))
            if abs(total - pool) > max(.01, pool * .001):
                lines.append('Сумма выплат отличается от фонда; требуется сверка условий и страницы.')
    results = record.get('results') or []
    if results:
        lines += ['', 'Результаты, опубликованные на странице (до 15 записей):']
        lines += ['%s · %s · место %s · %s' % (r['date'] or '?', r['tournament'],
                  r['place'] or 'не указано', amount(r['prizeUsd'])) for r in results[:15]]
        lines.append('Это выборка этой страницы, а не полная история всех выступлений.')
    if not table and not results and record.get('totalWinningsUsd') is None:
        lines += ['', 'На этой странице статистические таблицы не получены. Это не нулевой результат.']
    lines += ['', 'Счета серий, win rate, K/D и очные встречи здесь не рассчитываются.',
              'Источник: Liquipedia и её участники; ' + record['pageUrl'],
              'CC-BY-SA 3.0 — https://creativecommons.org/licenses/by-sa/3.0/']
    return '\n'.join(lines)


def render_tournament(record, at, stale=False, draft=False):
    lines = [record['name']]
    start, end = record.get('startDate'), record.get('endDate')
    if start or end:
        dates = ' — '.join(filter(None, (start, end))) if start != end else start
        lines.append(f"{lp.WIKIS[record['wiki']]} · {dates}")
    table = record.get('standings') or []
    final = record.get('finalSeries')
    if final:
        lines.extend(['', f"Финал: {final['winner']} {final['score'][0]}:{final['score'][1]} {final['runner']}."])
    lobby = record.get('apexLobby')
    if lobby:
        lines.extend(['', f"Финальное лобби: {lobby['teams']} команд, сыграно игр — {lobby['games']}."])
    pool = record.get('prizePoolUsd')
    if pool:
        lines.append('Призовой фонд: ' + amount(pool))
    if table:
        if draft:
            top = [row for row in table if int(row['place'].split('-')[0]) <= 5]
        else:
            top = table[:16]
        lines += ['', 'Итоговые места (выдержка):' if len(table) > len(top) else 'Итоговые места:']
        for row in top:
            payout = ' — ' + amount(row['usdPrize']) if row['usdPrize'] else ''
            lines.append(f"{row['place']}. {row['participant']}{payout}")
        expected = record.get('expectedTeams')
        if not draft or record.get('standingsCoverage') != 'complete':
            coverage = str(len(table)) + (f' из {expected}' if expected else '')
            lines.append(f'Позиций в ответе API: {coverage}.')
    elif not draft:
        lines += ['', 'В этом ответе нет итоговой таблицы мест.']
    at_text = datetime.fromtimestamp(at, timezone(timedelta(hours=3))).strftime('%d.%m.%Y')
    if not draft or stale:
        lines += ['', ('Сохранённые данные на ' if stale else 'Данные получены ') + at_text + '.']
    lines += ['', 'Источник данных: Liquipedia и её участники — ' + record['pageUrl'], LICENSE]
    return '\n'.join(lines)


def get(bot, value, refresh=False, legacy=False):
    official = lpdb.source(bot) if not legacy else None
    if official:
        try:
            return official.get(value, refresh=refresh)
        except lpdb.NotTournament:
            pass  # Existing team and player profile lookups still use the public source.
    return lp.source(bot).get(value, statistics=True, refresh=refresh)


def save_draft(bot, record, at, stale, chat_id):
    if record.get('statisticsSource') != 'liquipedia-db' or not record.get('standings'):
        raise lp.LiquipediaError('Для статистического черновика нужна итоговая таблица LiquipediaDB.')
    body = render_tournament(record, at, stale, draft=True)
    key = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    did = bot.add_draft(record['name'], body, own=True, source_url=record['pageUrl'], liquipedia_stats=key)
    bot.tg_send(chat_id, f'Статистика сохранена в черновике #{did}.')
    bot.show_draft_preview(did, chat_id)


def command(bot, argument, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    parts = argument.strip().split(maxsplit=1)
    if not parts:
        bot.tg_send(chat_id, 'Турнирная статистика Liquipedia\n\n'
                    '/liquistats <ссылка> — получить данные\n'
                    '/liquistats draft <ссылка или игра> — сохранить черновик\n'
                    '/liquistats draft all — подготовить подборку\n'
                    '/liquistats saved — показать сохранённые турниры\n\n'
                    + '\n'.join(f'/liquistats {alias} — {label}'
                                for alias, (label, _) in TOURNAMENTS.items()))
        return
    action = parts[0].lower()
    if action == 'saved' and len(parts) == 1:
        saved = lpdb.Source(bot.DATA_DIR, '').saved()
        lines = [record['name'] + '\n/liquistats ' + record['pageUrl'] for record, _ in saved]
        bot.tg_send(chat_id, '\n\n'.join(lines) if lines else 'Сохранённых турниров пока нет.')
        return
    draft, legacy = action == 'draft', action == 'legacy'
    value = parts[1] if (draft or legacy) and len(parts) > 1 else argument.strip()
    if value.lower() == 'all' and not legacy:
        values = [url for _, url in TOURNAMENTS.values()]
    elif value.lower() in TOURNAMENTS:
        values = [TOURNAMENTS[value.lower()][1]]
    else:
        values = [value]
    for url in values:
        try:
            lp.page_url(url)
            record, at, stale = get(bot, url, legacy=legacy)
            if draft:
                save_draft(bot, record, at, stale, chat_id)
            else:
                bot.tg_send(chat_id, render(record, at, stale))
        except lp.LiquipediaError as error:
            bot.tg_send(chat_id, str(error))
