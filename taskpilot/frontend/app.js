(() => {
  const $ = (id) => document.getElementById(id);
  let apiKey = sessionStorage.getItem("taskpilot_api_key") || "";
  let customerToken = sessionStorage.getItem("taskpilot_customer_token") || "";
  const icons = {
    telegram_reminder: "🔔", lead_notifications: "📥",
    lead_followup: "⏱️", customer_followup: "🤝",
    order_status: "📦", deadline_tracker: "📅",
    daily_digest: "📊", document_intake: "📄",
    rss_monitor: "📰", competitor_monitor: "🔎",
    vehicle_monitor: "🚗"
  };
  let catalogItems = [];
  let activeCategory = "Все";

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

  function renderCatalog() {
    const items = activeCategory === "Все"
      ? catalogItems
      : catalogItems.filter(item => item.category === activeCategory);
    $("catalog").innerHTML = items.map(item => `
      <article class="catalog-card">
        <div class="catalog-icon">${icons[item.id] || "⚙️"}</div>
        <p class="eyebrow">${escapeHtml(item.category)}</p>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.description)}</p>
        <p class="catalog-workflow">${escapeHtml(item.workflow || "")}</p>
        ${item.requirements ? `<p class="catalog-requirements">Потребуется: ${item.requirements.map(escapeHtml).join(", ")}</p>` : ""}
        <span class="tag ${item.status === "planned" ? "planned" : ""}">${item.status === "available" ? "Можно использовать" : "В плане разработки"}</span>
      </article>`).join("");
    document.querySelectorAll("[data-category]").forEach(button => {
      button.classList.toggle("active", button.dataset.category === activeCategory);
    });
  }

  async function loadCatalog() {
    catalogItems = await api("/api/catalog");
    const categories = ["Все", ...new Set(catalogItems.map(item => item.category))];
    $("catalog-filters").innerHTML = categories.map(category => `
      <button type="button" class="filter-btn ${category === "Все" ? "active" : ""}" data-category="${escapeHtml(category)}">${escapeHtml(category)}</button>
    `).join("");
    renderCatalog();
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


  async function customerApi(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...(customerToken ? {"Authorization": "Bearer " + customerToken} : {}),
        ...(options.headers || {})
      }
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Ошибка запроса: " + response.status);
    return data;
  }

  async function refreshAccount() {
    if (!customerToken) {
      $("account-status").textContent = "Вы не вошли в аккаунт.";
      $("workspace-list").innerHTML = "";
      $("workspace-form").hidden = true;
      $("logout-btn").hidden = true;
      return;
    }
    try {
      const me = await customerApi("/api/auth/me");
      const workspaces = await customerApi("/api/workspaces");
      $("account-status").textContent = "Вы вошли как " + me.email;
      $("workspace-list").innerHTML = workspaces.map(workspace => `
        <div class="workspace-card">
          <div><strong>${escapeHtml(workspace.name)}</strong><span>${escapeHtml(workspace.role)}</span></div>
          <small>${escapeHtml(workspace.id)}</small>
        </div>`).join("") || '<p class="muted">Рабочих пространств пока нет.</p>';
      $("workspace-form").hidden = false;
      $("logout-btn").hidden = false;
    } catch (error) {
      customerToken = "";
      sessionStorage.removeItem("taskpilot_customer_token");
      $("account-status").textContent = error.message;
      $("workspace-list").innerHTML = "";
      $("workspace-form").hidden = true;
      $("logout-btn").hidden = true;
    }
  }

  $("register-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("register-form").querySelector("button");
    button.disabled = true;
    try {
      const result = await customerApi("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          email: $("register-email").value,
          password: $("register-password").value,
          workspace_name: $("register-workspace").value
        })
      });
      customerToken = result.access_token;
      sessionStorage.setItem("taskpilot_customer_token", customerToken);
      $("register-form").reset();
      await refreshAccount();
    } catch (error) {
      $("account-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("login-form").querySelector("button");
    button.disabled = true;
    try {
      const result = await customerApi("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: $("login-email").value,
          password: $("login-password").value
        })
      });
      customerToken = result.access_token;
      sessionStorage.setItem("taskpilot_customer_token", customerToken);
      $("login-form").reset();
      await refreshAccount();
    } catch (error) {
      $("account-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("workspace-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("workspace-form").querySelector("button");
    button.disabled = true;
    try {
      await customerApi("/api/workspaces", {
        method: "POST",
        body: JSON.stringify({name: $("workspace-name").value})
      });
      $("workspace-form").reset();
      await refreshAccount();
    } catch (error) {
      $("account-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("logout-btn").addEventListener("click", async () => {
    try { await customerApi("/api/auth/logout", {method: "POST"}); }
    catch (_) {}
    customerToken = "";
    sessionStorage.removeItem("taskpilot_customer_token");
    await refreshAccount();
  });

  $("catalog-filters").addEventListener("click", event => {
    const button = event.target.closest("button[data-category]");
    if (!button) return;
    activeCategory = button.dataset.category;
    renderCatalog();
  });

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
