"""Owner-requested Liquipedia references, through a bounded MediaWiki API Actor.

No automatic discovery, model calls, or publishing. Unverified derived match
scores, participant lists and placement tables never enter the news context.
"""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import urlsplit, unquote, quote
import uuid

import requests

ACTOR = 'clintsa~liquipedia-scraper'
BASE = 'https://api.apify.com/v2'
WIKIS = {'counterstrike': 'CS2', 'valorant': 'Valorant',
         'rainbowsix': 'Rainbow Six Siege', 'apexlegends': 'Apex Legends'}
CAP = 250000  # $0.25 lifetime pilot; independent from the existing news collectors.
RESERVE = 20000
TTL = 24 * 3600
_lock = threading.Lock()
FIELDS = ('entityType', 'wiki', 'pageTitle', 'pageUrl', 'name', 'handle',
          'country', 'city', 'region', 'location', 'startDate', 'endDate',
          'prizePoolUsd', 'organizers', 'eventType', 'currentTeam', 'roles',
          'teamHistory', 'coaches', 'inGameLeader', 'lastEditedAt', 'scrapedAt')


class LiquipediaError(RuntimeError):
    pass


def is_link(value):
    try:
        return urlsplit(value).hostname in ('liquipedia.net', 'www.liquipedia.net')
    except ValueError:
        return False


def page_url(value):
    try:
        parsed = urlsplit(value.strip())
        wiki, title = unquote(parsed.path).strip('/').split('/', 1)
        if (parsed.scheme not in ('https', 'http') or not is_link(value)
                or parsed.username or parsed.password or parsed.port
                or wiki not in WIKIS or parsed.query or ':' in title
                or title.startswith(('Transfers/', 'index.php')) or len(title) > 300
                or any(ord(c) < 32 for c in title) or '\\' in title
                or any(p in ('.', '..') for p in title.split('/'))):
            raise ValueError()
    except (ValueError, AttributeError):
        raise LiquipediaError('Пришли ссылку на конкретную команду, профиль или турнир '
                             'Liquipedia: CS2, Valorant, R6 или Apex.') from None
    title = title.replace('_', ' ')
    return wiki, title, 'https://liquipedia.net/' + wiki + '/' + quote(title.replace(' ', '_'), safe='/')


