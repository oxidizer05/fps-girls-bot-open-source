"""Regression for the TikTok URL in the owner's /news screenshot."""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="tiktok_test_")
os.environ.setdefault("OPENAI_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fps_girls_bot as bot

url = "https://www.tiktok.com/@vilgss/video/7709166789627858208?is_from_webapp=1&sender_device=pc"
for link in (url, "https://vt.tiktok.com/AA1/", "https://www.tiktok.com/t/AA1/"):
    assert bot.TIKTOK_VIDEO_LINK.fullmatch(link)
for link in ("https://www.tiktok.com/@vilgss", "https://evil.com/tiktok.com/@a/video/1"):
    assert not bot.TIKTOK_VIDEO_LINK.fullmatch(link)

with patch.object(bot, "fetch_page_text", side_effect=AssertionError), \
     patch.object(bot, "download_tiktok_video") as download, \
     patch.object(bot, "tg_send") as send, patch.object(bot, "tg_api_multipart") as upload, \
     patch.object(bot, "ask_claude", return_value="Подводка.") as generate, patch.object(bot, "send_article_draft") as draft:
    upload.return_value = {"result": {"video": {"file_id": "telegram-file"}}}
    download.return_value = (b"clip", {"uploader": "vilgss", "uploader_id": "123", "description": "caption"})
    bot.run_link_news(url, 123)
    assert "caption" in generate.call_args.kwargs["extra_context"]
    item = draft.call_args.args[1]
    assert (item["body"], item["video"], item["source_url"]) == ("Подводка.", "telegram-file", url)
    generate.side_effect = RuntimeError()
    bot.run_link_news(url, 123)
    assert draft.call_args.args[1]["video"] == "telegram-file"
    assert not draft.call_args.args[1]["body"]
    assert upload.call_args.args[2]["video"][1] == b"clip"
    download.return_value = (b"clip", {})
    bot.run_link_news(url, 123)
    assert draft.call_args.args[1]["video"] == "telegram-file"

    upload.return_value = {}
    bot.run_link_news(url, 123)
    assert "Telegram" in send.call_args.args[1]
    download.side_effect = ValueError()
    bot.run_link_news(url, 123)
    assert "Не удалось скачать" in send.call_args.args[1]
    assert draft.call_count == 3 and generate.call_count == 2

# Existing drafts get the credit at render time, even after a rewrite.
original = url.split("?")[0]
stored = {"format": "article", "source_url": url, "video": "FILE", "body": "Описание.",
          "title": "TikTok · @vilgss", "photo": "COVER", "hide_title": False}
with patch.object(bot, "tg_api", return_value={"ok": True, "result": {"message_id": 77}}) as api:
    with patch.object(bot, "draft_format", return_value="rich"):
        assert bot._render_existing_draft(1, stored, 123)[0] == 77
    blocks = api.call_args.kwargs["rich_message"]["blocks"]
    assert blocks[1]["type"] == "video"
    credit = blocks[1]["caption"]["text"]
    assert any(isinstance(n, dict) and n.get("url") == original for n in credit)
    assert any("комментарий" in n for n in credit if isinstance(n, str))
    assert any(b.get("type") == "paragraph" and "Описание." in b["text"] for b in blocks[2:])
    api.reset_mock()
    with patch.object(bot, "draft_format", return_value="editable"):
        assert bot._render_existing_draft(1, stored, 123)[0] == 77
    video_call = next(c for c in api.call_args_list if c.args == ("sendVideo",))
    assert original in video_call.kwargs["caption"] and video_call.kwargs["parse_mode"] == "HTML"
    assert api.call_args.args == ("sendMessage",)
    api.reset_mock()
    bot._send_media_fallback(123, bot._article_images("", "FILE", url))
    assert api.call_args.kwargs["caption"] == video_call.kwargs["caption"]
assert "caption" not in bot._article_images("", "FILE", "https://x.com/a/status/1")[0]

with patch.object(bot, "CHANNEL_ID", -100123), patch.object(bot, "claim_draft", return_value=(stored, "")), \
     patch.object(bot, "tg_api", return_value={"ok": True, "result": {"message_id": 42}}) as api, \
     patch.object(bot, "_draft_photo_url", return_value=""), patch.object(bot, "_remember_own_posts"), \
     patch.object(bot, "update_draft"), patch.object(bot, "archive_editorial_draft"), \
     patch.object(bot, "remember_story"), patch.object(bot, "_update_stats"), \
     patch.object(bot, "_close_control"), patch.object(bot, "tg_send"), patch.object(bot, "_run_crosspost"):
    bot.publish_draft(1, 123)
    public = next(c.kwargs for c in api.call_args_list if c.args == ("sendRichMessage",))
    assert public["chat_id"] == -100123 and public["rich_message"]["blocks"] == blocks

# Legacy TikTok drafts default to no header. An explicit choice restores a neutral title.
legacy = {k: v for k, v in stored.items() if k != "hide_title"}
assert bot._draft_title(legacy) == ""
assert bot._draft_title({**legacy, "hide_title": False}) == "Видео из TikTok"
assert "TikTok · @vilgss" not in bot.article_flat_text(legacy)
buttons = bot.draft_keyboard(1, legacy)["inline_keyboard"]
assert any(b.get("callback_data") == "headon:1" for row in buttons for b in row)
with patch.object(bot, "tg_api", return_value={"ok": True, "result": {"message_id": 78}}) as api, \
     patch.object(bot, "draft_format", return_value="rich"):
    bot._render_existing_draft(1, legacy, 123)
    payload = api.call_args.kwargs["rich_message"]["blocks"]
    assert payload[0]["type"] == "video"
    assert all(b["type"] != "heading" for b in payload)
