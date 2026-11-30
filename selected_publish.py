"""Owner-approved VK/Discord sends with durable no-duplicate claims."""
from contextlib import closing
import hashlib
import json
import re
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

import distribution
import reddit_post
from social_api import SocialAPIError


class PublicationNotSent(SocialAPIError):
    """The wall publication was never attempted and a new approval is safe."""


def media(bot, d, platform):
    value = d.get('photo') if platform == 'vk' else distribution.image_id(bot, d, platform)
    return [value] if value else []


def videos(d):
    """Keep durable Telegram file IDs or source URLs, never resolved bot URLs."""
    refs = [d.get('video')] + [clip.get('ref') for clip in d.get('video_clips') or []]
    return list(dict.fromkeys(ref.strip() for ref in refs if isinstance(ref, str) and ref.strip()))


def vk_calendar_files(draft, originals):
    variants = draft.get("vk_compressed_videos") or {}
    return [variants.get(ref, ref) for ref in originals]


def publish(bot, platform, did, text, source_stamp, *, image_ids=None, video_ids=(), video_files=None, source_reader=None,
            before_publish=None):
    if platform not in ('vk', 'discord'):
        raise SocialAPIError('Неизвестная площадка.')
    if platform == 'discord' and re.search(r'[\u0400-\u04ff]', re.sub(r'https?://\S+', '', text)):
        raise SocialAPIError('Discord публикуется только на английском. Подготовь новую адаптацию.')
    d = bot.get_draft(did) or {}
    read_source = source_reader or bot._single_social_source
    video_ids = list(video_ids)
    if video_ids and (platform != 'vk' or len(video_ids) > 3 or video_ids != videos(d)):
        raise PublicationNotSent('Видео изменилось или выбран неподдерживаемый набор. Повтори /vkpost.')
    if video_files is not None and (platform != 'vk' or not video_ids or video_files != vk_calendar_files(d, video_ids)):
        raise PublicationNotSent('Версия видео для VK изменилась. Обнови предпросмотр.')
    image_ids = media(bot, d, platform) if image_ids is None else image_ids
    attachments = video_ids if video_files is None else video_files
    fingerprint = hashlib.sha256(json.dumps([text, source_stamp, image_ids, attachments], ensure_ascii=False).encode()).hexdigest()
    path = Path(bot.DATA_DIR) / 'selected_publications.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS sends (platform TEXT, did INTEGER, fingerprint TEXT, state TEXT, receipt TEXT, PRIMARY KEY(platform,did))')
        if 'sent_at' not in {r[1] for r in db.execute('PRAGMA table_info(sends)')}:
            db.execute('ALTER TABLE sends ADD COLUMN sent_at TEXT')
        old = db.execute('SELECT state,receipt FROM sends WHERE platform=? AND did=?', (platform, did)).fetchone()
        if old:
            if old[0] == 'sent':
                return old[1]
            raise SocialAPIError('Результат прошлой отправки не подтверждён. Повтор заблокирован, чтобы не создать дубль; сначала проверь площадку.')
        if reddit_post.source_hash(read_source(d)) != source_stamp:
            raise SocialAPIError('Текст, язык или картинка изменились. Подготовь новый предпросмотр.')
        if platform == 'discord' and not bot.os.environ.get('DISCORD_WEBHOOK_URL'):
            raise SocialAPIError('Не задан DISCORD_WEBHOOK_URL.')
        if platform == 'vk' and not all(bot.os.environ.get(k) for k in ('VK_TOKEN', 'VK_GROUP_ID')):
            raise SocialAPIError('Для VK нужны VK_TOKEN и VK_GROUP_ID.')
        db.execute('INSERT INTO sends (platform,did,fingerprint,state,receipt) VALUES (?,?,?,?,NULL)', (platform, did, fingerprint, 'pending'))
    result = None
    try:
        urls = [p if p.startswith(('https:', 'http:')) else bot.tg_file_url(p) for p in image_ids]
        if source_reader and not all(urls):
            raise PublicationNotSent('Не удалось получить выбранную картинку. Проверь черновик заново.')
        video_urls = [v if v.startswith(('https://', 'http://')) else bot.tg_file_url(v) for v in attachments]
        if not all(video_urls):
            raise PublicationNotSent('Не удалось получить видео из Telegram. Пост не отправлен. Проверь доступность файла и повтори /vkpost.')
        if (video_ids or source_reader) and reddit_post.source_hash(read_source(bot.get_draft(did) or {})) != source_stamp:
            raise PublicationNotSent('Новость изменилась при получении вложений. Проверь черновик заново.')
        sender = bot.crosspost.send_to_discord if platform == 'discord' else bot.crosspost.send_to_vk
        if video_ids or source_reader or before_publish:
            def still_current():
                fresh = bot.get_draft(did) or {}
                if (reddit_post.source_hash(read_source(fresh)) != source_stamp
                        or (video_ids and videos(fresh) != video_ids)
                        or (video_files is not None and vk_calendar_files(fresh, video_ids) != video_files)
                        or (fresh.get('social_posts') or {}).get(platform) != (d.get('social_posts') or {}).get(platform)):
                    raise PublicationNotSent('Новость изменилась во время подготовки отправки. Проверь черновик заново.')
                if before_publish:
                    before_publish()
            strict = {'require_photos': True} if source_reader and image_ids else {}
            media_options = {'video_urls': video_urls, 'require_video': bool(video_ids)} if platform == 'vk' else {}
            result = sender(text, [u for u in urls if u], before_publish=still_current, **media_options, **strict)
        else:
            result = sender(text, [u for u in urls if u])
        identifier = (result or {}).get('message_id' if platform == 'discord' else 'post_id')
        if not (result or {}).get('ok') or not identifier:
            if video_ids and (result or {}).get('publication_attempted') is False:
                raise PublicationNotSent('VK не загрузил видео или временно недоступен. Пост не отправлен. Повтори /vkpost после устранения ошибки.')
            if source_reader and (result or {}).get('publication_attempted') is False:
                label = 'VK' if platform == 'vk' else 'Discord'
                raise PublicationNotSent(f'Отправка в {label} остановилась на подготовке. Проверь черновик заново.')
            if source_reader and platform == 'discord' and (result or {}).get('rejected'):
                raise PublicationNotSent('Discord отклонил отправку. Проверь доступ или выбранное вложение.')
            raise SocialAPIError('Нет надёжного подтверждения отправки. Проверь площадку; повтор заблокирован.')
        receipt = (f'Сообщение Discord: {identifier}' if platform == 'discord' else
                   f'https://vk.com/wall-{bot.os.environ["VK_GROUP_ID"].lstrip("-")}_{identifier}')
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            db.execute("UPDATE sends SET state='sent',receipt=?,sent_at=? WHERE platform=? AND did=?",
                       (receipt, datetime.now(timezone.utc).isoformat(), platform, did))
    except PublicationNotSent:
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            db.execute("DELETE FROM sends WHERE platform=? AND did=? AND state='pending'", (platform, did))
        raise
    except Exception:
        with closing(sqlite3.connect(path, timeout=15)) as db, db:
            db.execute("UPDATE sends SET state='uncertain' WHERE platform=? AND did=?", (platform, did))
        raise SocialAPIError('Публикация не подтверждена. Проверь площадку; повтор заблокирован во избежание дубля.') from None
    # Preserve existing copies and text edits; never replace the whole cross-map row.
    pub = d.get('published') or {}
    ids = pub.get('message_ids') or []
    if ids:
        key = str(int(ids[0]))
        with bot._drafts_lock:
            mapping = bot.load_crossmap()
            entry = mapping.setdefault(key, {'tg_ids': ids, 'text_tg_id': ids[0], 'draft_id': did, 'markdown': True})
            if platform == 'discord':
                entry['discord_message_id'] = identifier
            else:
                entry.update(vk_post_id=identifier, vk_attachments=result.get('attachments') or [])
            bot._save_json(bot.CROSSMAP_PATH, mapping)
        bot._refresh_control(did)
    return receipt
