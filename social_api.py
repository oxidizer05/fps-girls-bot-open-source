"""Owner-triggered Facebook Page and X publishing and measured engagement.

No network or database writes at import. Persistent reservations are deliberately
conservative, not an invoice; X's console spending cap is still required.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

import requests
import apify_x

LABELS = {"facebook": "Facebook", "x": "X"}
REQUIRED = {
    "facebook": ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_ACCESS_TOKEN", "FACEBOOK_GRAPH_VERSION"),
    "x": ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"),
}
X_CAP = 5_000_000  # USD millionths. Owner's maximum is $5.
X_READ_USER = 10_000
X_READ_POSTS = 50_000  # Reserve 10 results at general $0.005, not discounted owned reads.
X_POST_LINK = 200_000
X_MAX_PUBLICATION_RESERVE = max(X_READ_USER + X_POST_LINK, apify_x.RESERVE + apify_x.VERIFY_RESERVE)
CACHE_SECONDS = 3600


class SocialAPIError(RuntimeError):
    pass


class Rejected(SocialAPIError):
    """Platform explicitly rejected an operation; no response body is exposed."""


class Uncertain(SocialAPIError):
    """No reliable publication acknowledgement; never retry automatically."""


class ApifyPending(SocialAPIError):
    """A saved Apify run can be checked without creating another publication."""


class FacebookVideoPending(SocialAPIError):
    """Facebook accepted the upload and is processing its video."""


class PublicationChanged(SocialAPIError):
    """The approved preview changed before the publication was attempted."""


def _check_before_publish(callback):
    if callback is not None:
        try:
            callback()
        except Exception:
            raise PublicationChanged("Пост или его расписание изменились до отправки. Открой календарь.") from None


class SocialAPI:
    def __init__(self, data_dir, env=None, session=None, clock=time.time):
        self.path = Path(data_dir) / "social_api.sqlite3"
        self.env = os.environ if env is None else env
        self.session = session or requests.Session()
        self.clock = clock

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS budget (at REAL NOT NULL, cost INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS publications (
                platform TEXT NOT NULL, post_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL, state TEXT NOT NULL, url TEXT,
                PRIMARY KEY(platform, post_key));
            CREATE TABLE IF NOT EXISTS snapshots (
                platform TEXT PRIMARY KEY, at REAL NOT NULL, account TEXT NOT NULL,
                payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS read_claims (
                platform TEXT PRIMARY KEY, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS apify_runs (
                post_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, actual_usd TEXT);
            CREATE TABLE IF NOT EXISTS provider_flags (name TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS apify_checks (
                post_key TEXT PRIMARY KEY, run_id TEXT, state TEXT NOT NULL, actual_usd TEXT);
        """)
        if "sent_at" not in {r[1] for r in db.execute("PRAGMA table_info(publications)")}:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if "sent_at" not in {r[1] for r in db.execute("PRAGMA table_info(publications)")}:
                    db.execute("ALTER TABLE publications ADD COLUMN sent_at TEXT")
        # Include owner-approved external trials when the production ledger starts.
        seed = self.env.get("X_API_EXTERNAL_SPEND")
        if seed:
            try:
                value = json.loads(seed)
                key = value["id"]
                usd = apify_x.Decimal(str(value["usd"]))
                stamp = datetime.fromisoformat(value["at"].replace("Z", "+00:00"))
                if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
                        or not usd.is_finite() or not 0 <= usd <= 5 or stamp.tzinfo is None
                        or stamp.timestamp() > self.clock() + 60):
                    raise ValueError
                micros = int((usd * 1_000_000).to_integral_value(rounding="ROUND_CEILING"))
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    inserted = db.execute("INSERT OR IGNORE INTO provider_flags VALUES (?, 'included')",
                                          ("external-spend:" + key,)).rowcount
                    if inserted:
                        db.execute("INSERT INTO budget VALUES (?,?)", (stamp.timestamp(), micros))
            except Exception:
                db.close()
                raise SocialAPIError("Не удалось учесть предыдущие расходы X. Проверь X_API_EXTERNAL_SPEND; платные запросы остановлены.") from None
        return db

    def missing(self, platform):
        if platform not in LABELS:
            raise SocialAPIError("Неизвестная площадка.")
        return [name for name in REQUIRED[platform] if not self.env.get(name, "").strip()]

    def _configured(self, platform):
        missing = self.missing(platform)
        if missing:
            raise SocialAPIError("Не настроены переменные сервера: " + ", ".join(missing))
        if platform == "facebook":
            if not re.fullmatch(r"[0-9]+", self.env["FACEBOOK_PAGE_ID"]):
                raise SocialAPIError("FACEBOOK_PAGE_ID должен быть числовым ID страницы.")
            if not re.fullmatch(r"v[0-9]+\.0", self.env["FACEBOOK_GRAPH_VERSION"]):
                raise SocialAPIError("Укажи поддерживаемую FACEBOOK_GRAPH_VERSION, например v25.0.")
        elif self.env.get("X_BILLING_LIMIT_CONFIRMED") != "true":
            raise SocialAPIError("Сначала установи лимит $5 в кабинете X и отключи автопополнение; "
                                 "затем X_BILLING_LIMIT_CONFIRMED=true на сервере.")

    def _reserve(self, db, amount):
        # Called inside the same write transaction as claim/cache checks.
        now = self.clock()
        used = db.execute("SELECT coalesce(sum(cost),0) FROM budget WHERE at>?",
                          (now - 31 * 86400,)).fetchone()[0]
        if used + amount > X_CAP:
            raise SocialAPIError("Лимит X $5 за последние 31 день исчерпан. Запрос не отправлен.")
        db.execute("INSERT INTO budget VALUES (?,?)", (now, amount))

    def x_publication_budget(self):
        """Report the bot's local rolling reserve, without a provider request."""
        self._configured("x")
        provider = self.env.get("X_PUBLISH_PROVIDER", "official")
        if provider not in ("official", "apify"):
            raise SocialAPIError("Для X выбран неизвестный способ отправки.")
        with closing(self._db()) as db:
            used = db.execute("SELECT coalesce(sum(cost),0) FROM budget WHERE at>?",
                              (self.clock() - 31 * 86400,)).fetchone()[0]
            disabled = db.execute("SELECT value FROM provider_flags WHERE name='apify_expensive'").fetchone()
        if provider == "apify" and not disabled:
            try:
                apify_x.ApifyX(self.env).configured()
            except apify_x.ApifyError as exc:
                raise SocialAPIError(str(exc)) from None
        return {"remaining": max(0, X_CAP - used) / 1_000_000,
                "limit": X_CAP / 1_000_000, "max_cost": X_MAX_PUBLICATION_RESERVE / 1_000_000}

    def status(self):
        with closing(self._db()) as db:
            used = db.execute("SELECT coalesce(sum(cost),0) FROM budget WHERE at>?",
                              (self.clock() - 31 * 86400,)).fetchone()[0]
        lines = []
        for platform, label in LABELS.items():
            try:
                self._configured(platform)
                detail = "переменные заданы; доступ проверяется через /socialstats " + platform
            except SocialAPIError as exc:
                detail = str(exc)
            lines.append(f"{label}: {detail}")
        lines.append(f"X: консервативно зарезервировано ${used / 1_000_000:.3f} / $5 за 31 день. "
                     "Это оценка этого бота, не счёт X. Другие приложения и новые тарифы она не учитывает.")
        if self.env.get("X_PUBLISH_PROVIDER", "official") == "apify":
            try:
                apify_x.ApifyX(self.env).configured()
                detail = "переменные заданы; публикация по кнопке, статистика отдельно через официальный API"
            except apify_x.ApifyError as exc:
                detail = str(exc)
            lines.append("Публикация X через Apify: " + detail)
            with closing(self._db()) as db:
                last = db.execute("SELECT actual_usd FROM apify_runs WHERE actual_usd IS NOT NULL ORDER BY rowid DESC LIMIT 1").fetchone()
                disabled = db.execute("SELECT value FROM provider_flags WHERE name='apify_expensive'").fetchone()
            if last:
                lines.append("Стоимость публикации по последнему ответу Apify: $" + last[0])
                with closing(self._db()) as db:
                    verified = db.execute("SELECT actual_usd FROM apify_checks WHERE actual_usd IS NOT NULL ORDER BY rowid DESC LIMIT 1").fetchone()
                if verified:
                    lines.append("Стоимость подтверждения по последнему ответу Apify: $" + verified[0])
            if disabled:
                lines.append("Apify остановлен по стоимости; новые посты идут через официальный X API.")
        return "\n\n".join(lines)

    def _request(self, platform, method, path, *, video_upload=False, **kwargs):
        if platform == "facebook":
            host = "graph-video.facebook.com" if video_upload else "graph.facebook.com"
            base = f"https://{host}/" + self.env["FACEBOOK_GRAPH_VERSION"]
            auth = None
            headers = {"Authorization": "Bearer " + self.env["FACEBOOK_PAGE_ACCESS_TOKEN"]}
        else:
            # OAuth 1.0a user tokens: enable Read+Write before issuing tokens.
            from requests_oauthlib import OAuth1
            base = "https://api.x.com/2"
            auth = OAuth1(self.env["X_API_KEY"], self.env["X_API_SECRET"],
                          self.env["X_ACCESS_TOKEN"], self.env["X_ACCESS_TOKEN_SECRET"])
            headers = {}
        try:
            response = self.session.request(method, base + path, auth=auth, headers=headers,
                                            timeout=(10, 90 if video_upload else 30), allow_redirects=False, **kwargs)
            if response.status_code in (400, 401, 403, 404, 422, 429):
                if video_upload and response.status_code in (400, 422):
                    raise Rejected(f"Facebook отклонил загрузку видео (HTTP {response.status_code}). Проверь файл и права страницы.")
                raise Rejected(f"{LABELS[platform]} отклонил запрос (HTTP {response.status_code}). "
                               "Проверь права, токен и квоту сервера.")
            if not 200 <= response.status_code < 300:
                raise Uncertain("Нет достоверного подтверждения площадки.")
            data = response.json()
            if not isinstance(data, dict) or data.get("error") or data.get("errors"):
                raise Uncertain("Ответ площадки не подтверждает успешное выполнение.")
            return data
        except (requests.RequestException, ValueError):
            # Exception strings and response bodies may contain tokens or request URLs.
            raise Uncertain("Ответ площадки не получен или повреждён.") from None

    def _identity(self, platform):
        if platform == "facebook":
            data = self._request(platform, "GET", "/me", params={"fields": "id,name,link,fan_count,followers_count"})
            if str(data.get("id", "")) != self.env["FACEBOOK_PAGE_ID"]:
                raise SocialAPIError("Токен Facebook принадлежит другой странице. Публикация остановлена.")
        else:
            data = self._request(platform, "GET", "/users/me", params={"user.fields": "public_metrics"}).get("data") or {}
            if str(data.get("username", "")).lower() != "fps_girls_" or not str(data.get("id", "")).isdigit():
                raise SocialAPIError("Токен X не принадлежит @FPS_Girls_. Публикация остановлена.")
        return data

    def _account_key(self, platform):
        # Invalidate snapshot if credentials or page selection change; do not store secrets.
        raw = "\n".join(self.env.get(k, "") for k in REQUIRED[platform])
        return hashlib.sha256(raw.encode()).hexdigest()

    def stats(self, platform):
        self._configured(platform)
        key = self._account_key(platform)
        # Serialize cache fills, including between processes, to avoid concurrent paid reads.
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cached = db.execute("SELECT * FROM snapshots WHERE platform=?", (platform,)).fetchone()
            if cached and cached["account"] == key and self.clock() - cached["at"] < CACHE_SECONDS:
                return json.loads(cached["payload"])
            claim = db.execute("SELECT at FROM read_claims WHERE platform=?", (platform,)).fetchone()
            started = self.clock()
            if claim and started - claim["at"] < 120:
                raise SocialAPIError("Статистика уже обновляется. Подожди завершения.")
            db.execute("INSERT OR REPLACE INTO read_claims VALUES (?,?)", (platform, started))
            if platform == "x":
                self._reserve(db, X_READ_USER + X_READ_POSTS)
            # Commit reservations before sending a request; timeouts/crashes retain cost.
        try:
            account = self._identity(platform)
            if platform == "facebook":
                posts = self._request(platform, "GET", "/" + account["id"] + "/posts", params={
                    "fields": "id,created_time,reactions.limit(0).summary(true),comments.limit(0).summary(true),shares",
                    "limit": 10}).get("data", [])
            else:
                posts = self._request(platform, "GET", "/users/" + account["id"] + "/tweets", params={
                    "tweet.fields": "public_metrics,created_at", "max_results": 10,
                    "exclude": "retweets,replies"}).get("data", [])
            if not isinstance(posts, list):
                raise SocialAPIError("Не удалось прочитать статистику постов.")
            result = {"platform": platform, "account": account, "posts": posts[:10],
                      "at": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()}
            with closing(self._db()) as db, db:
                db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?)",
                           (platform, self.clock(), key, json.dumps(result, ensure_ascii=False)))
            return result
        finally:
            with closing(self._db()) as db, db:
                db.execute("DELETE FROM read_claims WHERE platform=? AND at=?", (platform, started))

    def publish(self, platform, post_key, text, *, before_publish=None, video_file=None):
        if platform not in LABELS or not text.strip():
            raise SocialAPIError("Нет текста для публикации.")
        if video_file is not None and platform != "facebook":
            raise SocialAPIError("Этот способ загрузки видео доступен для Facebook.")
        if platform in ("facebook", "x") and re.search(r"[\u0400-\u04ff]", re.sub(r"https?://\S+", "", text)):
            raise SocialAPIError("Facebook и X публикуются только на английском. Подготовь новую адаптацию.")
        from social_post import weighted_units
        if (platform == "x" and weighted_units(text) > 280) or len(text) > 5000:
            raise SocialAPIError("Текст превышает лимит площадки.")
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        # Resolve the same publication across providers before checking new credentials.
        if platform == "x":
            with closing(self._db()) as db:
                previous = db.execute("SELECT * FROM publications WHERE platform='x' AND post_key=?", (str(post_key),)).fetchone()
                run = db.execute("SELECT * FROM apify_runs WHERE post_key=?", (str(post_key),)).fetchone()
                disabled = db.execute("SELECT value FROM provider_flags WHERE name='apify_expensive'").fetchone()
            if previous and previous["state"] == "sent":
                return previous["url"]
            if previous and previous["state"] in ("pending", "uncertain"):
                if before_publish is None and run and previous["fingerprint"] == fingerprint:
                    return self._resume_apify(post_key, run["run_id"], text, reserve_read=True)
                raise SocialAPIError("Результат прошлой отправки неизвестен; повтор заблокирован во избежание дубля.")
            provider = self.env.get("X_PUBLISH_PROVIDER", "official")
            if provider not in ("official", "apify"):
                raise SocialAPIError("X_PUBLISH_PROVIDER должен быть official или apify.")
            if provider == "apify" and not disabled:
                return self._publish_apify(post_key, text, fingerprint, before_publish=before_publish)
        self._configured(platform)
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM publications WHERE platform=? AND post_key=?",
                             (platform, str(post_key))).fetchone()
            if row and row["state"] == "sent":
                return row["url"]
            if row and row["state"] in ("pending", "uncertain"):
                raise SocialAPIError("У предыдущей попытки нет надёжного подтверждения. "
                                     "Проверь ленту площадки; повтор заблокирован, чтобы не создать дубль.")
            if platform == "x":
                # All generated news posts have a source URL. Reserve higher rate even without one.
                self._reserve(db, X_READ_USER + X_POST_LINK)
            db.execute("INSERT OR REPLACE INTO publications (platform,post_key,fingerprint,state) VALUES (?,?,?,?)",
                       (platform, str(post_key), fingerprint, "pending"))
        state = "failed"
        try:
            _check_before_publish(before_publish)
            account = self._identity(platform)
            _check_before_publish(before_publish)
            # From here, a lost/invalid acknowledgement means delivery is unknown.
            state = "uncertain"
            if video_file is not None:
                result = self._request(platform, "POST", "/" + account["id"] + "/videos", video_upload=True,
                                       data={"description": text, "published": "true"},
                                       files={"source": ("clip.mp4", video_file, "video/mp4")})
                identifier = str(result.get("id", ""))
                if not re.fullmatch(r"[0-9]+", identifier):
                    raise Uncertain("Нет номера загруженного видео Facebook.")
                self._finish(platform, post_key, "pending", f"https://www.facebook.com/watch/?v={identifier}")
                raise FacebookVideoPending("Facebook обрабатывает видео.")
            if platform == "facebook":
                result = self._request(platform, "POST", "/" + account["id"] + "/feed", json={"message": text})
                identifier = result.get("id", "")
                if not re.fullmatch(r"[0-9]+_[0-9]+", str(identifier)):
                    raise Uncertain("Нет номера опубликованного поста Facebook.")
                page, post = identifier.split("_", 1)
                url = f"https://www.facebook.com/{page}/posts/{post}"
            else:
                result = self._request(platform, "POST", "/tweets", json={"text": text})
                identifier = str((result.get("data") or {}).get("id", ""))
                if not identifier.isdigit():
                    raise Uncertain("Нет номера опубликованного поста X.")
                url = f"https://x.com/FPS_Girls_/status/{identifier}"
            self._finish(platform, post_key, "sent", url)
            return url
        except FacebookVideoPending:
            raise
        except (Rejected, PublicationChanged):
            self._finish(platform, post_key, "failed")
            raise
        except Exception:
            self._finish(platform, post_key, state)
            raise SocialAPIError("Публикация не подтверждена. " + (
                "Проверь ленту площадки; повтор заблокирован во избежание дубля."
                if state == "uncertain" else "Проверь доступ к нужному аккаунту через /socialstats.")) from None

    def confirm_scheduled_facebook(self, post_key):
        """Check only the existing uploaded video, including after a restart."""
        with closing(self._db()) as db:
            row = db.execute("SELECT state,url FROM publications WHERE platform='facebook' AND post_key=?",
                             (str(post_key),)).fetchone()
        if row and row["state"] == "sent":
            return row["url"]
        video = re.fullmatch(r"https://www\.facebook\.com/watch/\?v=([0-9]+)", row["url"] or "") if row else None
        if not video or row["state"] != "pending":
            raise Uncertain("Не удалось определить, какое видео принял Facebook.")
        try:
            result = self._request("facebook", "GET", "/" + video[1], params={"fields": "id,status"})
        except (Rejected, Uncertain):
            raise FacebookVideoPending("Facebook пока не подтвердил обработку видео.") from None
        status = result.get("status")
        publishing = status.get("publishing_phase") if isinstance(status, dict) else None
        if not isinstance(publishing, dict):
            raise FacebookVideoPending("Facebook пока не подтвердил обработку видео.")
        if status.get("video_status") == "error" or publishing.get("status") in ("error", "failed"):
            raise Uncertain("Facebook сообщил об ошибке обработки видео.")
        if str(result.get("id")) != video[1] or (
            status.get("video_status"), publishing.get("publish_status")
        ) != ("ready", "published"):
            raise FacebookVideoPending("Facebook обрабатывает видео.")
        self._finish("facebook", post_key, "sent", row["url"])
        return row["url"]

    def _publish_apify(self, post_key, text, fingerprint, *, before_publish=None):
        adapter = apify_x.ApifyX(self.env, self.session)
        try:
            adapter.configured()
            adapter.quote()  # Public metadata only; no posting if pricing is unknown.
        except apify_x.PriceChanged:
            # Only before any start request. Shared claims still prevent duplicates.
            env = dict(self.env, X_PUBLISH_PROVIDER="official")
            return SocialAPI(self.path.parent, env=env, session=self.session, clock=self.clock).publish(
                "x", post_key, text, before_publish=before_publish)
        except apify_x.ApifyError as exc:
            raise SocialAPIError(str(exc)) from None
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT state,url FROM publications WHERE platform='x' AND post_key=?", (str(post_key),)).fetchone()
            if previous and previous["state"] == "sent":
                return previous["url"]
            if previous and previous["state"] in ("pending", "uncertain"):
                raise SocialAPIError("Отправка уже начата. Нажми ту же кнопку позже для проверки результата.")
            self._reserve(db, apify_x.RESERVE + apify_x.VERIFY_RESERVE)
            db.execute("INSERT OR REPLACE INTO publications (platform,post_key,fingerprint,state) VALUES ('x',?,?,?)",
                       (str(post_key), fingerprint, "pending"))
        try:
            _check_before_publish(before_publish)
            run_id = adapter.start(text)
            with closing(self._db()) as db, db:
                db.execute("INSERT OR REPLACE INTO apify_runs VALUES (?,?,NULL)", (str(post_key), run_id))
        except (apify_x.StartRejected, PublicationChanged) as exc:
            self._finish("x", post_key, "failed")
            raise SocialAPIError(str(exc)) from None
        except Exception:
            self._finish("x", post_key, "uncertain")
            raise SocialAPIError("Не удалось подтвердить запуск Apify. Проверь задания Apify и ленту X; "
                                 "повтор и переход на другой провайдер заблокированы во избежание дубля.") from None
        return self._resume_apify(post_key, run_id, text)

    def confirm_scheduled_x(self, post_key, text):
        """Continue only the existing approved read-back, with no new post request."""
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        with closing(self._db()) as db:
            publication = db.execute("SELECT state,url,fingerprint FROM publications WHERE platform='x' AND post_key=?",
                                     (str(post_key),)).fetchone()
            run = db.execute("SELECT run_id FROM apify_runs WHERE post_key=?", (str(post_key),)).fetchone()
        if not publication or publication["fingerprint"] != fingerprint:
            raise SocialAPIError("Сохранённое задание X не соответствует подтверждённой версии.")
        if publication["state"] == "sent":
            return publication["url"]
        if not run or publication["state"] != "pending":
            raise SocialAPIError("Публикация X требует проверки в ленте. Повтор заблокирован.")
        return self._resume_apify(post_key, run["run_id"], text)

    def _resume_apify(self, post_key, run_id, text, reserve_read=False):
        # A changed provider must never turn a status check into a second publication.
        if not self.env.get("APIFY_TOKEN"):
            raise SocialAPIError("Для проверки прежнего задания нужен APIFY_TOKEN.")
        if reserve_read:
            with closing(self._db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self._reserve(db, 1000)
        try:
            result = apify_x.ApifyX(self.env, self.session).result(run_id, text)
        except apify_x.NeedsVerification as pending:
            with closing(self._db()) as db, db:
                db.execute("UPDATE apify_runs SET actual_usd=? WHERE post_key=?", (pending.writer["cost_usd"], str(post_key)))
            return self._verify_apify(post_key, text, pending.writer)
        except apify_x.StillRunning as exc:
            raise ApifyPending(str(exc)) from None
        except Exception:
            self._finish("x", post_key, "uncertain")
            raise SocialAPIError("Задание Apify сохранено, но публикация не подтверждена. "
                                 "Повторная кнопка проверит только это задание, без нового поста.") from None
        self._finish("x", post_key, "sent", result["url"])
        with closing(self._db()) as db, db:
            db.execute("UPDATE apify_runs SET actual_usd=? WHERE post_key=?", (result["cost_usd"], str(post_key)))
            if result["cost_usd"] is not None and apify_x.Decimal(result["cost_usd"]) >= apify_x.OFFICIAL_POST_USD:
                db.execute("INSERT OR REPLACE INTO provider_flags VALUES ('apify_expensive','true')")
        return result["url"]

    def _verify_apify(self, post_key, text, writer):
        adapter = apify_x.ApifyX(self.env, self.session)
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            check = db.execute("SELECT * FROM apify_checks WHERE post_key=?", (str(post_key),)).fetchone()
            if check is None:
                # Both run caps were reserved before publication; never reserve a new post here.
                db.execute("INSERT INTO apify_checks VALUES (?,NULL,'starting',NULL)", (str(post_key),))
        if check is None:
            try:
                verify_id = adapter.start_verification(writer)
                with closing(self._db()) as db, db:
                    db.execute("UPDATE apify_checks SET run_id=?,state='running' WHERE post_key=?",
                               (verify_id, str(post_key)))
            except Exception:
                # A lost read-start response may still have created a billable verification.
                raise SocialAPIError("Отправка сообщена, но запуск проверки не подтверждён. "
                                     "Проверь X вручную; новый пост и повтор платной проверки не создаются.") from None
        else:
            verify_id = check["run_id"]
            if not verify_id:
                raise SocialAPIError("Прежняя проверка не подтверждена. Проверь X вручную; пост не повторяется.")
        try:
            result = adapter.verification_result(verify_id, text, writer)
        except apify_x.StillRunning as exc:
            raise ApifyPending(str(exc)) from None
        except Exception:
            raise SocialAPIError("Пост мог уйти, но независимого подтверждения пока нет. "
                                 "Повторная кнопка прочитает те же задания; новой публикации не будет.") from None
        self._finish("x", post_key, "sent", result["url"])
        with closing(self._db()) as db, db:
            db.execute("UPDATE apify_checks SET state='confirmed',actual_usd=? WHERE post_key=?",
                       (result["cost_usd"], str(post_key)))
            charges = [apify_x.Decimal(value) for value in (writer["cost_usd"], result["cost_usd"]) if value is not None]
            if sum(charges) >= apify_x.OFFICIAL_POST_USD:
                db.execute("INSERT OR REPLACE INTO provider_flags VALUES ('apify_expensive','true')")
        return result["url"]

    def _finish(self, platform, post_key, state, url=None):
        with closing(self._db()) as db, db:
            sent_at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat() if state == "sent" else None
            db.execute("UPDATE publications SET state=?,url=?,sent_at=? WHERE platform=? AND post_key=? AND state<>'sent'",
                       (state, url, sent_at, platform, str(post_key)))


def format_stats(snapshot):
    platform = snapshot["platform"]
    account, posts = snapshot["account"], snapshot["posts"]
    count = lambda value: str(value) if isinstance(value, int) else "нет данных"
    followers = (account.get("public_metrics") or {}).get("followers_count") if platform == "x" else account.get("followers_count")
    lines = [f"{LABELS[platform]} · {account.get('name', '')}",
             f"Подписчики: {count(followers)}", f"Снимок UTC: {snapshot['at']}",
             "Последние посты (не весь период):"]
    for post in posts:
        if platform == "x":
            m = post.get("public_metrics") or {}
            metrics = f"лайки {count(m.get('like_count'))}, ответы {count(m.get('reply_count'))}, репосты {count(m.get('retweet_count'))}"
        else:
            reactions = ((post.get("reactions") or {}).get("summary") or {}).get("total_count")
            comments = ((post.get("comments") or {}).get("summary") or {}).get("total_count")
            shares = (post.get("shares") or {}).get("count")
            metrics = f"реакции {count(reactions)}, комментарии {count(comments)}, репосты {count(shares)}"
        lines.append(f"{post.get('id', '')}: {metrics}")
    if not posts:
        lines.append("Постов в ответе API нет.")
    lines.append("Охват и динамику роста этот отчёт не измеряет. Кэш — 1 час.")
    return "\n".join(lines)
