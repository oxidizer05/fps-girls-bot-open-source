"use strict";

const app = globalThis.Telegram?.WebApp;
const timeZone = "Europe/Moscow";
const dayString = new Intl.DateTimeFormat("sv-SE", {
  timeZone, year: "numeric", month: "2-digit", day: "2-digit",
});
const timeString = new Intl.DateTimeFormat("ru-RU", {
  timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const dayHeading = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "UTC", weekday: "long", day: "numeric", month: "long",
});
const dayMonth = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "UTC", day: "numeric", month: "long",
});
const dayMonthYear = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "UTC", day: "numeric", month: "long", year: "numeric",
});
const platforms = { telegram: "Telegram", vk: "VK", threads: "Threads", discord: "Discord",
  facebook: "Facebook", x: "X", instagram: "Instagram", reddit: "Reddit" };
const manualPlatforms = new Set(["instagram", "reddit"]);
const statuses = {
  queued: "Запланировано",
  late: "Срок прошёл",
  sending: "Публикуется",
  paused: "Пауза",
  waiting_telegram: "Ждёт Telegram",
  review: "Нужна проверка",
  uncertain: "Проверь площадку",
  partial: "Видео опубликовано · опрос требует проверки",
  published: "Опубликовано",
  manual_due: "Требуется публикация",
  manual_done: "Отмечено вручную",
};
const weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const byId = (id) => document.getElementById(id);
const viewControls = [...document.querySelectorAll("[data-view]")];
const platformFilter = byId("platform-filter");
const schedulePlatforms = [...document.querySelectorAll("[data-schedule-platform]")];

function calendarDay(date) {
  return new Date(`${dayString.format(date)}T00:00:00Z`);
}

function shift(date, days) {
  const next = new Date(date);
  next.setUTCDate(next.getUTCDate() + days);
  return next;
}

function monday(date) {
  return shift(date, -((date.getUTCDay() + 6) % 7));
}

const state = { rows: [], view: "week", platform: "all", selectedDay: calendarDay(new Date()) };
let schedulePage = null;

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function eventTime(row) {
  const stamp = ["published", "manual_done"].includes(row.status)
    ? row.published_at || row.scheduled_at : row.scheduled_at;
  if (!stamp) return null;
  const parsed = new Date(stamp);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function filteredRows() {
  return state.rows.filter((row) => state.platform === "all" || row.platform === state.platform);
}

function renderWeek(rows) {
  const first = monday(state.selectedDay);
  const last = shift(first, 6);
  const today = calendarDay(new Date());
  const startsInOtherYear = first.getUTCFullYear() !== last.getUTCFullYear();
  const formatFirst = startsInOtherYear ? dayMonthYear : dayMonth;
  byId("week-range").textContent = `${formatFirst.format(first)} – ${dayMonthYear.format(last)}`;
  byId("week-days").replaceChildren(...weekdays.map((label, index) => {
    const date = shift(first, index);
    const count = rows.filter((row) => {
      const time = eventTime(row);
      return time && +calendarDay(time) === +date;
    }).length;
    const button = element("button", "day-button");
    button.type = "button";
    button.setAttribute("aria-label", `${dayHeading.format(date)}. Публикаций: ${count}`);
    button.setAttribute("aria-pressed", String(+state.selectedDay === +date));
    if (+today === +date) button.setAttribute("aria-current", "date");
    button.append(element("span", "day-name", label),
                  element("span", "day-number", date.getUTCDate()),
                  element("span", "day-count", count || ""));
    button.addEventListener("click", () => {
      state.selectedDay = date;
      render();
      byId("week-days").children[index].focus();
    });
    return button;
  }));
  byId("today").disabled = +today === +state.selectedDay;
}

function eventCard(row) {
  const actionable = row.platform !== "telegram" || ["queued", "late", "published"].includes(row.status);
  const card = element("li", actionable ? "" : "event");
  const content = actionable ? element("button", "event event-action") : card;
  const time = eventTime(row);
  const clock = element(time ? "time" : "span", "event-time", time ? timeString.format(time) : "—");
  if (time) clock.dateTime = time.toISOString();
  const info = element("span", "event-info");
  const status = Object.hasOwn(statuses, row.status) ? row.status : "";
  const details = element("span", "event-details");
  const statusLabel = manualPlatforms.has(row.platform) && status === "queued"
    ? "Напоминание запланировано" : statuses[status] || "Статус уточняется";
  details.append(element("span", `event-platform ${row.platform}`, platforms[row.platform]),
                 element("span", `event-status ${status}`, statusLabel),
                 element("span", "event-id", `#${row.draft_id}`));
  info.append(element("span", "event-title", row.title || "Без заголовка"), details);
  content.append(clock, info);
  if (actionable) {
    content.type = "button";
    content.dataset.openSchedule = `${row.platform}:${row.draft_id}`;
    const label = row.platform === "telegram" ? "Выбрать площадку" : `Расписание ${platforms[row.platform]}`;
    content.setAttribute("aria-label", `${label} · ${row.title || "Без заголовка"} #${row.draft_id}`);
    content.append(element("span", "event-open-label", row.platform === "telegram" ? "Площадки ›" : "›"));
    content.addEventListener("click", () => openSchedule(row));
    card.append(content);
  }
  return card;
}

function renderGroup(container, label, rows) {
  container.append(element("h2", "", label));
  if (!rows.length) {
    container.append(element("p", "notice", "Нет публикаций на этот день."));
    return;
  }
  const list = element("ul", "event-list");
  list.append(...rows.map(eventCard));
  container.append(list);
}

function render() {
  const rows = filteredRows();
  const events = byId("events");
  events.replaceChildren();
  byId("week").hidden = state.view !== "week";
  if (state.view === "week") {
    renderWeek(rows);
    const selected = rows.filter((row) => {
      const time = eventTime(row);
      return time && +calendarDay(time) === +state.selectedDay;
    }).sort((a, b) => eventTime(a) - eventTime(b));
    renderGroup(events, dayHeading.format(state.selectedDay), selected);
    return;
  }
  if (!rows.length) {
    events.append(element("p", "notice", "Пока нет публикаций в расписании."));
    return;
  }
  const dates = new Map();
  const ordered = [...rows].sort((a, b) => (eventTime(a)?.getTime() ?? Infinity)
                                         - (eventTime(b)?.getTime() ?? Infinity));
  for (const row of ordered) {
    const time = eventTime(row);
    const day = time ? +calendarDay(time) : null;
    if (!dates.has(day)) dates.set(day, []);
    dates.get(day).push(row);
  }
  for (const [day, items] of dates) {
    renderGroup(events, day === null ? "Без даты" : dayHeading.format(new Date(day)), items);
  }
}

viewControls.forEach((button) => {
  button.addEventListener("click", () => {
    state.view = button.dataset.view;
    viewControls.forEach((entry) => {
      entry.setAttribute("aria-pressed", String(entry.dataset.view === state.view));
    });
    render();
  });
});
platformFilter.addEventListener("change", () => {
  state.platform = platformFilter.value;
  render();
});
byId("previous").addEventListener("click", () => { state.selectedDay = shift(state.selectedDay, -7); render(); });
byId("next").addEventListener("click", () => { state.selectedDay = shift(state.selectedDay, 7); render(); });
byId("today").addEventListener("click", () => { state.selectedDay = calendarDay(new Date()); render(); });

const jobStatuses = { ...statuses, sent: "Опубликовано", cancelled: "Отменено" };
const lockedJobs = new Set(["queued", "sending", "sent", "published", "uncertain", "partial", "paused", "manual_due", "manual_done"]);
const cancellableJobs = new Set(["queued", "waiting_telegram", "review", "manual_due"]);
const usd = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "USD", maximumFractionDigits: 3 });
const scheduleErrorFallback = "Не удалось связаться с ботом. Попробуй ещё раз.";

