"use strict";

/* ------------------------------------------------------------------ helpers */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const escapeHtml = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));

function downloadFilename(...parts) {
  const clean = parts
    .map((part) => String(part ?? "").replace(/[\\/:*?"<>|\r\n]+/g, " ").replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .join(" — ");
  return (clean || "audio").slice(0, 140);
}

const fmtChars = (value) => new Intl.NumberFormat("ru-RU").format(Number(value) || 0);

function pluralRu(value, one, few, many) {
  const n = Math.abs(Number(value) || 0) % 100;
  const n1 = n % 10;
  if (n > 10 && n < 20) return many;
  if (n1 > 1 && n1 < 5) return few;
  if (n1 === 1) return one;
  return many;
}

function fmtDuration(seconds) {
  const total = Math.max(0, Number(seconds) || 0);
  if (!total) return "—";
  if (total < 60) return `${Math.round(total)} с`;
  const hours = Math.floor(total / 3600);
  const minutes = Math.round((total % 3600) / 60);
  if (!hours) return `${minutes} мин`;
  return `${hours} ч ${minutes} мин`;
}

function fmtSize(bytes) {
  const value = Number(bytes) || 0;
  if (value > 1024 * 1024 * 1024) return `${(value / 1024 / 1024 / 1024).toFixed(1)} ГБ`;
  if (value > 1024 * 1024) return `${(value / 1024 / 1024).toFixed(0)} МБ`;
  return `${Math.max(1, Math.round(value / 1024))} КБ`;
}

const KIND_LABEL = { preset: "Базовый голос", design: "Создан по описанию", clone: "Клон голоса" };

const PRESET_DESCRIPTIONS_RU = {
  "Нина": "Тёплый, мягкий женский голос начала тридцати — спокойный и располагающий рассказчик.",
  "Артём": "Глубокий спокойный мужской голос сорока лет, уверенный и вдумчивый.",
  "Лада": "Светлый, живой молодой женский голос с лёгкой улыбкой; выразительная и ясная.",
  "Глеб": "Зрелый мужской голос пятидесяти лет, с лёгкой хрипотцой; мудрый и драматичный рассказчик.",
};

const JOB_LABEL = {
  render_chapter: "Озвучка главы",
  render_book: "Озвучка книги",
  preview: "Предпросмотр",
  design_voice: "Создание голоса",
  export: "Экспорт книги",
  render_batch: "Пакетная озвучка",
  export_batch: "Пакетный экспорт",
  director: "Авторежиссёр",
};

const FORMATS = {
  wav: { title: "WAV", note: "48 кГц, без сжатия" },
  mp3: { title: "MP3", note: "192 кбит/с, один файл" },
  m4b: { title: "M4B", note: "AAC с главами и метаданными" },
  zip: { title: "ZIP", note: "MP3 по отдельным главам" },
};

const COVER_PALETTE = [
  ["rgba(231,177,95,.32)", "rgba(104,201,193,.26)"],
  ["rgba(126,161,255,.30)", "rgba(231,177,95,.18)"],
  ["rgba(237,142,142,.26)", "rgba(126,161,255,.24)"],
  ["rgba(117,214,166,.24)", "rgba(104,201,193,.26)"],
  ["rgba(203,145,255,.24)", "rgba(231,177,95,.20)"],
];

const state = {
  route: { name: "projects" },
  section: "projects",
  status: null,
  styles: [],
  voices: [],
  projects: [],
  project: null,
  chapterId: null,
  chapter: null,
  pending: {},
  saveTimer: null,
  savePromise: null,
  lastSavedChapterId: null,
  previewJobId: null,
  previewAudioUrl: null,
  jobs: [],
  jobsInitialized: false,
  jobStatus: new Map(),
  polling: false,
  batchSelected: new Set(),
  modalSession: 0,
};

const modal = $("#modal");
const modalTitle = $("#modalTitle");
const modalBody = $("#modalBody");
const jobDock = $("#jobDock");

/* ------------------------------------------------------------------ api */

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = {};
  const hasBody = options.body !== undefined;
  if (method !== "GET" && method !== "HEAD") headers["X-Runa-Studio"] = "1";
  if (hasBody) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: hasBody ? JSON.stringify(options.body) : undefined,
      cache: "no-store",
    });
  } catch (error) {
    throw new Error("Сервер студии не отвечает. Проверьте, запущен ли он.");
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (error) {
    payload = null;
  }
  if (!response.ok) {
    let detail = payload && payload.detail;
    if (Array.isArray(detail)) {
      detail = detail.map((item) => item.msg || "некорректное значение").join("; ");
    }
    if (detail && typeof detail === "object") detail = JSON.stringify(detail);
    throw new Error(detail || `Ошибка сервера (HTTP ${response.status})`);
  }
  return payload;
}

/* ------------------------------------------------------------------ saving */

// В редакторе главы есть собственная функция saveNow; она публикуется в
// state.saveNow. Эта обёртка нужна обработчикам маршрута, задач и кнопок,
// которые живут вне renderProjectView.
async function saveNow() {
  if (state.saveNow) await state.saveNow();
}

/* ------------------------------------------------------------------ toast / modal */

function toast(message, kind = "info", timeout = 5200) {
  const host = $("#toasts");
  const element = document.createElement("div");
  element.className = `toast ${kind}`;
  element.textContent = message;
  host.appendChild(element);
  window.setTimeout(() => {
    element.classList.add("leaving");
    window.setTimeout(() => element.remove(), 280);
  }, timeout);
}

function openModal(title, html) {
  if (modal.open) modal.close();
  state.modalSession = (state.modalSession || 0) + 1;
  modalTitle.textContent = title;
  modalBody.innerHTML = html;
  modal.showModal();
}

function closeModal() {
  if (modal.open) modal.close();
}

function formError(form, message) {
  const element = form.querySelector("[data-form-error]");
  if (!element) {
    if (message) toast(message, "error");
    return;
  }
  element.textContent = message || "";
  element.classList.toggle("hidden", !message);
}

function confirmModal(title, messageHtml, confirmLabel = "Удалить", danger = true) {
  return new Promise((resolve) => {
    openModal(
      title,
      `<p class="muted" style="margin:0 0 4px;line-height:1.55">${messageHtml}</p>
       <div class="modal-actions">
         <button class="btn ghost" type="button" id="confirmNo">Отмена</button>
         <button class="btn ${danger ? "danger" : "primary"}" type="button" id="confirmYes">${escapeHtml(confirmLabel)}</button>
       </div>`
    );
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      closeModal();
      resolve(value);
    };
    $("#confirmNo").addEventListener("click", () => finish(false));
    $("#confirmYes").addEventListener("click", () => finish(true));
    modal.addEventListener(
      "close",
      () => {
        if (!settled) {
          settled = true;
          resolve(false);
        }
      },
      { once: true }
    );
  });
}

/* ------------------------------------------------------------------ status */

function updateEngineCard() {
  const card = $("#engineCard");
  if (!card) return;
  const engine = state.status && state.status.engine;
  if (!engine) {
    card.dataset.state = "error";
    card.innerHTML = `<span class="engine-dot"></span><div><strong>Движок</strong><small>Сервер недоступен</small></div>`;
    return;
  }
  const labels = {
    ready: "VoxCPM2 готова",
    loading: "Загрузка VoxCPM2…",
    idle: "VoxCPM2",
    error: "Ошибка движка",
    missing: "Модель не найдена",
  };
  let sub = "";
  if (engine.state === "ready") {
    sub = engine.gpu
      ? `${engine.gpu.name} · ${engine.gpu.free_gb.toFixed(1)} ГБ свободно`
      : "Локальный синтез 48 кГц";
  } else if (engine.state === "loading") {
    sub = "Первый запуск обычно 1–2 минуты";
  } else if (engine.state === "error") {
    sub = engine.error || "Проверьте логи запуска";
  } else if (engine.state === "missing") {
    sub = "Запустите setup или проверьте models/VoxCPM2";
  } else {
    sub = "Ожидание";
  }
  card.dataset.state = engine.state || "idle";
  card.innerHTML = `<span class="engine-dot"></span><div><strong>${escapeHtml(labels[engine.state] || "VoxCPM2")}</strong><small>${escapeHtml(sub)}</small></div>`;
}

async function refreshStatus() {
  try {
    const status = await api("/api/status");
    state.status = status;
    if (Array.isArray(status.styles) && status.styles.length) state.styles = status.styles;
    updateEngineCard();
  } catch (error) {
    updateEngineCard();
  }
}

/* ------------------------------------------------------------------ jobs */

function registerJob(job) {
  if (!job || !job.id) return;
  state.jobStatus.set(job.id, job.status || "queued");
  pollJobs();
}

function renderJobDock() {
  if (!jobDock) return;
  const running = state.jobs.find((job) => job.status === "running");
  const queued = state.jobs.filter((job) => job.status === "queued");
  const active = running || queued[0];
  if (!active) {
    jobDock.classList.add("hidden");
    jobDock.innerHTML = "";
    return;
  }
  const total = (running ? 1 : 0) + queued.length;
  const pct = Math.max(0, Math.min(100, (Number(active.progress) || 0) * 100));
  jobDock.classList.remove("hidden");
  jobDock.innerHTML = `
    <div class="job-dock-head">
      <span class="job-spinner"></span>
      <span class="job-dock-title">${escapeHtml(JOB_LABEL[active.type] || "Задача")}</span>
      ${total > 1 ? `<span class="job-dock-count">ещё ${total - 1} в очереди</span>` : ""}
      <button class="btn ghost small" type="button" data-cancel-job="${escapeHtml(active.id)}" ${active.cancel_requested ? "disabled" : ""}>${active.cancel_requested ? "Отмена…" : "Отменить"}</button>
    </div>
    <div class="job-progress"><div style="width:${pct.toFixed(1)}%"></div></div>
    <div class="job-message">${escapeHtml(active.message || "…")}</div>`;
  const cancelButton = jobDock.querySelector("[data-cancel-job]");
  if (cancelButton) {
    cancelButton.addEventListener("click", async () => {
      cancelButton.disabled = true;
      try {
        await api(`/api/jobs/${active.id}/cancel`, { method: "POST" });
        toast("Задача будет остановлена после текущего фрагмента.", "warn");
        await pollJobs();
      } catch (error) {
        toast(error.message, "error");
        cancelButton.disabled = false;
      }
    });
  }
}

async function pollJobs() {
  if (state.polling) return;
  state.polling = true;
  try {
    const jobs = await api("/api/jobs?limit=20");
    const fresh = !state.jobsInitialized;
    for (const job of jobs) {
      const previous = state.jobStatus.get(job.id);
      if (previous === undefined) {
        state.jobStatus.set(job.id, job.status);
        continue;
      }
      if (previous !== job.status) {
        state.jobStatus.set(job.id, job.status);
        if (!fresh && ["done", "error", "canceled"].includes(job.status)) {
          handleJobFinished(job);
        }
      }
    }
    state.jobs = jobs;
    state.jobsInitialized = true;
    renderJobDock();
  } catch (error) {
    // тихо: сервер может перезапускаться
  } finally {
    state.polling = false;
  }
}