@contextmanager
def database(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        with db:
            db.executescript('''CREATE TABLE IF NOT EXISTS pages (
                url TEXT PRIMARY KEY, record TEXT, fetched REAL, attempted REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS spend (
                id TEXT PRIMARY KEY, run_id TEXT, micros INTEGER NOT NULL);''')
            yield db
    finally:
        db.close()


class Source:
    def __init__(self, directory, token, http=requests, clock=time.time, sleep=time.sleep):
        self.path = os.path.join(directory, 'liquipedia.sqlite3')
        self.token, self.http, self.clock, self.sleep = token, http, clock, sleep

    def request(self, method, path, **kwargs):
        try:
            r = self.http.request(method, BASE + path, timeout=30,
                headers={'Authorization': 'Bearer ' + self.token,
                         'x-apify-integration-platform': 'fps-girls-liquipedia'}, **kwargs)
            if r.status_code not in (200, 201):
                raise LiquipediaError('Сервис Liquipedia сейчас недоступен (HTTP %d).' % r.status_code)
            return r.json()
        except (requests.RequestException, ValueError):
            raise LiquipediaError('Сервис Liquipedia сейчас недоступен.') from None

    def get(self, value, statistics=False, refresh=False):
        wiki, title, url = page_url(value)
        cache_key = url + ('#statistics' if statistics else '')
        with _lock:
            with database(self.path) as db:
                row = db.execute('SELECT record,fetched,attempted FROM pages WHERE url=?', (cache_key,)).fetchone()
            if row and row[0] and self.clock() - row[1] < TTL and not refresh:
                return json.loads(row[0]), row[1], False
            try:
                if row and self.clock() - row[2] < 900:
                    raise LiquipediaError('Недавний запрос не завершился; повторная попытка доступна через 15 минут.')
                if not self.token:
                    raise LiquipediaError('Для подключения Liquipedia не задан APIFY_TOKEN.')
                ticket = uuid.uuid4().hex
                with database(self.path) as db:
                    db.execute('BEGIN IMMEDIATE')
                    used = db.execute('SELECT COALESCE(SUM(micros),0) FROM spend').fetchone()[0]
                    if used + RESERVE > CAP:
                        raise LiquipediaError('Бюджет пилота Liquipedia исчерпан; сохранённые справки доступны.')
                    db.execute('INSERT INTO spend VALUES(?,NULL,?)', (ticket, RESERVE))
                    db.execute('INSERT INTO pages(url,attempted) VALUES(?,?) '
                               'ON CONFLICT(url) DO UPDATE SET attempted=excluded.attempted', (cache_key, self.clock()))
                run = self.request('POST', '/acts/' + ACTOR + '/runs',
                    params={'maxTotalChargeUsd': .01, 'timeout': 240 if statistics else 120, 'memory': 256}, json={
                        'wiki': wiki, 'pages': [title], 'maxPagesPerWiki': 1,
                        'entityTypes': ['team', 'player', 'tournament'],
                        'includeMatches': False, 'includeBrackets': False,
                        'includeStandings': statistics, 'maxStandingsLookups': 1,
                        'includeResults': statistics, 'maxResultLookups': 1,
                        'includeHeadToHead': False, 'includeTransferFeed': False,
                        'includeMatchTicker': False, 'includeWikitext': False,
                        'useApifyProxy': False, 'monitorId': 'fps-girls-reference'})['data']
                ident = run['id']
                with database(self.path) as db:
                    db.execute('UPDATE spend SET run_id=? WHERE id=?', (ident, ticket))
                deadline = self.clock() + (265 if statistics else 145)
                try:
                    while run.get('status') not in ('SUCCEEDED', 'FAILED', 'ABORTED', 'TIMED-OUT'):
                        if self.clock() >= deadline:
                            raise LiquipediaError('Разбор Liquipedia не завершился вовремя.')
                        self.sleep(2)
                        run = self.request('GET', '/actor-runs/' + ident)['data']
                    cost = run.get('usageTotalUsd')
                    if isinstance(cost, (int, float)) and cost >= 0:
                        with database(self.path) as db:
                            db.execute('UPDATE spend SET micros=? WHERE id=?',
                                       (int(round(cost * 1_000_000)) + 2000, ticket))
                    if run['status'] != 'SUCCEEDED':
                        raise LiquipediaError('Не удалось получить справку Liquipedia.')
                    items = self.request('GET', '/datasets/' + run['defaultDatasetId'] + '/items',
                                         params={'clean': 'true', 'limit': 2})
                    if not isinstance(items, list) or len(items) != 1:
                        raise LiquipediaError('Страница не найдена или её тип пока не поддерживается.')
                    item = items[0]
                    if (item.get('wiki') != wiki or item.get('entityType') not in ('team', 'player', 'tournament')
                            or item.get('requestedTitle', '').replace('_', ' ') != title):
                        raise LiquipediaError('Liquipedia вернула другую страницу; справка не создана.')
                    record = {k: item[k] for k in FIELDS if k in item}
                    if statistics:
                        from liquipedia_stats import normalize
                        record.update(normalize(item))
                    returned_wiki, _, record['pageUrl'] = page_url(record['pageUrl'])
                    if returned_wiki != wiki:
                        raise LiquipediaError('Liquipedia вернула другую дисциплину; справка не создана.')
                    # Source attribution is fixed and cannot be changed by external data.
                    record['license'] = 'CC-BY-SA 3.0'
                    encoded = json.dumps(record, ensure_ascii=False)
                    if len(encoded) > 100000:
                        raise LiquipediaError('Справка слишком большая для безопасного сохранения.')
                    fetched = self.clock()
                    with database(self.path) as db:
                        db.execute('UPDATE pages SET record=?,fetched=? WHERE url=?', (encoded, fetched, cache_key))
                        alias_key = record['pageUrl'] + ('#statistics' if statistics else '')
                        if alias_key != cache_key:
                            db.execute('INSERT INTO pages(url,record,fetched,attempted) VALUES(?,?,?,?) '
                                       'ON CONFLICT(url) DO UPDATE SET record=excluded.record, '
                                       'fetched=excluded.fetched,attempted=excluded.attempted',
                                       (alias_key, encoded, fetched, fetched))
                    return record, fetched, False
                finally:
                    if run.get('status') not in ('SUCCEEDED', 'FAILED', 'ABORTED', 'TIMED-OUT'):
                        try:
                            self.request('POST', '/actor-runs/' + ident + '/abort')
                        except LiquipediaError:
                            pass  # Keep reservation; server-side timeout/cap remain in force.
            except Exception as error:
                if row and row[0]:
                    return json.loads(row[0]), row[1], True
                if isinstance(error, LiquipediaError):
                    raise
                raise LiquipediaError('Не удалось получить справку Liquipedia. Попробуй позже.') from None


def render(record, fetched, stale=False):
    lines = ['Liquipedia — справка', str(record.get('name') or record.get('pageTitle') or ''),
             'Игра: ' + WIKIS.get(record.get('wiki'), record.get('wiki', ''))]
    for key, label in [('entityType', 'Тип'), ('startDate', 'Начало турнира'), ('endDate', 'Окончание'),
                       ('prizePoolUsd', 'Призовой фонд, USD'), ('country', 'Страна'), ('city', 'Город'),
                       ('location', 'Местоположение'), ('organizers', 'Организаторы'),
                       ('currentTeam', 'Команда по странице'), ('roles', 'Роли'),
                       ('coaches', 'Тренеры по странице'), ('inGameLeader', 'Капитан по странице')]:
        value = record.get(key)
        if value is not None and value != '' and value != []:
            if isinstance(value, list):
                value = ', '.join(str(x) for x in value[:10])
            lines.append(label + ': ' + str(value))
    history = record.get('teamHistory')
    if isinstance(history, list) and history:
        lines += ['', 'История команд (последние записи страницы):']
        for h in history[-8:]:
            lines.append('%s — %s: %s' % (h.get('from') or '?', h.get('to') or '?', h.get('team') or '?'))
    if record.get('lastEditedAt'):
        lines.append('\nПравка страницы: ' + str(record['lastEditedAt']))
    moment = datetime.fromtimestamp(fetched, timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')
    lines += ['Получено: ' + moment, 'Показана сохранённая копия: обновление не удалось.' if stale else 'Кеш справки — до 24 часов.',
              '', 'Это справочная страница, не подтверждение новой новости или открытой регистрации.',
              'Счета матчей, итоговые места и актуальный состав этой версией не подтверждаются.',
              'Источник: Liquipedia и её участники; ' + str(record.get('pageUrl', '')),
              'Лицензия: CC-BY-SA 3.0 — https://creativecommons.org/licenses/by-sa/3.0/']
    return '\n'.join(lines)


def source(bot):
    return Source(bot.DATA_DIR, os.environ.get('APIFY_TOKEN', ''))


def command(bot, argument, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    if not argument.strip():
        bot.tg_send(chat_id, 'Справка Liquipedia: /liqui https://liquipedia.net/counterstrike/Imperial_Female\n'
                    'Поддерживаются страницы команд, профилей и турниров CS2, Valorant, R6 и Apex. '
                    'Повторный запрос в течение суток использует кеш. Ничего не публикуется.')
        return
    try:
        page_url(argument)
        bot.tg_send(chat_id, 'Получаю справку Liquipedia…')
        bot.tg_send(chat_id, render(*source(bot).get(argument)))
    except LiquipediaError as error:
        bot.tg_send(chat_id, str(error))
