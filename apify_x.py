"""Pinned publisher and independent public read-back. Never retry a start POST."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
import re
import unicodedata
from urllib.parse import urlparse
import requests

ACTOR = "7XW2l7ET9i5HXmkm3"  # pixelated_pulse/twitter-poster, live-tested 2026-11-04
BUILD = "1.0.5"
READER = "nfp1fpt5gUlBwPcor"  # Existing apidojo/twitter-scraper-lite; no cookie.
READER_BUILD = "0.0.1053"
RUN_CAP_USD = Decimal("0.02")
RESERVE = VERIFY_RESERVE = 21_000  # USD millionths: run cap plus read/storage allowance.
OFFICIAL_POST_USD = Decimal("0.20")
EXPECTED_USER_ID = "1110988653289975811"


class ApifyError(RuntimeError):
    pass


class PriceChanged(ApifyError):
    pass


class StartRejected(ApifyError):
    pass


class StillRunning(ApifyError):
    pass


class NeedsVerification(ApifyError):
    def __init__(self, writer):
        super().__init__("Actor сообщил об отправке; требуется подтверждение в публичной ленте.")
        self.writer = writer


def cost(run):
    try:
        value = Decimal(str(run.get("usageTotalUsd")))
        return str(value) if value.is_finite() and value >= 0 else None
    except InvalidOperation:
        return None


def current_pricing(actor):
    current = []
    for value in actor.get("pricingInfos") or []:
        try:
            stamp = datetime.fromisoformat(value["startedAt"].replace("Z", "+00:00"))
            if stamp <= datetime.now(timezone.utc):
                current.append((stamp, value))
        except (KeyError, ValueError, TypeError):
            continue
    if not current:
        raise PriceChanged("Не удалось подтвердить действующий тариф Apify.")
    return max(current, key=lambda pair: pair[0])[1]


class ApifyX:
    def __init__(self, env, session=None):
        self.env = env
        self.session = session or requests.Session()

    def configured(self):
        if self.env.get("X_APIFY_PAUSED") == "true":
            raise ApifyError("Публикация через Apify приостановлена. Новые платные запуски отключены.")
        missing = [key for key in ("APIFY_TOKEN", "X_AUTH_TOKEN") if not self.env.get(key, "").strip()]
        if missing:
            raise ApifyError("На сервере не настроены: " + ", ".join(missing))

    def _call(self, method, path, *, public=False, **kwargs):
        try:
            response = self.session.request(method, "https://api.apify.com/v2" + path,
                headers={} if public else {"Authorization": "Bearer " + self.env["APIFY_TOKEN"]},
                timeout=(10, 45), allow_redirects=False, **kwargs)
            if method == "POST" and response.status_code in (400, 401, 402, 403, 404, 422, 429):
                raise StartRejected(f"Apify не принял запуск (HTTP {response.status_code}). Проверь ключ, баланс и доступ.")
            if not 200 <= response.status_code < 300:
                raise ApifyError("Не получено подтверждение Apify.")
            return response.json()
        except (requests.RequestException, ValueError):
            raise ApifyError("Ответ Apify потерян или повреждён. Не запускай новый пост до проверки задания.") from None

    def quote(self):
        actor = self._call("GET", "/acts/" + ACTOR, public=True).get("data") or {}
        if current_pricing(actor).get("pricingModel") != "FREE":
            raise PriceChanged("Тариф Apify изменился; перед отправкой используется официальный API.")
        # FREE means pay-per-usage, not zero cost. Actual usage is capped per run.
        return RUN_CAP_USD

    def start(self, text):
        self.configured()
        return self._start(ACTOR, BUILD, 4096, {"postingMethod": "browser", "tweetText": text,
                                               "twitterAuthToken": self.env["X_AUTH_TOKEN"].strip()})

    def _start(self, actor, build, memory, body):
        result = self._call("POST", "/acts/" + actor + "/runs", params={
            "build": build, "memory": memory, "timeout": 120, "waitForFinish": 0,
            "maxTotalChargeUsd": str(RUN_CAP_USD), "restartOnError": "false",
            "forcePermissionLevel": "LIMITED_PERMISSIONS"}, json=body)
        identifier = str((result.get("data") or {}).get("id", ""))
        if not re.fullmatch(r"[A-Za-z0-9]+", identifier):
            raise ApifyError("Apify не вернул номер задания; повторный запуск запрещён.")
        return identifier

    def _finished(self, run_id, expected_actor):
        if not re.fullmatch(r"[A-Za-z0-9]+", str(run_id)):
            raise ApifyError("Неверный номер задания Apify.")
        run = self._call("GET", "/actor-runs/" + run_id).get("data") or {}
        if run.get("actId") != expected_actor:
            raise ApifyError("Это задание другого Actor; новая отправка не выполняется.")
        if run.get("status") in ("READY", "RUNNING", "TIMING-OUT", "ABORTING"):
            raise StillRunning("Задание ещё выполняется. Повторная кнопка проверит его без новой публикации.")
        if run.get("status") != "SUCCEEDED":
            raise ApifyError("Задание завершилось без подтверждения. Проверь ленту; повтор заблокирован.")
        dataset = str(run.get("defaultDatasetId", ""))
        if not re.fullmatch(r"[A-Za-z0-9]+", dataset):
            raise ApifyError("Apify не вернул результат задания.")
        return run, self._call("GET", "/datasets/" + dataset + "/items", params={"limit": 5})

    def result(self, run_id, expected_text):
        run, items = self._finished(run_id, ACTOR)
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ApifyError("Неоднозначный результат публикации; повтор заблокирован.")
        item = items[0]
        if item.get("success") is not True or item.get("tweetText") != expected_text or item.get("method") != "browser":
            raise ApifyError("Actor не подтвердил отправку показанного текста.")
        # Live browser mode returns no ID. Never turn this report into an unverified receipt.
        raise NeedsVerification({"run_id": run_id, "cost_usd": cost(run),
                                 "started_at": run.get("startedAt"), "finished_at": run.get("finishedAt")})

    def start_verification(self, writer):
        actor = self._call("GET", "/acts/" + READER, public=True).get("data") or {}
        pricing = current_pricing(actor)
        if pricing.get("pricingModel") != "PAY_PER_EVENT" or pricing.get("isPPEPlatformUsagePaidByUser"):
            raise ApifyError("Тариф проверки изменился. Пост мог уйти; повторной отправки нет.")
        events = (pricing.get("pricingPerEvent") or {}).get("actorChargeEvents") or {}
        allowed = {"list-query", "get-tweet-query"} | {f"dataset-item-tier-{x}" for x in ("one", "two", "three", "four", "five")}
        if set(events) != allowed or (pricing.get("minimalMaxTotalChargeUsd") or 0) > float(RUN_CAP_USD):
            raise ApifyError("Сборы проверки изменились; требуется проверка владельцем.")
        for name, ceiling in (("list-query", Decimal("0.016")), ("dataset-item-tier-one", Decimal("0.0004"))):
            tiers = (events.get(name) or {}).get("eventTieredPricingUsd") or {}
            try:
                prices = [Decimal(str(value["tieredEventPriceUsd"])) for value in tiers.values()]
                if not prices or any(not value.is_finite() or value < 0 or value > ceiling for value in prices):
                    raise InvalidOperation
            except (KeyError, InvalidOperation, ValueError, TypeError):
                raise ApifyError("Цена проверки выросла; пост повторно не отправляется.") from None
        start = datetime.fromisoformat(writer["started_at"].replace("Z", "+00:00"))
        query = "from:FPS_Girls_ since:" + start.astimezone(timezone.utc).date().isoformat()
        return self._start(READER, READER_BUILD, 256, {"searchTerms": [query], "sort": "Latest", "maxItems": 5})

    def verification_result(self, run_id, expected_text, writer):
        run, items = self._finished(run_id, READER)
        start = datetime.fromisoformat(writer["started_at"].replace("Z", "+00:00")).timestamp() - 10
        end = datetime.fromisoformat(writer["finished_at"].replace("Z", "+00:00")).timestamp() + 10
        normalize = lambda s: unicodedata.normalize("NFC", s.replace("\r\n", "\n")).strip()
        matches = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            author = item.get("author") or {}
            if (str(author.get("id")) != EXPECTED_USER_ID or str(author.get("userName", "")).lower() != "fps_girls_"
                    or item.get("isRetweet") is not False or item.get("isReply") is not False):
                continue
            text = item.get("fullText") or item.get("text") or ""
            if not isinstance(text, str):
                continue
            for link in (item.get("entities") or {}).get("urls") or []:
                if isinstance(link, dict) and isinstance(link.get("url"), str) and link["url"] and isinstance(link.get("expanded_url"), str):
                    text = text.replace(link["url"], link["expanded_url"])
            try:
                stamp = parsedate_to_datetime(item["createdAt"]).timestamp()
            except (KeyError, TypeError, ValueError):
                continue
            identifier = str(item.get("id", ""))
            url = urlparse(str(item.get("url", "")))
            if (start <= stamp <= end and normalize(text) == normalize(expected_text) and identifier.isdigit()
                    and url.scheme == "https" and url.hostname in ("x.com", "www.x.com")
                    and url.path.lower() == "/fps_girls_/status/" + identifier):
                matches.append("https://x.com/FPS_Girls_/status/" + identifier)
        if len(matches) != 1:
            raise ApifyError("Нет одного однозначного подтверждения в ленте. Проверь X вручную; пост не повторяется.")
        return {"url": matches[0], "cost_usd": cost(run)}