async function handleJobFinished(job) {
  if (job.status === "canceled") {
    toast("Задача отменена.", "warn");
    if (job.type === "preview" && state.previewJobId === job.id) {
      state.previewJobId = null;
      if (state.updatePreviewBox) state.updatePreviewBox();
    }
    if (["render_chapter", "render_book", "export"].includes(job.type)) {
      await refreshProjectForJob(job);
    }
    if (["render_batch", "export_batch"].includes(job.type)) {
      await refreshProjectsViewIfNeeded();
    }
    return;
  }
  if (job.status === "error") {
    toast(`Не удалось выполнить: ${job.error || "неизвестная ошибка"}`, "error", 8000);
    if (job.type === "preview" && state.previewJobId === job.id) {
      state.previewJobId = null;
      if (state.updatePreviewBox) state.updatePreviewBox();
    }
    if (["render_chapter", "render_book", "export"].includes(job.type)) {
      await refreshProjectForJob(job);
    }
    if (["render_batch", "export_batch"].includes(job.type)) {
      await refreshProjectsViewIfNeeded();
    }
    return;
  }
  if (job.status !== "done") return;
  if (job.type === "preview") {
    if (state.previewJobId === job.id) {
      state.previewJobId = null;
      state.previewAudioUrl = job.result && job.result.audio_url;
      if (state.updatePreviewBox) state.updatePreviewBox();
    }
    return;
  }
  if (job.type === "design_voice") {
    toast("Образец голоса готов.", "success");
    await loadVoices();
    if (parseRoute().name === "voices") renderVoicesPage();
    else if (parseRoute().name === "project" && state.updateVoicePreview) state.updateVoicePreview();
    return;
  }
  if (job.type === "render_chapter" || job.type === "render_book") {
    toast(job.type === "render_chapter" ? "Глава озвучена." : "Озвучка книги завершена.", "success");
    const route = parseRoute();
    if (route.name === "project" && state.project && state.project.id === job.project_id) {
      await reloadProjectAfterJob();
    }
    return;
  }
  if (job.type === "export" && job.result) {
    const route = parseRoute();
    if (route.name === "project" && state.project && state.project.id === job.project_id) {
      await reloadProjectAfterJob();
    }
    openExportDoneModal(job.result);
    return;
  }
  if (job.type === "render_batch") {
    toast("Пакетная озвучка завершена.", "success");
    await refreshProjectsViewIfNeeded();
    if (job.result) openBatchResultModal(job.result, "render");
    return;
  }
  if (job.type === "export_batch") {
    toast("Пакетный экспорт завершён.", "success");
    await refreshProjectsViewIfNeeded();
    if (job.result) openBatchResultModal(job.result, "export");
    return;
  }
}

async function refreshProjectsViewIfNeeded() {
  if (parseRoute().name !== "projects") return;
  try {
    await loadProjects();
    renderProjectsPage();
  } catch (error) {
    // Не мешаем показать результат задачи, даже если библиотека не обновилась.
  }
}

async function refreshProjectForJob(job) {
  const route = parseRoute();
  if (
    job &&
    job.project_id &&
    route.name === "project" &&
    state.project &&
    state.project.id === job.project_id
  ) {
    await reloadProjectAfterJob();
  }
}

function openExportDoneModal(result) {
  openModal(
    "Аудиокнига готова",
    `<p class="muted" style="line-height:1.55;margin:0 0 10px">
       Файл <strong style="color:var(--text)">${escapeHtml(result.filename)}</strong>
       · ${escapeHtml(fmtDuration(result.duration))} · ${escapeHtml(fmtSize(result.size_bytes))}
     </p>
     <div class="modal-actions">
       <button class="btn ghost" type="button" id="exportClose">Закрыть</button>
        <a class="btn primary" href="${escapeHtml(result.download_url)}" download="${escapeHtml(result.filename || downloadFilename("audio"))}">Скачать файл</a>
     </div>`
  );
  const button = $("#exportClose");
  if (button) button.addEventListener("click", closeModal);
}

/* ------------------------------------------------------------------ routing */

function parseRoute() {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const parts = raw.split("/");
  if (parts[0] === "project" && parts[1]) return { name: "project", id: Number(parts[1]) };
  if (parts[0] === "voices") return { name: "voices" };
  return { name: "projects" };
}

function setActiveNav(name) {
  $$(".nav-link[data-nav]").forEach((element) => {
    element.classList.toggle("active", element.dataset.nav === name);
  });
}

let routeToken = 0;

async function handleRoute() {
  const token = ++routeToken;
  await saveNow();
  state.pending = {};
  const route = parseRoute();
  state.route = route;
  setActiveNav(route.name);
  try {
    if (route.name === "project") {
      const [voices, styles, project] = await Promise.all([
        api("/api/voices"),
        state.styles.length ? Promise.resolve(state.styles) : api("/api/styles"),
        api(`/api/projects/${route.id}`),
      ]);
      if (token !== routeToken) return;
      state.voices = voices;
      state.styles = styles;
      state.project = project;
      const chosen =
        project.chapters.find((item) => item.id === state.chapterId) ||
        project.chapters[0] ||
        null;
      state.chapterId = chosen ? chosen.id : null;
      state.chapter = chosen;
      state.previewJobId = null;
      state.previewAudioUrl = null;
      state.pending = {};
      renderProjectView();
    } else if (route.name === "voices") {
      state.project = null;
      state.chapter = null;
      state.chapterId = null;
      state.previewJobId = null;
      state.previewAudioUrl = null;
      state.voices = await api("/api/voices");
      if (token !== routeToken) return;
      renderVoicesPage();
    } else {
      state.project = null;
      state.chapter = null;
      state.chapterId = null;
      state.previewJobId = null;
      state.previewAudioUrl = null;
      state.projects = await api("/api/projects");
      if (token !== routeToken) return;
      renderProjectsPage();
    }
    window.scrollTo({ top: 0, behavior: "auto" });
  } catch (error) {
    if (token === routeToken) renderRouteError(error);
  }
}

function renderRouteError(error) {
  $("#view").innerHTML = `
    <div class="empty-state view-enter">
      <strong>Не удалось открыть раздел</strong>
      <p>${escapeHtml(error.message || "Неизвестная ошибка")}</p>
      <a class="btn" href="#/projects">К списку книг</a>
    </div>`;
}

/* ------------------------------------------------------------------ projects */

function projectCoverHtml(project) {
  const title = (project.title || "").trim();
  const initial = (title ? title[0] : "Р").toUpperCase();
  const colors = COVER_PALETTE[Number(project.id || 0) % COVER_PALETTE.length];
  return `<div class="project-cover" style="--cover-1:${colors[0]};--cover-2:${colors[1]}">
      <span class="cover-letter">${escapeHtml(initial)}</span>
      <span class="cover-glyph">ᚱ</span>
    </div>`;
}

function projectDotClass(project) {
  if (!project.chapter_count) return "";
  if (project.rendered_count >= project.chapter_count) return "done";
  if (project.rendered_count > 0) return "partial";
  return "";
}

function renderProjectsPage() {
  const projects = state.projects || [];
  const availableIds = new Set(projects.map((item) => item.id));
  state.batchSelected = new Set(
    [...(state.batchSelected || new Set())].filter((id) => availableIds.has(id))
  );
  const totalChapters = projects.reduce((sum, item) => sum + (item.chapter_count || 0), 0);
  const totalDuration = projects.reduce((sum, item) => sum + (item.total_duration || 0), 0);
  const cards = projects.map((project) => `
    <article class="project-card">
      <label class="project-check" title="Выбрать для пакетной обработки">
        <input type="checkbox" data-select-project="${project.id}" ${state.batchSelected.has(project.id) ? "checked" : ""}>
        <span class="project-check-box" aria-hidden="true"></span>
      </label>
      ${projectCoverHtml(project)}
      <div class="project-body">
        <h3>${escapeHtml(project.title)}</h3>
        <div class="project-author">${escapeHtml(project.author || "Без автора")}</div>
        <div class="project-desc">${escapeHtml(project.description || "Без описания")}</div>
        <div class="project-meta">
          <span><i class="progress-dot ${projectDotClass(project)}"></i>${project.rendered_count || 0} из ${project.chapter_count || 0} ${pluralRu(project.chapter_count || 0, "главы", "глав", "глав")}</span>
          <span>${fmtChars(project.char_count || 0)} знаков</span>
          ${project.total_duration ? `<span>${fmtDuration(project.total_duration)}</span>` : ""}
        </div>
      </div>
      <div class="project-actions">
        <button class="btn primary" type="button" data-open-project="${project.id}">Открыть книгу</button>
        <button class="btn ghost small" type="button" data-delete-project="${project.id}">Удалить</button>
      </div>
    </article>`).join("");

  $("#view").innerHTML = `
    <div class="view-enter">
      <div class="page-head">
        <div>
          <p class="eyebrow">Библиотека</p>
          <h1 class="page-title">Мои аудиокниги</h1>
          <p class="page-sub">Пишите главы, выбирайте голос и настроение, а «Руна» озвучит книгу целиком и соберёт её в WAV, MP3 или M4B.</p>
        </div>
        <div class="head-actions">
          <button class="btn ghost" id="importProjectBtn" type="button">Импорт TXT / EPUB</button>
          <button class="btn primary" id="newProjectBtn" type="button">+ Новая книга</button>
        </div>
      </div>
      ${projects.length ? `
        <div class="stats-row">
          <div class="stat"><strong>${projects.length}</strong> ${pluralRu(projects.length, "книга", "книги", "книг")}</div>
          <div class="stat"><strong>${totalChapters}</strong> ${pluralRu(totalChapters, "глава", "главы", "глав")}</div>
          <div class="stat"><strong>${fmtDuration(totalDuration)}</strong> озвучено</div>
        </div>
        <div class="batch-bar ${state.batchSelected.size ? "" : "hidden"}" id="batchBar">
          <span class="batch-count">Выбрано книг: <strong id="batchCount">${state.batchSelected.size}</strong></span>
          <div class="batch-actions">
            <button class="btn teal small" type="button" id="batchRenderBtn">Озвучить выбранные</button>
            <button class="btn primary small" type="button" id="batchExportBtn">Экспорт выбранных</button>
            <button class="btn ghost small" type="button" id="batchClearBtn">Сбросить</button>
          </div>
        </div>
        <div class="project-grid">${cards}</div>
      ` : `
        <div class="empty-state">
          <strong>Здесь начнётся ваша первая аудиокнига</strong>
          <p>Создайте проект, вставьте текст главы и выберите голос. Эмоции можно менять ремарками прямо в тексте.</p>
          <div class="empty-actions">
            <button class="btn primary" id="emptyNewProjectBtn" type="button">Создать книгу</button>
            <button class="btn ghost" id="emptyImportProjectBtn" type="button">Импортировать TXT / EPUB</button>
          </div>
        </div>
      `}
    </div>`;

  const newButton = $("#newProjectBtn") || $("#emptyNewProjectBtn");
  if (newButton) newButton.addEventListener("click", openNewProjectModal);
  const importButton = $("#importProjectBtn") || $("#emptyImportProjectBtn");
  if (importButton) importButton.addEventListener("click", openImportModal);

  const updateBatchBar = () => {
    const bar = $("#batchBar");
    const count = state.batchSelected.size;
    if (bar) bar.classList.toggle("hidden", count === 0);
    const label = $("#batchCount");
    if (label) label.textContent = String(count);
  };
  $$("[data-select-project]").forEach((checkbox) => {
    checkbox.addEventListener("change", () => {
      const id = Number(checkbox.dataset.selectProject);
      if (checkbox.checked) state.batchSelected.add(id);
      else state.batchSelected.delete(id);
      updateBatchBar();
    });
  });
  const batchClear = $("#batchClearBtn");
  if (batchClear) {
    batchClear.addEventListener("click", () => {
      state.batchSelected.clear();
      renderProjectsPage();
    });
  }
  const batchRender = $("#batchRenderBtn");
  if (batchRender) {
    batchRender.addEventListener("click", async () => {
      const ids = [...state.batchSelected];
      if (!ids.length) return;
      batchRender.disabled = true;
      try {
        const job = await api("/api/batch/render", {
          method: "POST",
          body: { project_ids: ids },
        });
        registerJob(job);
        toast(`Пакетная озвучка запущена: ${ids.length} книг(и).`);
      } catch (error) {
        toast(error.message, "error");
      } finally {
        batchRender.disabled = false;
      }
    });
  }
  const batchExport = $("#batchExportBtn");
  if (batchExport) {
    batchExport.addEventListener("click", () => {
      openBatchExportModal([...state.batchSelected]);
    });
  }
  $$("[data-open-project]").forEach((button) => {
    button.addEventListener("click", () => {
      window.location.hash = `#/project/${button.dataset.openProject}`;
    });
  });
  $$("[data-delete-project]").forEach((button) => {
    button.addEventListener("click", async () => {
      const project = projects.find((item) => item.id === Number(button.dataset.deleteProject));
      if (!project) return;
      const ok = await confirmModal(
        "Удалить книгу?",
        `Книга «${escapeHtml(project.title)}», её главы, озвученные файлы и задачи будут удалены без возможности восстановления.`,
        "Удалить книгу"
      );
      if (!ok) return;
      try {
        await api(`/api/projects/${project.id}`, { method: "DELETE" });
        toast("Книга удалена.");
        await loadProjects();
        renderProjectsPage();
      } catch (error) {
        toast(error.message, "error");
      }
    });
  });
}

