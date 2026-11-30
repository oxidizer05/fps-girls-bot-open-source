"""Generated fallback illustrations, followed by the existing FPS Girls layout.

Queue receipts and finished JPEGs live on the bot volume. An uncertain submission
is never submitted again automatically; known queued jobs resume by request URL.
"""
import hashlib
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from PIL import Image
from cards.render_card import render, save_jpeg

SEEDREAM_ENDPOINT = "bytedance/seedream/v5/pro/text-to-image"
FLUX_PRO_ENDPOINT = "fal-ai/flux-2-pro"
ENDPOINT = os.environ.get("FAL_COVER_MODEL", SEEDREAM_ENDPOINT)
STYLE_VERSION = "grunge-bw-v4-fal-2"
_lock = threading.Lock()


class CoverError(RuntimeError):
    pass


def _generation_input(item):
    if ENDPOINT not in (SEEDREAM_ENDPOINT, FLUX_PRO_ENDPOINT):
        raise CoverError("Неизвестная FAL_COVER_MODEL. Используй Seedream 5 Pro или FLUX 2 Pro.")
    spec = cover_spec(item)
    prompt = (
        "Editorial still life for a tactical FPS esports news magazine. "
        "A single unbranded matte black gaming mouse on a worn dark concrete desk, "
        "its braided cable forms a clean tournament bracket shape on the surface; "
        "a mechanical keyboard is cropped at the far edge. Close-up, three-quarter "
        "overhead angle, one hard side light, crisp realistic materials, deep shadows, "
        "strong simple silhouette with generous negative space. Restrained monochrome "
        "silver-gelatin photograph with subtle halftone print texture, raw indie sports "
        "magazine art direction. Black background. No people, faces, characters, weapons, "
        "chains, birds, trophies, screens, writing, numbers, branding, watermarks or colored lights. "
        "A conceptual illustration, not a photo of the actual event. Keep the mouse and "
        "bracket-cable composition in the central-right part, composed to remain legible "
        "when cropped vertically for a magazine cover. "
        f"Game context: {spec['game']}. News topic, for context only: {item.get('title', '')[:160]}"
    )
    payload = {"prompt": prompt, "image_size": {"width": 1024, "height": 1024},
               "enable_safety_checker": True, "output_format": "png"}
    if ENDPOINT == SEEDREAM_ENDPOINT:
        payload.update(num_images=1, enhance_prompt_mode="standard")
    return payload


