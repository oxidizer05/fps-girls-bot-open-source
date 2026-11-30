"""Regression tests for event duplicates across URLs, restarts and channel posts."""
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='story_history_test_')
os.environ.setdefault('BOT_TOKEN', 'test:token')
os.environ.setdefault('OPENAI_API_KEY', 'test')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import news_history as history
import fps_girls_bot as bot

body = ('Команда Aurora выиграла финал кубка по CS2 со счётом 2:1. '
        'В решающей серии команда победила на двух картах и получила место в следующем этапе турнира.')
a = history.record('Aurora выиграла кубок', body, 'https://x.com/a/status/1')
b = {'title': 'Итоги финала', 'body': body, 'source_url': 'https://news.example/final'}
assert history.duplicate(b, [a]), 'копия с другим заголовком и URL'
assert history.duplicate({**b, 'body': body.replace('получила', 'заработала')}, [a])
assert not history.duplicate({**b, 'body': body.replace('2:1', '2:0')}, [a]), 'новый счёт'
assert not history.duplicate({**b, 'body': body.replace('выиграла', 'не выиграла')}, [a]), 'отрицание меняет факт'
assert not history.duplicate({'title': a['title'], 'body': 'Aurora открыла набор в команду.'}, [a])
now = datetime.now(timezone.utc)
old = history.record('Old', 'Old', stamp=(now-timedelta(days=181)).isoformat())
assert history.add([old], a) == [a]
assert history.add([a], a) == [a], 'одна запись после рестарта'

# All article creation passes through the guard, before paid cover calls.
bot.tg_send = lambda *a, **kw: None
with patch.object(bot, '_send_article_draft', side_effect=lambda chat, item: bot.add_draft(
        item['title'], item['body'], format='article', source_url=item['source_url'])) as send:
 first = bot.send_article_draft(1, dict(title=a['title'], body=body, source_url=a['source_url']))
 assert first
 assert bot.send_article_draft(1, b) is None
 assert send.call_count == 1
 bot.forget_seen()
 assert bot.send_article_draft(1, b) is None, '/forget не стирает опубликованные события'
 assert history.duplicate(b, bot._load_json(bot.NEWS_HISTORY_PATH, [])), 'память на диске'
 # Own authored posts still use the chosen unchanged workflow.
 assert bot.send_article_draft(1, {**b, 'own': True})

# Concurrent source searches cannot both create the same new article.
c = dict(title='Регистрация на другой кубок', body='Набор открыт до 25 декабря.', source_url='https://cup.example/new')
with patch.object(bot, '_send_article_draft', side_effect=lambda chat, item: bot.add_draft(
        item['title'], item['body'], format='article', source_url=item['source_url'])) as send:
 with ThreadPoolExecutor(max_workers=2) as pool:
  results = list(pool.map(lambda _: bot.send_article_draft(1, c), range(2)))
 assert sum(x is not None for x in results) == 1
 assert send.call_count == 1

# A manually published post contributes full content and hidden source URLs.
post = {'message_id': 12345, 'chat': {'id': bot.CHANNEL_ID}, 'date': int(now.timestamp()),
        'text': 'Новый состав команды Orion\nNova присоединилась к составу.',
        'entities': [{'type': 'text_link', 'offset': 0, 'length': 5, 'url': 'https://orion.example/roster'}]}
bot.remember_post(post)
assert any('Nova' in r['body'] for r in bot.story_history())
assert bot.is_seen('https://orion.example/roster')

# The existing model call receives semantic history; no second call on []
# that could turn an intentional empty answer back into duplicate drafts.
with patch.object(bot, 'ask_claude', return_value='[]') as ask:
 assert bot.ask_claude_articles('Новый пересказ той же победы') == []
 assert 'Aurora' in ask.call_args.args[0] and history.POLICY in ask.call_args.args[0]
with patch.object(bot, '_news_context', return_value=('есть данные', 'CS2')), \
     patch.object(bot, 'ask_claude_articles', return_value=[]), \
     patch.object(bot, '_news_digest') as fallback:
 assert not bot.handle_news_articles()[0]
 fallback.assert_not_called()
# Structured classifier: a paraphrase from a different source is blocked;
# substantive updates pass; broken checks cannot create drafts or pay for covers.
from types import SimpleNamespace as NS
paraphrase = dict(title='Трофей у Aurora', body='Финал завершился победой Aurora над соперницами.',
                  source_url='https://other.example/trophy', _check_story=True)
def reply(value):
 return NS(status='completed', output=[], output_text=value)
with patch.object(bot.ai_provider, 'generate', return_value=reply('{"duplicate_of": 1}')) as classify:
 assert bot.semantic_story_duplicate(paraphrase, [a]) == a
 payload = __import__('json').loads(classify.call_args.kwargs['input'])
 assert payload['candidate']['body'] == paraphrase['body']
 assert payload['history'][0]['body'] == body
with patch.object(bot.ai_provider, 'generate', return_value=reply('{"duplicate_of": 0}')):
 assert bot.semantic_story_duplicate(paraphrase, [a]) is None
for invalid in ['{"duplicate_of": 999}', '{"duplicate_of": true}', 'broken']:
 with patch.object(bot.ai_provider, 'generate', return_value=reply(invalid)), \
      patch.object(bot, '_send_article_draft') as deliver:
  try:
   bot.send_article_draft(1, paraphrase)
   raise AssertionError('invalid duplicate check accepted')
  except bot.ai_provider.ModelOutputError:
   pass
  deliver.assert_not_called()
with patch.object(bot.ai_provider, 'generate', return_value=reply('{"duplicate_of": 1}')), \
     patch.object(bot, '_send_article_draft') as deliver:
 assert bot.send_article_draft(1, paraphrase) is None
 deliver.assert_not_called()
print('ТЕСТ ПРОЙДЕН')