async function loadProjects() {
  state.projects = await api("/api/projects");
}

function openNewProjectModal() {
  openModal(
    "Новая аудиокнига",
    `<form id="newProjectForm">
      <div class="form-error hidden" data-form-error></div>
      <div class="field">
        <label for="newProjectTitle">Название книги</label>
        <input class="input" id="newProjectTitle" name="title" required maxlength="220" placeholder="Например, «Тени старого города»">
      </div>
      <div class="field">
        <label for="newProjectAuthor">Автор</label>
        <input class="input" id="newProjectAuthor" name="author" maxlength="180" placeholder="Имя автора">
      </div>
      <div class="field">
        <label for="newProjectDescription">Описание</label>
        <textarea class="input" id="newProjectDescription" name="description" maxlength="1200" placeholder="Жанр, настроение, заметка для себя…"></textarea>
      </div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="newProjectCancel">Отмена</button>
        <button class="btn primary" type="submit">Создать книгу</button>
      </div>
    </form>`
  );
  $("#newProjectCancel").addEventListener("click", closeModal);
  const form = $("#newProjectForm");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const project = await api("/api/projects", {
        method: "POST",
        body: {
          title: form.elements.title.value,
          author: form.elements.author.value,
          description: form.elements.description.value,
        },
      });
      closeModal();
      state.chapterId = null;
      window.location.hash = `#/project/${project.id}`;
    } catch (error) {
      formError(form, error.message);
      button.disabled = false;
    }
  });
  const input = $("#newProjectTitle");
  if (input) input.focus();
}

function openImportModal() {
  openModal(
    "Импорт книги",
    `<form id="importForm">
      <div class="form-error hidden" data-form-error></div>
      <div class="upload-box">
        <label class="field-label" for="importFile">Файл TXT или EPUB</label>
        <input id="importFile" name="file" type="file" accept=".txt,.text,.md,.markdown,.epub,text/plain,application/epub+zip">
        <small id="importFileInfo">Текст или EPUB без DRM. Для EPUB главы берутся из структуры книги; для TXT — по заголовкам «Глава», «Часть» или крупным фрагментам.</small>
      </div>
      <div class="field" style="margin-top:14px">
        <label for="importSplit">Как разбить на главы</label>
        <select class="input" id="importSplit" name="split_mode">
          <option value="auto">Автоматически (главы книги / части текста)</option>
          <option value="single">Одной главой</option>
        </select>
      </div>
      <div class="field">
        <label for="importTitle">Название книги (необязательно)</label>
        <input class="input" id="importTitle" name="title" maxlength="220" placeholder="Оставьте пустым — возьмём из EPUB или имени файла">
      </div>
      <div class="field">
        <label for="importAuthor">Автор (необязательно)</label>
        <input class="input" id="importAuthor" name="author" maxlength="180" placeholder="Если в файле нет автора">
      </div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="importCancel">Отмена</button>
        <button class="btn primary" type="submit">Импортировать</button>
      </div>
    </form>`
  );
  const form = $("#importForm");
  const fileInput = $("#importFile");
  $("#importCancel").addEventListener("click", closeModal);
  fileInput.addEventListener("change", () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    $("#importFileInfo").textContent = `${file.name} · ${fmtSize(file.size)}`;
    const titleInput = $("#importTitle");
    if (titleInput && !titleInput.value.trim()) {
      titleInput.placeholder = file.name.replace(/\.[^.]+$/, "");
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      formError(form, "Выберите файл TXT или EPUB.");
      return;
    }
    if (file.size > 80 * 1024 * 1024) {
      formError(form, "Файл больше 80 МБ.");
      return;
    }
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const originalLabel = button.textContent;
    button.textContent = "Импортирую…";
    try {
      const content = await readFileAsBase64(file);
      const project = await api("/api/import", {
        method: "POST",
        body: {
          filename: file.name,
          content_base64: content,
          split_mode: form.elements.split_mode.value,
          title: form.elements.title.value,
          author: form.elements.author.value,
        },
      });
      closeModal();
      state.chapterId = null;
      toast(`Книга импортирована: глав — ${project.chapter_count}.`, "success");
      window.location.hash = `#/project/${project.id}`;
    } catch (error) {
      formError(form, error.message);
      button.disabled = false;
      button.textContent = originalLabel;
    }
  });
  const fileLabel = $("#importFile");
  if (fileLabel) fileLabel.focus();
}

function openBatchExportModal(projectIds) {
  const ids = (projectIds || []).map(Number).filter(Boolean);
  if (!ids.length) return;
  const projects = state.projects.filter((project) => ids.includes(project.id));
  const stale = projects.reduce((sum, project) => sum + (project.needs_render_count || 0), 0);
  let selected = "mp3";
  const cards = Object.entries(FORMATS).map(([key, info]) => `
    <button class="format-card ${key === selected ? "active" : ""}" type="button" data-format-card="${key}">
      <strong>${escapeHtml(info.title)}</strong>
      <span>${escapeHtml(info.note)}</span>
    </button>`).join("");
  openModal(
    "Пакетный экспорт",
    `<p class="muted" style="margin:0 0 13px;line-height:1.55">
       Книг выбрано: <strong style="color:var(--amber-bright)">${projects.length}</strong>.
       ${stale ? `Перед экспортом будет озвучено глав: <strong style="color:var(--amber-bright)">${stale}</strong>. ` : ""}
       Каждая книга будет собрана отдельным файлом.
     </p>
     <div class="format-grid" id="formatGrid">${cards}</div>
     <div class="modal-actions">
       <button class="btn ghost" type="button" id="batchExportCancel">Отмена</button>
       <button class="btn primary" type="button" id="batchExportStart">Собрать книги</button>
     </div>`
  );
  $("#batchExportCancel").addEventListener("click", closeModal);
  const grid = $("#formatGrid");
  grid.addEventListener("click", (event) => {
    const card = event.target.closest("[data-format-card]");
    if (!card) return;
    selected = card.dataset.formatCard;
    $$("[data-format-card]", grid).forEach((item) => item.classList.toggle("active", item === card));
  });
  $("#batchExportStart").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    closeModal();
    try {
      const job = await api("/api/batch/export", {
        method: "POST",
        body: { project_ids: ids, format: selected },
      });
      registerJob(job);
      toast(`Пакетный экспорт ${FORMATS[selected].title} запущен.`);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });
}

function openBatchResultModal(result, kind) {
  const results = result.results || [];
  const errors = result.errors || [];
  const warnings = result.warnings || [];
  const downloadRows = results.map((item) => `
    <li>
      <strong>${escapeHtml(item.title || ("Книга " + item.project_id))}</strong>
      ${item.filename ? `<span class="muted"> — ${escapeHtml(item.filename)}, ${escapeHtml(fmtDuration(item.duration))}, ${escapeHtml(fmtSize(item.size_bytes))}</span><br><a class="btn teal small" href="${escapeHtml(item.download_url)}" download="${escapeHtml(item.filename)}">Скачать</a>` : ""}
    </li>`).join("");
  const resultRows = results.map((item) => `
    <li><strong>${escapeHtml(item.title || ("Книга " + item.project_id))}</strong> — озвучено ${item.rendered_chapters} из ${item.planned_chapters || item.rendered_chapters} глав</li>`).join("");
  const errorRows = errors.map((item) => `
    <li>${escapeHtml(item.project_title || "")}${item.chapter_title ? ` · ${escapeHtml(item.chapter_title)}` : ""}: ${escapeHtml(item.error || "")}</li>`).join("");
  const warningRows = warnings.map((item) => `
    <li>${escapeHtml(item.project_title || "")}${item.chapter_title ? ` · ${escapeHtml(item.chapter_title)}` : ""}: ${escapeHtml(item.message || "")}</li>`).join("");
  const title = kind === "export" ? "Пакетный экспорт готов" : "Пакетная озвучка завершена";
  openModal(
    title,
    `<div class="batch-result">
      ${kind === "export" && downloadRows ? `<ul class="batch-file-list">${downloadRows}</ul>` : ""}
      ${kind !== "export" && resultRows ? `<ul class="batch-result-list">${resultRows}</ul>` : ""}
      ${errorRows ? `<h3 style="color:var(--rose);margin:16px 0 6px;font-family:var(--font-display);font-weight:500">Ошибки</h3><ul class="batch-error-list">${errorRows}</ul>` : ""}
      ${warningRows ? `<h3 style="color:var(--amber-bright);margin:16px 0 6px;font-family:var(--font-display);font-weight:500">Предупреждения</h3><ul class="batch-warning-list">${warningRows}</ul>` : ""}
      ${!downloadRows && !resultRows && !errorRows && !warningRows ? `<p class="muted">Задача завершена.</p>` : ""}
      <div class="modal-actions">
        <button class="btn primary" type="button" id="batchResultClose">Закрыть</button>
      </div>
    </div>`
  );
  const close = $("#batchResultClose");
  if (close) close.addEventListener("click", closeModal);
}

/* ------------------------------------------------------------------ studio */

function activeChapter() {
  return state.chapter;
}

function selectedVoice() {
  if (!state.chapter) return null;
  return state.voices.find((voice) => voice.id === state.chapter.voice_id) || null;
}

function styleByKey(key) {
  return state.styles.find((item) => item.key === key) || null;
}