def _save(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as out:
        json.dump(value, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def _queue_url(url):
    p = urlsplit(url or "")
    if p.scheme != "https" or p.netloc != "queue.fal.run" or "/requests/" not in p.path:
        raise CoverError("fal вернул неподходящий адрес очереди.")
    return url


def _json(response):
    if not 200 <= response.status_code < 300:
        raise CoverError(f"fal: ошибка HTTP {response.status_code}. Проверь доступ и баланс.")
    try:
        value = response.json()
    except ValueError:
        raise CoverError("fal вернул нечитаемый ответ.") from None
    if not isinstance(value, dict):
        raise CoverError("fal вернул неподходящий ответ.")
    return value


def cover_spec(item):
    title = re.sub(r"^[^\w]+", "", item.get("title") or "FPS Girls", flags=re.UNICODE)
    text = title + " " + (item.get("body") or "")
    game = next((name for pattern, name in [
        (r"\bCS2\b|Counter.Strike|\bCCT\b", "CS2"), (r"Valorant|Game Changers", "Valorant"),
        (r"Rainbow Six|Siege|\bR6\b", "R6 Siege"), (r"Apex|ALGS", "Apex"),
        (r"Tarkov", "Tarkov"),
    ] if re.search(pattern, text, re.I)), "FPS")
    # The renderer wraps title lines and chooses its established font sizes.
    heading, colon, subline = title.partition(":")
    if not colon and len(title.split()) > 6:
        words = title.split()
        heading, subline = " ".join(words[:6]), " ".join(words[6:])
    words = heading.split()
    lines, line = [], ""
    for word in words:
        if len(line + " " + word) > 18 and line:
            lines.append(line)
            line = word
        else:
            line = (line + " " + word).strip()
    if line:
        lines.append(line)
    headline = lines[:3]
    if len(lines) > 3:
        headline[2] = headline[2][:17] + "…"
    return {"game": game, "topic": "NEWS", "headline": headline or ["FPS GIRLS"],
            "seed": int(hashlib.sha256(title.encode()).hexdigest()[:8], 16),
            "subline": subline.strip()[:110],
            "sources": [urlsplit(item.get("source_url") or "").hostname or "FPS GIRLS"],
            "bg_text": game + " / FPS GIRLS"}


def _download(url, http):
    p = urlsplit(url or "")
    if p.scheme != "https" or not (p.hostname == "fal.media" or (p.hostname or "").endswith(".fal.media")) \
            or p.username or p.password or p.port not in (None, 443):
        raise CoverError("fal вернул неподходящий адрес картинки.")
    # No Authorization header is sent to the media CDN; redirects aren't followed.
    r = http.get(url, timeout=30, stream=True, allow_redirects=False)
    try:
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            raise CoverError("Не удалось скачать сгенерированную картинку.")
        content = bytearray()
        for chunk in r.iter_content(65536):
            content.extend(chunk)
            if len(content) > 10_000_000:
                raise CoverError("Сгенерированная картинка слишком большая.")
    finally:
        r.close()
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.width * image.height > 5_000_000:
                raise CoverError("Размер сгенерированной картинки не поддерживается.")
            image.verify()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise CoverError("fal вернул повреждённую картинку.") from None
    return bytes(content)


def _render_cached_visual(item, visual_path, result_path):
    spec = cover_spec(item)
    spec["seed"] = item.get("layout_seed", spec["seed"])
    spec["visual"] = {"kind": "photo", "path": str(visual_path)}
    temporary = result_path.with_suffix(".rendering.jpg")
    save_jpeg(render(spec), temporary)
    with Image.open(temporary) as image:
        image.verify()
    os.replace(temporary, result_path)
    return result_path.read_bytes()


def _identity(item):
    value = json.dumps([STYLE_VERSION, ENDPOINT, item.get("title"), item.get("source_url")], ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def visual_key(item):
    return _identity(item)


def localized_cover(original_item, english_item, data_dir, *, require_same_visual=False):
    """Re-use a saved unlettered visual and render English typography separately."""
    root = Path(data_dir) / "generated_covers"
    key = original_item.get("cover_visual_key") or _identity(original_item)
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise CoverError("Неверная привязка исходника обложки.")
    if require_same_visual and (not original_item.get("cover_source_photo") or
            original_item.get("photo") != original_item["cover_source_photo"] or
            (original_item.get("cover_title_ru") or "").strip() != (original_item.get("title") or "").strip()):
        raise CoverError("Исходник не привязан к текущей картинке/заголовку. Нужна проверка обложки перед локализацией.")
    original_visual = root / (key + ".visual.png")
    if original_item.get("cover_origin") != "generated_fal" or not original_visual.exists():
        if require_same_visual:
            raise CoverError("Нет сохранённого исходника без надписей. Нужна локализация исходной картинки, новую сцену не генерирую.")
        return generate_cover(english_item, data_dir)
    english_item = dict(english_item, layout_seed=original_item.get("cover_layout_seed", cover_spec(original_item)["seed"]))
    with _lock:
        result = root / (_identity(english_item) + ".en.jpg")
        try:
            return _render_cached_visual(english_item, original_visual, result)
        except (OSError, ValueError, TypeError):
            raise CoverError("Не удалось собрать английскую обложку из сохранённого визуала.") from None


def generate_cover(item, data_dir, *, http=requests, sleep=time.sleep, monotonic=time.monotonic,
                   max_wait=120):
    """Return branded JPEG bytes. Only call after source media has been tried."""
    key = os.environ.get("FAL_KEY")
    if not key:
        raise CoverError("Для генерации обложки в Railway нужен FAL_KEY.")
    root = Path(data_dir) / "generated_covers"
    payload = _generation_input(item)
    digest = _identity(item)
    with _lock:
        root.mkdir(parents=True, exist_ok=True)
        receipt, result_path, visual_path = (root / (digest + suffix) for suffix in (".json", ".jpg", ".visual.png"))
        if result_path.exists():
            try:
                with Image.open(result_path) as image:
                    image.verify()
                return result_path.read_bytes()
            except (OSError, ValueError):
                pass  # Incomplete old cache: re-render the saved visual, never re-submit.
        if visual_path.exists():
            try:
                return _render_cached_visual(item, visual_path, result_path)
            except (OSError, ValueError):
                raise CoverError("Повреждён сохранённый визуал. Новая генерация автоматически не запускается.") from None
        job = json.loads(receipt.read_text()) if receipt.exists() else None
        headers = {"Authorization": "Key " + key}
        try:
            if not job:
                # Fence before POST. A timeout may mean fal accepted a paid request.
                _save(receipt, {"phase": "submitting", "endpoint": ENDPOINT})
                submitted = http.post("https://queue.fal.run/" + ENDPOINT, headers=headers,
                    json=payload,
                    timeout=30, allow_redirects=False)
                if 400 <= submitted.status_code < 500:
                    # A definite rejection didn't start a job. Corrected credentials
                    # or replenished balance may be tried later without ambiguity.
                    receipt.unlink()
                job = _json(submitted)
                job = {"phase": "queued", "endpoint": ENDPOINT, "request_id": job.get("request_id"),
                       "status_url": _queue_url(job.get("status_url")),
                       "response_url": _queue_url(job.get("response_url"))}
                _save(receipt, job)
            if job.get("phase") != "queued":
                raise CoverError("Исход генерации не подтверждён. Проверь запрос fal; повторно не оплачиваю.")
            deadline = monotonic() + max_wait
            while True:
                status = _json(http.get(_queue_url(job["status_url"]), headers=headers,
                                        timeout=30, allow_redirects=False))
                if status.get("error"):
                    raise CoverError("fal не смог сгенерировать обложку.")
                if status.get("status") == "COMPLETED":
                    break
                if status.get("status") not in ("IN_QUEUE", "IN_PROGRESS"):
                    raise CoverError("fal вернул неизвестное состояние генерации.")
                if monotonic() >= deadline:
                    raise CoverError("Обложка ещё генерируется. Запрос сохранён, повторно не оплачиваю.")
                sleep(2)
            result = _json(http.get(_queue_url(job["response_url"]), headers=headers,
                                    timeout=30, allow_redirects=False))
            if any(result.get("has_nsfw_concepts") or []):
                raise CoverError("fal отклонил картинку при проверке содержимого.")
            images = result.get("images") or []
            if not images or not isinstance(images[0], dict):
                raise CoverError("В ответе fal нет картинки.")
            visual_tmp = visual_path.with_suffix(".tmp")
            visual_tmp.write_bytes(_download(images[0].get("url"), http))
            os.replace(visual_tmp, visual_path)
            return _render_cached_visual(item, visual_path, result_path)
        except requests.RequestException:
            raise CoverError("Нет связи с fal. Состояние запроса сохранено, повторная оплата не запускается.") from None
        except (OSError, ValueError, KeyError, TypeError):
            raise CoverError("Не удалось подготовить обложку. Запрос fal сохранён, новая генерация не запускается.") from None
