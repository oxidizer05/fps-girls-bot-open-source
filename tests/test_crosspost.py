"""Тесты кросспостинга: гиперссылки Telegram и честный отчёт об отправке.

Сеть не используется: проверяются преобразование текста и контракт
возвращаемых значений, когда Discord и VK не настроены.
Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_crosspost.py
"""
import os
import sys

for var in ("DISCORD_WEBHOOK_URL", "VK_TOKEN", "VK_GROUP_ID"):
    os.environ.pop(var, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crosspost import apply_text_links, crosspost  # noqa: E402


def u16(s):
    """Смещения entities Telegram считаются в UTF-16 (эмодзи = 2 единицы)."""
    return len(s.encode("utf-16-le")) // 2


text = "🔥 Турнир тут, а расписание здесь! #News"
entities = [
    {"type": "text_link", "offset": u16("🔥 Турнир "), "length": u16("тут"),
     "url": "https://a.gg/t"},
    {"type": "text_link", "offset": u16("🔥 Турнир тут, а расписание "),
     "length": u16("здесь"), "url": "https://b.gg/s"},
    {"type": "hashtag", "offset": u16("🔥 Турнир тут, а расписание здесь! "),
     "length": 5},
]

md = apply_text_links(text, entities, "markdown")
pl = apply_text_links(text, entities, "plain")
assert md == ("🔥 Турнир [тут](https://a.gg/t), а расписание "
              "[здесь](https://b.gg/s)! #News"), md
assert pl == ("🔥 Турнир тут (https://a.gg/t), а расписание "
              "здесь (https://b.gg/s)! #News"), pl
assert apply_text_links(text, [], "markdown") == text
assert apply_text_links("", entities, "plain") == ""

# перекрывающиеся entities не должны ломать текст
overlap = [
    {"type": "text_link", "offset": 0, "length": u16("🔥 Турнир"), "url": "https://x/1"},
    {"type": "text_link", "offset": 1, "length": 3, "url": "https://x/2"},
]
assert apply_text_links(text, overlap, "markdown").endswith("#News")

# отчёт: без настроек оба сервиса «пропущены» (None), а не «успех»
res = crosspost("текст поста")
assert set(res) == {"discord", "vk"}, res
for name in ("discord", "vk"):
    assert res[name]["ok"] is None and res[name]["why"], (name, res[name])

# #nocross отменяет кросспостинг целиком
res2 = crosspost("не дублировать #nocross")
assert res2["discord"]["ok"] is None and res2["vk"]["ok"] is None
assert res2["discord"]["why"] == "#nocross"

# правка без настроенных сервисов тоже не притворяется успехом
from crosspost import edit_in_discord, edit_in_vk  # noqa: E402
assert edit_in_discord("123", "текст")["ok"] is None
assert edit_in_vk(77, "текст")["ok"] is None

# ── Discord без превью ссылок (27.10.2026) ───────────────────────────────────
# под постом висела карточка «Telegram / FPS Girls Channel» от ссылки на канал
import json as _json  # noqa: E402
import crosspost as _cp  # noqa: E402


class _R:
    status_code = 200

    def json(self):
        return {"id": "777"}


_calls = []
_real_post, _real_patch, _real_dl = _cp.requests.post, _cp.requests.patch, _cp._download
_cp.requests.post = lambda url, **kw: _calls.append(("post", kw)) or _R()
_cp.requests.patch = lambda url, **kw: _calls.append(("patch", kw)) or _R()
_cp._download = lambda url, timeout=20: b"\xff\xd8jpeg"
os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.com/api/webhooks/1/abc"
assert _cp.send_to_discord("Text https://t.me/fpsgirls/5022")["ok"] is True
assert _calls[-1][1]["json"]["flags"] == 4, _calls[-1]
assert _cp.send_to_discord("With a photo", ["https://cdn/p.jpg"])["ok"] is True
assert _json.loads(_calls[-1][1]["data"]["payload_json"])["flags"] == 4, _calls[-1]
assert _cp.edit_in_discord("777", "Edited text")["ok"] is True
assert _calls[-1][0] == "patch" and _calls[-1][1]["json"]["flags"] == 4, _calls[-1]
_cp.requests.post, _cp.requests.patch, _cp._download = _real_post, _real_patch, _real_dl
del os.environ["DISCORD_WEBHOOK_URL"]
print("✓ Discord: превью ссылок выключены (SUPPRESS_EMBEDS) — при отправке, с файлами и при правке")

print("ТЕСТ ПРОЙДЕН")
