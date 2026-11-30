"""Тест реакции на «Flood control» ВКонтакте (error_code 9).

18.09.2026 ВК заблокировал токен бота: отбивались даже запросы на чтение, а бот
на каждое фото делал по три попытки и этим продлевал блокировку. Проверяем:
  - при флуд-контроле нет повторов, ВК встаёт на паузу, владельцу одно сообщение;
  - во время паузы к ВК не уходит ни одного запроса (и при правке записи тоже);
  - после паузы всё работает, а адрес загрузки берётся ОДИН на весь пост;
  - обычный сбой загрузки по-прежнему повторяется, с новым адресом.
Сеть не используется. Запуск (Windows, из папки бота):
    set PYTHONUTF8=1 && python tests\\test_vk_flood.py
"""
import os
import sys

os.environ["VK_TOKEN"] = "test-token"
os.environ["VK_GROUP_ID"] = "178815317"
os.environ.pop("DISCORD_WEBHOOK_URL", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crosspost  # noqa: E402


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class FakeVK:
    """Подменяет requests.post: считает вызовы методов ВК и загрузки."""

    def __init__(self, flood=(), fail_uploads=0):
        self.calls = []          # имена методов ВК и "upload"
        self.flood = set(flood)  # методы, которые отвечают флуд-контролем
        self.fail_uploads = fail_uploads
        self.servers = 0

    def post(self, url, data=None, files=None, timeout=None):
        if files is not None:  # загрузка файла на сервер ВК
            self.calls.append("upload")
            if self.fail_uploads:
                self.fail_uploads -= 1
                return FakeResponse({"photo": "[]"})
            return FakeResponse({"photo": "p", "server": 1, "hash": "h"})
        method = url.rsplit("/", 1)[-1]
        self.calls.append(method)
        if method in self.flood:
            return FakeResponse({"error": {"error_code": 9, "error_msg": "Flood control"}})
        if method == "photos.getWallUploadServer":
            self.servers += 1
            return FakeResponse({"response": {"upload_url": f"https://up/{self.servers}"}})
        if method == "photos.saveWallPhoto":
            return FakeResponse({"response": [{"owner_id": -178815317, "id": len(self.calls)}]})
        if method == "wall.post":
            return FakeResponse({"response": {"post_id": 777}})
        if method == "wall.edit":
            return FakeResponse({"response": 1})
        raise AssertionError(f"неожиданный метод {method}")


def reset(fake):
    crosspost.requests.post = fake.post
    crosspost._download = lambda url, timeout=20: b"jpeg"
    crosspost.time.sleep = lambda s: None
    crosspost._vk_blocked_until[0] = 0.0


alerts = []
crosspost.on_vk_blocked = alerts.append
photos = ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"]

# 1. Флуд-контроль на первом же запросе: ни одного повтора, пауза, одно сообщение
fake = FakeVK(flood={"photos.getWallUploadServer"})
reset(fake)
res = crosspost.send_to_vk("пост", photos)
assert res["ok"] is False and "Flood control" in res["why"], res
assert fake.calls == ["photos.getWallUploadServer"], fake.calls
assert crosspost._vk_pause_left() > 0
assert len(alerts) == 1 and "Flood control" in alerts[0], alerts
print("OK  флуд-контроль: 1 запрос вместо десятков, пауза включена, владелец предупреждён")

# 2. Во время паузы — ноль запросов к ВК, и при публикации, и при правке
fake2 = FakeVK()
crosspost.requests.post = fake2.post
res = crosspost.send_to_vk("второй пост", photos)
assert res["ok"] is False and "пауза" in res["why"], res
res = crosspost.edit_in_vk(777, "правка", ["photo-1_2"])
assert res["ok"] is False and "пауза" in res["why"], res
assert fake2.calls == [], fake2.calls
assert len(alerts) == 1, "повторное сообщение владельцу во время паузы лишнее"
print("OK  пауза: к ВК не ушло ни одного запроса, повторного сообщения нет")

# 3. После паузы работает, и адрес загрузки один на весь пост
fake3 = FakeVK()
reset(fake3)
res = crosspost.send_to_vk("третий пост", photos)
assert res["ok"] is True and res["post_id"] == 777, res
assert fake3.calls.count("photos.getWallUploadServer") == 1, fake3.calls
assert fake3.calls.count("upload") == 3 and fake3.calls.count("photos.saveWallPhoto") == 3
assert fake3.calls[-1] == "wall.post"
print(f"OK  после паузы: пост вышел, запросов к ВК {len([c for c in fake3.calls if c != 'upload'])} "
      "(адрес загрузки один на 3 фото)")

# 4. Флуд на самой публикации — тоже пауза, без повторов
fake4 = FakeVK(flood={"wall.post"})
reset(fake4)
alerts.clear()
res = crosspost.send_to_vk("четвёртый пост", ["https://img/1.jpg"])
assert res["ok"] is False and fake4.calls.count("wall.post") == 1, fake4.calls
assert crosspost._vk_pause_left() > 0 and len(alerts) == 1
print("OK  флуд на wall.post: одна попытка, пауза")

# 5. Обычный сбой загрузки (пустой ответ сервера) повторяется с НОВЫМ адресом
fake5 = FakeVK(fail_uploads=1)
reset(fake5)
res = crosspost.send_to_vk("пятый пост", ["https://img/1.jpg"])
assert res["ok"] is True, res
assert fake5.calls.count("photos.getWallUploadServer") == 2, fake5.calls
print("OK  обычный сбой загрузки: повтор с новым адресом, пост вышел")

# 6. Флуд на правке записи — пауза, без повторов
fake6 = FakeVK(flood={"wall.edit"})
reset(fake6)
res = crosspost.edit_in_vk(777, "правка", ["photo-1_2"])
assert res["ok"] is False and fake6.calls == ["wall.edit"], fake6.calls
assert crosspost._vk_pause_left() > 0
print("OK  флуд на правке записи: одна попытка, пауза")

# 7. Остаток паузы меньше минуты — пауза ещё идёт (раньше округлялось до 0,
#    и бот возвращался в ВК раньше срока — нашло ревью Codex)
fake7 = FakeVK()
reset(fake7)
crosspost._vk_blocked_until[0] = crosspost.time.time() + 30
assert crosspost._vk_pause_left() == 1, crosspost._vk_pause_left()
res = crosspost.send_to_vk("пост на последних секундах паузы", photos)
assert res["ok"] is False and fake7.calls == [], fake7.calls
print("OK  остаток паузы 30 секунд: пауза ещё действует, запросов нет")

# 8. Флуд пойман дважды (кросспост и кнопка «Обновить» в разных потоках):
#    одно сообщение владельцу и пауза не продлевается
import threading  # noqa: E402

reset(FakeVK())
alerts.clear()
barrier = threading.Barrier(4)


def hit_flood():
    barrier.wait()
    crosspost._vk_start_pause(crosspost.VkFloodControl("wall.post: Flood control"))


threads = [threading.Thread(target=hit_flood) for _ in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()
first_deadline = crosspost._vk_blocked_until[0]
crosspost._vk_start_pause(crosspost.VkFloodControl("wall.edit: Flood control"))
assert len(alerts) == 1, f"сообщений владельцу {len(alerts)} вместо одного"
assert crosspost._vk_blocked_until[0] == first_deadline, "пауза продлилась повторным флудом"
print("OK  флуд из 5 мест сразу: одно сообщение владельцу, пауза не продлевается")

# 9. В предупреждении нет совета /recross — он дублировал бы пост в Discord
assert "/recross" not in alerts[0], alerts[0]
print("OK  предупреждение не советует /recross")

print("\nВсе проверки флуд-контроля ВК пройдены.")