function chapterRailHtml() {
  const project = state.project;
  if (!project) return "";
  const chapters = project.chapters || [];
  return chapters.map((chapter, index) => {
    const active = chapter.id === state.chapterId;
    const dot = chapter.audio_url && !chapter.needs_render ? "done" : (chapter.audio_url || chapter.text ? "pending" : "");
    return `<div class="chapter-item ${active ? "active" : ""}" data-chapter-id="${chapter.id}">
      <button class="chapter-select" type="button">
        <span class="chapter-num">${String(index + 1).padStart(2, "0")}</span>
        <span style="min-width:0">
          <span class="chapter-name">${escapeHtml(chapter.title)}</span>
          <span class="chapter-sub">${fmtChars(chapter.text.length)} зн.${chapter.audio_url && !chapter.needs_render ? " · озвучено" : ""}</span>
        </span>
      </button>
      <span class="chapter-status ${dot}" title="${dot === "done" ? "Озвучено" : "Есть неозвученный текст"}"></span>
      <span class="chapter-move">
        <button class="move-btn" type="button" data-move="up" data-chapter-id="${chapter.id}" ${index === 0 ? "disabled" : ""} aria-label="Выше">▲</button>
        <button class="move-btn" type="button" data-move="down" data-chapter-id="${chapter.id}" ${index === chapters.length - 1 ? "disabled" : ""} aria-label="Ниже">▼</button>
      </span>
    </div>`;
  }).join("");
}

function styleChipsHtml(selectedKey) {
  return (state.styles || []).map((style) => `
    <button class="style-chip ${style.key === "custom" ? "style-chip-custom" : ""} ${style.key === selectedKey ? "active" : ""}"
      type="button" data-style="${escapeHtml(style.key)}" title="${escapeHtml(style.hint || "")}">
      ${escapeHtml(style.label)}
    </button>`).join("");
}

function voicePreviewHtml() {
  const voice = selectedVoice();
  if (!voice) return `<span class="voice-empty">Голос не выбран.</span>`;
  if (voice.preview_url) return `<audio controls preload="metadata" src="${escapeHtml(voice.preview_url)}"></audio>`;
  return `<span class="voice-empty">${voice.kind === "clone" ? "Запись загружена, но файл недоступен." : "Образец этого голоса будет создан при первой озвучке."}</span>`;
}

function audioAreaHtml(chapter) {
  if (!chapter || !chapter.audio_url) {
    return `<span class="voice-empty">Аудио ещё не создано. Нажмите «Озвучить главу».</span>`;
  }
  const stale = chapter.needs_render ? ` <span class="audio-stale">· требуется переозвучка</span>` : "";
  const wavFilename = downloadFilename(state.project && state.project.title, chapter.title) + ".wav";
  return `<audio controls preload="metadata" src="${escapeHtml(chapter.audio_url)}"></audio>
    <div class="audio-meta">
      <span>${escapeHtml(fmtDuration(chapter.audio_duration || 0))}${stale}</span>
      <a href="${escapeHtml(chapter.audio_url)}" download="${escapeHtml(wavFilename)}">Скачать WAV</a>
    </div>`;
}

function renderStateText(chapter) {
  if (!chapter) return "";
  if (!chapter.audio_url) return "Не озвучено";
  return chapter.needs_render ? "Требуется переозвучка" : "Озвучено";
}

