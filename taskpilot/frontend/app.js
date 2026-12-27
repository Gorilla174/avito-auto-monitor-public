(() => {
  const $ = (id) => document.getElementById(id);
  let apiKey = sessionStorage.getItem("taskpilot_api_key") || "";
  const icons = {
    telegram_reminder: "🔔", rss_monitor: "📰",
    vehicle_monitor: "🚗", competitor_monitor: "📊",
    document_report: "📄"
  };

  function setStatus(element, message, kind = "") {
    element.textContent = message;
    element.className = "status-text " + kind;
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + apiKey,
        ...(options.headers || {})
      }
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Ошибка запроса: " + response.status);
    return data;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, ch => ({
      "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"
    }[ch]));
  }

  async function loadCatalog() {
    const items = await api("/api/catalog");
    $("catalog").innerHTML = items.map(item => `
      <article class="catalog-card">
        <div class="catalog-icon">${icons[item.id] || "⚙️"}</div>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.description)}</p>
        <span class="tag ${item.status === "planned" ? "planned" : ""}">${item.status === "available" ? "Доступно" : "В разработке"}</span>
      </article>`).join("");
  }

  async function loadTasks() {
    const tasks = await api("/api/tasks");
    if (!tasks.length) {
      $("tasks").innerHTML = '<p class="muted">Пока нет задач. Создайте первую автоматизацию ниже.</p>';
      return;
    }
    $("tasks").innerHTML = tasks.map(task => `
      <article class="task-row">
        <div>
          <h3>${escapeHtml(task.name)}</h3>
          <div class="task-meta">${task.status === "active" ? "Активна" : "На паузе"} · повтор каждые ${task.interval_minutes} мин · следующее выполнение: ${new Date(task.next_run_at).toLocaleString()}</div>
        </div>
        <div class="task-actions">
          <button class="small-btn" data-action="run" data-id="${task.id}">Запустить</button>
          <button class="small-btn" data-action="${task.status === "active" ? "pause" : "resume"}" data-id="${task.id}">${task.status === "active" ? "Пауза" : "Возобновить"}</button>
          <button class="small-btn" data-action="delete" data-id="${task.id}">Удалить</button>
        </div>
      </article>`).join("");
  }

  async function connect() {
    apiKey = $("api-key").value.trim();
    if (!apiKey) {
      setStatus($("connection-status"), "Введите API-ключ.", "error");
      return;
    }
    sessionStorage.setItem("taskpilot_api_key", apiKey);
    try {
      await loadCatalog();
      await loadTasks();
      setStatus($("connection-status"), "Подключено. Рабочее пространство доступно.", "ok");
    } catch (error) {
      sessionStorage.removeItem("taskpilot_api_key");
      apiKey = "";
      setStatus($("connection-status"), error.message, "error");
    }
  }

  $("connect-btn").addEventListener("click", connect);
  $("refresh-btn").addEventListener("click", async () => {
    try { await loadTasks(); }
    catch (error) { setStatus($("connection-status"), error.message, "error"); }
  });

  $("task-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!apiKey) {
      setStatus($("form-status"), "Сначала подключите рабочее пространство.", "error");
      return;
    }
    const button = $("task-form").querySelector("button[type=submit]");
    button.disabled = true;
    try {
      await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          name: $("task-name").value,
          message: $("task-message").value,
          interval_minutes: Number($("task-interval").value),
          task_type: "telegram_reminder"
        })
      });
      $("task-form").reset();
      setStatus($("form-status"), "Задача создана. Она появится в списке.", "ok");
      await loadTasks();
    } catch (error) {
      setStatus($("form-status"), error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  $("tasks").addEventListener("click", async event => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const {action, id} = button.dataset;
    button.disabled = true;
    try {
      if (action === "delete" && !confirm("Удалить задачу и историю её запусков?")) return;
      if (action === "run") await api("/api/tasks/" + id + "/run", {method:"POST"});
      if (action === "pause") await api("/api/tasks/" + id + "/pause", {method:"POST"});
      if (action === "resume") await api("/api/tasks/" + id + "/resume", {method:"POST"});
      if (action === "delete") await api("/api/tasks/" + id, {method:"DELETE"});
      await loadTasks();
    } catch (error) {
      alert(error.message);
    } finally {
      button.disabled = false;
    }
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
  }

  if (apiKey) {
    $("api-key").value = apiKey;
    connect();
  }
})();
