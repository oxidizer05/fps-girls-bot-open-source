"""Private owner controls; importing this module does not call any API."""
import reddit_post
import social_api
import social_post
import selected_publish
import network_plan
import threads_api
import threads_plan
import vk_plan

LABELS = dict(social_api.LABELS, vk="VK", discord="Discord", threads="Threads")


def offer_publish(bot, did, platform, stamp):
    if platform not in LABELS:
        return
    if platform == "vk":
        draft = bot.get_draft(did) or {}
        saved = (draft.get("social_posts") or {}).get("vk") or {}
        draft_preview = saved.get("from_draft") and not draft.get("published")
        awaits_telegram = saved.get("from_draft") and bot._vk_draft_source(draft)["awaits_telegram_url"]
        has_image = bool(selected_publish.media(bot, draft, "vk"))
        videos = selected_publish.videos(draft)
        if videos:
            if len(videos) > 3 or any(v.startswith('attach://') for v in videos):
                bot.tg_send(bot.OWNER_CHAT_ID, "Для VK нужны от 1 до 3 сохранённых видео. Проверь ролики и повтори /vkpost.")
                return False
            for index, ref in enumerate(videos, 1):
                shown = bot.tg_api("sendVideo", chat_id=bot.OWNER_CHAT_ID, video=ref,
                                   caption=f"VK · #{did} · видео {index}/{len(videos)} к показанному тексту")
                if not shown.get("ok"):
                    bot.tg_send(bot.OWNER_CHAT_ID, "Не удалось показать видео для проверки. Повтори /vkpost.")
                    return False
        try:
            with vk_plan.database(bot) as db:
                if not vk_plan.config(db)[0]:
                    raise social_api.SocialAPIError("План на паузе: /vkplan on.")
                due = vk_plan.next_slot(db, vk_plan.datetime.now(vk_plan.MSK))
            suffix = ":" + str(int(due.timestamp()))
            slot_note = f"Ближайший слот: {due:%d.%m в %H:%M} МСК. "
        except social_api.SocialAPIError as exc:
            suffix, slot_note = None, str(exc) + " "
        rows = []
        if videos:
            if not draft_preview:
                rows.append([{"text": "В VK сейчас · видео и текст", "callback_data": f"vknow:{did}:{stamp[:16]}:video"}])
            if suffix:
                rows.append([{"text": "В план по умолчанию · видео и текст", "callback_data": f"vkqueue:{did}:{stamp[:16]}:video{suffix}"}])
            rows.append([{"text": "Своя дата и время VK · видео и текст", "callback_data": f"vkcustom:{did}:{stamp[:16]}:video"}])
        if has_image:
            if not draft_preview:
                rows.append([{"text": "В VK сейчас · визуал проверен", "callback_data": f"vknow:{did}:{stamp[:16]}:image"}])
            if suffix:
                rows.append([{"text": "В план по умолчанию · визуал проверен", "callback_data": f"vkqueue:{did}:{stamp[:16]}:image{suffix}"}])
            rows.append([{"text": "Своя дата и время VK · визуал проверен", "callback_data": f"vkcustom:{did}:{stamp[:16]}:image"}])
        text_label = "· только текст" if videos else "без картинки"
        if not draft_preview:
            rows.append([{"text": f"В VK сейчас {text_label}", "callback_data": f"vknow:{did}:{stamp[:16]}:text"}])
        if suffix:
            rows.append([{"text": f"В план по умолчанию {text_label}", "callback_data": f"vkqueue:{did}:{stamp[:16]}:text{suffix}"}])
        rows.append([{"text": f"Своя дата и время VK {text_label}", "callback_data": f"vkcustom:{did}:{stamp[:16]}:text"}])
        result = bot.tg_api("sendMessage", chat_id=bot.OWNER_CHAT_ID,
            text=(f"VK · #{did}: отправится именно показанный текст с источником. "
                  + (vk_plan.VISUAL_NOTE + " " if has_image else "")
                  + slot_note + "«В план по умолчанию» — публикация в показанное время. "
                  "«Своя дата и время» — выбор дня/часа и отдельное подтверждение. "
                  "Проверь, что новость останется актуальной к этой дате. "
                  "График и очередь: /vkplan. "
                  + ("Ссылка на Telegram добавится после выхода поста. Если к сроку её не будет, попрошу новую дату. "
                     if awaits_telegram else "")
                  + ("«Видео и текст» прикрепит показанный ролик к посту на стене. "
                     "Если видео не загрузится, публикация остановится. "
                     + ("«Визуал проверен» выбирает картинку. " if has_image else "")
                     + "«Только текст» отправит текст со ссылкой."
                     if videos else "Для видео нужен сохранённый ролик в новости.")),
            reply_markup={"inline_keyboard": rows})
        return bool(result.get("ok"))
    label = LABELS[platform]
    result = bot.tg_api("sendMessage", chat_id=bot.OWNER_CHAT_ID,
        text=(f"{label} · новость #{did}: по кнопке ниже будет опубликован именно показанный текст с источником. "
              + (("Картинка из предпросмотра прикрепится, если доступна проверенная языковая версия; видео не отправляются. "
                if platform in ("vk", "discord") else "Картинки и видео не прикрепляются. ")) +
              (("Pixelated Pulse: публикация и отдельное подтверждение в ленте, по $0,02 максимум за задание. Общий бюджет X — $5 за 31 день. "
                "При изменении тарифа до запуска может использоваться официальный X API ($0,21 с проверкой аккаунта)."
                if social_api.os.environ.get("X_PUBLISH_PROVIDER") == "apify" else
                "Запрос X резервирует до $0,21 вместе с проверкой аккаунта; лимит — $5 за 31 день.")
               if platform == "x" else ("Публикация — от имени настроенной страницы Facebook." if platform == "facebook" else
                   "Отправка в @fps_girls_ только после твоего подтверждения. Повтор не создаёт второй пост; "
                   "при неизвестном результате повторная отправка блокируется." if platform == "threads" else
                   "Отправка только после твоего подтверждения."))),
        reply_markup={"inline_keyboard": [[{
            "text": "Опубликовать в Threads" if platform == "threads" else f"Опубликовать текст в {label}",
            "callback_data": f"spub:{platform}:{did}:{stamp[:16]}"}]]})
    return bool(result.get("ok"))


