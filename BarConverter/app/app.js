(() => {
  "use strict";

  const EXT = {
    photo: ["jpg", "jpeg", "png", "webp", "gif", "bmp", "tif", "tiff", "ico", "avif", "heic", "heif"],
    music: ["mp3", "wav", "flac", "m4a", "aac", "ogg", "oga", "opus", "wma", "aiff", "aif", "mp4"],
    video: ["mp4", "mkv", "webm", "avi", "mov", "m4v", "flv", "wmv", "mpg", "mpeg", "ts", "3gp", "gif"],
  };

  const HINTS = {
    photo: "JPG, PNG, WEBP, GIF, BMP, TIFF, ICO, AVIF, HEIC",
    music: "MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WMA",
    video: "MP4, MKV, WEBM, AVI, MOV, M4V, FLV, WMV",
  };

  const NAMES = { photo: "Фото", music: "Музыка", video: "Видео", tools: "Инструменты" };

  const S = {
    config: null,
    category: "photo",
    operation: "extract_audio",
    format: {},
    options: {
      photo: { quality: 88, scale: 100, maxWidth: 0, maxHeight: 0, animated: true },
      music: { bitrate: 192 },
      video: { quality: "medium", speed: "fast", scale: 100, bitrate: 192, fps: 12, threads: 2 },
      tools: { bitrate: 192, quality: "medium", speed: "fast", scale: 100, threads: 2, interval: 1, width: 480, duration: 200, angle: 90, jpegQuality: 90 },
    },
    items: [],
    polling: false,
    converting: false,
  };

  const $ = (id) => document.getElementById(id);

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    let data = {};
    try { data = await response.json(); } catch (_) { /* empty */ }
    if (!response.ok) throw new Error(data.error || `Ошибка ${response.status}`);
    return data;
  }

  function jsonPost(path, payload) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  function toast(message, isError = false) {
    const element = $("toast");
    element.textContent = message;
    element.classList.toggle("error", isError);
    element.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => element.classList.remove("show"), 3600);
  }

  function sizeText(bytes) {
    if (!bytes) return "0 КБ";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} КБ`;
    if (bytes < 1024 ** 3) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`;
    return `${(bytes / 1024 ** 3).toFixed(2)} ГБ`;
  }

  function extOf(name) {
    const index = name.lastIndexOf(".");
    return index < 0 ? "" : name.slice(index + 1).toLowerCase();
  }

  function currentItems() {
    return S.items.filter((item) => item.category === S.category);
  }

  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    $("themeBtn").innerHTML = `<svg><use href="#i-${theme === "dark" ? "sun" : "moon"}"></use></svg>`;
  }

  async function init() {
    try {
      S.config = await api("/api/config");
    } catch (error) {
      toast("Не удалось подключиться к приложению", true);
      return;
    }
    for (const category of Object.keys(S.config.formats)) {
      if (S.config.formats[category].length) S.format[category] = S.config.formats[category][0];
    }
    S.format.tools = S.config.operations[S.operation].targets[0];
    setTheme(S.config.theme);
    $("outputDir").value = S.config.outputDir;
    renderOperations();
    renderFormats();
    renderSettings();
    renderQueue();
    bindEvents();
    const requestedTab = new URLSearchParams(window.location.search).get("tab");
    if (requestedTab && S.config.formats[requestedTab]) setCategory(requestedTab);
    if (!S.config.ffmpeg) toast("FFmpeg не найден: аудио и видео будут недоступны", true);
  }

  function bindEvents() {
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => setCategory(tab.dataset.cat));
    });

    const zone = $("dropzone");
    zone.addEventListener("click", () => $("fileInput").click());
    zone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") $("fileInput").click();
    });
    $("fileInput").addEventListener("change", (event) => {
      addFiles(event.target.files);
      event.target.value = "";
    });
    ["dragenter", "dragover"].forEach((type) => {
      zone.addEventListener(type, (event) => { event.preventDefault(); zone.classList.add("drag"); });
    });
    ["dragleave", "drop"].forEach((type) => {
      zone.addEventListener(type, (event) => { event.preventDefault(); zone.classList.remove("drag"); });
    });
    zone.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));

    $("convertBtn").addEventListener("click", convertAll);
    $("clearBtn").addEventListener("click", clearCompleted);
    $("themeBtn").addEventListener("click", async () => {
      const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      setTheme(theme);
      try { await jsonPost("/api/settings", { theme }); } catch (_) { /* ignore */ }
    });
    $("exitBtn").addEventListener("click", async () => {
      try { await api("/api/shutdown"); } catch (_) { /* ignore */ }
      toast("Готово. Можешь закрыть окно.");
      setTimeout(() => window.close(), 1200);
    });

    const folderInput = $("outputDir");
    folderInput.addEventListener("change", async () => {
      try {
        const data = await jsonPost("/api/settings", { outputDir: folderInput.value });
        folderInput.value = data.outputDir;
        toast("Папка результата обновлена");
      } catch (error) { toast(error.message, true); }
    });
    const pickFolder = async () => {
      try {
        const data = await jsonPost("/api/pick-folder", {});
        if (data.folder) {
          folderInput.value = data.folder;
          folderInput.dispatchEvent(new Event("change"));
        }
      } catch (error) { toast("Не удалось открыть выбор папки", true); }
    };
    $("pickFolder").addEventListener("click", pickFolder);
    $("chooseFolderMain").addEventListener("click", pickFolder);
    $("openFolder").addEventListener("click", async () => {
      try {
        await api(`/api/browse?path=${encodeURIComponent($("outputDir").value)}`);
      } catch (error) { toast(error.message, true); }
    });
  }

  function updateHint() {
    if (S.category === "tools") {
      const inputs = S.config.operations[S.operation].inputs;
      $("hintText").textContent = inputs.slice(0, 12).map((item) => item.slice(1).toUpperCase()).join(", ");
    } else {
      $("hintText").textContent = HINTS[S.category];
    }
  }

  function setCategory(category) {
    if (!S.config || !S.config.formats[category]) return;
    S.category = category;
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.cat === category);
    });
    $("catPill").textContent = NAMES[category];
    updateHint();
    renderOperations();
    renderFormats();
    renderSettings();
    renderQueue();
    $("noteText").textContent = category === "tools"
      ? (S.config.operations[S.operation].multi
        ? "Добавь несколько файлов — они соберутся в один результат."
        : "Операция выполняется локально, без загрузки в облако.")
      : category === "photo"
        ? "Изображения обрабатываются через Pillow — быстро и без лишней памяти."
        : "FFmpeg использует не более 2 потоков: компьютер остаётся отзывчивым.";
  }

  function renderOperations() {
    const block = $("toolsBlock");
    if (S.category !== "tools") { block.innerHTML = ""; return; }
    const operations = Object.entries(S.config.operations);
    block.innerHTML = `<div class="field"><label>Операция</label><div class="op-grid">${operations
      .map(([key, op]) => `<button class="op-card ${key === S.operation ? "active" : ""}" data-op="${key}">
        <svg><use href="#${op.icon}"></use></svg><b>${op.label}</b><small>${op.description}</small>
      </button>`).join("")}</div></div>`;
    block.querySelectorAll(".op-card").forEach((card) => {
      card.addEventListener("click", () => {
        S.operation = card.dataset.op;
        S.format.tools = S.config.operations[S.operation].targets[0];
        setCategory("tools");
      });
    });
  }

  function renderFormats() {
    const formats = S.category === "tools"
      ? S.config.operations[S.operation].targets
      : S.config.formats[S.category];
    if (!formats.includes(S.format[S.category])) S.format[S.category] = formats[0];
    $("formats").innerHTML = formats
      .map((format) => `<button class="fmt ${format === S.format[S.category] ? "active" : ""}" data-fmt="${format}">${format}</button>`)
      .join("");
    $("formats").querySelectorAll(".fmt").forEach((button) => {
      button.addEventListener("click", () => {
        S.format[S.category] = button.dataset.fmt;
        renderFormats();
        renderSettings();
      });
    });
  }

  function segHtml(id, pairs, current) {
    return `<div class="seg" id="${id}">${pairs
      .map(([value, label]) => `<button data-value="${value}" class="${value === current ? "active" : ""}">${label}</button>`)
      .join("")}</div>`;
  }

  function bindSeg(id, key, cast = (value) => value) {
    const group = $(id);
    if (!group) return;
    group.querySelectorAll("button").forEach((button) => {
      button.addEventListener("click", () => {
        S.options[S.category][key] = cast(button.dataset.value);
        group.querySelectorAll("button").forEach((item) => item.classList.toggle("active", item === button));
        if (id === "videoFps" || id === "photoFormatAnimated") renderSettings();
      });
    });
  }

  function renderSettings() {
    const box = $("dynamicSettings");
    const options = S.options[S.category];
    const format = S.format[S.category];

    if (S.category === "photo") {
      box.innerHTML = `
        <div class="field">
          <label>Качество · <span id="qualityLabel">${options.quality}%</span></label>
          <div class="range-row">
            <input type="range" id="photoQuality" min="1" max="100" value="${options.quality}">
            <output>${options.quality}%</output>
          </div>
        </div>
        <div class="field">
          <label>Масштаб</label>
          ${segHtml("photoScale", [[100, "100%"], [75, "75%"], [50, "50%"], [25, "25%"]], options.scale)}
        </div>
        <div class="field row-2">
          <div class="mini-field"><label>Ширина, px (0 = без изм.)</label><input type="number" id="maxWidth" min="0" value="${options.maxWidth}"></div>
          <div class="mini-field"><label>Высота, px (0 = без изм.)</label><input type="number" id="maxHeight" min="0" value="${options.maxHeight}"></div>
        </div>
        ${["gif", "webp"].includes(format) ? `<div class="field"><label class="check-row"><input type="checkbox" id="animated" ${options.animated ? "checked" : ""}> Сохранить анимацию</label></div>` : ""}`;
      $("photoQuality").addEventListener("input", (event) => {
        options.quality = Number(event.target.value);
        $("qualityLabel").textContent = `${options.quality}%`;
        event.target.nextElementSibling.textContent = `${options.quality}%`;
      });
      bindSeg("photoScale", "scale", Number);
      $("maxWidth").addEventListener("input", (event) => { options.maxWidth = Math.max(0, Number(event.target.value) || 0); });
      $("maxHeight").addEventListener("input", (event) => { options.maxHeight = Math.max(0, Number(event.target.value) || 0); });
      const animated = $("animated");
      if (animated) animated.addEventListener("change", () => { options.animated = animated.checked; });
    }

    if (S.category === "music") {
      box.innerHTML = `
        <div class="field">
          <label>Битрейт</label>
          ${segHtml("audioBitrate", [[128, "128k"], [192, "192k"], [320, "320k"]], options.bitrate)}
        </div>
        <p class="note" style="text-align:left;margin-top:-4px">FLAC и WAV сохраняются без потерь — битрейт на них не влияет.</p>`;
      bindSeg("audioBitrate", "bitrate", Number);
    }

    if (S.category === "video") {
      box.innerHTML = `
        <div class="field">
          <label>Качество / размер</label>
          ${segHtml("videoQuality", [["high", "Высокое"], ["medium", "Среднее"], ["small", "Лёгкое"]], options.quality)}
        </div>
        <div class="field">
          <label>Скорость обработки</label>
          ${segHtml("videoSpeed", [["fast", "Быстро"], ["medium", "Баланс"], ["quality", "Качество"]], options.speed)}
        </div>
        <div class="field">
          <label>Масштаб</label>
          ${segHtml("videoScale", [[100, "100%"], [75, "75%"], [50, "50%"]], options.scale)}
        </div>
        <div class="field row-2">
          <div class="mini-field"><label>Аудио</label>${segHtml("videoBitrate", [[128, "128k"], [192, "192k"], [320, "320k"]], options.bitrate)}</div>
          <div class="mini-field"><label>Потоки CPU</label>${segHtml("videoThreads", [[1, "1"], [2, "2"], [4, "4"]], options.threads)}</div>
        </div>
        ${format === "gif" ? `<div class="field"><label>Кадров в секунду</label>${segHtml("videoFps", [[10, "10"], [12, "12"], [15, "15"], [20, "20"]], options.fps)}</div>` : ""}`;
      bindSeg("videoQuality", "quality");
      bindSeg("videoSpeed", "speed");
      bindSeg("videoScale", "scale", Number);
      bindSeg("videoBitrate", "bitrate", Number);
      bindSeg("videoThreads", "threads", Number);
      bindSeg("videoFps", "fps", Number);
    }

    if (S.category === "tools") {
      const op = S.operation;
      if (op === "extract_audio") {
        box.innerHTML = `<div class="field"><label>Битрейт</label>${segHtml("toolBitrate", [[128, "128k"], [192, "192k"], [320, "320k"]], options.bitrate)}</div>`;
        bindSeg("toolBitrate", "bitrate", Number);
      } else if (op === "mute_video") {
        box.innerHTML = `
          <div class="field"><label>Качество</label>${segHtml("toolQuality", [["high", "Высокое"], ["medium", "Среднее"], ["small", "Лёгкое"]], options.quality)}</div>
          <div class="field"><label>Масштаб</label>${segHtml("toolScale", [[100, "100%"], [75, "75%"], [50, "50%"]], options.scale)}</div>
          <div class="field"><label>Потоки CPU</label>${segHtml("toolThreads", [[1, "1"], [2, "2"], [4, "4"]], options.threads)}</div>`;
        bindSeg("toolQuality", "quality");
        bindSeg("toolScale", "scale", Number);
        bindSeg("toolThreads", "threads", Number);
      } else if (op === "extract_frames") {
        box.innerHTML = `
          <div class="field"><label>Интервал, сек</label>${segHtml("toolInterval", [[1, "1"], [2, "2"], [5, "5"], [10, "10"]], options.interval)}</div>
          <div class="field"><label>Масштаб</label>${segHtml("toolScale", [[100, "100%"], [75, "75%"], [50, "50%"]], options.scale)}</div>
          <p class="note" style="text-align:left;margin-top:-4px">Все кадры будут собраны в один ZIP-архив.</p>`;
        bindSeg("toolInterval", "interval", Number);
        bindSeg("toolScale", "scale", Number);
      } else if (op === "images_to_gif") {
        box.innerHTML = `
          <div class="field row-2">
            <div class="mini-field"><label>Ширина, px</label><input type="number" id="gifWidth" min="64" max="1200" value="${options.width}"></div>
            <div class="mini-field"><label>Задержка, мс</label><input type="number" id="gifDuration" min="20" max="5000" value="${options.duration}"></div>
          </div>`;
        $("gifWidth").addEventListener("input", (event) => { options.width = Math.max(64, Number(event.target.value) || 480); });
        $("gifDuration").addEventListener("input", (event) => { options.duration = Math.max(20, Number(event.target.value) || 200); });
      } else if (op === "images_to_pdf") {
        box.innerHTML = `<p class="note" style="text-align:left;margin-top:-4px">Страницы идут в том порядке, в котором файлы добавлены в очередь.</p>`;
      } else if (op === "rotate_image") {
        box.innerHTML = `
          <div class="field"><label>Угол</label>${segHtml("toolAngle", [[90, "90°"], [180, "180°"], [270, "270°"]], options.angle)}</div>
          <div class="field"><label>Качество · <span id="toolQualityLabel">${options.jpegQuality}%</span></label>
            <div class="range-row"><input type="range" id="toolJpegQuality" min="1" max="100" value="${options.jpegQuality}"><output>${options.jpegQuality}%</output></div>
          </div>`;
        bindSeg("toolAngle", "angle", Number);
        $("toolJpegQuality").addEventListener("input", (event) => {
          options.jpegQuality = Number(event.target.value);
          $("toolQualityLabel").textContent = `${options.jpegQuality}%`;
          event.target.nextElementSibling.textContent = `${options.jpegQuality}%`;
        });
      }
    }
  }

  function addFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    let skipped = 0;
    const allowed = S.category === "tools"
      ? S.config.operations[S.operation].inputs.map((item) => item.slice(1))
      : EXT[S.category];
    for (const file of files) {
      const extension = extOf(file.name);
      if (!allowed.includes(extension)) { skipped += 1; continue; }
      S.items.push({
        key: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        file,
        name: file.name,
        size: file.size,
        category: S.category,
        operation: S.category === "tools" ? S.operation : "",
        batchId: "",
        status: "ready",
        progress: 0,
        error: "",
      });
    }
    renderQueue();
    if (skipped) toast(`Пропущено файлов с неподходящим расширением: ${skipped}`, true);
  }

  function removeItem(key) {
    const index = S.items.findIndex((item) => item.key === key);
    if (index < 0) return;
    const item = S.items[index];
    if (item.uploadId && ["ready", "uploading", "queued"].includes(item.status)) {
      api(`/api/upload/cancel?id=${encodeURIComponent(item.uploadId)}`, { method: "POST" }).catch(() => {});
    }
    S.items.splice(index, 1);
    renderQueue();
  }

  function renderQueue() {
    const queue = $("queue");
    const items = currentItems();
    if (!items.length) {
      queue.innerHTML = `<div class="empty"><svg><use href="#i-info"></use></svg><span>Пока пусто. Добавь файлы выше — они появятся здесь.</span></div>`;
    } else {
      queue.innerHTML = items.map((item) => {
        const statusMap = {
          ready: "Готов к работе",
          uploading: `Загрузка ${item.progress}%`,
          queued: "В очереди",
          working: `${item.progress}%`,
          done: "Готово ✓",
          error: "Ошибка",
          cancelled: "Отменено",
        };
        const active = ["uploading", "queued", "working"].includes(item.status);
        const canDownload = item.status === "done" && item.jobId;
        const canRemove = !["uploading", "queued", "working"].includes(item.status);
        const statusClass = item.status === "done" ? "done" : item.status === "error" ? "error" : "";
        return `<div class="q-item ${active ? "active" : ""}" data-key="${item.key}">
          <div class="q-badge">${extOf(item.name).slice(0, 4).toUpperCase()}</div>
          <div class="q-info">
            <div class="q-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</div>
            <div class="q-meta"><span>${sizeText(item.size)}</span><span class="arrow">→</span><span>${(item.outputName || `${item.name.split(".")[0]}.${S.format[S.category]}`).toUpperCase()}</span></div>
            <div class="progress"><i style="width:${item.progress}%"></i></div>
          </div>
          <div class="q-status ${statusClass}" title="${escapeHtml(item.error || "")}">${statusMap[item.status] || item.status}</div>
          <div class="q-actions">
            ${canDownload ? `<button class="q-mini" data-action="download" title="Скачать результат"><svg><use href="#i-check"></use></svg></button>` : ""}
            ${canRemove ? `<button class="q-mini" data-action="remove" title="Убрать из очереди"><svg><use href="#i-close"></use></svg></button>` : ""}
          </div>
        </div>`;
      }).join("");
      queue.querySelectorAll(".q-item").forEach((row) => {
        row.querySelectorAll("button[data-action]").forEach((button) => {
          button.addEventListener("click", () => {
            const item = S.items.find((entry) => entry.key === row.dataset.key);
            if (!item) return;
            if (button.dataset.action === "remove") removeItem(item.key);
            else window.location.href = `/api/download?job=${encodeURIComponent(item.jobId)}`;
          });
        });
      });
    }
    updateCount();
  }

  function escapeHtml(value) {
    return String(value || "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  function updateCount() {
    const count = currentItems().filter((item) => ["ready", "error"].includes(item.status)).length;
    $("convertCount").textContent = String(count);
    $("convertBtn").disabled = count === 0 || S.converting;
  }

  async function uploadItem(item) {
    const start = await api("/api/upload/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: item.name,
        size: item.size,
        category: item.category,
        operation: item.category === "tools" ? item.operation : "",
      }),
    });
    item.uploadId = start.uploadId;
    const chunkSize = start.chunkSize || 4 * 1024 * 1024;
    for (let index = 0; index * chunkSize < item.file.size; index += 1) {
      const slice = item.file.slice(index * chunkSize, (index + 1) * chunkSize);
      await api(`/api/upload/chunk?id=${encodeURIComponent(item.uploadId)}&index=${index}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: slice,
      });
      item.progress = Math.min(99, Math.round(((index + 1) * chunkSize) / item.file.size * 100));
      item.status = "uploading";
      renderQueue();
    }
    await api(`/api/upload/finish?id=${encodeURIComponent(item.uploadId)}`, { method: "POST" });
    item.progress = 100;
  }

  async function convertAll() {
    const items = currentItems().filter((item) => ["ready", "error"].includes(item.status));
    if (!items.length) return;
    S.converting = true;
    updateCount();

    const ready = [];
    for (const item of items) {
      item.status = "uploading";
      item.progress = 0;
      renderQueue();
      try {
        await uploadItem(item);
        ready.push(item);
      } catch (error) {
        item.status = "error";
        item.error = error.message;
        renderQueue();
      }
    }

    if (ready.length) {
      try {
        const isTools = S.category === "tools";
        const multi = isTools && S.config.operations[S.operation].multi;
        const batchId = multi ? `batch-${Date.now()}-${Math.random().toString(36).slice(2, 6)}` : "";
        ready.forEach((item) => { item.batchId = batchId; });
        const options = { ...S.options[S.category] };
        if (isTools && S.operation === "rotate_image") options.quality = options.jpegQuality;
        const result = await jsonPost("/api/convert", {
          category: S.category,
          target: S.format[S.category],
          operation: isTools ? S.operation : "",
          options,
          items: ready.map((item) => ({ uploadId: item.uploadId, batchId: item.batchId })),
        });
        ready.forEach((item) => {
          const index = ready.indexOf(item);
          item.jobId = result.jobs[index];
          item.status = "queued";
          item.progress = 0;
        });
        toast(`В очереди: ${result.jobs.length}`);
        startPolling();
      } catch (error) {
        ready.forEach((item) => { item.status = "error"; item.error = error.message; });
        toast(error.message, true);
      }
    }

    renderQueue();
    S.converting = false;
    updateCount();
  }

  function startPolling() {
    if (S.polling) return;
    S.polling = true;
    pollStatus();
  }

  async function pollStatus() {
    try {
      const data = await api("/api/status");
      let pending = false;
      for (const item of S.items) {
        if (!item.jobId) continue;
        const job = data.jobs.find((entry) => entry.id === item.jobId);
        if (!job) continue;
        item.status = job.status;
        item.progress = job.progress || 0;
        item.error = job.error || "";
        item.outputName = job.outputName || "";
        if (["queued", "working"].includes(job.status)) pending = true;
      }
      renderQueue();
      if (pending) {
        setTimeout(pollStatus, 450);
      } else {
        S.polling = false;
        toast("Конвертация завершена — результат в папке вывода");
      }
    } catch (_) {
      S.polling = false;
    }
  }

  async function clearCompleted() {
    try { await api("/api/clear", { method: "POST" }); } catch (_) { /* ignore */ }
    S.items = S.items.filter((item) => !["done", "error", "cancelled"].includes(item.status));
    renderQueue();
  }

  init();
})();
