"""Owner-facing social previews and scheduling for the Mini App."""

from datetime import datetime
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic
from urllib.parse import unquote, urlsplit

import facebook_clip_media
import manual_publication_plan
import network_plan
import reddit_post
import selected_publish
import social_post
import threads_plan
import vk_plan
from social_api import Rejected, SocialAPI, SocialAPIError


MAX_PREVIEW_BYTES = 20_000_000
MAX_UPLOAD_BYTES = 256_000_000
FILE_ID = re.compile(r"[A-Za-z0-9_-]{8,512}={0,2}")
_BLOCKING_STATES = ("queued", "sending", "sent", "uncertain", "partial", "paused", "manual_due", "manual_done")
PLATFORMS = ("vk", "threads", *network_plan.PLATFORMS, *manual_publication_plan.PLATFORMS)


def _external_media(ref, bot_token):
    if not ref.startswith("https://") or (bot_token and bot_token in unquote(ref)):
        return None
    try:
        url = reddit_post.source_url(ref)
    except reddit_post.RedditPostError:
        return None
    return url if urlsplit(url).hostname.rstrip(".") != "api.telegram.org" else None


def _media_type(content, kind):
    if kind == "image":
        if content.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if content.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if content[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
        if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
            return "image/webp"
    elif content[4:8] == b"ftyp":
        return "video/mp4"
    elif content.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    raise SocialAPIError("Формат вложения не подошёл для предпросмотра.")


class SocialCalendar:
    def __init__(self, bot, platform):
        self.bot = bot
        self.platform = platform
        self.label = "Reddit" if platform == "reddit" else social_post.PLATFORMS[platform]
        self.manual = platform in manual_publication_plan.PLATFORMS
        self._lock = Lock()
        self._upload_lock = Lock()
        self._preparing = None
        self._failure = None
        self._connection = None

    def _facebook_connection(self):
        with self._lock:
            cached = self._connection
        if cached and monotonic() - cached[0] < 60:
            return cached[1]
        api = SocialAPI(self.bot.DATA_DIR)
        try:
            api._configured("facebook")
            api._identity("facebook")
            status = {"available": True}
        except Rejected:
            status = {"available": False, "message": "Facebook отклонил доступ к странице. Нужно проверить или обновить токен в Railway."}
        except SocialAPIError:
            status = {"available": False, "message": "Доступ к странице Facebook не подтверждён. Попробуй позже."}
        with self._lock:
            self._connection = (monotonic(), status)
        return status

    def _draft(self, did):
        draft = self.bot.get_draft(did) or {}
        if self.platform == "vk":
            source = self.bot._vk_draft_source(draft)
        elif self.platform == "threads":
            source = self.bot._threads_draft_source(draft)
        else:
            source = self.bot._network_draft_source(draft, self.platform)
        return draft, source

    def _job(self, did):
        if self.platform == "threads":
            return threads_plan.entry(self.bot, did)
        if self.manual:
            return manual_publication_plan.entry(self.bot, self.platform, did)
        if self.platform in network_plan.PLATFORMS:
            return network_plan.entry(self.bot, self.platform, did)
        entry = vk_plan.entry(self.bot, did)
        delivery = vk_plan.delivery_state(self.bot, did)
        if delivery:
            status = {"sent": "sent", "pending": "sending"}.get(delivery, "uncertain")
        elif entry and entry["state"] != "cancelled":
            status = entry["state"]
        else:
            return None
        return {"status": status, "scheduled_at": entry["due"] if entry else None}

    def _snapshot(self, did, draft, source, mode):
        if self.platform == "threads":
            if mode == "video":
                return threads_plan.video_discussion_preview(self.bot, did)[3]
            if mode != "text":
                raise SocialAPIError("Выбери формат обсуждения Threads.")
            alternative = self._discussion(did, draft)
            return alternative if alternative else threads_plan.draft_preview(self.bot, did)[3]
        if self.manual:
            return manual_publication_plan.draft_preview(self.bot, self.platform, did, mode)[3]
        if self.platform in network_plan.PLATFORMS:
            return network_plan.draft_preview(self.bot, self.platform, did, mode)[3]
        saved = (draft.get("social_posts") or {}).get("vk") or {}
        stamp = reddit_post.source_hash(source)
        if not saved.get("from_draft") or saved.get("source_hash") != stamp:
            raise SocialAPIError("Версия VK изменилась. Обнови предпросмотр.")
        item = vk_plan.snapshot(self.bot, did, stamp[:16], mode)
        if mode == "video":
            files = selected_publish.vk_calendar_files(draft, item["videos"])
            if files != item["videos"]:
                item["video_files"] = files
        return item

    def _choice(self, mode, item, label):
        refs = item["images"] if mode == "image" else item.get("video_files", item["videos"]) if mode == "video" else ()
        media = []
        for index, ref in enumerate(refs):
            url = _external_media(ref, self.bot.BOT_TOKEN)
            if not url and not FILE_ID.fullmatch(ref):
                return None
            entry = {"kind": mode, "index": index}
            if url:
                entry["url"] = url
            media.append(entry)
        return {"mode": mode, "label": label, "approval": reddit_post.source_hash(item), "media": media}

    def _discussion(self, did, draft):
        if draft.get("threads_discussion_alt"):
            try:
                return threads_plan.discussion_preview(self.bot, did)[3]
            except (SocialAPIError, social_post.SocialPostError):
                pass
        return None

    def detail(self, did, *, open_repost=False):
        draft, source = self._draft(did)
        telegram_at = self.bot.scheduled_at(draft)
        job = self._job(did)
        result = {"draft_id": did, "title": source["title"], "telegram_at": telegram_at.isoformat() if telegram_at else None,
                  "job": job, "state": "unprepared", "preview": None}
        if self.manual:
            result["manual"] = True
            material = manual_publication_plan.delivered_material(self.bot, self.platform, did)
            if material:
                mode = material.get("mode") or ("image" if material.get("images") else "text")
                return self._manual_detail(result, material, [self._choice(mode, material, "Готовые материалы")])
        if self.platform == "x":
            try:
                result["budget"] = network_plan.budget(self.bot)
            except SocialAPIError as exc:
                result["budget"] = {"available": False, "message": str(exc)}
        if self.platform == "facebook":
            result["connection"] = self._facebook_connection()
            if (job or {}).get("previous_url"):
                result["previous_url"] = job["previous_url"]
            repost = network_plan.facebook_repost_preview(self.bot, did)
            if repost and (choice := self._choice("video", repost, "Видео и текст")):
                result.update(can_repost=True, previous_url=repost["repost_of"])
                if open_repost:
                    return {**result, "state": "ready", "repost_preview": True,
                            "preview": {"text": repost["text"], "choices": [choice]}}
                return result
            if open_repost:
                raise SocialAPIError("Перезалив доступен для текстовой публикации с сохранённым клипом.")
        if job and job["status"] in _BLOCKING_STATES:
            return result
        with self._lock:
            if self._preparing == did:
                return {**result, "state": "preparing"}
            failure = self._failure
        if self.platform == "threads" and (alternative := self._discussion(did, draft)):
            choices = [self._choice("text", alternative, "Текстовый пост с опросом")]
            try:
                video = threads_plan.video_discussion_preview(self.bot, did)[3]
            except (SocialAPIError, social_post.SocialPostError):
                video = None
            if video and (choice := self._choice("video", video, "Видео и опрос первым ответом")):
                choices.insert(0, {**choice, "video_caption": video["video_caption"],
                                   "poll_text": video["poll_text"]})
            return {**result, "state": "ready", "preview": {
                "text": alternative["text"], "poll_options": alternative["poll_options"],
                "editorial_note": draft["threads_discussion_alt"]["skip_reason"],
                "needs_telegram": alternative["awaits_telegram_url"] and not draft.get("published"),
                "choices": choices,
            }}
        saved = (draft.get("social_posts") or {}).get(self.platform) or {}
        current = social_post.cache_matches(saved, self.platform, reddit_post.source_hash(source), from_draft=True)
        clip_review = self.bot.facebook_clip_review(draft, source) if self.platform == "facebook" else None
        clip_post_ready = clip_review and current and saved.get("clip_revision") == clip_review["revision"]
        if clip_review and not clip_post_ready:
            clip = {key: clip_review[key] for key in ("revision", "facts")}
            if url := facebook_clip_media.public_preview_url(draft):
                clip["video_url"] = url
            message = clip_review["skip_reason"]
            if failure and failure[0] == did:
                message += "\n\n" + failure[1]
            return {**result, "state": "clip_review", "message": message, "clip_review": clip}
        if self.manual:
            if self.platform == "instagram" and saved.get("source_hash") == reddit_post.source_hash(source):
                prepared = social_post.validate(saved.get("prepared"), self.platform, source)
                if prepared["decision"] == "skip":
                    return {**result, "state": "skipped", "message": prepared["reason"]}
            try:
                item = self._snapshot(did, draft, source, "text")
            except (reddit_post.RedditPostError, social_post.SocialPostError, SocialAPIError):
                if failure and failure[0] == did:
                    return {**result, "state": "error", "message": failure[1]}
                return result
            choices = [self._choice("text", item, "Текст и материалы")]
            if manual_publication_plan.approved_image(self.bot, draft, self.platform):
                image = self._snapshot(did, draft, source, "image")
                choices.insert(0, self._choice("image", image, "С проверенной картинкой"))
            return self._manual_detail(result, item, choices)
        if not current:
            if failure and failure[0] == did:
                return {**result, "state": "error", "message": failure[1]}
            return result
        prepared = social_post.validate(saved["prepared"], self.platform, source)
        if prepared["decision"] == "skip":
            skip = {**result, "state": "skipped", "message": prepared["reason"]}
            if self.platform == "threads":
                skip["can_prepare_discussion"] = True
            if self.platform == "facebook" and facebook_clip_media.video_ref(draft):
                skip["can_prepare_clip_review"] = True
            if failure and failure[0] == did:
                skip["message"] = prepared["reason"] + "\n\n" + failure[1]
            return skip
        text = social_post.publishable_text(prepared, self.platform, source)
        modes = []
        if self.platform == "vk":
            video = selected_publish.videos(draft)
            if video and len(video) <= 3 and not any(ref.startswith("attach://") for ref in video):
                modes.append(("video", "Видео и текст"))
            if selected_publish.media(self.bot, draft, "vk"):
                modes.append(("image", "Картинка и текст"))
        if self.platform == "discord" and network_plan.preview_images(self.bot, self.platform, draft):
            modes.append(("image", "Картинка и текст"))
        if self.platform == "facebook":
            if facebook_clip_media.video_ref(draft):
                modes.append(("video", "Видео и текст"))
            elif saved.get("clip_revision"):
                return {**result, "state": "error", "message": "Клип недоступен. Восстанови видео в исходной новости."}
        if self.platform != "facebook" or not saved.get("clip_revision"):
            modes.append(("text", "Только текст"))
        choices = []
        for mode, label in modes:
            choice = self._choice(mode, self._snapshot(did, draft, source, mode), label)
            if choice:
                choices.append(choice)
        needs_telegram = source["awaits_telegram_url"] and not draft.get("published")
        preview = {"text": text, "reason": prepared["reason"], "needs_telegram": needs_telegram, "choices": choices}
        if clip_post_ready:
            preview["editorial_note"] = clip_review["skip_reason"]
        return {**result, "state": "ready", "preview": preview}

    def _manual_detail(self, result, item, choices):
        return {**result, "state": "ready", "target_url": item["target_url"],
                "preview": {"text": item["text"], "notes": item.get("notes", ""),
                            "needs_telegram": bool(item.get("awaits_telegram_url")),
                            "choices": [choice for choice in choices if choice]}}

    def _prepare(self, did, action, args):
        message = None
        try:
            if action == "prepare_discussion":
                self.bot.prepare_threads_calendar_discussion(did)
            elif action == "prepare_clip_review":
                self.bot.prepare_facebook_clip_review(did)
            elif action == "confirm_clip_facts":
                self.bot.prepare_facebook_clip_post(did, *args)
            elif self.platform == "vk":
                self.bot.prepare_vk_calendar_post(did)
            elif self.platform == "threads":
                self.bot.prepare_threads_calendar_post(did)
            else:
                self.bot._prepare_calendar_post(did, self.platform)
        except (SocialAPIError, social_post.SocialPostError, reddit_post.RedditPostError) as exc:
            message = str(exc)
        except Exception as exc:
            print(f"  ⚠️ Не удалось подготовить {self.label} в календаре: {type(exc).__name__}")
            message = f"Не удалось подготовить версию {self.label}. Попробуй ещё раз."
        finally:
            with self._lock:
                self._preparing = None
                self._failure = (did, message) if message else None

    def prepare(self, did, *, discussion=False):
        detail = self.detail(did)
        if discussion:
            if detail["state"] == "preparing" or (detail.get("preview") or {}).get("poll_options"):
                return detail
            if not detail.get("can_prepare_discussion"):
                raise SocialAPIError("Дискуссия доступна после рекомендации пропустить пост в Threads.")
        elif detail["state"] in ("ready", "skipped", "preparing", "clip_review") or (
                detail["job"] and detail["job"]["status"] in _BLOCKING_STATES):
            return detail
        return self._start_prepare(did, detail, "prepare_discussion" if discussion else "prepare")

    def prepare_clip_review(self, did):
        detail = self.detail(did)
        if detail["state"] in ("preparing", "clip_review"):
            return detail
        if not detail.get("can_prepare_clip_review"):
            raise SocialAPIError("Проверка клипа доступна после рекомендации пропустить пост с видео.")
        return self._start_prepare(did, detail, "prepare_clip_review")

    def confirm_clip_facts(self, did, revision, fact_ids):
        detail = self.detail(did)
        if detail["state"] == "preparing":
            return detail
        review = detail.get("clip_review") or {}
        if detail["state"] != "clip_review" or review.get("revision") != revision:
            raise SocialAPIError("Наблюдения изменились. Открой карточку заново.")
        if not set(fact_ids) <= {fact["id"] for fact in review["facts"]}:
            raise SocialAPIError("Отметь верные детали из текущего списка.")
        return self._start_prepare(did, detail, "confirm_clip_facts", revision, fact_ids)

    def _start_prepare(self, did, detail, action, *args):
        with self._lock:
            if self._preparing is not None:
                if self._preparing != did:
                    raise SocialAPIError(f"Другая новость ещё готовится для {self.label}. Попробуй позже.")
            else:
                self._preparing = did
                self._failure = None
                Thread(target=self._prepare, args=(did, action, args), name=f"{self.platform}-calendar-preview", daemon=True).start()
        return {**detail, "state": "preparing", "message": None}

    def _approved(self, did, mode, approval):
        draft, source = self._draft(did)
        repost = network_plan.facebook_repost_preview(self.bot, did) if self.platform == "facebook" and mode == "video" else None
        item = repost or self._snapshot(did, draft, source, mode)
        if reddit_post.source_hash(item) != approval or not self._choice(mode, item, ""):
            raise SocialAPIError(f"Версия {self.label} изменилась. Обнови предпросмотр.")
        return item

    def schedule(self, did, mode, approval, date, time):
        try:
            due = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M").replace(tzinfo=vk_plan.MSK)
        except ValueError:
            raise SocialAPIError("Выбери корректные дату и время.") from None
        item = self._approved(did, mode, approval)
        if self.platform == "vk":
            vk_plan.schedule_preview(self.bot, did, item, due)
        elif self.platform == "threads":
            threads_plan.schedule_preview(self.bot, did, item, due)
        elif self.manual:
            manual_publication_plan.schedule_preview(self.bot, self.platform, did, item, due)
        else:
            network_plan.schedule_preview(self.bot, self.platform, did, item, due)
        return self.detail(did)

    def cancel(self, did):
        if self.platform == "threads":
            threads_plan.cancel(self.bot, did)
        elif self.manual:
            manual_publication_plan.cancel(self.bot, self.platform, did)
        else:
            network_plan.cancel(self.bot, self.platform, did)
        return self.detail(did)

    def retry_poll(self, did):
        threads_plan.retry_poll(self.bot, did)
        return self.detail(did)

    def mark_published(self, did):
        manual_publication_plan.mark_published(self.bot, self.platform, did)
        return self.detail(did)

    def compress_upload(self, did, approval, index, stream, length):
        """Use an owner-supplied original when cloud getFile cannot download the clip."""
        if self.platform != "vk" or not 0 < length <= MAX_UPLOAD_BYTES:
            raise SocialAPIError("Выбери исходный MP4 или MOV до 256 МБ.")
        if not self._upload_lock.acquire(blocking=False):
            raise SocialAPIError("Уже обрабатываю видео. Дождись завершения.")
        try:
            item = self._approved(did, "video", approval)
            if not 0 <= index < len(item["videos"]):
                raise SocialAPIError("Видео изменилось. Обнови карточку VK.")
            if (self._job(did) or {}).get("status") in _BLOCKING_STATES:
                raise SocialAPIError("У этой публикации уже подтверждено расписание.")
            with TemporaryDirectory(prefix="vk-clip-") as temp:
                src, dst = Path(temp) / "source", Path(temp) / "compressed.mp4"
                remaining = length
                deadline = monotonic() + 300
                with src.open("wb") as output:
                    while remaining:
                        chunk = stream.read(min(remaining, 256 * 1024))
                        if not chunk or monotonic() > deadline:
                            raise SocialAPIError("Загрузка прервалась. Выбери исходник ещё раз.")
                        output.write(chunk)
                        remaining -= len(chunk)
                with src.open("rb") as clip:
                    if clip.read(12)[4:8] != b"ftyp":
                        raise SocialAPIError("Выбери видео в контейнере MP4 или MOV.")
                exe = self.bot.crosspost._ffmpeg_exe()
                if not exe or not self.bot.crosspost.compress_video_file(exe, src, dst, MAX_PREVIEW_BYTES, mp4_only=True):
                    raise SocialAPIError("Не удалось сжать весь ролик до 20 МБ. Выбери более короткую версию.")
                data = dst.read_bytes()
                if not 0 < len(data) <= MAX_PREVIEW_BYTES:
                    raise SocialAPIError("Сжатый файл не уложился в 20 МБ.")
                response = self.bot.tg_api_multipart("sendVideo", {
                    "chat_id": str(self.bot.OWNER_CHAT_ID), "disable_notification": "true",
                    "supports_streaming": "true"}, {"video": ("vk.mp4", data, "video/mp4")})
            result = response.get("result") or {}
            file_id = (result.get("video") or {}).get("file_id") or ""
            if not FILE_ID.fullmatch(file_id):
                raise SocialAPIError("Telegram не сохранил сжатый ролик. Попробуй ещё раз.")
            if result.get("message_id"):
                self.bot.tg_api("deleteMessage", chat_id=self.bot.OWNER_CHAT_ID, message_id=result["message_id"])
            with vk_plan._lock:
                self._approved(did, "video", approval)
                if (self._job(did) or {}).get("status") in _BLOCKING_STATES:
                    raise SocialAPIError("Расписание уже подтвердили. Открой карточку заново.")
                draft = self.bot.get_draft(did) or {}
                variants = dict(draft.get("vk_compressed_videos") or {})
                variants[item["videos"][index]] = file_id
                self.bot.update_draft(did, vk_compressed_videos=variants)
            return self.detail(did)
        finally:
            self._upload_lock.release()

    def media(self, did, mode, approval, index):
        item = manual_publication_plan.delivered_material(self.bot, self.platform, did) if self.manual else None
        if item is None:
            item = self._approved(did, mode, approval)
        elif mode != "image" or reddit_post.source_hash(item) != approval:
            raise SocialAPIError("Материалы изменились. Обнови предпросмотр.")
        refs = item["images"] if mode == "image" else item.get("video_files", item["videos"])
        if not 0 <= index < len(refs) or not FILE_ID.fullmatch(refs[index]):
            raise SocialAPIError("Вложение недоступно для предпросмотра.")
        if self.platform == "facebook":
            with facebook_clip_media.downloaded_clip(self.bot, refs[index]) as path:
                return path.read_bytes(), "video/mp4"
        url = self.bot.tg_file_url(refs[index])
        if not url or not url.startswith(f"https://api.telegram.org/file/bot{self.bot.BOT_TOKEN}/"):
            raise SocialAPIError("Telegram не выдал файл для предпросмотра.")
        try:
            with self.bot.requests.get(url, stream=True, allow_redirects=False, timeout=(5, 12)) as response:
                if response.status_code != 200:
                    raise SocialAPIError("Telegram не отдал файл для предпросмотра.")
                data = bytearray()
                for chunk in response.iter_content(chunk_size=65_536):
                    if len(data) + len(chunk) > MAX_PREVIEW_BYTES:
                        raise SocialAPIError("Файл слишком большой для предпросмотра в календаре.")
                    data.extend(chunk)
        except self.bot.requests.RequestException:
            raise SocialAPIError("Не удалось загрузить вложение из Telegram. Попробуй ещё раз.") from None
        return bytes(data), _media_type(data, mode)