def publish_callback(bot, arg):
    fields = arg.split(":")
    if len(fields) != 3 or fields[0] not in LABELS or not fields[1].isdigit():
        return
    platform, number, prefix = fields
    did = int(number)
    if platform == "vk":
        bot.tg_send(bot.OWNER_CHAT_ID, f"Для VK нужны новые кнопки с проверкой визуала. Повтори /vkpost {did}.")
        return
    try:
        if platform == "threads" or platform in network_plan.PLATFORMS:
            job = (threads_plan.entry(bot, did) if platform == "threads"
                   else network_plan.entry(bot, platform, did))
            if job and job["scheduled_at"] and job["status"] in ("queued", "sending"):
                raise social_api.SocialAPIError(f"Пост уже запланирован для {LABELS[platform]}. Управление — в календаре.")
        original = bot.get_draft(did) or {}
        source = bot._single_social_source(original)
        stamp = reddit_post.source_hash(source)
        saved = (original.get("social_posts") or {}).get(platform) or {}
        if (len(prefix) != 16 or not stamp.startswith(prefix) or saved.get("source_hash") != stamp
                or saved.get("version") != social_post.VERSION):
            raise social_api.SocialAPIError("Текст или источник изменился. Заново подготовь /" +
                                          social_post.COMMANDS[platform].lstrip("/") + f" {did}.")
        text = social_post.publishable_text(saved.get("prepared"), platform, source)
        if not text:
            raise social_api.SocialAPIError("Адаптация рекомендует пропустить эту новость.")
        if platform == "threads":
            def still_current():
                try:
                    current = bot.get_draft(did) or {}
                    fresh_source = bot._single_social_source(current)
                    fresh = (current.get("social_posts") or {}).get(platform) or {}
                    valid = (reddit_post.source_hash(fresh_source) == stamp and fresh.get("source_hash") == stamp
                             and fresh.get("version") == social_post.VERSION
                             and social_post.publishable_text(fresh.get("prepared"), platform, fresh_source) == text)
                except social_post.SocialPostError:
                    valid = False
                if not valid:
                    raise social_api.SocialAPIError("Текст или источник изменился во время подготовки Threads. "
                                                   f"Отправка остановлена; заново подготовь /threadspost {did}.")
            bot.tg_send(bot.OWNER_CHAT_ID, "Threads: проверяю подготовку поста и результат отправки…")
            url = threads_api.ThreadsPublisher(bot.DATA_DIR).publish(did, text, before_publish=still_current)
        elif platform in ("vk", "discord"):
            url = selected_publish.publish(bot, platform, did, text, stamp)
        else:
            url = social_api.SocialAPI(bot.DATA_DIR).publish(platform, did, text)
        bot.tg_send(bot.OWNER_CHAT_ID, f"{LABELS[platform]}: публикация подтверждена.\n{url}")
    except (social_api.SocialAPIError, social_post.SocialPostError) as exc:
        bot.tg_send(bot.OWNER_CHAT_ID, str(exc))
    except Exception as exc:
        print(f"  social publish #{did}: {type(exc).__name__}")
        bot.tg_send(bot.OWNER_CHAT_ID, "Не удалось подтвердить публикацию. Проверь ленту площадки и /social.")


def handle_command(bot, command, args, chat_id):
    if chat_id != bot.OWNER_CHAT_ID:
        return
    try:
        api = social_api.SocialAPI(bot.DATA_DIR)
        if command == "/social":
            bot.tg_send(chat_id, api.status() + "\n\n" + threads_api.ThreadsPublisher(bot.DATA_DIR).status()
                        + "\n\nVK: /vkplan — очередь и цель от 3 постов в неделю."
                        + "\n\n/socialstats facebook — измеренные реакции и подписчики."
                        "\n/socialstats x — последние 10 постов и подписчики, до $0,06 за обновление."
                        "\n/facebookpost N или /xpost N — подготовить текст; публикация отдельной кнопкой.")
        elif args.strip().lower() in social_api.LABELS:
            snapshot = api.stats(args.strip().lower())
            bot.tg_send(chat_id, social_api.format_stats(snapshot))
        else:
            bot.tg_send(chat_id, "Выбери площадку: /socialstats facebook или /socialstats x. "
                        "X: до $0,06 за обновление, повтор в течение часа берётся из кэша.")
    except social_api.SocialAPIError as exc:
        bot.tg_send(chat_id, str(exc))
    except Exception as exc:
        print(f"  social stats: {type(exc).__name__}")
        bot.tg_send(chat_id, "Статистика недоступна. Проверь подключение через /social.")
