"""Statistics explicitly present in public API-rendered tables, not derived scores."""
from datetime import datetime, timezone, timedelta
import math
import re

import liquipedia_source as lp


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


def command(bot, argument, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    if not argument.strip():
        bot.tg_send(chat_id, 'Статистика по странице: /liquistats https://liquipedia.net/valorant/VCT/2026/Game_Changers_Championship\n'
                    'Места, выплаты, опубликованная история результатов и призовые. '
                    'Разбор может занять несколько минут; повтор в течение суток использует кеш.')
        return
    try:
        lp.page_url(argument)
        bot.tg_send(chat_id, 'Получаю статистические таблицы Liquipedia…')
        bot.tg_send(chat_id, render(*lp.source(bot).get(argument, statistics=True)))
    except lp.LiquipediaError as error:
        bot.tg_send(chat_id, str(error))