function renderProjectView() {
  const project = state.project;
  const chapter = activeChapter();
  if (!project) return;
  if (!chapter) {
    $("#view").innerHTML = `<div class="empty-state"><strong>В книге нет глав</strong><p>Добавьте первую главу.</p></div>`;
    return;
  }
  const voice = selectedVoice();
  const view = $("#view");
  view.innerHTML = `
    <div class="view-enter">
      <div class="studio-head">
        <div>
          <a class="back-link" href="#/projects">← Все книги</a>
          <div class="studio-title-row">
            <h1>${escapeHtml(project.title)}</h1>
            <button class="btn ghost small" id="projectSettingsBtn" type="button">Изменить</button>
          </div>
          <div class="studio-author">${escapeHtml(project.author || "Автор не указан")}</div>
          <div class="studio-progress" id="projectProgress"></div>
        </div>
        <div class="head-actions">
          <button class="btn teal" id="renderBookBtn" type="button">Озвучить книгу</button>
          <button class="btn primary" id="exportBtn" type="button">Экспорт</button>
        </div>
      </div>
      <div class="studio">
        <aside class="panel chapters-panel">
          <div class="panel-head">
            <div>
              <p class="eyebrow">Структура</p>
              <h2>Главы</h2>
            </div>
            <button class="btn icon" id="addChapterBtn" type="button" title="Добавить главу" aria-label="Добавить главу">+</button>
          </div>
          <div class="chapter-list" id="chapterList">${chapterRailHtml()}</div>
          <div class="chapter-foot">
            <button class="btn ghost small" id="deleteChapterBtn" type="button">Удалить главу</button>
          </div>
        </aside>
        <section class="editor-panel">
          <div class="editor-top">
            <input class="chapter-title-input" id="chapterTitleInput" value="" maxlength="220" placeholder="Название главы" aria-label="Название главы">
            <span class="editor-badge" id="renderStateBadge"></span>
          </div>
          <textarea class="editor-textarea" id="chapterText" spellcheck="false" placeholder="Вставьте сюда текст главы…"></textarea>
          <div class="editor-footer">
            <span><strong id="charCount">0</strong> знаков · <strong id="wordCount">0</strong> слов</span>
            <span class="save-state" id="saveState">Сохранено</span>
          </div>
          <div class="editor-hint">
            Ремарки для актёров: <code>[[эмоция: шёпот]]</code> <code>[[голос: Артём]]</code> <code>[[пауза: 1.5]]</code> — действуют до следующей ремарки.
          </div>
        </section>
        <aside class="panel speech-panel">
          <div class="panel-head">
            <div>
              <p class="eyebrow">Голос и настроение</p>
              <h2>Речь</h2>
            </div>
          </div>
          <div class="speech-body">
            <div class="speech-block">
              <label class="field-label" for="voiceSelect">Голос <em id="voiceKindLabel"></em></label>
              <select class="input" id="voiceSelect"></select>
              <div class="voice-preview" id="voicePreview">${voicePreviewHtml()}</div>
            </div>
            <div class="speech-block">
              <div class="field-label">Эмоция и стиль <em>для всей главы</em></div>
              <div class="style-grid" id="styleGrid">${styleChipsHtml(chapter.style_key)}</div>
              <div id="customStyleWrap" class="${chapter.style_key === "custom" ? "" : "hidden"}">
                <textarea class="input custom-style" id="customStyleInput" maxlength="600" placeholder="Например: read slowly, with a warm, thoughtful, slightly melancholic tone">${escapeHtml(chapter.style_custom || "")}</textarea>
                <p class="field-hint">Своя режиссёрская ремарка. Лучше всего работает по-английски; можно и по-русски.</p>
              </div>
            </div>
            <div class="speech-block">
              <label class="check-row">
                <input type="checkbox" id="normalizeCheck" ${chapter.normalize_text ? "checked" : ""}>
                <span>Нормализовать числа, даты, проценты и сокращения</span>
              </label>
              <p class="field-hint">«35%» станет «тридцать пять процентов», «т.е.» — «то есть», «2026 году» — «две тысячи двадцать шестом году».</p>
            </div>
            <div class="speech-block">
              <div class="field-label">Режиссура <em>Ollama и диалоги</em></div>
              <div class="render-actions">
                <button class="btn ghost" id="directorBtn" type="button" title="Расставить эмоции и паузы с помощью локальной Ollama">Авторежиссёр</button>
                <button class="btn ghost" id="dialogueBtn" type="button" title="Найти реплики и назначить им голоса">Диалоги</button>
              </div>
              ${chapter.can_restore ? `<button class="btn ghost small" id="undoMarkupBtn" type="button">↩ Вернуть текст до разметки</button>` : ""}
              <p class="field-hint">Авторежиссёр только добавляет ремарки, не меняя слова. Для диалогов можно назначить репликам разные голоса через <code>[[голос: Имя]]</code>.</p>
            </div>
            <div class="speech-block">
              <div id="audioArea" class="audio-box">${audioAreaHtml(chapter)}</div>
              <div class="render-actions">
                <button class="btn primary" id="renderChapterBtn" type="button">Озвучить главу</button>
                <button class="btn ghost" id="previewChapterBtn" type="button">Прослушать фрагмент</button>
              </div>
              <div class="preview-audio" id="previewAudio"></div>
              <p class="render-note" id="renderNote"></p>
            </div>
          </div>
        </aside>
      </div>
    </div>`;

  // Поля ввода значениями, а не HTML-экранированием.
  const titleInput = $("#chapterTitleInput");
  const textArea = $("#chapterText");
  titleInput.value = chapter.title || "";
  textArea.value = chapter.text || "";

  // Голоса.
  const voiceSelect = $("#voiceSelect");
  const voicesSorted = [...state.voices].sort((a, b) => {
    const rank = { preset: 0, design: 1, clone: 2 };
    return (rank[a.kind] ?? 3) - (rank[b.kind] ?? 3) || a.id - b.id;
  });
  voiceSelect.innerHTML = voicesSorted.map((item) => `
    <option value="${item.id}" ${item.id === chapter.voice_id ? "selected" : ""}>
      ${escapeHtml(item.name)}${item.kind === "preset" ? " · базовый" : item.kind === "clone" ? " · клон" : ""}
    </option>`).join("");
  if (!voice && voicesSorted.length) {
    voiceSelect.value = String(voicesSorted[0].id);
  }

  const updateHeaderProgress = () => {
    const progress = $("#projectProgress");
    if (!progress) return;
    const chapters = state.project.chapters;
    const fresh = chapters.filter((item) => item.audio_url && !item.needs_render).length;
    const stale = chapters.filter((item) => item.needs_render && item.text).length;
    progress.textContent = `Глав: ${chapters.length} · озвучено: ${fresh}${stale ? ` · требуют озвучки: ${stale}` : ""}`;
  };
  updateHeaderProgress();

  const updateBadge = () => {
    const badge = $("#renderStateBadge");
    if (!badge) return;
    badge.textContent = renderStateText(state.chapter);
  };
  updateBadge();

  const refreshRail = () => {
    const list = $("#chapterList");
    if (list) list.innerHTML = chapterRailHtml();
    updateHeaderProgress();
  };

  const refreshAudioArea = () => {
    const area = $("#audioArea");
    if (area) area.innerHTML = audioAreaHtml(state.chapter);
    updateBadge();
    const note = $("#renderNote");
    if (note) {
      note.textContent = state.jobStatus.size
        ? "Задачи выполняются по очереди на вашей видеокарте. Прогресс — внизу справа."
        : "Текст и ремарки сохраняются автоматически. Эмоции внутри текста меняют настроение со следующей фразы.";
    }
  };

  const updateCounts = () => {
    const chars = $("#charCount");
    const words = $("#wordCount");
    const text = state.chapter.text || "";
    if (chars) chars.textContent = fmtChars(text.length);
    if (words) words.textContent = fmtChars(text.trim() ? text.trim().split(/\s+/).length : 0);
  };
  updateCounts();
  refreshAudioArea();

  // ------------------------------------------------------------------ save helpers

  const setSaveState = (mode) => {
    const element = $("#saveState");
    if (!element) return;
    element.classList.remove("saving", "error");
    if (mode === "saving") {
      element.textContent = "Сохраняю…";
      element.classList.add("saving");
    } else if (mode === "error") {
      element.textContent = "Ошибка сохранения";
      element.classList.add("error");
    } else {
      element.textContent = "Сохранено";
    }
  };

  const markAudioDirty = () => {
    if (!state.chapter) return;
    state.chapter.needs_render = true;
    refreshAudioArea();
    refreshRail();
  };

  const scheduleSave = (delay = 700) => {
    window.clearTimeout(state.saveTimer);
    state.saveTimer = window.setTimeout(() => { saveNow(); }, delay);
  };

  const saveNow = async () => {
    window.clearTimeout(state.saveTimer);
    state.saveTimer = null;
    if (!state.project || !state.chapter) return;
    if (state.savePromise) {
      try { await state.savePromise; } catch (error) { /* обработано ниже */ }
    }
    const keys = Object.keys(state.pending);
    if (!keys.length) return;
    const chapterId = state.chapter.id;
    const fields = {};
    for (const key of keys) fields[key] = state.chapter[key];
    setSaveState("saving");
    const promise = (async () => {
      try {
        const updated = await api(`/api/chapters/${chapterId}`, {
          method: "PATCH",
          body: fields,
        });
        if (!state.project || state.chapterId !== chapterId) return;
        for (const key of keys) {
          if (state.chapter[key] === fields[key]) delete state.pending[key];
        }
        const local = state.chapter;
        const merged = { ...local, ...updated };
        for (const key of Object.keys(state.pending)) merged[key] = local[key];
        if (
          state.pending.text ||
          state.pending.voice_id ||
          state.pending.style_key ||
          state.pending.style_custom ||
          state.pending.normalize_text
        ) {
          merged.needs_render = true;
        }
        state.chapter = merged;
        const index = state.project.chapters.findIndex((item) => item.id === chapterId);
        if (index >= 0) state.project.chapters[index] = merged;
        setSaveState(Object.keys(state.pending).length ? "saving" : "saved");
        updateCounts();
        refreshAudioArea();
        refreshRail();
      } catch (error) {
        setSaveState("error");
        toast(`Не удалось сохранить: ${error.message}`, "error");
      } finally {
        state.savePromise = null;
        if (Object.keys(state.pending).length) scheduleSave(350);
      }
    })();
    state.savePromise = promise;
    await promise;
  };

  // Пробрасываем saveNow наружу, чтобы им могли пользоваться обработчики маршрута и задач.
  state.saveNow = saveNow;

  // ------------------------------------------------------------------ voice / style

  const updateVoicePreview = () => {
    const preview = $("#voicePreview");
    if (preview) preview.innerHTML = voicePreviewHtml();
    const kind = $("#voiceKindLabel");
    if (kind) {
      const current = selectedVoice();
      kind.textContent = current ? (KIND_LABEL[current.kind] || "") : "";
    }
  };
  state.updateVoicePreview = updateVoicePreview;

  const syncStyleUi = () => {
    $$("#styleGrid [data-style]").forEach((button) => {
      button.classList.toggle("active", button.dataset.style === state.chapter.style_key);
    });
    const wrap = $("#customStyleWrap");
    if (wrap) wrap.classList.toggle("hidden", state.chapter.style_key !== "custom");
  };

  voiceSelect.addEventListener("change", async () => {
    state.chapter.voice_id = Number(voiceSelect.value);
    state.pending.voice_id = true;
    markAudioDirty();
    updateVoicePreview();
    setSaveState("saving");
    scheduleSave(250);
  });

  $("#styleGrid").addEventListener("click", (event) => {
    const button = event.target.closest("[data-style]");
    if (!button) return;
    const style = button.dataset.style;
    if (!style || state.chapter.style_key === style) return;
    state.chapter.style_key = style;
    state.pending.style_key = true;
    markAudioDirty();
    syncStyleUi();
    if (style === "custom") {
      const input = $("#customStyleInput");
      if (input) input.focus();
    }
    setSaveState("saving");
    scheduleSave(250);
  });

  const customInput = $("#customStyleInput");
  if (customInput) {
    customInput.addEventListener("input", () => {
      state.chapter.style_custom = customInput.value;
      state.pending.style_custom = true;
      markAudioDirty();
      setSaveState("saving");
      scheduleSave();
    });
  }

  const normalizeCheck = $("#normalizeCheck");
  if (normalizeCheck) {
    normalizeCheck.addEventListener("change", () => {
      state.chapter.normalize_text = normalizeCheck.checked;
      state.pending.normalize_text = true;
      markAudioDirty();
      setSaveState("saving");
      scheduleSave(250);
    });
  }

  // ------------------------------------------------------------------ editor

  titleInput.addEventListener("input", () => {
    state.chapter.title = titleInput.value;
    state.pending.title = true;
    setSaveState("saving");
    const activeName = $(`.chapter-item[data-chapter-id="${state.chapter.id}"] .chapter-name`);
    if (activeName) activeName.textContent = titleInput.value || "Без названия";
    scheduleSave();
  });

  textArea.addEventListener("input", () => {
    state.chapter.text = textArea.value;
    state.pending.text = true;
    markAudioDirty();
    updateCounts();
    setSaveState("saving");
    scheduleSave();
  });

  textArea.addEventListener("keydown", (event) => {
    if (event.key === "Tab") {
      event.preventDefault();
      const start = textArea.selectionStart;
      const end = textArea.selectionEnd;
      textArea.value = textArea.value.slice(0, start) + "    " + textArea.value.slice(end);
      textArea.selectionStart = textArea.selectionEnd = start + 4;
      textArea.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });

  // ------------------------------------------------------------------ preview

  const updatePreviewBox = () => {
    const box = $("#previewAudio");
    if (!box) return;
    if (state.previewAudioUrl) {
      box.innerHTML = `<audio controls preload="metadata" src="${escapeHtml(state.previewAudioUrl)}"></audio>`;
    } else if (state.previewJobId) {
      box.innerHTML = `<span class="voice-empty">Готовлю фрагмент…</span>`;
    } else {
      box.innerHTML = "";
    }
  };
  state.updatePreviewBox = updatePreviewBox;
  updatePreviewBox();

  const renderButton = $("#renderChapterBtn");
  const previewButton = $("#previewChapterBtn");
  if (renderButton) {
    renderButton.addEventListener("click", async () => {
      await saveNow();
      if (!state.chapter || !String(state.chapter.text || "").trim()) {
        toast("Сначала добавьте текст главы.", "warn");
        return;
      }
      renderButton.disabled = true;
      try {
        const job = await api(`/api/chapters/${state.chapter.id}/render`, { method: "POST" });
        registerJob(job);
        toast("Глава поставлена в очередь на озвучку.");
      } catch (error) {
        toast(error.message, "error");
      } finally {
        renderButton.disabled = false;
      }
    });
  }
  if (previewButton) {
    previewButton.addEventListener("click", async () => {
      await saveNow();
      if (!state.chapter || !String(state.chapter.text || "").trim()) {
        toast("Сначала добавьте текст главы.", "warn");
        return;
      }
      const start = textArea.selectionStart || 0;
      const end = textArea.selectionEnd || 0;
      let snippet = start !== end ? state.chapter.text.slice(start, end).trim() : "";
      if (!snippet) {
        snippet = state.chapter.text.slice(0, 900).trim();
        toast("Взял начало главы для примера. Выделите фрагмент, чтобы прослушать именно его.", "info");
      }
      if (snippet.length > 2400) snippet = snippet.slice(0, 2400);
      if (!snippet) {
        toast("Нет текста для прослушивания.", "warn");
        return;
      }
      previewButton.disabled = true;
      state.previewAudioUrl = null;
      try {
        const job = await api("/api/preview", {
          method: "POST",
          body: {
            text: snippet,
            voice_id: state.chapter.voice_id,
            style_key: state.chapter.style_key,
            style_custom: state.chapter.style_custom,
            normalize: state.chapter.normalize_text,
            chapter_id: state.chapter.id,
          },
        });
        state.previewJobId = job.id;
        registerJob(job);
        updatePreviewBox();
      } catch (error) {
        toast(error.message, "error");
        updatePreviewBox();
      } finally {
        previewButton.disabled = false;
      }
    });
  }

  const directorButton = $("#directorBtn");
  if (directorButton) {
    directorButton.addEventListener("click", () => openDirectorFlow());
  }
  const dialogueButton = $("#dialogueBtn");
  if (dialogueButton) {
    dialogueButton.addEventListener("click", () => openDialogueModal());
  }
  const undoButton = $("#undoMarkupBtn");
  if (undoButton) {
    undoButton.addEventListener("click", async () => {
      if (!state.chapter) return;
      const ok = await confirmModal(
        "Вернуть текст до разметки?",
        "Будет восстановлена последняя сохранённая версия текста этой главы. Несохранённые правки будут потеряны.",
        "Вернуть текст"
      );
      if (!ok) return;
      try {
        await saveNow();
        await api(`/api/chapters/${state.chapter.id}/restore`, { method: "POST" });
        await reloadProjectAfterJob();
        toast("Текст главы восстановлен.", "success");
      } catch (error) {
        toast(error.message, "error");
      }
    });
  }

  // ------------------------------------------------------------------ chapters

  const chapterList = $("#chapterList");
  chapterList.addEventListener("click", async (event) => {
    const move = event.target.closest("[data-move]");
    const item = event.target.closest(".chapter-item");
    if (!item) return;
    if (move) {
      event.stopPropagation();
      const chapterId = Number(move.dataset.chapterId);
      await moveChapter(chapterId, move.dataset.move);
      return;
    }
    await selectChapter(Number(item.dataset.chapterId));
  });

  $("#addChapterBtn").addEventListener("click", async () => {
    await saveNow();
    try {
      const chapter = await api(`/api/projects/${state.project.id}/chapters`, { method: "POST" });
      await reloadProjectAfterJob(chapter.id);
      toast("Глава добавлена.");
    } catch (error) {
      toast(error.message, "error");
    }
  });

  const deleteChapterBtn = $("#deleteChapterBtn");
  if (deleteChapterBtn) {
    deleteChapterBtn.disabled = state.project.chapters.length <= 1;
    deleteChapterBtn.addEventListener("click", async () => {
      if (!state.chapter || state.project.chapters.length <= 1) return;
      const ok = await confirmModal(
        "Удалить главу?",
        `Глава «${escapeHtml(state.chapter.title)}» и её озвученный файл будут удалены. Это действие нельзя отменить.`,
        "Удалить главу"
      );
      if (!ok) return;
      try {
        await api(`/api/chapters/${state.chapter.id}`, { method: "DELETE" });
        await reloadProjectAfterJob();
        toast("Глава удалена.");
      } catch (error) {
        toast(error.message, "error");
      }
    });
  }

  $("#renderBookBtn").addEventListener("click", async () => {
    await saveNow();
    const button = $("#renderBookBtn");
    button.disabled = true;
    try {
      const job = await api(`/api/projects/${state.project.id}/render`, { method: "POST" });
      registerJob(job);
      toast("Книга поставлена в очередь: озвучатся новые и изменённые главы.");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  $("#exportBtn").addEventListener("click", () => openExportModal());
  $("#projectSettingsBtn").addEventListener("click", () => openProjectSettingsModal());
}

/* ------------------------------------------------------------------ dialogues */

function normVoiceName(value) {
  return String(value ?? "").toLowerCase().replace(/ё/g, "е").trim();
}

function voiceOptionsHtml(selectedId) {
  return [...(state.voices || [])]
    .sort((a, b) => {
      const rank = { preset: 0, design: 1, clone: 2 };
      return (rank[a.kind] ?? 3) - (rank[b.kind] ?? 3) || a.id - b.id;
    })
    .map((voice) => `<option value="${voice.id}" ${voice.id === selectedId ? "selected" : ""}>${escapeHtml(voice.name)}${voice.kind === "preset" ? " · базовый" : voice.kind === "clone" ? " · клон" : ""}</option>`)
    .join("");
}

function dialogueRowsHtml(data, primaryId) {
  const voices = state.voices || [];
  const used = new Set([Number(primaryId)]);
  const suggestions = {};
  for (const speaker of data.speakers) {
    const name = speaker.name;
    const exact = voices.find((voice) => normVoiceName(voice.name) === normVoiceName(name));
    if (exact) {
      suggestions[name] = exact.id;
      used.add(exact.id);
      continue;
    }
    const candidate =
      voices.find((voice) => !used.has(voice.id) && voice.id !== Number(primaryId)) ||
      voices.find((voice) => !used.has(voice.id)) ||
      voices.find((voice) => voice.id === Number(primaryId));
    if (candidate) {
      suggestions[name] = candidate.id;
      used.add(candidate.id);
    } else {
      suggestions[name] = Number(primaryId);
    }
  }
  return data.speakers.map((speaker) => {
    const selected = suggestions[speaker.name] ?? Number(primaryId);
    const sample = (speaker.samples || [])[0] || "";
    return `<div class="dialogue-row" data-speaker="${escapeHtml(speaker.name)}">
      <div class="dialogue-head">
        <strong>${escapeHtml(speaker.name)}</strong>
        <span>${speaker.count} ${pluralRu(speaker.count, "реплика", "реплики", "реплик")}</span>
      </div>
      <select class="input dialogue-voice-select" aria-label="Голос для ${escapeHtml(speaker.name)}">${voiceOptionsHtml(selected)}</select>
      ${sample ? `<div class="dialogue-sample">${escapeHtml(sample)}</div>` : ""}
    </div>`;
  }).join("");
}

async function openDialogueModal() {
  if (!state.chapter) return;
  await saveNow();
  if (Object.keys(state.pending).length) {
    toast("Не удалось сохранить главу — повторите разметку после сохранения.", "error");
    return;
  }
  const chapterId = state.chapter.id;
  openModal("Редактор диалогов", `<p class="muted">Анализирую реплики…</p>`);
  const session = state.modalSession;
  try {
    const data = await api(`/api/chapters/${chapterId}/dialogues/analyze`, { method: "POST" });
    if (!modal.open || state.modalSession !== session) return;
    if (!data.dialogue_count) {
      $("#modalBody").innerHTML = `
        <p class="muted" style="line-height:1.55">Реплик не найдено. Редактор ищет абзацы, начинающиеся с тире или кавычек, а также строки вида «Имя: реплика».</p>
        <div class="modal-actions"><button class="btn primary" id="dialogueEmptyClose" type="button">Понятно</button></div>`;
      const close = $("#dialogueEmptyClose");
      if (close) close.addEventListener("click", closeModal);
      return;
    }
    const primaryId = Number(state.chapter.voice_id);
    if (!state.voices.length) {
      $("#modalBody").innerHTML = `<p class="form-error">В библиотеке нет голосов.</p>`;
      return;
    }
    if (!primaryId) {
      $("#modalBody").innerHTML = `<p class="form-error">Сначала выберите основной голос главы.</p>`;
      return;
    }
    $("#modalBody").innerHTML = `
      <form id="dialogueForm">
        <div class="form-error hidden" data-form-error></div>
        <p class="muted" style="margin:0 0 8px;line-height:1.55">
          Найдено реплик: <strong style="color:var(--amber-bright)">${data.dialogue_count}</strong>.
          Ремарки будут расставлены перед репликами; авторский текст останется на основном голосе.
        </p>
        ${data.existing_voice_markers ? `<p class="field-hint" style="margin:0 0 12px">В тексте уже есть голосовые ремарки (${data.existing_voice_markers}) — при применении они будут пересобраны.</p>` : ""}
        <div class="dialogue-list">${dialogueRowsHtml(data, primaryId)}</div>
        <p class="field-hint" style="margin-top:12px">Голос применяется ко всему абзацу с репликой. Если у реплики не удалось определить говорящего, она попадёт в группу «${escapeHtml("Без имени")}». После применения текст можно вернуть кнопкой «Вернуть текст до разметки».</p>
        <div class="modal-actions">
          <button class="btn ghost" type="button" id="dialogueCancel">Отмена</button>
          <button class="btn primary" type="submit" id="dialogueApplyBtn">Применить голоса</button>
        </div>
      </form>`;
    $("#dialogueCancel").addEventListener("click", closeModal);
    const form = $("#dialogueForm");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      formError(form, "");
      const assignments = {};
      $$(".dialogue-row", form).forEach((row) => {
        const select = row.querySelector("select");
        assignments[row.dataset.speaker] = select ? Number(select.value) : null;
      });
      const button = $("#dialogueApplyBtn");
      button.disabled = true;
      try {
        const result = await api(`/api/chapters/${chapterId}/dialogues/apply`, {
          method: "POST",
          body: { assignments },
        });
        closeModal();
        await reloadProjectAfterJob();
        toast(`Диалоги размечены: голосовых ремарок — ${result.voice_markers}.`, "success");
      } catch (error) {
        formError(form, error.message);
        button.disabled = false;
      }
    });
  } catch (error) {
    if (!modal.open || state.modalSession !== session) return;
    $("#modalBody").innerHTML = `
      <p class="form-error">${escapeHtml(error.message)}</p>
      <div class="modal-actions"><button class="btn primary" id="dialogueErrorClose" type="button">Закрыть</button></div>`;
    const close = $("#dialogueErrorClose");
    if (close) close.addEventListener("click", closeModal);
  }
}

/* ------------------------------------------------------------------ director */

async function openDirectorFlow() {
  if (!state.chapter) return;
  await saveNow();
  if (Object.keys(state.pending).length) {
    toast("Не удалось сохранить главу — запустите авторежиссёра ещё раз.", "error");
    return;
  }
  if (!String(state.chapter.text || "").trim()) {
    toast("Сначала добавьте текст главы.", "warn");
    return;
  }
  const chapterId = state.chapter.id;
  const directorInfo = state.status && state.status.director;
  const statusText = !directorInfo
    ? "Проверяю локальную Ollama…"
    : directorInfo.available
      ? `Ollama доступна · ${(directorInfo.models || []).join(", ") || "модель не выбрана"}`
      : "Ollama сейчас недоступна — при запуске приложение попробует её запустить.";
  openModal(
    "Авторежиссёр",
    `<form id="directorForm">
      <div class="form-error hidden" data-form-error></div>
      <p class="muted" style="margin:0 0 12px;line-height:1.55">
        Локальная Ollama расставит ремарки эмоций и пауз. Слова, порядок слов и пунктуация не изменятся.
        Длинная глава может обрабатываться несколько минут; задачу можно остановить.
      </p>
      <div class="field">
        <label for="directorHint">Пожелание режиссёру (необязательно)</label>
        <textarea class="input" id="directorHint" maxlength="300" placeholder="Например: мрачный детектив, напряжённая сцена, мягкая грусть"></textarea>
        <p class="field-hint">${escapeHtml(statusText)}</p>
      </div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="directorCancel">Отмена</button>
        <button class="btn primary" type="submit" id="directorStartBtn">Запустить</button>
      </div>
    </form>`
  );
  $("#directorCancel").addEventListener("click", closeModal);
  const form = $("#directorForm");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const button = $("#directorStartBtn");
    button.disabled = true;
    button.textContent = "Запускаю…";
    const hint = ($("#directorHint") && $("#directorHint").value.trim()) || "";
    try {
      const job = await api(`/api/chapters/${chapterId}/director`, {
        method: "POST",
        body: { hint },
      });
      registerJob(job);
      await waitForDirectorJob(job.id, chapterId);
    } catch (error) {
      formError(form, error.message);
      button.disabled = false;
      button.textContent = "Запустить";
    }
  });
  const hint = $("#directorHint");
  if (hint) hint.focus();
}

