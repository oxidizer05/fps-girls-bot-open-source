"""Durable owner-only page-change monitoring; no posts and no inferred transfers."""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import json
import sqlite3
import threading
import time
from pathlib import Path

import liquipedia_source as lp
import liquipedia_stats as stats

INTERVAL = 12 * 3600
PILOT = 7 * 86400
DEFAULTS = ['https://liquipedia.net/counterstrike/Imperial_Female',
            'https://liquipedia.net/valorant/VCT/2026/Game_Changers_Championship']
LABELS = {'name': 'Название', 'currentTeam': 'Команда по странице', 'coaches': 'Тренеры',
          'inGameLeader': 'Капитан', 'teamHistory': 'История команд', 'startDate': 'Дата начала',
          'endDate': 'Дата окончания', 'prizePoolUsd': 'Призовой фонд', 'standings': 'Таблица мест',
          'results': 'Результаты на странице', 'totalWinningsUsd': 'Суммарные призовые',
          'finalSeries': 'Финальная серия', 'apexLobby': 'Финальное лобби Apex'}
_tick_lock = threading.Lock()


@contextmanager
def database(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.executescript('''CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY,value REAL);
                CREATE TABLE IF NOT EXISTS watches (id INTEGER PRIMARY KEY,url TEXT UNIQUE,
                active INTEGER NOT NULL DEFAULT 1, next_at REAL NOT NULL DEFAULT 0,
                baseline TEXT,last_success REAL,error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY,watch_id INTEGER,
                at REAL,content TEXT,delivery TEXT NOT NULL DEFAULT 'new');''')
            yield db
    finally:
        db.close()


def projection(record):
    result = {k: record.get(k) for k in LABELS}
    result['source'] = record.get('statisticsSource') or 'public-api-rendered-tables'
    for key in ['standings', 'results', 'coaches']:
        if isinstance(result[key], list):
            result[key] = sorted(result[key], key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
    return result


class Monitor:
    def __init__(self, bot, clock=time.time):
        self.bot, self.clock = bot, clock
        self.path = str(Path(bot.DATA_DIR) / 'liquipedia_monitor.sqlite3')

    def add(self, url):
        _, _, url = lp.page_url(url)
        with database(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT id,active FROM watches WHERE url=?', (url,)).fetchone()
            if existing and existing['active']:
                return existing['id']
            if db.execute('SELECT COUNT(*) FROM watches WHERE active=1').fetchone()[0] >= 5:
                raise lp.LiquipediaError('В пилоте можно отслеживать до пяти страниц.')
            if existing:
                db.execute('UPDATE watches SET active=1,next_at=0 WHERE id=?', (existing['id'],))
                return existing['id']
            return db.execute('INSERT INTO watches(url) VALUES(?)', (url,)).lastrowid

    def enable(self):
        with database(self.path) as db:
            if db.execute('SELECT COUNT(*) FROM watches WHERE active=1').fetchone()[0] == 0:
                raise lp.LiquipediaError('Сначала добавь страницу: /liquiwatch add <ссылка>.')
            # Resume an existing pilot without silently extending its end date.
            row = db.execute("SELECT value FROM config WHERE key='until'").fetchone()
            until = row['value'] if row else self.clock() + PILOT
            if until <= self.clock():
                raise lp.LiquipediaError('Семидневный пилот завершён. Новый срок нужно согласовать отдельно.')
            db.execute("INSERT OR REPLACE INTO config VALUES('until',?)", (until,))
            db.execute("INSERT OR REPLACE INTO config VALUES('enabled',1)")

    def disable(self):
        with database(self.path) as db:
            db.execute("INSERT OR REPLACE INTO config VALUES('enabled',0)")

    def status(self):
        with database(self.path) as db:
            config = {r['key']: r['value'] for r in db.execute('SELECT * FROM config')}
            rows = [dict(r) for r in db.execute('SELECT * FROM watches ORDER BY id')]
            uncertain = db.execute("SELECT COUNT(*) FROM changes WHERE delivery='uncertain'").fetchone()[0]
        enabled = config.get('enabled', 0) and config.get('until', 0) > self.clock()
        end = (datetime.fromtimestamp(config['until'], timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M МСК')
               if config.get('until') else 'ещё не начат')
        lines = ['Liquipedia — мониторинг: ' + ('включён' if enabled else 'выключен'),
                 'Проверка каждые 12 часов; конец пилота: ' + end,
                 'Турниры проверяются через LiquipediaDB. Бюджет источника Apify: $0.25 на пилот.']
        with lp.database(lp.source(self.bot).path) as db:
            used = db.execute('SELECT COALESCE(SUM(micros),0) FROM spend').fetchone()[0]
        lines.append('Учтено/зарезервировано: $%.3f.' % (used / 1e6))
        for r in rows:
            lines.append('#%d · %s · %s' % (r['id'], 'активна' if r['active'] else 'удалена', r['url']))
            if r['active']:
                lines.append('  ' + (r['error'] or ('Базовая копия сохранена.' if r['baseline'] else 'Ожидает первой проверки.')))
        if uncertain:
            lines.append('Есть уведомления с неподтверждённой доставкой: /liquiwatch changes')
        return '\n'.join(lines)

    def tick(self):
        if not _tick_lock.acquire(blocking=False):
            return
        try:
            with database(self.path) as db:
                config = {r['key']: r['value'] for r in db.execute('SELECT * FROM config')}
                if not config.get('enabled') or config.get('until', 0) <= self.clock():
                    return
                watches = [dict(r) for r in db.execute('SELECT * FROM watches WHERE active=1 AND next_at<=? ORDER BY id', (self.clock(),))]
            for watch in watches:
                with database(self.path) as db:
                    db.execute('UPDATE watches SET next_at=? WHERE id=?', (self.clock() + INTERVAL, watch['id']))
                try:
                    record, fetched, stale = stats.get(self.bot, watch['url'], refresh=bool(watch['baseline']))
                    if stale:
                        raise lp.LiquipediaError('Обновление не удалось; прежняя базовая копия сохранена.')
                    if (record.get('standings') and record.get('standingsCoverage') != 'complete'
                            and (record.get('statisticsSource') != 'liquipedia-db' or record.get('expectedTeams'))):
                        raise lp.LiquipediaError('Получена неполная таблица мест; базовая копия сохранена.')
                    current = projection(record)
                    previous = json.loads(watch['baseline']) if watch['baseline'] else None
                    if previous and previous.get('source', 'public-api-rendered-tables') != current['source']:
                        previous = None
                    if previous and any(previous.get(key) and not current.get(key)
                                        for key in ('standings', 'results', 'finalSeries', 'apexLobby')):
                        raise lp.LiquipediaError('Прежняя таблица не получена при обновлении; базовая копия сохранена.')
                    content = None
                    differences = [k for k in LABELS if previous and previous.get(k) != current.get(k)]
                    if differences:
                        content = 'Liquipedia: изменена страница\n' + str(record.get('name') or record['pageTitle'])
                        for key in differences:
                            old = json.dumps(previous.get(key), ensure_ascii=False)[:650]
                            new = json.dumps(current.get(key), ensure_ascii=False)[:650]
                            content += '\n\n%s\nБыло: %s\nСтало: %s' % (LABELS[key], old, new)
                        content += ('\n\nИзменение wiki требует сверки: это не подтверждённый трансфер или новость.\n'
                                    + record['pageUrl'] + '\nLiquipedia / CC-BY-SA 3.0')
                    with database(self.path) as db:
                        db.execute('BEGIN IMMEDIATE')
                        # Do not commit a response to a watch removed while the network call ran.
                        active = db.execute('SELECT active FROM watches WHERE id=?', (watch['id'],)).fetchone()
                        config = {r['key']:r['value'] for r in db.execute('SELECT * FROM config')}
                        if (not active or not active['active'] or not config.get('enabled')
                                or config.get('until', 0) <= self.clock()):
                            continue
                        db.execute('UPDATE watches SET baseline=?,last_success=?,error=? WHERE id=?',
                                   (json.dumps(current, ensure_ascii=False), fetched, '', watch['id']))
                        event = db.execute('INSERT INTO changes(watch_id,at,content,delivery) VALUES(?,?,?,?)',
                                           (watch['id'], self.clock(), content, 'uncertain')).lastrowid if content else None
                    if event:
                        # Durable receipt before sending: an unknown response never causes duplicate alerts.
                        try:
                            delivered = self.bot.tg_send(self.bot.OWNER_CHAT_ID, content)
                            if delivered:
                                with database(self.path) as db:
                                    db.execute("UPDATE changes SET delivery='sent' WHERE id=?", (event,))
                        except Exception:
                            pass
                except Exception as error:
                    reason = str(error)[:400] if isinstance(error, lp.LiquipediaError) else 'Источник сейчас недоступен.'
                    with database(self.path) as db:
                        db.execute('UPDATE watches SET error=? WHERE id=?', (reason, watch['id']))
        finally:
            _tick_lock.release()

    def changes(self):
        with database(self.path) as db:
            rows = db.execute('SELECT content FROM changes ORDER BY id DESC LIMIT 5').fetchall()
        return '\n\n---\n\n'.join(r['content'] for r in rows) or 'Изменений после базовой проверки пока нет.'


def command(bot, argument, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    monitor = Monitor(bot)
    verb, _, tail = argument.strip().partition(' ')
    try:
        if verb == 'add':
            ident = monitor.add(tail.strip())
            bot.tg_send(chat_id, 'Страница #%d добавлена. /liquiwatch on — включить пилот.' % ident)
        elif verb == 'remove' and tail.strip().isdigit():
            with database(monitor.path) as db:
                db.execute('UPDATE watches SET active=0 WHERE id=?', (int(tail),))
            bot.tg_send(chat_id, 'Страница снята с наблюдения.')
        elif verb == 'on':
            monitor.enable()
            bot.tg_send(chat_id, monitor.status())
        elif verb == 'off':
            monitor.disable()
            bot.tg_send(chat_id, 'Мониторинг остановлен. История и кеш сохранены.')
        elif verb == 'changes':
            bot.tg_send(chat_id, monitor.changes())
        elif verb in ('', 'status', 'list'):
            bot.tg_send(chat_id, monitor.status() + '\n\n/liquiwatch add <ссылка>\n/liquiwatch remove <номер>\n'
                        '/liquiwatch on · off · changes')
        else:
            bot.tg_send(chat_id, 'Команды: /liquiwatch status, add <ссылка>, remove <номер>, on, off, changes.')
    except lp.LiquipediaError as error:
        bot.tg_send(chat_id, str(error))
