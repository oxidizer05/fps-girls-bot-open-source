"""Authenticated Reddit Actor calls with a persistent single-run gate."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

import requests

ACTOR = "trudax/reddit-scraper-lite"
BUILD = "6.0.7"  # inspected on 2026-11-12; do not silently follow latest
BASE = "https://api.apify.com/v2"
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
_lock = threading.Lock()


class ScraperError(RuntimeError):
    """Safe for user/log output; never contains HTTP bodies or credentials."""


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]{1,64}", value):
        raise ScraperError("Apify вернул некорректный идентификатор задания.")
    return value


class Scraper:
    def __init__(self, data_dir, *, env=None, http=requests, clock=time.monotonic, sleep=time.sleep):
        self.env = os.environ if env is None else env
        self.http, self.clock, self.sleep = http, clock, sleep
        root = Path(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "reddit_scraper.sqlite3"

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS active (slot INTEGER PRIMARY KEY CHECK(slot=1), fingerprint TEXT NOT NULL, run_id TEXT)")
        return db

    def _claim(self, fingerprint):
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM active WHERE slot=1").fetchone()
            if not row:
                db.execute("INSERT INTO active VALUES (1, ?, NULL)", (fingerprint,))
            db.commit()
            return dict(row) if row else None
        finally:
            db.close()

    def _save_id(self, run_id):
        db = self._db()
        try:
            with db:
                db.execute("UPDATE active SET run_id=? WHERE slot=1 AND run_id IS NULL", (run_id,))
        finally:
            db.close()

    def _clear(self, run_id=None):
        db = self._db()
        try:
            with db:
                db.execute("DELETE FROM active WHERE slot=1 AND run_id IS ?", (run_id,))
        finally:
            db.close()

    def _request(self, method, path, **kwargs):
        try:
            response = self.http.request(method, BASE + path,
                headers={"Authorization": "Bearer " + self.env["APIFY_TOKEN"].strip()},
                timeout=30, allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise ScraperError("Нет ответа Apify. Новое задание не повторяется автоматически.") from None
        return response

    @staticmethod
    def _data(response):
        if not 200 <= response.status_code < 300:
            raise ScraperError(f"Apify HTTP {response.status_code}; проверь доступ в кабинете.")
        try:
            value = response.json()
            data = value["data"]
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, TypeError, KeyError):
            raise ScraperError("Не удалось разобрать ответ Apify; новое задание не повторяется.") from None

    def _wait(self, run_id, deadline, *, different=False):
        while True:
            data = self._data(self._request("GET", "/actor-runs/" + run_id))
            if data.get("status") in TERMINAL:
                return data
            if different or self.clock() >= deadline:
                raise ScraperError(f"Reddit: задание {run_id} ещё не завершено. Повтори запрос позже; второй запуск не создан.")
            self.sleep(min(5, max(0, deadline - self.clock())))

    def _results(self, run_id, data, limit):
        if data.get("status") != "SUCCEEDED":
            self._clear(run_id)
            raise ScraperError(f"Reddit: задание {run_id} завершилось со статусом {data.get('status')}.")
        dataset = _identifier(data.get("defaultDatasetId"))
        response = self._request("GET", "/datasets/" + dataset + "/items",
                                 params={"format": "json", "limit": limit, "clean": "true"})
        if response.status_code != 200:
            raise ScraperError(f"Не удалось прочитать результат Reddit (HTTP {response.status_code}); повтор использует то же задание.")
        try:
            items = response.json()
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ValueError
        except (ValueError, TypeError):
            raise ScraperError("Некорректный результат Reddit; повтор использует то же задание.") from None
        self._clear(run_id)
        return items[:limit]

    def run(self, payload, timeout=120, dataset_limit=30):
        if not self.env.get("APIFY_TOKEN", "").strip():
            raise ScraperError("Не задан APIFY_TOKEN.")
        session = self.env.get("REDDIT_SESSION_TOKEN", "").strip()
        if not session:
            raise ScraperError("Не задан REDDIT_SESSION_TOKEN; Reddit-сборщик не запускался.")
        if not _lock.acquire(blocking=False):
            raise ScraperError("Сбор Reddit уже идёт. Дождись завершения и повтори запрос.")
        try:
            # Input fingerprints and receipts contain no session/API credentials.
            body = {k: v for k, v in payload.items() if k != "sessionToken"}
            count = body.get("maxItems", dataset_limit)
            if type(count) is not int or not 1 <= count <= 100:
                raise ScraperError("Число результатов Reddit должно быть от 1 до 100.")
            limit = min(count, max(1, int(dataset_limit)))
            body.update(maxItems=count, debugMode=False, maxRequestRetries=1)
            body.setdefault("includeMediaLinks", True)
            fingerprint = hashlib.sha256(json.dumps([BUILD, body], sort_keys=True).encode()).hexdigest()
            deadline = self.clock() + max(1, timeout)
            old = self._claim(fingerprint)
            if old:
                if not old["run_id"]:
                    raise ScraperError("Предыдущий запуск Reddit не подтверждён. Проверь Apify Runs перед новым запуском; автоматический повтор заблокирован.")
                run_id = _identifier(old["run_id"])
                data = self._wait(run_id, deadline, different=old["fingerprint"] != fingerprint)
                if old["fingerprint"] == fingerprint:
                    return self._results(run_id, data, limit)
                self._clear(run_id)
                # Another process may claim the slot between clear and claim.
                if self._claim(fingerprint):
                    raise ScraperError("Другое задание Reddit уже готовится. Повтори позже.")
            body["sessionToken"] = session  # only the outgoing HTTPS body
            response = self._request("POST", "/acts/" + ACTOR.replace("/", "~") + "/runs",
                json=body, params={"build": BUILD, "memory": 2048,
                    "timeout": min(1800, max(60, int(timeout))), "restartOnError": "false",
                    "maxTotalChargeUsd": math.ceil((0.04 + count * 0.004 + 0.02) * 100) / 100})
            # Only explicit validation/auth rejections establish that no run started.
            if response.status_code in (400, 401, 403, 404, 422):
                self._clear()
            data = self._data(response)
            run_id = _identifier(data.get("id"))
            self._save_id(run_id)
            data = self._wait(run_id, deadline)
            return self._results(run_id, data, limit)
        finally:
            _lock.release()