function directorProgressHtml() {
  return `<p class="muted" style="margin:0 0 12px;line-height:1.55">Модель читает главу и расставляет ремарки. Это может занять несколько минут.</p>
    <div class="job-progress" style="margin:0 0 8px"><div id="directorJobBar" style="width:0%"></div></div>
    <p class="job-message" id="directorJobMessage">Авторежиссёр работает…</p>
    <div class="modal-actions">
      <button class="btn ghost" type="button" id="directorJobCancel">Остановить</button>
    </div>`;
}

function directorFailureHtml(job) {
  const canceled = job.status === "canceled";
  const message = canceled ? "Обработка остановлена." : (job.error || "Не удалось выполнить обработку.");
  return `<p class="${canceled ? "muted" : "form-error"}" style="line-height:1.55">${escapeHtml(message)}</p>
    <div class="modal-actions"><button class="btn primary" type="button" id="directorFailureClose">Закрыть</button></div>`;
}

async function waitForDirectorJob(jobId, chapterId) {
  openModal("Авторежиссёр", directorProgressHtml());
  const session = state.modalSession;
  let cancelRequested = false;
  const cancelButton = $("#directorJobCancel");
  if (cancelButton) {
    cancelButton.addEventListener("click", async () => {
      cancelRequested = true;
      cancelButton.disabled = true;
      try {
        await api(`/api/jobs/${jobId}/cancel`, { method: "POST" });
        toast("Останавливаю авторежиссёра после текущего фрагмента.", "warn");
      } catch (error) {
        toast(error.message, "error");
        cancelButton.disabled = false;
      }
    });
  }
  while (true) {
    if (!modal.open || state.modalSession !== session) {
      if (!cancelRequested) {
        try { await api(`/api/jobs/${jobId}/cancel`, { method: "POST" }); } catch (error) { /* ignore */ }
      }
      return;
    }
    let job;
    try {
      job = await api(`/api/jobs/${jobId}`);
    } catch (error) {
      if (modal.open && state.modalSession === session) {
        openModal("Авторежиссёр", directorFailureHtml({ status: "error", error: error.message }));
        const close = $("#directorFailureClose");
        if (close) close.addEventListener("click", closeModal);
      }
      return;
    }
    if (!modal.open || state.modalSession !== session) {
      if (!cancelRequested) {
        try { await api(`/api/jobs/${jobId}/cancel`, { method: "POST" }); } catch (error) { /* ignore */ }
      }
      return;
    }
    if (job.status === "done") {
      showDirectorPreview(job, chapterId);
      return;
    }
    if (job.status === "error" || job.status === "canceled") {
      openModal("Авторежиссёр", directorFailureHtml(job));
      const close = $("#directorFailureClose");
      if (close) close.addEventListener("click", closeModal);
      return;
    }
    const bar = $("#directorJobBar");
    if (bar) bar.style.width = `${Math.round(Math.max(0, Math.min(1, job.progress || 0)) * 100)}%`;
    const label = $("#directorJobMessage");
    if (label) label.textContent = job.message || "Авторежиссёр работает…";
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
  }
}

