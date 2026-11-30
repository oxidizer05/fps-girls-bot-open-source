"""Tournament snapshots from the official LiquipediaDB v3 API."""

from contextlib import contextmanager
from datetime import date
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from email.utils import parsedate_to_datetime

import requests

import liquipedia_source as lp


API = 'https://api.liquipedia.net/api/v3/'
TTL = 12 * 3600
LIMIT = 101
HOURLY_LIMIT = 54  # Leave room for occasional manual probes with the same key.
_lock = threading.Lock()


class NotTournament(lp.LiquipediaError):
    pass


@contextmanager
def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        with db:
            db.executescript('''CREATE TABLE IF NOT EXISTS pages (
                url TEXT PRIMARY KEY, record TEXT, fetched REAL, attempted REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS backoff (wiki TEXT PRIMARY KEY, until REAL NOT NULL);''')
            yield db
    finally:
        db.close()


def clean(value):
    return ' '.join(value.split())[:180] if isinstance(value, str) else ''


def name(value):
    value = clean(value)
    return '' if value.casefold() in ('tbd', 'tba', 'bye', 'unknown', '-') else value


def money(value):
    if type(value) in (int, float) and 0 <= value < 1e12 and math.isfinite(value):
        return round(value, 2)
    return None


def day(value):
    try:
        parsed = date.fromisoformat(value[:10])
        return parsed.isoformat() if parsed.year >= 1990 else ''
    except (TypeError, ValueError):
        return ''


def page_key(value):
    return value.replace(' ', '_').casefold() if isinstance(value, str) else ''


def same_page(row, wiki, page):
    return (isinstance(row, dict) and row.get('wiki') == wiki
            and page_key(row.get('pagename')) == page_key(page))


def positions(rows, expected):
    """Choose the main prize table only when the candidate is unambiguous."""
    groups = {}
    for row in rows:
        if clean(row.get('mode')).startswith('award'):
            continue
        place, participant = clean(row.get('placement')), name(row.get('opponentname'))
        if not participant or not re.fullmatch(r'[1-9]\d{0,2}(?:-[1-9]\d{0,2})?', place):
            continue
        first, _, last = place.partition('-')
        if last and int(last) <= int(first):
            continue
        group = groups.setdefault(str(row.get('prizepoolindex')), {})
        slot = (place, participant.casefold())
        group[slot] = {'place': place, 'participant': participant,
                       'usdPrize': money(row.get('prizemoney'))}

    def valid(table):
        return len({r['participant'].casefold() for r in table}) == len(table)

    tables = [list(group.values()) for group in groups.values()]
    exact = [table for table in tables if len(table) == expected and valid(table)]
    chosen = exact if exact else [table for table in tables if valid(table)]
    if len(chosen) != 1:
        return []
    return sorted(chosen[0], key=lambda r: (int(r['place'].split('-')[0]), r['participant'].casefold()))


def full_table(table, expected):
    if not expected or len(table) != expected:
        return False
    index = 0
    while index < len(table):
        place = table[index]['place']
        first, _, last = place.partition('-')
        end = int(last or first)
        if int(first) != index + 1 or end > expected or any(r['place'] != place for r in table[index:end]):
            return False
        index = end
    return True


def played_series(row):
    opponents = row.get('match2opponents')
    if (row.get('finished') != 1 or row.get('walkover') or row.get('resulttype')
            or not isinstance(opponents, list) or len(opponents) != 2
            or not all(isinstance(o, dict) and o.get('status') == 'S' for o in opponents)):
        return None
    names = [name(o.get('name')) for o in opponents]
    scores = [o.get('score') for o in opponents]
    best_of, winner = row.get('bestof'), str(row.get('winner'))
    if (not all(names) or names[0].casefold() == names[1].casefold()
            or winner not in ('1', '2') or best_of not in (1, 3, 5, 7, 9)
            or not all(type(score) is int and 0 <= score <= best_of for score in scores)):
        return None
    i = int(winner) - 1
    if scores[i] != best_of // 2 + 1 or scores[1 - i] >= scores[i] or not day(row.get('date')):
        return None
    return {'winner': names[i], 'runner': names[1 - i],
            'score': [scores[i], scores[1 - i]], 'date': day(row['date'])}


