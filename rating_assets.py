"""Durable English rating PNG, bound to the exact Russian draft and photo."""
import hashlib
import json
from pathlib import Path
import re


def _stamp(source, photo):
    value = [(source.get(k) or '').strip() for k in ('title', 'body')]
    return hashlib.sha256(json.dumps(value + [photo], ensure_ascii=False).encode()).hexdigest()


def bind(data_dir, item, english_png):
    if not item.get('photo'):
        return None
    if not english_png.startswith(b'\x89PNG\r\n\x1a\n') or len(english_png) > 12_000_000:
        raise ValueError('Invalid English rating PNG')
    digest = hashlib.sha256(english_png).hexdigest()
    folder = Path(data_dir) / 'rating_cards'
    folder.mkdir(parents=True, exist_ok=True)
    # Content-addressed: different weeks cannot overwrite each other's images.
    (folder / (digest + '.en.png')).write_bytes(english_png)
    return {'version': 1, 'photo_ru': item['photo'], 'english_sha256': digest,
            'content_hash': _stamp(item, item['photo'])}


def bound(draft, source=None):
    entry = draft.get('rating_card') or {}
    return bool(isinstance(entry, dict) and entry.get('version') == 1
                and draft.get('cover_origin') == 'rating_template' and draft.get('photo')
                and entry.get('photo_ru') == draft['photo']
                and re.fullmatch(r'[0-9a-f]{64}', str(entry.get('english_sha256') or ''))
                and entry.get('content_hash') == _stamp(draft, draft['photo'])
                and entry['content_hash'] == _stamp(source if source is not None else draft, draft['photo']))


def image_bytes(data_dir, draft, source=None):
    if not bound(draft, source):
        return None
    digest = draft['rating_card']['english_sha256']
    path = Path(data_dir) / 'rating_cards' / (digest + '.en.png')
    try:
        if path.stat().st_size > 12_000_000:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != digest:
        return None
    return data