function showDirectorPreview(job, chapterId) {
  const result = job.result || {};
  if (!result.text) {
    openModal("Авторежиссёр", directorFailureHtml({ status: "error", error: "Модель не вернула текст." }));
    const close = $("#directorFailureClose");
    if (close) close.addEventListener("click", closeModal);
    return;
  }
  openModal(
    "Авторежиссёр — проверьте ремарки",
    `<p class="muted" style="margin:0 0 8px;line-height:1.55">
       Добавлено эмоций: <strong style="color:var(--amber-bright)">${result.added_emotions || 0}</strong>,
       пауз: <strong style="color:var(--amber-bright)">${result.added_pauses || 0}</strong>.
       Модель: ${escapeHtml(result.model || "Ollama")}. Слова и пунктуация сохранены.
     </p>
     <textarea class="input director-preview" id="directorPreview" readonly></textarea>
     <div class="form-error hidden" data-form-error></div>
     <p class="field-hint" style="margin-top:8px">После применения текст можно вернуть кнопкой «Вернуть текст до разметки».</p>
     <div class="modal-actions">
       <button class="btn ghost" type="button" id="directorDiscard">Не применять</button>
       <button class="btn primary" type="button" id="directorApplyBtn">Применить</button>
     </div>`
  );
  const preview = $("#directorPreview");
  if (preview) preview.value = result.text;
  $("#directorDiscard").addEventListener("click", closeModal);
  $("#directorApplyBtn").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await api(`/api/chapters/${chapterId}/director/apply`, {
        method: "POST",
        body: { text: result.text },
      });
      closeModal();
      await reloadProjectAfterJob();
      toast(
        `Авторежиссёр применил ремарки: эмоций — ${result.added_emotions || 0}, пауз — ${result.added_pauses || 0}.`,
        "success"
      );
    } catch (error) {
      formError(modalBody, error.message);
      button.disabled = false;
    }
  });
}

/* ------------------------------------------------------------------ chapter operations */

async function selectChapter(chapterId) {
  if (!state.project || chapterId === state.chapterId) return;
  await saveNow();
  if (Object.keys(state.pending).length) {
    toast("Не удалось сохранить текущую главу — переключение отменено.", "error");
    return;
  }
  const chapter = state.project.chapters.find((item) => item.id === chapterId);
  if (!chapter) return;
  state.chapterId = chapterId;
  state.chapter = chapter;
  state.previewJobId = null;
  state.previewAudioUrl = null;
  state.pending = {};
  renderProjectView();
}

async function moveChapter(chapterId, direction) {
  if (!state.project) return;
  await saveNow();
  const ids = state.project.chapters.map((item) => item.id);
  const index = ids.indexOf(chapterId);
  const nextIndex = direction === "up" ? index - 1 : index + 1;
  if (index < 0 || nextIndex < 0 || nextIndex >= ids.length) return;
  [ids[index], ids[nextIndex]] = [ids[nextIndex], ids[index]];
  try {
    const project = await api(`/api/projects/${state.project.id}/reorder`, {
      method: "POST",
      body: { chapter_ids: ids },
    });
    state.project = project;
    state.chapter = project.chapters.find((item) => item.id === state.chapterId) || project.chapters[0];
    renderProjectView();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function reloadProjectAfterJob(preferredChapterId) {
  if (!state.project) return;
  await saveNow();
  const projectId = state.project.id;
  try {
    const [voices, project] = await Promise.all([
      api("/api/voices"),
      api(`/api/projects/${projectId}`),
    ]);
    if (!state.project || state.project.id !== projectId) return;
    state.voices = voices;
    state.project = project;
    const wantedId =
      preferredChapterId && project.chapters.some((item) => item.id === preferredChapterId)
        ? preferredChapterId
        : state.chapterId;
    const chapter =
      project.chapters.find((item) => item.id === wantedId) || project.chapters[0] || null;
    state.chapterId = chapter ? chapter.id : null;
    state.chapter = chapter;
    state.pending = {};
    renderProjectView();
  } catch (error) {
    toast(error.message, "error");
  }
}

function openProjectSettingsModal() {
  const project = state.project;
  if (!project) return;
  openModal(
    "Настройки книги",
    `<form id="projectSettingsForm">
      <div class="form-error hidden" data-form-error></div>
      <div class="field">
        <label for="settingsTitle">Название</label>
        <input class="input" id="settingsTitle" name="title" required maxlength="220" value="${escapeHtml(project.title)}">
      </div>
      <div class="field">
        <label for="settingsAuthor">Автор</label>
        <input class="input" id="settingsAuthor" name="author" maxlength="180" value="${escapeHtml(project.author || "")}">
      </div>
      <div class="field">
        <label for="settingsDescription">Описание</label>
        <textarea class="input" id="settingsDescription" name="description" maxlength="1200">${escapeHtml(project.description || "")}</textarea>
      </div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="settingsCancel">Отмена</button>
        <button class="btn primary" type="submit">Сохранить</button>
      </div>
    </form>`
  );
  $("#settingsCancel").addEventListener("click", closeModal);
  const form = $("#projectSettingsForm");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const updated = await api(`/api/projects/${project.id}`, {
        method: "PATCH",
        body: {
          title: form.elements.title.value,
          author: form.elements.author.value,
          description: form.elements.description.value,
        },
      });
      await saveNow();
      closeModal();
      state.project = { ...state.project, ...updated };
      state.project.chapters = updated.chapters || state.project.chapters;
      state.chapter = state.project.chapters.find((item) => item.id === state.chapterId) || state.project.chapters[0] || null;
      renderProjectView();
    } catch (error) {
      formError(form, error.message);
      button.disabled = false;
    }
  });
}

function openExportModal() {
  if (!state.project) return;
  const stale = state.project.chapters.filter((item) => item.needs_render && String(item.text || "").trim()).length;
  let selected = "mp3";
  const cards = Object.entries(FORMATS).map(([key, info]) => `
    <button class="format-card ${key === selected ? "active" : ""}" type="button" data-format-card="${key}">
      <strong>${escapeHtml(info.title)}</strong>
      <span>${escapeHtml(info.note)}</span>
    </button>`).join("");
  openModal(
    "Экспорт аудиокниги",
    `<p class="muted" style="margin:0 0 13px;line-height:1.55">
       ${stale ? `Перед сборкой будут озвучены новые или изменённые главы: <strong style="color:var(--amber-bright)">${stale}</strong>. ` : "Все главы уже озвучены. "}
       Файл появится здесь после завершения рендера.
     </p>
     <div class="format-grid" id="formatGrid">${cards}</div>
     <div class="modal-actions">
       <button class="btn ghost" type="button" id="exportCancel">Отмена</button>
       <button class="btn primary" type="button" id="exportStart">Собрать книгу</button>
     </div>`
  );
  $("#exportCancel").addEventListener("click", closeModal);
  const grid = $("#formatGrid");
  grid.addEventListener("click", (event) => {
    const card = event.target.closest("[data-format-card]");
    if (!card) return;
    selected = card.dataset.formatCard;
    $$("[data-format-card]", grid).forEach((item) => item.classList.toggle("active", item === card));
  });
  $("#exportStart").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    await saveNow();
    closeModal();
    try {
      const job = await api(`/api/projects/${state.project.id}/export`, {
        method: "POST",
        body: { format: selected },
      });
      registerJob(job);
      toast(`Экспорт ${FORMATS[selected].title} запущен.`);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });
}

/* ------------------------------------------------------------------ voices */

let createVoiceMode = "design";

async function loadVoices() {
  state.voices = await api("/api/voices");
}

function voiceCardHtml(voice) {
  const initial = (voice.name || "?").trim().charAt(0).toUpperCase();
  const preview = voice.preview_url
    ? `<audio controls preload="metadata" src="${escapeHtml(voice.preview_url)}"></audio>`
    : `<div class="voice-note">${voice.kind === "clone" ? "Запись ещё не загружена." : "Образец создастся при первой озвучке или предпросмотре."}</div>`;
  const deleteButton = voice.kind === "preset"
    ? ""
    : `<button class="btn ghost small" type="button" data-delete-voice="${voice.id}">Удалить</button>`;
  const description =
    voice.kind === "preset"
      ? PRESET_DESCRIPTIONS_RU[voice.name] || voice.description
      : voice.description;
  return `<article class="voice-card">
    <div class="voice-top">
      <div class="voice-avatar">${escapeHtml(initial)}</div>
      <div class="voice-name">
        <h3>${escapeHtml(voice.name)}</h3>
        <div class="voice-kind">${escapeHtml(KIND_LABEL[voice.kind] || voice.kind)}</div>
      </div>
    </div>
    <p class="voice-desc">${escapeHtml(description || "Без описания")}</p>
    ${preview}
    <div class="voice-actions">${deleteButton}</div>
  </article>`;
}

function renderVoicesPage() {
  const voices = state.voices || [];
  $("#view").innerHTML = `
    <div class="view-enter">
      <div class="page-head">
        <div>
          <p class="eyebrow">Актёры</p>
          <h1 class="page-title">Библиотека голосов</h1>
          <p class="page-sub">Базовые русские голоса, голоса по описанию и клоны с вашей записи. Все голоса звучат локально, без отправки в облако.</p>
        </div>
        <div class="head-actions">
          <button class="btn primary" id="newVoiceBtn" type="button">+ Создать голос</button>
        </div>
      </div>
      <div class="voice-grid">
        ${voices.map(voiceCardHtml).join("")}
      </div>
    </div>`;
  $("#newVoiceBtn").addEventListener("click", openVoiceModal);
  $$("[data-delete-voice]").forEach((button) => {
    button.addEventListener("click", async () => {
      const voice = voices.find((item) => item.id === Number(button.dataset.deleteVoice));
      if (!voice) return;
      const ok = await confirmModal(
        "Удалить голос?",
        `Голос «${escapeHtml(voice.name)}» и его образец будут удалены. Если голос используется в главах, удаление будет отклонено.`,
        "Удалить голос"
      );
      if (!ok) return;
      try {
        await api(`/api/voices/${voice.id}`, { method: "DELETE" });
        await loadVoices();
        renderVoicesPage();
        toast("Голос удалён.");
      } catch (error) {
        toast(error.message, "error");
      }
    });
  });

  if (!state.jobsInitialized) return;
  const pendingVoiceIds = new Set(
    state.jobs
      .filter((job) => job.type === "design_voice" && ["queued", "running"].includes(job.status))
      .map((job) => job.voice_id)
  );
  if (pendingVoiceIds.size) {
    $$(".voice-card").forEach((card) => {
      // найдём голос по имени в заголовке и добавим подсказку, если это новый голос
      const title = card.querySelector("h3");
      if (!title) return;
      const voice = voices.find((item) => item.name === title.textContent);
      if (voice && pendingVoiceIds.has(voice.id)) {
        const note = card.querySelector(".voice-note");
        if (note) note.textContent = "Создаю образец голоса…";
      }
    });
  }
}