def final_series(matches, table):
    first = [r['participant'].casefold() for r in table if r['place'] == '1']
    second = [r['participant'].casefold() for r in table if r['place'] == '2']
    if len(first) != 1 or len(second) != 1:
        return None
    finals = []
    for row in matches:
        bracket = row.get('match2bracketdata')
        if not isinstance(bracket, dict) or bracket.get('upperMatchId'):
            continue
        coordinates = bracket.get('coordinates')
        if bracket.get('type') != 'bracket' or not isinstance(coordinates, dict) or coordinates.get('depth') != 0:
            continue
        series = played_series(row)
        if series and series['winner'].casefold() == first[0] and series['runner'].casefold() == second[0]:
            finals.append(series)
    return finals[0] if len(finals) == 1 else None


def apex_lobby(matches, table):
    first = [r['participant'].casefold() for r in table if r['place'] == '1']
    if len(first) != 1 or len(matches) != 1:
        return None
    match = matches[0]
    opponents, games = match.get('match2opponents'), match.get('match2games')
    if (match.get('finished') != 1 or not isinstance(opponents, list) or len(opponents) < 3
            or not isinstance(games, list) or not 1 <= len(games) <= 30):
        return None
    winner = [o for o in opponents if isinstance(o, dict) and o.get('placement') == 1
              and name(o.get('name')).casefold() == first[0]]
    return {'games': len(games), 'teams': len(opponents)} if len(winner) == 1 else None


def summarize(wiki, title, url, tournament, placements, matches):
    expected = tournament.get('participantsnumber')
    expected = expected if type(expected) is int and 0 < expected < LIMIT else None
    table = positions(placements, expected)
    return {'entityType': 'tournament', 'wiki': wiki, 'pageTitle': title, 'pageUrl': url,
            'name': name(tournament.get('name')) or title, 'startDate': day(tournament.get('startdate')),
            'endDate': day(tournament.get('enddate')), 'prizePoolUsd': money(tournament.get('prizepool')),
            'expectedTeams': expected, 'standings': table,
            'standingsCoverage': ('complete' if full_table(table, expected)
                                  else 'partial' if table else 'unavailable'),
            'finalSeries': final_series(matches, table) if wiki != 'apexlegends' else None,
            'apexLobby': apex_lobby(matches, table) if wiki == 'apexlegends' else None,
            'statisticsSource': 'liquipedia-db'}