class ScheduleRequestError extends Error {}

function show(id, value, tone = "") {
  const item = byId(id);
  item.textContent = value || "";
  item.dataset.tone = tone;
  item.hidden = !value;
}

function printedDate(date) {
  return `${dayMonthYear.format(calendarDay(date))}, ${timeString.format(date)} МСК`;
}

function readDateTime(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function savingSchedule(page) {
  return ["schedule", "cancel", "mark_published", "retry_poll"].includes(page.busy);
}

function isManual(page) {
  return page.data?.manual ?? manualPlatforms.has(page.platform);
}

function hasBudget(page) {
  const budget = page.data?.budget;
  return [budget?.remaining, budget?.limit, budget?.max_cost].every((value) => Number.isFinite(value) && value >= 0);
}

function budgetAllows(page) {
  if (page.platform !== "x") return true;
  const budget = page.data?.budget;
  return hasBudget(page) && budget.available !== false && budget.enabled !== false && budget.remaining >= budget.max_cost;
}

function drawBudget(page, visible) {
  if (page.platform !== "x" || !visible) {
    show("schedule-budget", "");
    return;
  }
  const budget = page.data?.budget;
  const available = budgetAllows(page);
  const summary = hasBudget(page)
    ? `Остаток бюджета X ${usd.format(budget.remaining)} из ${usd.format(budget.limit)}\nЗа одну отправку до ${usd.format(budget.max_cost)}`
    : "Бюджет X пока недоступен.";
  const detail = budget?.message || (available ? "" : "Подтверждение станет доступно, когда бюджет позволит отправку.");
  show("schedule-budget", [summary, detail].filter(Boolean).join("\n"), available ? "" : "error");
}

async function requestSchedule(page, action, fields = {}, signal = page.controller.signal) {
  const response = await fetch(`/api/publication-calendar/${page.platform}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ initData: app.initData, draftId: page.row.draft_id, action, ...fields }),
    cache: "no-store",
    signal,
  });
  if (response.status === 403) {
    throw new ScheduleRequestError("Сессия Telegram истекла или доступ ограничен. Открой календарь заново в чате с ботом.");
  }
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    throw new ScheduleRequestError(problem?.message || "Действие не выполнено. Попробуй ещё раз.");
  }
  return action === "media" ? response.blob() : response.json();
}

function clearScheduleMedia(page) {
  page.mediaController?.abort();
  for (const video of byId("schedule-media").querySelectorAll("video")) {
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
  page.mediaUrls.forEach((url) => URL.revokeObjectURL(url));
  page.mediaUrls = [];
  page.mediaReady = false;
  byId("schedule-media").replaceChildren();
  show("schedule-media-status", "");
  byId("schedule-media-retry").hidden = true;
  byId("vk-compress").hidden = true;
  page.failedClip = null;
}

function showScheduleMedia(item, url, signal, platform) {
  const isImage = item.kind === "image";
  const media = element(isImage ? "img" : "video");
  if (isImage) {
    media.alt = `Изображение для ${platform}`;
    media.referrerPolicy = "no-referrer";
  } else {
    media.controls = true;
    media.preload = "metadata";
    media.playsInline = true;
    media.setAttribute("aria-label", `Видео для ${platform}`);
  }
  return new Promise((resolve, reject) => {
    const abort = () => {
      media.removeAttribute("src");
      reject(new Error("aborted"));
    };
    const settle = (complete) => {
      window.clearTimeout(timeout);
      signal.removeEventListener("abort", cancel);
      complete();
    };
    const cancel = () => settle(abort);
    const timeout = window.setTimeout(cancel, 18_000);
    media.addEventListener(isImage ? "load" : "loadedmetadata", () => settle(resolve), { once: true });
    media.addEventListener("error", () => settle(() => reject(new Error("media unavailable"))), { once: true });
    signal.addEventListener("abort", cancel, { once: true });
    byId("schedule-media").append(media);
    media.src = url;
  });
}

async function selectScheduleChoice(page, choice) {
  clearScheduleMedia(page);
  page.choice = choice;
  drawScheduleContent(page);
  if (!choice) {
    updateScheduleConfirm(page);
    return;
  }
  const items = choice.media;
  page.mediaReady = items.length === 0;
  updateScheduleConfirm(page);
  if (!items.length) return;
  const controller = new AbortController();
  page.mediaController = controller;
  let currentItem;
  show("schedule-media-status", "Загружаю медиа для проверки…");
  try {
    // Keep the attachments in the exact order returned by the preview.
    for (const item of items) {
      currentItem = item;
      let url;
      if (item.url) {
        const remote = new URL(item.url);
        if (remote.protocol !== "https:" || remote.username || remote.password) throw new Error("invalid media URL");
        url = remote.href;
      } else {
        const file = await requestSchedule(page, "media", {
          mode: choice.mode, approval: choice.approval, index: item.index,
        }, controller.signal);
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(file);
        page.mediaUrls.push(url);
      }
      await showScheduleMedia(item, url, controller.signal, platforms[page.platform]);
    }
    if (schedulePage !== page || controller.signal.aborted) return;
    page.mediaReady = true;
    show("schedule-media-status", page.platform === "vk" && choice.mode === "image"
      ? "Проверь, что надписи занимают не больше 15% картинки." : "");
  } catch (error) {
    if (schedulePage !== page || controller.signal.aborted) return;
    show("schedule-media-status", error instanceof ScheduleRequestError ? error.message : "Медиа не открылось. Повтори загрузку или выбери другой вариант.");
    byId("schedule-media-retry").hidden = false;
    if (page.platform === "vk" && choice.mode === "video" && currentItem) {
      page.failedClip = currentItem.index;
      byId("vk-compress").hidden = false;
      byId("vk-compress").textContent = items.length > 1
        ? `Выбрать исходник для видео №${currentItem.index + 1} и сжать` : "Выбрать исходник и сжать для VK";
    }
  }
  if (schedulePage === page && !controller.signal.aborted) updateScheduleConfirm(page);
}

function isVideoDiscussion(page, choice) {
  return page.platform === "threads" && choice?.mode === "video"
    && Boolean(choice.video_caption && choice.poll_text);
}

function drawScheduleContent(page) {
  const platform = platforms[page.platform];
  const preview = page.data?.preview;
  const videoThread = isVideoDiscussion(page, page.choice);
  const attachmentSection = byId("schedule-attachments");
  const threadMedia = byId("schedule-discussion-media");
  const mediaPreview = byId("schedule-media-preview");
  const mediaTarget = videoThread ? threadMedia : attachmentSection;
  if (mediaPreview.parentElement !== mediaTarget) mediaTarget.append(mediaPreview);
  threadMedia.hidden = !videoThread;
  byId("schedule-preview-title").textContent = videoThread ? "Основной пост с видео"
    : isManual(page) ? `Материалы для ${platform}` : `Текст для ${platform}`;
  byId("schedule-preview").textContent = (videoThread ? page.choice.video_caption : preview?.text) || "";
  byId("schedule-poll-title").textContent = videoThread ? "Первый ответ с опросом" : "Варианты опроса";
  show("schedule-poll-question", videoThread ? page.choice.poll_text : "");
}

function updateScheduleConfirm(page) {
  const dateInput = byId("schedule-date");
  const timeInput = byId("schedule-time");
  const date = dateInput.value;
  const time = timeInput.value;
  const chosen = date && time ? readDateTime(`${date}T${time}:00+03:00`) : null;
  const future = chosen && chosen.getTime() > Date.now();
  const btn = byId("schedule-confirm");
  const saving = savingSchedule(page);
  dateInput.disabled = timeInput.disabled = saving;
  for (const choice of byId("schedule-choices").querySelectorAll("input")) choice.disabled = saving || page.busy === "compress";
  btn.disabled = Boolean(page.busy || page.checkFirst || page.confirmAction || !page.choice || !page.mediaReady
    || !future || page.data?.connection?.available === false || !budgetAllows(page));
  const platform = platforms[page.platform];
  btn.textContent = saving ? "Сохраняю расписание…" : isManual(page) ? "Напомнить о публикации"
    : page.data?.repost_preview === true ? "Подтвердить время перезалива" : `Подтвердить расписание ${platform}`;
  show("schedule-confirm-when", chosen ? (future ? `${platform} · ${printedDate(chosen)}` : "Выбери время в будущем.") : "");
}

function manualTarget(page) {
  const hosts = page.platform === "instagram" ? ["instagram.com", "www.instagram.com"] : ["reddit.com", "www.reddit.com", "old.reddit.com"];
  try {
    const url = new URL(page.data?.target_url);
    if (url.protocol === "https:" && !url.username && !url.password && !url.port && hosts.includes(url.hostname)) {
      return url.href;
    }
  } catch {
    return "";
  }
  return "";
}

function threadsPermalink(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password && !url.port
      && ["threads.com", "www.threads.com", "threads.net", "www.threads.net"].includes(url.hostname)
      && /^\/@fps_girls_\/post\/[A-Za-z0-9_-]+\/?$/i.test(url.pathname)) {
      return url.origin + url.pathname;
    }
  } catch {
    return "";
  }
  return "";
}

function drawThreadsLinks(page) {
  const job = page.platform === "threads" ? page.data?.job : null;
  const mainUrl = threadsPermalink(job?.main_url);
  const pollUrl = threadsPermalink(job?.poll_url);
  for (const [id, url] of [["schedule-threads-main-link", mainUrl], ["schedule-threads-poll-link", pollUrl]]) {
    const link = byId(id);
    link.hidden = !url;
    if (url) link.href = url;
    else link.removeAttribute("href");
  }
  byId("schedule-threads-links").hidden = !mainUrl && !pollUrl;
}

function clipVideoUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password && !url.port) return url.href;
  } catch {
    return "";
  }
  return "";
}

function clipTime(seconds) {
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

function updateClipConfirm(page) {
  byId("schedule-confirm-clip-facts").disabled = Boolean(page.busy || page.checkFirst || !page.clipSelected?.size);
}

function drawClipReview(page, visible) {
  const review = page.data?.clip_review;
  const section = byId("schedule-clip-review");
  const video = byId("schedule-clip-video");
  section.hidden = !visible || typeof review?.revision !== "string" || !Array.isArray(review.facts);
  if (section.hidden) {
    if (video.src) video.pause();
    return;
  }
  if (page.clipRevision !== review.revision) {
    page.clipRevision = review.revision;
    page.clipSelected = new Set();
    const url = clipVideoUrl(review.video_url);
    video.hidden = !url;
    if (url) video.src = url;
    else video.removeAttribute("src");
    const facts = review.facts.filter((fact) => Number.isInteger(fact?.id) && Number.isInteger(fact.time_seconds)
      && fact.time_seconds >= 0 && typeof fact.text === "string");
    byId("schedule-clip-facts").replaceChildren(...facts.map((fact) => {
      const row = element("li", "clip-fact");
      const time = clipTime(fact.time_seconds);
      const marker = element(url ? "button" : "span", "clip-time", time);
      if (url) {
        marker.type = "button";
        marker.setAttribute("aria-label", `Перейти к ${time} в видео`);
        marker.addEventListener("click", () => { video.currentTime = fact.time_seconds; });
      }
      const check = element("input");
      check.type = "checkbox";
      check.addEventListener("change", () => {
        if (check.checked) page.clipSelected.add(fact.id);
        else page.clipSelected.delete(fact.id);
        updateClipConfirm(page);
      });
      const label = element("label", "mode-choice");
      label.append(check, element("span", "", fact.text));
      row.append(marker, label);
      return row;
    }));
  }
  for (const check of byId("schedule-clip-facts").querySelectorAll("input")) check.disabled = Boolean(page.busy);
  updateClipConfirm(page);
}

function drawSchedule(page) {
  const { data } = page;
  const platform = platforms[page.platform];
  const job = data?.job;
  const preview = data?.preview;
  const telegram = readDateTime(data?.telegram_at) || telegramDate(page.row);
  const scheduled = readDateTime(job?.scheduled_at);
  const isLocked = lockedJobs.has(job?.status);
  const repostPreview = page.platform === "facebook" && data?.repost_preview === true;
  const canPrepareRepost = page.platform === "facebook" && data?.can_repost === true
    && !repostPreview && !page.checkFirst && !page.confirmAction;
  const previousUrl = page.platform === "facebook" ? data?.previous_url : null;
  const previousLink = byId("schedule-facebook-previous-link");
  const hasPrevious = typeof previousUrl === "string" && /^https:\/\/www\.facebook\.com\/[0-9]+\/posts\/[0-9]+$/.test(previousUrl);
  byId("schedule-facebook-links").hidden = !hasPrevious;
  if (hasPrevious) previousLink.href = previousUrl;
  else previousLink.removeAttribute("href");
  const saving = savingSchedule(page);
  const manual = isManual(page);
  const canCancel = page.platform !== "vk" && !page.checkFirst && cancellableJobs.has(job?.status);
  const canMark = manual && !page.checkFirst && job?.status === "manual_due";
  const canRetryPoll = page.platform === "threads" && !page.checkFirst
    && job?.status === "partial" && job.can_retry_poll === true;
  const canPrepareDiscussion = page.platform === "threads" && data?.can_prepare_discussion === true
    && ["skipped", "error"].includes(data.state) && !isLocked && !page.checkFirst && !page.confirmAction;
  const canPrepareClip = page.platform === "facebook" && data?.can_prepare_clip_review === true
    && ["skipped", "error"].includes(data.state) && !isLocked && !page.checkFirst && !page.confirmAction;
  const showClipReview = page.platform === "facebook" && data?.state === "clip_review" && !isLocked && !page.confirmAction;
  show("schedule-telegram-time", telegram ? `Telegram · ${printedDate(telegram)}` : "");
  const label = manual && job?.status === "queued" ? "Напоминание запланировано"
    : hasPrevious && job?.status === "sent" && (canPrepareRepost || repostPreview) ? "Текст опубликован"
    : job && Object.hasOwn(jobStatuses, job.status) ? jobStatuses[job.status] : "";
  show("schedule-job", label ? `${platform} · ${label}${scheduled ? ` · ${printedDate(scheduled)}` : ""}` : "");
  drawThreadsLinks(page);
  let notice = page.error || (["error", "skipped", "clip_review"].includes(data?.state) ? data.message : "");
  let tone = page.error || data?.state === "error" ? "error" : "";
  if (page.result) {
    if (page.result === "poll_sent") notice = "Опрос опубликован под видео.";
    else if (page.result === "poll_queued") notice = "Опрос поставлен в очередь под опубликованным видео.";
    else if (page.result === "marked") notice = `Публикация в ${platform} отмечена вручную.`;
    else if (page.result === "cancelled") notice = manual ? "Напоминание снято с расписания." : `Публикация в ${platform} снята с расписания.`;
    else notice = manual ? `Напоминание для ${platform} добавлено в календарь.` : `Публикация для ${platform} добавлена в календарь.`;
    tone = "success";
  } else if (!page.error && page.preparingDiscussion) {
    notice = "Готовлю вопрос и варианты для опроса…";
    tone = "";
  } else if (!page.error && page.clipAction) {
    notice = page.clipAction === "prepare_clip_review" ? "Смотрю кадры клипа и собираю детали…" : "Готовлю текст для Facebook…";
    tone = "";
  } else if (!notice && page.busy === "prepare_repost") {
    notice = "Открываю предпросмотр видео…";
  } else if (!notice && (page.busy === "prepare" || data?.state === "preparing")) {
    notice = `Готовлю версию для ${platform}. Это может занять минуту.`;
  } else if (!data && page.busy === "read") {
    notice = "Открываю пост…";
  }
  show("schedule-message", notice, tone);
  const connection = data?.connection;
  show("schedule-connection", connection?.message || (connection?.available === false ? `Подключение ${platform} недоступно.` : ""),
    connection?.available === false ? "error" : "");
  byId("schedule-back").disabled = saving;
  for (const button of schedulePlatforms) {
    button.setAttribute("aria-pressed", String(button.dataset.schedulePlatform === page.platform));
    button.disabled = saving;
  }
  byId("schedule-retry").hidden = !page.checkFirst || Boolean(page.busy);
  byId("schedule-prepare").hidden = isLocked || page.checkFirst || page.confirmAction || canPrepareDiscussion || canPrepareClip || canPrepareRepost
    || !["unprepared", "error"].includes(data?.state);
  byId("schedule-prepare").disabled = Boolean(page.busy);
  byId("schedule-prepare").textContent = `Подготовить для ${platform}`;
  byId("schedule-prepare-discussion").hidden = !canPrepareDiscussion;
  byId("schedule-prepare-discussion").disabled = Boolean(page.busy);
  byId("schedule-prepare-clip-review").hidden = !canPrepareClip;
  byId("schedule-prepare-clip-review").disabled = Boolean(page.busy);
  byId("schedule-prepare-repost").hidden = !canPrepareRepost;
  byId("schedule-prepare-repost").disabled = Boolean(page.busy);
  drawClipReview(page, showClipReview);
  byId("schedule-show-date").hidden = !scheduled || job.status !== "queued" || Boolean(page.confirmAction);
  byId("schedule-retry-poll").hidden = !canRetryPoll || Boolean(page.confirmAction);
  byId("schedule-retry-poll").disabled = Boolean(page.busy);
  byId("schedule-cancel").hidden = !canCancel || Boolean(page.confirmAction);
  byId("schedule-cancel").disabled = Boolean(page.busy);
  byId("schedule-mark").hidden = !canMark || Boolean(page.confirmAction);
  byId("schedule-mark").disabled = Boolean(page.busy);
  const cancelPrompt = canCancel && page.confirmAction === "cancel";
  const markPrompt = canMark && page.confirmAction === "mark_published";
  const retryPollPrompt = canRetryPoll && page.confirmAction === "retry_poll";
  byId("schedule-action-prompt").hidden = !cancelPrompt && !markPrompt && !retryPollPrompt;
  if (cancelPrompt || markPrompt || retryPollPrompt) {
    byId("schedule-action-question").textContent = retryPollPrompt ? "Отправить опрос ответом под опубликованным видео?"
      : markPrompt ? `Пост уже опубликован в ${platform}?`
      : manual ? `Снять напоминание для ${platform}?` : `Снять публикацию в ${platform} с расписания?`;
    const action = byId("schedule-action-submit");
    action.textContent = saving ? "Сохраняю…" : retryPollPrompt ? "Отправить опрос"
      : markPrompt ? "Да, опубликован" : "Снять";
    action.classList.toggle("danger-button", cancelPrompt);
    action.disabled = saving;
    byId("schedule-action-back").disabled = saving;
  }

  const showForm = (!isLocked || (repostPreview && job?.status === "sent"))
    && !page.confirmAction && data?.state === "ready" && preview?.choices?.length > 0;
  const showHandoff = manual && (job?.status === "manual_due" || job?.status === "manual_done") && Boolean(preview?.text);
  const showPreview = showForm || showHandoff;
  byId("schedule-form").hidden = !showForm;
  byId("schedule-repost-note").hidden = !showForm || !repostPreview;
  byId("schedule-preview-section").hidden = !showPreview;
  byId("schedule-handoff").hidden = !showHandoff;
  drawBudget(page, showForm);
  if (showHandoff) {
    const url = manualTarget(page);
    const link = byId("schedule-target");
    link.hidden = !url;
    if (url) {
      link.href = url;
      link.textContent = `Открыть ${platform}`;
    } else {
      link.removeAttribute("href");
    }
  }
  if (!showPreview) {
    if (page.shownPreview) clearScheduleMedia(page);
    page.shownPreview = null;
    byId("schedule-attachments").hidden = true;
    return;
  }
  const choices = preview.choices || [];
  byId("schedule-timing-title").textContent = manual ? "Когда напомнить"
    : repostPreview ? "Когда опубликовать видео в Facebook" : `Когда опубликовать в ${platform}`;
  const videoThread = choices.find((choice) => isVideoDiscussion(page, choice));
  byId("schedule-attachments-title").textContent = videoThread ? "Формат публикации" : showHandoff ? "Вложения" : "Что прикрепить";
  byId("schedule-attachments").hidden = choices.length < 2 && !choices.some((choice) => choice.media?.length);
  if (preview !== page.shownPreview) {
    const pollOptions = page.platform === "threads" && Array.isArray(preview.poll_options) ? preview.poll_options : [];
    byId("schedule-poll").hidden = pollOptions.length !== 2;
    byId("schedule-poll-options").replaceChildren(...pollOptions.map((option) => element("li", "", option)));
    const editorialNote = pollOptions.length === 2 || page.platform === "facebook" ? preview.editorial_note : "";
    byId("schedule-editorial-note").hidden = !editorialNote;
    byId("schedule-editorial-reason").textContent = editorialNote || "";
    show("schedule-preview-notes", preview.notes);
    show("schedule-copy-status", "");
    byId("schedule-source-note").hidden = !preview.needs_telegram;
    const compressed = page.selectCompressed && choices.find((choice) => choice.mode === "video");
    page.selectCompressed = false;
    const selected = compressed || videoThread || (choices.length === 1 || showHandoff ? choices[0] : null);
    byId("schedule-choices").replaceChildren(...choices.map((choice) => {
      const radio = element("input");
      radio.type = "radio";
      radio.name = "schedule-attachments";
      radio.checked = choice === selected;
      radio.addEventListener("change", () => selectScheduleChoice(page, choice));
      const item = element("label", "mode-choice");
      item.append(radio, element("span", "", choice.label));
      return item;
    }));
    page.shownPreview = preview;
    selectScheduleChoice(page, selected);
  }
  updateScheduleConfirm(page);
}

async function refreshSchedule(page, action = "read", fields = {}) {
  if (!page || schedulePage !== page || page.busy) return;
  window.clearTimeout(page.poll);
  page.busy = action;
  if (action === "prepare_discussion") page.preparingDiscussion = true;
  if (["prepare_clip_review", "confirm_clip_facts"].includes(action)) page.clipAction = action;
  page.error = "";
  page.result = "";
  drawSchedule(page);
  try {
    const data = await requestSchedule(page, action, fields);
    if (schedulePage !== page) return;
    page.data = data;
    if (data?.state !== "preparing") {
      page.preparingDiscussion = false;
      page.clipAction = "";
    }
    page.checkFirst = false;
    if (action === "schedule") {
      if (data?.job?.status === "queued") {
        page.result = "scheduled";
        state.rows = state.rows.filter((row) => row.platform !== page.platform || row.draft_id !== page.row.draft_id);
        state.rows.push({ platform: page.platform, draft_id: page.row.draft_id, title: page.row.title,
          status: "queued", scheduled_at: data.job.scheduled_at });
        load(true);
      } else {
        page.error = data?.message || `Проверь, сохранилось ли время для ${platforms[page.platform]}.`;
      }
    } else if (action === "cancel") {
      page.confirmAction = null;
      const restoredTextPost = page.platform === "facebook" && data?.job?.status === "sent" && typeof data.previous_url === "string";
      if (!data?.job || data.job.status === "cancelled" || restoredTextPost) {
        page.result = "cancelled";
        state.rows = state.rows.filter((row) => row.platform !== page.platform || row.draft_id !== page.row.draft_id);
        load(true);
      } else {
        page.error = data?.message || `Проверь, снята ли публикация в ${platforms[page.platform]} с расписания.`;
      }
    } else if (action === "mark_published") {
      page.confirmAction = null;
      if (data?.job?.status === "manual_done") {
        page.result = "marked";
        load(true);
      } else {
        page.error = data?.message || "Проверь, сохранилась ли отметка.";
      }
    } else if (action === "retry_poll") {
      page.confirmAction = null;
      const status = data?.job?.status;
      if (status === "sent" || status === "published") page.result = "poll_sent";
      else if (status === "queued" || status === "sending") page.result = "poll_queued";
      else page.error = data?.message || "Проверь статус опроса в календаре.";
      load(true);
    }
  } catch (error) {
    if (schedulePage !== page) return;
    page.error = error instanceof ScheduleRequestError ? error.message : scheduleErrorFallback;
    page.preparingDiscussion = false;
    page.clipAction = "";
    page.confirmAction = null;
    page.checkFirst = true;
  } finally {
    if (schedulePage === page) {
      page.busy = "";
      drawSchedule(page);
      if (!page.error && page.data?.state === "preparing" && !lockedJobs.has(page.data?.job?.status)) {
        page.poll = window.setTimeout(() => refreshSchedule(page), 1600);
      }
    }
  }
}

function telegramDate(row) {
  const telegram = row.platform === "telegram" ? row : state.rows.find((item) =>
    item.platform === "telegram" && item.draft_id === row.draft_id);
  return telegram ? eventTime(telegram) : null;
}

function releaseSchedule(page) {
  page.controller.abort();
  clearScheduleMedia(page);
  const video = byId("schedule-clip-video");
  if (video.hasAttribute("src")) {
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
  window.clearTimeout(page.poll);
}

function openSchedule(row, platform = row.platform === "telegram" ? "vk" : row.platform) {
  const previous = schedulePage;
  if (previous && (savingSchedule(previous) || previous.platform === platform)) return;
  if (previous) releaseSchedule(previous);
  const page = { row, platform, data: null, controller: new AbortController(), mediaUrls: [],
    scroll: previous ? previous.scroll : window.scrollY };
  schedulePage = page;
  byId("schedule-title").textContent = `${row.title || "Без заголовка"} #${row.draft_id}`;
  const today = dayString.format(new Date());
  const date = telegramDate(row);
  const telegramDay = date ? dayString.format(date) : "";
  byId("schedule-date").min = today;
  byId("schedule-date").value = telegramDay >= today ? telegramDay : today;
  byId("schedule-time").value = "";
  byId("calendar-content").hidden = true;
  byId("refresh").hidden = true;
  byId("message").hidden = true;
  byId("schedule-detail").hidden = false;
  if (!previous) {
    byId("schedule-title").focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  refreshSchedule(page);
}

function closeSchedule(showScheduled = false) {
  const page = schedulePage;
  if (!page || savingSchedule(page)) return;
  schedulePage = null;
  releaseSchedule(page);
  byId("schedule-detail").hidden = true;
  byId("calendar-content").hidden = false;
  byId("refresh").hidden = false;
  if (showScheduled) {
    const due = readDateTime(page.data?.job?.scheduled_at);
    if (due) state.selectedDay = calendarDay(due);
    state.platform = "all";
    platformFilter.value = "all";
  }
  render();
  const platform = showScheduled ? page.platform : page.row.platform;
  const card = byId("events").querySelector(`[data-open-schedule="${platform}:${Number(page.row.draft_id)}"]`);
  (card || byId("refresh")).focus({ preventScroll: true });
  window.scrollTo(0, showScheduled ? 0 : page.scroll);
}

for (const button of schedulePlatforms) {
  button.addEventListener("click", () => {
    if (schedulePage) openSchedule(schedulePage.row, button.dataset.schedulePlatform);
  });
}
byId("schedule-back").addEventListener("click", () => closeSchedule());
byId("schedule-show-date").addEventListener("click", () => closeSchedule(true));
byId("schedule-retry").addEventListener("click", () => refreshSchedule(schedulePage));
byId("schedule-prepare").addEventListener("click", () => refreshSchedule(schedulePage, "prepare"));
byId("schedule-prepare-discussion").addEventListener("click", () => refreshSchedule(schedulePage, "prepare_discussion"));
byId("schedule-prepare-clip-review").addEventListener("click", () => refreshSchedule(schedulePage, "prepare_clip_review"));
byId("schedule-prepare-repost").addEventListener("click", () => refreshSchedule(schedulePage, "prepare_repost"));
byId("schedule-confirm-clip-facts").addEventListener("click", () => {
  const page = schedulePage;
  if (!page || page.data?.state !== "clip_review" || byId("schedule-confirm-clip-facts").disabled) return;
  refreshSchedule(page, "confirm_clip_facts", { revision: page.clipRevision, factIds: [...page.clipSelected].sort((a, b) => a - b) });
});
byId("schedule-retry-poll").addEventListener("click", () => {
  if (!schedulePage || schedulePage.busy || schedulePage.data?.job?.can_retry_poll !== true) return;
  schedulePage.confirmAction = "retry_poll";
  drawSchedule(schedulePage);
  byId("schedule-action-back").focus();
});
byId("schedule-cancel").addEventListener("click", () => {
  if (!schedulePage || schedulePage.busy) return;
  schedulePage.confirmAction = "cancel";
  drawSchedule(schedulePage);
  byId("schedule-action-back").focus();
});
byId("schedule-mark").addEventListener("click", () => {
  if (!schedulePage || schedulePage.busy || schedulePage.data?.job?.status !== "manual_due") return;
  schedulePage.confirmAction = "mark_published";
  drawSchedule(schedulePage);
  byId("schedule-action-back").focus();
});
byId("schedule-action-back").addEventListener("click", () => {
  if (!schedulePage || savingSchedule(schedulePage)) return;
  const previous = schedulePage.confirmAction;
  schedulePage.confirmAction = null;
  drawSchedule(schedulePage);
  byId(previous === "retry_poll" ? "schedule-retry-poll" : previous === "mark_published" ? "schedule-mark" : "schedule-cancel").focus();
});
byId("schedule-action-submit").addEventListener("click", () => {
  const action = schedulePage?.confirmAction;
  if (["cancel", "mark_published", "retry_poll"].includes(action)) refreshSchedule(schedulePage, action);
});
byId("schedule-copy").addEventListener("click", async () => {
  const page = schedulePage;
  const text = page?.data?.preview?.text;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    if (schedulePage === page) show("schedule-copy-status", "Текст скопирован.");
  } catch {
    if (schedulePage !== page) return;
    const range = document.createRange();
    range.selectNodeContents(byId("schedule-preview"));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    show("schedule-copy-status", "Текст выделен. Скопируй его через меню выделения.");
  }
});
byId("schedule-target").addEventListener("click", (event) => {
  if (!schedulePage || typeof app?.openLink !== "function" || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const url = manualTarget(schedulePage);
  if (!url) return;
  app.openLink(url);
  event.preventDefault();
});
byId("schedule-media-retry").addEventListener("click", () => {
  if (schedulePage?.choice) selectScheduleChoice(schedulePage, schedulePage.choice);
});
byId("vk-compress").addEventListener("click", () => byId("vk-original").click());
byId("vk-original").addEventListener("change", async (event) => {
  const page = schedulePage;
  const file = event.target.files[0];
  event.target.value = "";
  if (!file || !page || page.platform !== "vk" || page.failedClip == null || page.busy) return;
  if (!file.size || file.size > 256_000_000) {
    show("schedule-media-status", "Выбери исходный MP4 или MOV до 256 МБ.");
    return;
  }
  const index = page.failedClip;
  page.busy = "compress";
  byId("vk-compress").hidden = byId("schedule-media-retry").hidden = true;
  updateScheduleConfirm(page);
  show("schedule-media-status", "Загружаю исходник и сжимаю видео до 20 МБ…");
  try {
    const response = await fetch("/api/publication-calendar/vk/clip", {
      method: "POST", headers: { "Content-Type": "application/octet-stream",
        "X-Telegram-Init-Data": app.initData, "X-Draft-Id": String(page.row.draft_id),
        "X-Clip-Index": String(index), "X-Approval": page.choice.approval },
      body: file, signal: page.controller.signal, cache: "no-store",
    });
    const data = await response.json();
    if (schedulePage !== page) return;
    if (!response.ok) throw new Error(data.message || "Обнови карточку VK и проверь статус видео.");
    page.data = data;
    page.selectCompressed = true;
  } catch (error) {
    if (schedulePage !== page) return;
    show("schedule-media-status", error.message || "Загрузка прервалась. Выбери файл ещё раз.");
    byId("vk-compress").hidden = byId("schedule-media-retry").hidden = false;
  } finally {
    if (schedulePage === page) {
      page.busy = "";
      drawSchedule(page);
    }
  }
});
byId("schedule-form").addEventListener("input", () => {
  if (schedulePage) updateScheduleConfirm(schedulePage);
});
byId("schedule-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const page = schedulePage;
  if (!page || !page.choice || byId("schedule-confirm").disabled) return;
  const { mode, approval } = page.choice;
  refreshSchedule(page, "schedule", { mode, approval, date: byId("schedule-date").value, time: byId("schedule-time").value });
});

function theme() {
  document.documentElement.dataset.theme = app?.colorScheme === "dark" ? "dark" : "light";
}

async function load(silent = false) {
  const message = byId("message");
  const refresh = byId("refresh");
  refresh.disabled = true;
  if (!silent) message.hidden = false;
  if (!app?.initData) {
    message.textContent = "Открой календарь через /schedule в личном чате с ботом.";
    refresh.disabled = false;
    return;
  }
  if (!silent) message.textContent = "Загружаю календарь…";
  try {
    const response = await fetch("/api/publication-calendar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initData: app.initData }),
      cache: "no-store",
    });
    if (response.status === 403) {
      if (!silent) {
        byId("calendar-content").hidden = true;
        message.textContent = "Календарь доступен владельцу. Если сессия истекла, открой его заново через /schedule.";
      }
      return;
    }
    if (!response.ok) throw new Error("calendar unavailable");
    const data = await response.json();
    if (!Array.isArray(data.rows)) throw new Error("invalid calendar");
    state.rows = data.rows.filter((row) => row && Object.hasOwn(platforms, row.platform));
    byId("calendar-content").hidden = Boolean(schedulePage);
    message.hidden = true;
    render();
  } catch {
    if (!silent) message.textContent = "Не удалось загрузить расписание. Нажми «Обновить календарь».";
  } finally {
    refresh.disabled = false;
  }
}

theme();
app?.onEvent?.("themeChanged", theme);
app?.ready?.();
byId("refresh").addEventListener("click", () => load());
load();