function voiceFieldsHtml(mode, preserved = {}) {
  const name = preserved.name || "";
  const description = preserved.description || "";
  const sampleText = preserved.sampleText || "";
  if (mode === "design") {
    return `
      <div class="field">
        <label for="voiceName">Имя голоса</label>
        <input class="input" id="voiceName" name="name" required maxlength="80" value="${escapeHtml(name)}" placeholder="Например, «Нина» или «Мастер детективов»">
      </div>
      <div class="field">
        <label for="voiceDescription">Описание голоса</label>
        <textarea class="input" id="voiceDescription" name="description" required maxlength="900" placeholder="A warm, gentle native Russian female voice in her thirties, soft timbre, clear pronunciation, calm storyteller">${escapeHtml(description)}</textarea>
        <p class="field-hint">Опишите тембр, возраст, пол, характер, темп. Английский текст описания обычно точнее; русский тоже поддерживается.</p>
      </div>
      <div class="field">
        <label for="voiceSampleText">Фраза для образца</label>
        <textarea class="input" id="voiceSampleText" name="sample_text" maxlength="600" placeholder="Здравствуйте. Меня зовут Нина. Я буду рассказывать вам эту историю.">${escapeHtml(sampleText)}</textarea>
        <p class="field-hint">По этой записи голос будет узнавать себя в книге. Оставьте поле пустым — подставим стандартную фразу.</p>
      </div>`;
  }
  return `
    <div class="field">
      <label for="voiceName">Имя голоса</label>
      <input class="input" id="voiceName" name="name" required maxlength="80" value="${escapeHtml(name)}" placeholder="Например, «Мой голос»">
    </div>
    <div class="field">
      <label for="voiceDescription">Описание (необязательно)</label>
      <input class="input" id="voiceDescription" name="description" maxlength="300" value="${escapeHtml(description)}" placeholder="Например, «мой спокойный голос для нон-фикшн»">
    </div>
    <div class="upload-box">
      <label class="field-label" for="voiceFile">Запись голоса</label>
      <input id="voiceFile" name="audio" type="file" accept="audio/*">
      <small>WAV, MP3, M4A, OGG или WEBM. Лучше чистая студийная речь 10–20 секунд, один говорящий, без музыки. Файл обрабатывается локально.</small>
    </div>
    <div class="field" style="margin-top:14px">
      <label class="check-row">
        <input type="checkbox" id="voiceConsent" name="consent">
        <span>У меня есть право использовать этот голос для синтеза (это мой голос или есть согласие человека).</span>
      </label>
    </div>`;
}

function openVoiceModal() {
  createVoiceMode = "design";
  openModal(
    "Новый голос",
    `<div class="mode-tabs">
      <button class="mode-tab active" type="button" data-voice-mode="design">Голос из описания</button>
      <button class="mode-tab" type="button" data-voice-mode="clone">Клон по записи</button>
    </div>
    <form id="voiceForm">
      <div class="form-error hidden" data-form-error></div>
      <div id="voiceFields"></div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" id="voiceCancel">Отмена</button>
        <button class="btn primary" type="submit" id="voiceSubmit">Создать голос</button>
      </div>
    </form>`
  );
  const fields = $("#voiceFields");
  const preserved = {};
  fields.innerHTML = voiceFieldsHtml(createVoiceMode, preserved);
  $("#voiceCancel").addEventListener("click", closeModal);
  $$("[data-voice-mode]").forEach((tab) => {
    tab.addEventListener("click", () => {
      preserved.name = ($("#voiceName") && $("#voiceName").value) || "";
      preserved.description = ($("#voiceDescription") && $("#voiceDescription").value) || "";
      preserved.sampleText = ($("#voiceSampleText") && $("#voiceSampleText").value) || "";
      createVoiceMode = tab.dataset.voiceMode;
      $$("[data-voice-mode]").forEach((item) => item.classList.toggle("active", item === tab));
      fields.innerHTML = voiceFieldsHtml(createVoiceMode, preserved);
    });
  });
  const form = $("#voiceForm");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    formError(form, "");
    const button = $("#voiceSubmit");
    const name = ($("#voiceName") && $("#voiceName").value.trim()) || "";
    if (!name) {
      formError(form, "Укажите имя голоса.");
      return;
    }
    button.disabled = true;
    try {
      if (createVoiceMode === "design") {
        const description = ($("#voiceDescription") && $("#voiceDescription").value.trim()) || "";
        if (!description) throw new Error("Опишите голос — хотя бы несколько слов о тембре и характере.");
        const result = await api("/api/voices", {
          method: "POST",
          body: {
            name,
            kind: "design",
            description,
            sample_text: ($("#voiceSampleText") && $("#voiceSampleText").value.trim()) || "",
          },
        });
        closeModal();
        await loadVoices();
        if (result.job) registerJob(result.job);
        if (parseRoute().name === "voices") renderVoicesPage();
        toast("Голос создаётся. Образец появится через несколько секунд.");
      } else {
        const fileInput = $("#voiceFile");
        const file = fileInput && fileInput.files && fileInput.files[0];
        if (!file) throw new Error("Выберите аудиофайл с записью голоса.");
        if (file.size > 30 * 1024 * 1024) throw new Error("Файл больше 30 МБ — выберите запись покороче.");
        if (!($("#voiceConsent") && $("#voiceConsent").checked)) {
          throw new Error("Подтвердите право использовать этот голос.");
        }
        const audioBase64 = await readFileAsBase64(file);
        const result = await api("/api/voices", {
          method: "POST",
          body: {
            name,
            kind: "clone",
            description: ($("#voiceDescription") && $("#voiceDescription").value.trim()) || "",
            audio_base64: audioBase64,
            consent: true,
          },
        });
        closeModal();
        await loadVoices();
        if (parseRoute().name === "voices") renderVoicesPage();
        toast("Голос-клон создан.", "success");
      }
    } catch (error) {
      formError(form, error.message);
      button.disabled = false;
    }
  });
  const nameField = $("#voiceName");
  if (nameField) nameField.focus();
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
    reader.readAsDataURL(file);
  });
}

/* ------------------------------------------------------------------ help */

function openHelpModal() {
  openModal(
    "Как работает «Руна»",
    `<div class="help-content">
      <h3>От текста до аудиокниги</h3>
      <p>Создайте книгу в разделе «Проекты» или импортируйте TXT/EPUB — приложение само разобьёт книгу на главы. В панели «Речь» выберите голос, настроение и нажмите «Озвучить главу». Кнопка «Озвучить книгу» обработает все новые и изменённые главы, а «Экспорт» соберёт WAV, MP3, M4B с главами или ZIP с MP3 по главам.</p>
      <p>Для нескольких книг отметьте их флажками в библиотеке и используйте «Озвучить выбранные» или «Экспорт выбранных».</p>
      <h3>Эмоции прямо в тексте</h3>
      <p>Ремарка действует на весь последующий текст до следующей ремарки:</p>
      <ul>
        <li><code>[[эмоция: шёпот]]</code> — перейти на шёпот;</li>
        <li><code>[[эмоция: драматично]]</code>, <code>[[эмоция: нежно]]</code>, <code>[[эмоция: иронично]]</code> — другие настроения;</li>
        <li><code>[[пауза: 1.5]]</code> — добавить паузу 1,5 секунды;</li>
        <li><code>[[стиль: задумчиво и медленно]]</code> — своя ремарка (лучше по-английски).</li>
        <li><code>[[голос: Артём]]</code> — следующие реплики озвучивает другой голос; <code>[[голос: основной]]</code> возвращает голос главы.</li>
      </ul>
      <p>Например: <code>Он вошёл в комнату. [[эмоция: шёпот]] — Ты здесь? [[пауза: 1.0]] — ответа не было.</code></p>
      <h3>Диалоги и авторежиссёр</h3>
      <p>Кнопка «Диалоги» находит реплики и помогает назначить каждому персонажу свой голос. Определяются реплики с тире, кавычками и строки вида «Имя: реплика». Голоса можно поправить вручную; для говорящих с тем же именем, что и голос из библиотеки, голос подставится автоматически.</p>
      <p>Кнопка «Авторежиссёр» просит локальную Ollama (модель qwen2.5:3b-instruct) расставить эмоции и паузы. Модель не переписывает книгу: она возвращает только план вида «предложение → эмоция/пауза», поэтому слова, пунктуация и ваши голосовые ремарки остаются нетронутыми. Перед применением показывается предпросмотр. Если Ollama недоступна, приложение попробует запустить её само.</p>
      <p>Если автоматическая разметка не понравилась, нажмите «Вернуть текст до разметки» — последняя сохранённая версия текста главы восстановится.</p>
      <h3>Голоса</h3>
      <p>Базовые голоса уже готовы. Можно создать новый виртуальный голос по описанию или клонировать запись своего голоса. Для клонирования нужно подтвердить право на использование голоса. Все голоса хранятся и обрабатываются только на этом компьютере.</p>
      <h3>Нормализация текста</h3>
      <p>Опция в панели «Речь» разворачивает числа, даты, проценты, валюту и частые сокращения в слова — это улучшает чтение вслух. Имена собственные и необычные обозначения лучше проверить на слух.</p>
      <h3>Форматы</h3>
      <table>
        <tr><th>Формат</th><th>Что внутри</th></tr>
        <tr><td>WAV</td><td>48 кГц, без сжатия, вся книга одним файлом</td></tr>
        <tr><td>MP3</td><td>192 кбит/с, вся книга одним файлом</td></tr>
        <tr><td>M4B</td><td>AAC 128 кбит/с, главы и метаданные для плееров и подкаст-приложений</td></tr>
        <tr><td>ZIP</td><td>MP3 по отдельным главам</td></tr>
      </table>
      <h3>Технология</h3>
      <p>Локальный движок VoxCPM2 (2 млрд параметров, 30 языков, русский, 48 кГц). Он поддерживает дизайн голоса, клонирование по записи и управление стилем через ремарки. Скорость зависит от видеокарты; на этой машине используется RTX 3050 8 ГБ. При первом запуске модель загружается 1–2 минуты. Авторежиссёр и диалоговый анализ работают локально и не отправляют текст в интернет.</p>
      <h3>Окно и трей</h3>
      <p>Приложение можно открыть в нативном окне. Крестик закрытия сворачивает его в системный трей; чтобы вернуться, нажмите на значок «Руны» и выберите «Открыть», а для полного выхода — «Выход». Обычный браузерный режим тоже остаётся доступным через ярлык и пункт «Открыть в браузере».</p>
      <p>Кнопка «Скачать WAV» и ссылки на готовые экспортные файлы открывают системный диалог сохранения. Имя файла подставляется из названия книги и главы.</p>
      <h3>Что стоит знать</h3>
      <ul>
        <li>Очень длинные главы режутся на фрагменты и озвучиваются по очереди; это защищает видеопамять.</li>
        <li>Эмоции и интонация — вероятностные: один и тот же стиль может звучать немного по-разному. Для важных мест можно переозвучить главу или изменить ремарку.</li>
        <li>Не используйте клонирование чужого голоса без согласия. Приложение локальное и не отправляет записи в сеть.</li>
      </ul>
    </div>`
  );
}

/* ------------------------------------------------------------------ init */

async function init() {
  // Модальное окно.
  $("#modalClose").addEventListener("click", closeModal);
  modal.addEventListener("click", (event) => {
    if (event.target === modal) closeModal();
  });
  $("#helpNav").addEventListener("click", openHelpModal);

  // Клавиши.
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      if (parseRoute().name === "project") {
        event.preventDefault();
        if (state.saveNow) state.saveNow();
      }
    }
  });

  // Сохранение при уходе со страницы.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && state.saveNow) {
      state.saveNow();
    }
  });

  window.addEventListener("hashchange", () => {
    handleRoute();
  });

  if (!window.location.hash) {
    window.history.replaceState(null, "", "#/projects");
  }

  await refreshStatus();
  await handleRoute();
  await pollJobs();

  window.setInterval(pollJobs, 1000);
  window.setInterval(refreshStatus, 5000);
}

// renderProjectView назначает эти функции, чтобы ими могли пользоваться
// обработчики завершения задач и маршрутизации.
state.saveNow = async () => {};
state.updatePreviewBox = () => {};
state.updateVoicePreview = () => {};

window.addEventListener("DOMContentLoaded", () => {
  init().catch((error) => {
    const view = $("#view");
    if (view) {
      view.innerHTML = `<div class="empty-state"><strong>Не удалось запустить интерфейс</strong><p>${escapeHtml(error.message || String(error))}</p></div>`;
    }
  });
});