class Source:
    def __init__(self, directory, token, http=requests, clock=time.time):
        self.path = Path(directory) / 'liquipedia_db.sqlite3'
        self.token, self.http, self.clock = token, http, clock

    def rows(self, wiki, page, endpoint, limit):
        now = self.clock()
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            cooldown = db.execute('SELECT until FROM backoff WHERE wiki=?', (wiki,)).fetchone()
            if cooldown and cooldown[0] > now:
                raise lp.LiquipediaError('LiquipediaDB ограничила запросы для этой игры. Попробуй позже.')
            db.execute('DELETE FROM requests WHERE at<=?', (now - 3600,))
            if db.execute('SELECT COUNT(*) FROM requests').fetchone()[0] >= HOURLY_LIMIT:
                raise lp.LiquipediaError('Часовой лимит LiquipediaDB исчерпан. Сохранённые карточки доступны.')
            db.execute('INSERT INTO requests VALUES (?)', (now,))
        try:
            response = self.http.get(API + endpoint, allow_redirects=False, timeout=(8, 20),
                params={'wiki': wiki, 'conditions': f'[[pagename::{page}]]', 'limit': limit},
                headers={'Authorization': 'Apikey ' + self.token, 'Accept': 'application/json',
                         'User-Agent': 'FPSGirlsBot/1.0 (https://fpsgirls.com)'})
            if response.status_code == 429:
                retry = response.headers.get('Retry-After', '')
                wait = 300
                try:
                    seconds = int(retry) if retry.isascii() and retry.isdecimal() else (
                        parsedate_to_datetime(retry).timestamp() - self.clock())
                    wait = max(wait, min(seconds, 86400))
                except (TypeError, ValueError, OverflowError):
                    pass
                with database(self.path) as db:
                    db.execute('INSERT OR REPLACE INTO backoff VALUES (?, ?)', (wiki, self.clock() + wait))
            if response.status_code != 200:
                raise lp.LiquipediaError(f'LiquipediaDB не отдала данные для {lp.WIKIS[wiki]} (HTTP {response.status_code}).')
            data = response.json()
        except (requests.RequestException, ValueError):
            raise lp.LiquipediaError('Не удалось получить ответ официального LiquipediaDB.') from None
        rows = data.get('result') if isinstance(data, dict) and not data.get('error') else None
        if not isinstance(rows, list) or len(rows) >= limit or not all(same_page(r, wiki, page) for r in rows):
            raise lp.LiquipediaError('LiquipediaDB вернула слишком много записей или данные другой страницы.')
        return rows

    def get(self, value, refresh=False):
        wiki, title, url = lp.page_url(value)
        page = title.replace(' ', '_')
        if re.search(r'[\[\]{}|<>]', page) or page.startswith(('!', '~')):
            raise lp.LiquipediaError('Название страницы нельзя безопасно использовать в запросе LiquipediaDB.')
        with _lock:
            now = self.clock()
            with database(self.path) as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT record,fetched,attempted FROM pages WHERE url=?', (url,)).fetchone()
                if row and row[0] and now - row[1] < TTL and not refresh:
                    return json.loads(row[0]), row[1], False
                if row and now - row[2] < 120:
                    if row[0]:
                        return json.loads(row[0]), row[1], True
                    raise lp.LiquipediaError('Страницу недавно проверяли. Повтори запрос через две минуты.')
                db.execute('INSERT INTO pages(url,attempted) VALUES(?,?) '
                           'ON CONFLICT(url) DO UPDATE SET attempted=excluded.attempted', (url, now))
            try:
                tournaments = self.rows(wiki, page, 'tournament', 2)
                if not tournaments:
                    with database(self.path) as db:
                        db.execute('DELETE FROM pages WHERE url=? AND record IS NULL', (url,))
                    raise NotTournament('На этой странице нет турнирной записи LiquipediaDB.')
                placements = self.rows(wiki, page, 'placement', LIMIT)
                matches = self.rows(wiki, page, 'match', LIMIT)
                record = summarize(wiki, title, url, tournaments[0], placements, matches)
                if row and row[0]:
                    previous = json.loads(row[0])
                    if (len(record['standings']) < len(previous.get('standings') or [])
                            and record['standingsCoverage'] != 'complete'):
                        raise lp.LiquipediaError('Получена неполная таблица мест; сохранена предыдущая версия.')
            except lp.LiquipediaError:
                if row and row[0]:
                    return json.loads(row[0]), row[1], True
                raise
            fetched = self.clock()
            with database(self.path) as db:
                db.execute('UPDATE pages SET record=?, fetched=? WHERE url=?',
                           (json.dumps(record, ensure_ascii=False), fetched, url))
            return record, fetched, False

    def saved(self):
        with database(self.path) as db:
            rows = db.execute('SELECT record,fetched FROM pages WHERE record IS NOT NULL '
                              'ORDER BY fetched DESC LIMIT 12').fetchall()
        return [(json.loads(record), fetched) for record, fetched in rows]


def source(bot):
    token = os.environ.get('LIQUIPEDIA_DB_API_KEY', '').strip()
    return Source(bot.DATA_DIR, token) if token else None
