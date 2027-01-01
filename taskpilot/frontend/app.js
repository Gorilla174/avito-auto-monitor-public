(() => {
  const $ = (id) => document.getElementById(id);
  let apiKey = sessionStorage.getItem("taskpilot_api_key") || "";
  sessionStorage.removeItem("taskpilot_customer_token"); // discard bearer tokens from the previous prototype
  let customerToken = "cookie-session";
  const icons = {
    telegram_reminder: "🔔", webhook_notifications: "🔗", lead_notifications: "📥",
    lead_followup: "⏱️", customer_followup: "🤝",
    order_status: "📦", deadline_tracker: "📅",
    daily_digest: "📊", document_intake: "📄",
    rss_monitor: "📰", competitor_monitor: "🔎",
    vehicle_monitor: "🚗"
  };
  let catalogItems = [];
  let activeCategory = "Все";
  let catalogQuery = "";
  let customerWorkspaces = [];
  let activeWorkspaceId = sessionStorage.getItem("taskpilot_workspace_id") || "";
  let lastPlan = null;
  let integrationRegistry = null;
  let workspaceConnections = [];
  let editingWorkflowId = "";
  let editingWorkflowVersion = 0;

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

  function addConditionRow() {
    const row = document.createElement("div");
    row.className = "condition-row";
    row.innerHTML = `
      <input class="condition-path" maxlength="120" placeholder="lead.score" aria-label="Путь к полю события">
      <select class="condition-op" aria-label="Оператор">
        <option value="eq">равно</option><option value="ne">не равно</option>
        <option value="gt">больше</option><option value="gte">не меньше</option>
        <option value="lt">меньше</option><option value="lte">не больше</option>
        <option value="contains">содержит</option><option value="not_contains">не содержит</option>
        <option value="starts_with">начинается с</option><option value="ends_with">заканчивается на</option>
        <option value="exists">поле заполнено</option><option value="is_empty">поле пустое</option>
        <option value="not_empty">поле не пустое</option><option value="in">одно из списка</option>
      </select>
      <input class="condition-value" maxlength="500" placeholder="Значение (для списка через запятую)" aria-label="Значение условия">
      <button class="small-btn" data-remove-condition type="button" aria-label="Удалить условие">×</button>`;
    const op = row.querySelector(".condition-op");
    const value = row.querySelector(".condition-value");
    const sync = () => {
      const noValue = ["exists", "is_empty", "not_empty"].includes(op.value);
      value.disabled = noValue;
      value.placeholder = noValue ? "Не требуется" : op.value === "in" ? "Значения через запятую" : "Значение";
      if (noValue) value.value = "";
    };
    op.addEventListener("change", sync);
    sync();
    $("workflow-condition-builder").appendChild(row);
  }

  function readWorkflowConditions() {
    return [...$("workflow-condition-builder").querySelectorAll(".condition-row")].map(row => {
      const path = row.querySelector(".condition-path").value.trim();
      const op = row.querySelector(".condition-op").value;
      const raw = row.querySelector(".condition-value").value.trim();
      if (!path) {
        if (!raw) return null;
        throw new Error("Укажи путь к полю для каждого условия.");
      }
      if (!/^[a-zA-Z0-9_.-]{1,120}$/.test(path)) throw new Error("Путь к полю может содержать только латинские буквы, цифры, точку, дефис и подчёркивание.");
      let value = raw;
      if (["exists", "is_empty", "not_empty"].includes(op)) value = null;
      else if (["gt", "gte", "lt", "lte"].includes(op)) {
        value = Number(raw);
        if (!raw || !Number.isFinite(value)) throw new Error("Для числового условия введи число.");
      } else if (op === "in") {
        value = raw.split(",").map(item => item.trim()).filter(Boolean);
        if (!value.length || value.length > 50) throw new Error("Для списка укажи от 1 до 50 значений через запятую.");
      } else if (!raw) throw new Error("Заполни значение условия.");
      return {path, op, value};
    }).filter(Boolean);
  }

  function toggleWorkflowSchedule() {
    $("workflow-schedule-wrap").hidden = $("workflow-trigger").value !== "schedule";
  }

  async function loadWorkspacePlan() {
    const panel = $("plan-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    const plan = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/plan");
    const labels = {
      workflows: "Сценарии всего", active_workflows: "Активные сценарии",
      reminders: "Напоминания", connections: "Подключения", members: "Участники",
      ai_requests: "Запросы планировщика в месяц"
    };
    $("plan-title").textContent = plan.plan_title;
    $("plan-status").textContent = plan.subscription_status === "active" ? "Активен" : plan.subscription_status;
    $("plan-usage").innerHTML = Object.entries(plan.resources).map(([key, item]) => {
      const percent = Math.min(100, Math.round(item.used / Math.max(1, item.limit) * 100));
      return `<div class="plan-usage-item">
        <div><span>${labels[key] || escapeHtml(key)}</span><strong>${item.used} / ${item.limit}</strong></div>
        <div class="plan-meter"><span style="width:${percent}%"></span></div>
      </div>`;
    }).join("");
    $("plan-note").textContent = plan.billing_enabled
      ? "Лимиты тарифа применяются автоматически."
      : "Оплата пока не подключена. Сейчас действует бесплатный тариф; лимиты уже проверяются сервером.";
    panel.hidden = false;
  }

  function renderCatalog() {
    const query = catalogQuery.trim().toLocaleLowerCase();
    const items = catalogItems.filter(item => {
      const categoryMatches = activeCategory === "Все" || item.category === activeCategory;
      const searchable = [item.title, item.description, item.workflow, item.category, ...(item.requirements || [])].join(" ").toLocaleLowerCase();
      return categoryMatches && (!query || searchable.includes(query));
    });
    $("catalog").innerHTML = items.length ? items.map(item => `
      <article class="catalog-card">
        <div class="catalog-icon">${icons[item.id] || "⚙️"}</div>
        <p class="eyebrow">${escapeHtml(item.category)}</p>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.description)}</p>
        <p class="catalog-workflow">${escapeHtml(item.workflow || "")}</p>
        ${item.requirements ? `<p class="catalog-requirements">Потребуется: ${item.requirements.map(escapeHtml).join(", ")}</p>` : ""}
        <span class="tag ${item.status === "planned" ? "planned" : item.status === "draftable" ? "draftable" : ""}">${item.status === "available" ? "Можно использовать" : item.status === "draftable" ? "Можно подготовить черновик" : "В плане разработки"}</span>
      </article>`).join("") : '<p class="muted catalog-empty">Ничего не найдено. Попробуй изменить запрос или категорию.</p>';
    document.querySelectorAll("[data-category]").forEach(button => {
      button.classList.toggle("active", button.dataset.category === activeCategory);
    });
  }

  async function loadCatalog() {
    catalogItems = customerToken
      ? await customerApi("/api/customer/catalog")
      : await api("/api/catalog");
    const categories = ["Все", ...new Set(catalogItems.map(item => item.category))];
    $("catalog-filters").innerHTML = categories.map(category => `
      <button type="button" class="filter-btn ${category === "Все" ? "active" : ""}" data-category="${escapeHtml(category)}">${escapeHtml(category)}</button>
    `).join("");
    renderCatalog();
  }

  async function loadLegacyTasks() {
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

  async function loadConnections() {
    const panel = $("connections-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    panel.hidden = false;
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    const canManage = workspace && ["owner", "admin"].includes(workspace.role);
    $("connection-form").hidden = !canManage;
    const items = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/connections");
    workspaceConnections = items;
    $("connections-list").innerHTML = items.length ? items.map(item => {
      const config = Object.entries(item.config || {}).map(([key, value]) =>
        escapeHtml(key) + ": " + escapeHtml(String(value))
      ).join(" · ");
      return '<article class="webhook-row" data-connection-row="' + item.id + '">' +
        '<div class="webhook-row-head"><strong>' + escapeHtml(item.name) + '</strong><small>' +
        escapeHtml(item.provider_title) + ' · ' + escapeHtml(item.status) + '</small></div>' +
        '<small>' + config + '</small>' +
        '<small>Секреты сохранены в зашифрованном виде и не возвращаются браузеру.</small>' +
        (canManage ? '<div class="webhook-row-actions"><button class="small-btn" data-connection-delete="' + item.id + '" type="button">Удалить подключение</button></div>' : '') +
        '</article>';
    }).join("") : '<p class="muted">Подключения пока не добавлены.</p>';
  }

  async function loadAuditLog() {
    const panel = $("audit-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    if (!workspace || !["owner", "admin"].includes(workspace.role)) { panel.hidden = true; return; }
    panel.hidden = false;
    const events = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/audit?limit=100");
    $("audit-events").innerHTML = events.length ? events.map(event => {
      const details = Object.entries(event.details || {}).map(([key,value]) => escapeHtml(key) + ": " + escapeHtml(String(value))).join(" · ");
      return '<article class="webhook-row"><div class="webhook-row-head"><strong>' + escapeHtml(event.event_type) +
        '</strong><small>' + escapeHtml(new Date(event.created_at).toLocaleString()) + '</small></div>' +
        '<small>' + escapeHtml(event.actor_email || "Удалённый пользователь") + ' · ' + escapeHtml(event.resource_type) +
        (event.resource_id ? " · " + escapeHtml(event.resource_id) : "") + '</small>' +
        (details ? '<small>' + details + '</small>' : '') + '</article>';
    }).join("") : '<p class="muted">Событий пока нет.</p>';
  }

  function toggleConnectionProvider() {
    const smtp = $("connection-provider").value === "smtp";
    $("connection-smtp-fields").hidden = !smtp;
    $("connection-http-fields").hidden = smtp;
  }

  async function loadTeam() {
    const panel = $("team-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    if (!workspace) { panel.hidden = true; return; }
    panel.hidden = false;
    const members = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/members");
    const isOwner = workspace.role === "owner";
    const canInvite = isOwner || workspace.role === "admin";
    $("invite-form").hidden = !canInvite;
    $("invite-role").querySelector('option[value="admin"]').hidden = !isOwner;
    $("team-members").innerHTML = members.map(member => `
      <div class="team-member">
        <div><strong>${escapeHtml(member.email)}</strong><span>${escapeHtml(member.role)}</span></div>
        ${isOwner && member.role !== "owner" ? `
          <div class="team-actions">
            <select data-member-role="${member.id}">
              <option value="admin" ${member.role === "admin" ? "selected" : ""}>Администратор</option>
              <option value="member" ${member.role === "member" ? "selected" : ""}>Сотрудник</option>
              <option value="viewer" ${member.role === "viewer" ? "selected" : ""}>Наблюдатель</option>
            </select>
            <button class="small-btn" data-member-remove="${member.id}" type="button">Удалить</button>
          </div>` : ""}
      </div>`).join("");
  }


  async function loadTelegramConnection() {
    const panel = $("telegram-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    panel.hidden = false;
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    const canManage = workspace && (workspace.role === "owner" || workspace.role === "admin");
    $("telegram-pair-btn").hidden = !canManage;
    const state = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/telegram");
    $("telegram-status").textContent = state.connected ? "Telegram подключён. Уведомления этой компании будут приходить в привязанный личный чат." : "Telegram пока не подключён. Сначала привяжи личный чат компании.";
    $("telegram-disconnect-btn").hidden = !state.connected || !canManage;
    if (!state.connected) $("telegram-pair-result").hidden = true;
  }

  async function loadWebhooks() {
    const panel = $("webhook-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    panel.hidden = false;
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    const canManage = workspace && (workspace.role === "owner" || workspace.role === "admin");
    $("webhook-form").hidden = !canManage;
    const items = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/webhooks");
    $("webhook-list").innerHTML = items.length ? items.map(item => `
      <article class="webhook-row" data-webhook-row="${item.id}">
        <div class="webhook-row-head"><strong>${escapeHtml(item.name)}</strong><small>${item.enabled ? "Активен" : "Отключён"} · событий: ${item.event_count}</small></div>
        <small>Создан: ${new Date(item.created_at).toLocaleString()}${item.last_received_at ? " · последнее событие: " + new Date(item.last_received_at).toLocaleString() : ""}</small>
        <details class="webhook-config">
          <summary>Условия и текст уведомления</summary>
          <label>Фильтры JSON (например {"event.type":"lead.created"})<input data-webhook-filters value="${escapeHtml(JSON.stringify(item.filters || {}))}" ${canManage ? "" : "disabled"}></label>
          <label>Шаблон сообщения<textarea data-webhook-template rows="3" ${canManage ? "" : "disabled"}>${escapeHtml(item.message_template || "📨 {{webhook_name}}\\n\\n{{payload}}")}</textarea></label>
          ${canManage ? `<button class="small-btn" data-webhook-save="${item.id}" type="button">Сохранить настройки</button>` : ""}
        </details>
        <div class="webhook-row-actions"><button class="small-btn" data-webhook-events="${item.id}" type="button">Журнал событий</button>${canManage && item.enabled ? `<button class="small-btn" data-webhook-revoke="${item.id}" type="button">Отключить</button>` : ""}</div>
      </article>`).join("") : '<p class="muted">Webhook-интеграции пока не созданы.</p>';
  }
  async function loadPlannerAIStatus() {
    const status = $("planner-ai-status");
    if (!customerToken || !activeWorkspaceId) {
      status.textContent = "Войди в компанию, чтобы проверить режим планировщика.";
      return;
    }
    try {
      const info = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/ai/status");
      status.textContent = info.configured
        ? "ИИ подключён: " + info.provider + " · " + info.model + ". " + info.notice
        : "ИИ пока не подключён. " + info.notice;
    } catch (error) {
      status.textContent = "Не удалось проверить подключение ИИ: " + error.message;
    }
  }

  async function loadAIUsage() {
    const panel = $("ai-usage-panel");
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    if (!customerToken || !activeWorkspaceId || !workspace || !["owner", "admin"].includes(workspace.role)) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    $("ai-usage-summary").textContent = "Загружаю статистику…";
    try {
      const usage = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/ai/usage");
      const month = usage.current_month || {};
      const cost = value => value == null ? "неизвестна" : "$" + Number(value).toFixed(6);
      $("ai-usage-summary").innerHTML =
        "<p><strong>За текущий месяц:</strong> " + Number(month.requests || 0) +
        " запросов · " + Number(month.total_tokens || 0) + " токенов · стоимость: " +
        cost(month.reported_cost_usd) + "</p>" +
        "<p><strong>Всего:</strong> " + Number(usage.totals.requests || 0) +
        " запросов · " + Number(usage.totals.total_tokens || 0) + " токенов · стоимость: " +
        cost(usage.totals.reported_cost_usd) + "</p>" +
        "<p>Запросов с неизвестной стоимостью: " +
        Number(month.unknown_cost_requests || 0) + "</p>";
      $("ai-usage-providers").innerHTML = (usage.by_provider || []).length
        ? usage.by_provider.map(item =>
            '<article class="webhook-row"><div class="webhook-row-head"><strong>' +
            escapeHtml(item.provider) + '</strong><small>' + Number(item.requests) +
            ' запросов</small></div><small>' + escapeHtml(item.model || "без модели") +
            ' · ' + Number(item.total_tokens || 0) + ' токенов · стоимость: ' +
            cost(item.reported_cost_usd) + '</small></article>'
          ).join("")
        : '<p class="muted">Запросов к планировщику пока нет.</p>';
      $("ai-usage-note").textContent = usage.notice || "";
    } catch (error) {
      $("ai-usage-summary").textContent = "Не удалось загрузить статистику: " + error.message;
      $("ai-usage-providers").innerHTML = "";
      $("ai-usage-note").textContent = "";
    }
  }

  async function loadIntegrationRegistry() {
    if (!integrationRegistry) integrationRegistry = await customerApi("/api/integrations/registry");
    const planned = integrationRegistry.actions.filter(item => !item.available);
    $("integration-roadmap").textContent = planned.length
      ? "Следующие интеграции: " + planned.map(item => item.title + " — " + item.reason).join(" ")
      : "";
  }

  function renderWorkflowActionRow(row, action = {}) {
    const available = (integrationRegistry?.actions || []).filter(item => item.available);
    const type = available.some(item => item.type === action.type) ? action.type : (available[0]?.type || "log");
    const connections = type === "email_send"
      ? workspaceConnections.filter(item => item.provider === "smtp")
      : type === "http_request" ? workspaceConnections.filter(item => item.provider === "http_bearer") : [];
    const connectionOptions = connections.map(item =>
      '<option value="' + escapeHtml(item.id) + '"' + (item.id === action.connection_id ? " selected" : "") + '>' + escapeHtml(item.name) + '</option>'
    ).join("");
    const options = available.map(item =>
      '<option value="' + escapeHtml(item.type) + '"' + (item.type === type ? " selected" : "") + '>' + escapeHtml(item.title) + '</option>'
    ).join("");
    let fields = "";
    if (type === "email_send") {
      fields = '<label>Подключение SMTP<select data-field="connection_id" required>' + connectionOptions + '</select></label>' +
        '<label>Получатели<input data-field="recipients" required maxlength="2000" value="' + escapeHtml(action.recipients || "") + '" placeholder="client@example.com"></label>' +
        '<label>Тема письма<input data-field="subject" required maxlength="200" value="' + escapeHtml(action.subject || "") + '" placeholder="Новая заявка {{lead.name}}"></label>' +
        '<label>Текст письма<textarea data-field="body" rows="4" required maxlength="12000">' + escapeHtml(action.body || "") + '</textarea></label>' +
        (connections.length ? "" : '<p class="muted">Сначала добавь SMTP-подключение компании.</p>');
    } else if (type === "http_request") {
      fields = '<label>Подключение HTTPS API<select data-field="connection_id" required>' + connectionOptions + '</select></label>' +
        '<label>Путь API<input data-field="path" required maxlength="1024" value="' + escapeHtml(action.path || "") + '" placeholder="v1/leads"></label>' +
        '<p class="muted">Только POST к сохранённому HTTPS-подключению; данные события отправляются в JSON.</p>' +
        (connections.length ? "" : '<p class="muted">Сначала добавь HTTPS API-подключение компании.</p>');
    } else {
      fields = '<label>' + (type === "log" ? "Сообщение в журнал" : "Текст сообщения Telegram") +
        '<textarea data-field="message" rows="3" maxlength="' + (type === "log" ? "500" : "1000") + '"' +
        (type === "log" ? "" : " required") + '>' + escapeHtml(action.message || "") + '</textarea></label>';
    }
    row.innerHTML = '<div class="workflow-action-head"><strong>Действие</strong><div class="workflow-action-tools">' +
      '<button class="small-btn" data-action-up type="button" aria-label="Переместить выше">↑</button>' +
      '<button class="small-btn" data-action-down type="button" aria-label="Переместить ниже">↓</button>' +
      '<button class="small-btn" data-action-remove type="button" aria-label="Удалить действие">×</button></div></div>' +
      '<label>Тип действия<select data-action-type>' + options + '</select></label>' +
      '<div class="workflow-action-fields">' + fields + '</div>';
    row.dataset.type = type;
  }

  function refreshWorkflowActionOrder() {
    [...$("workflow-actions").children].forEach((row, index, rows) => {
      row.querySelector(".workflow-action-head strong").textContent = "Шаг " + (index + 1);
      row.querySelector("[data-action-up]").disabled = index === 0;
      row.querySelector("[data-action-down]").disabled = index === rows.length - 1;
      row.querySelector("[data-action-remove]").disabled = rows.length <= 1;
    });
    $("add-workflow-action").disabled = $("workflow-actions").children.length >= 20;
  }

  function addWorkflowAction(action = {}) {
    if ($("workflow-actions").children.length >= 20) throw new Error("В одном сценарии можно создать не более 20 действий.");
    const row = document.createElement("div");
    row.className = "workflow-action-row";
    renderWorkflowActionRow(row, action);
    $("workflow-actions").appendChild(row);
    refreshWorkflowActionOrder();
  }

  function readWorkflowActions() {
    return [...$("workflow-actions").children].map(row => {
      const type = row.querySelector("[data-action-type]").value;
      const action = {type};
      row.querySelectorAll("[data-field]").forEach(field => { action[field.dataset.field] = field.value.trim(); });
      if ((type === "email_send" || type === "http_request") && !action.connection_id)
        throw new Error("Выбери подключение для каждого действия Email/HTTPS API.");
      return action;
    });
  }

  function resetWorkflowEditor() {
    editingWorkflowId = "";
    editingWorkflowVersion = 0;
    $("workflow-form").reset();
    $("workflow-condition-builder").innerHTML = "";
    $("workflow-actions").innerHTML = "";
    addWorkflowAction({type: "telegram_message", message: ""});
    $("workflow-create-btn").textContent = "Сохранить черновик";
    $("workflow-cancel-edit").hidden = true;
    toggleWorkflowSchedule();
  }

  function openWorkflowEditor(item) {
    editingWorkflowId = item.id;
    editingWorkflowVersion = item.version;
    $("workflow-name").value = item.name;
    $("workflow-description").value = item.description || "";
    $("workflow-trigger").value = item.config.trigger.type;
    $("workflow-interval").value = item.config.trigger.interval_minutes || 60;
    $("workflow-condition-mode").value = item.config.condition_mode || "all";
    $("workflow-condition-builder").innerHTML = "";
    (item.config.conditions || []).forEach(condition => {
      addConditionRow();
      const row = $("workflow-condition-builder").lastElementChild;
      row.querySelector(".condition-path").value = condition.path;
      row.querySelector(".condition-op").value = condition.op;
      row.querySelector(".condition-op").dispatchEvent(new Event("change"));
      row.querySelector(".condition-value").value = Array.isArray(condition.value) ? condition.value.join(", ") : (condition.value ?? "");
    });
    $("workflow-actions").innerHTML = "";
    item.config.actions.forEach(action => addWorkflowAction(action));
    $("workflow-create-btn").textContent = "Сохранить изменения";
    $("workflow-cancel-edit").hidden = false;
    toggleWorkflowSchedule();
    $("workflow-form").scrollIntoView({behavior: "smooth", block: "start"});
  }

  async function loadWorkflows() {
    const panel = $("workflow-panel");
    if (!customerToken || !activeWorkspaceId) { panel.hidden = true; return; }
    panel.hidden = false;
    await loadConnections();
    await loadIntegrationRegistry();
    if (!$("workflow-actions").children.length && !editingWorkflowId) addWorkflowAction({type: "telegram_message"});
    const workspace = customerWorkspaces.find(item => item.id === activeWorkspaceId);
    const canManage = workspace && ["owner", "admin", "member"].includes(workspace.role);
    $("workflow-form").hidden = !canManage;
    const items = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/workflows");
    $("workflow-list").innerHTML = items.length ? items.map(item => {
      const trigger = item.trigger_type === "webhook" ? "Входящий webhook" : item.trigger_type === "schedule" ? "Расписание" : "Ручной запуск";
      const actionTitles = {telegram_message:"Telegram",log:"Журнал",email_send:"Email",http_request:"HTTPS API"};
      const actions = item.config.actions.map(action => actionTitles[action.type] || action.type).join(" → ");
      const buttons = [];
      if (canManage && item.status !== "active") buttons.push('<button class="small-btn" data-workflow-action="activate" data-id="' + item.id + '" type="button">Активировать</button>');
      if (canManage && item.status === "active") buttons.push('<button class="small-btn" data-workflow-action="pause" data-id="' + item.id + '" type="button">Пауза</button>');
      if (canManage && item.status !== "active") buttons.push('<button class="small-btn" data-workflow-action="edit" data-id="' + item.id + '" type="button">Редактировать</button>');
      buttons.push('<button class="small-btn" data-workflow-action="test" data-id="' + item.id + '" type="button">Проверить</button>');
      if (item.trigger_type === "manual" && item.status === "active") buttons.push('<button class="small-btn" data-workflow-action="run" data-id="' + item.id + '" type="button">Запустить</button>');
      buttons.push('<button class="small-btn" data-workflow-action="runs" data-id="' + item.id + '" type="button">История</button>');
      return '<article class="webhook-row" data-workflow-row="' + item.id + '">' +
        '<div class="webhook-row-head"><strong>' + escapeHtml(item.name) + '</strong><small>' + escapeHtml(item.status) + ' · v' + item.version + '</small></div>' +
        '<small>' + escapeHtml(trigger) + ' · ' + escapeHtml(actions) + ' · условий: ' + item.config.conditions.length + '</small>' +
        '<div class="webhook-row-actions">' + buttons.join("") + '</div></article>';
    }).join("") : '<p class="muted">Сценарии ещё не созданы. Добавь первый выше.</p>';
  }

  async function loadCustomerTasks() {
    if (!customerToken || !activeWorkspaceId) {
      $("tasks").innerHTML = '<p class="muted">Войди в аккаунт и выбери рабочее пространство.</p>';
      return;
    }
    const tasks = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/tasks");
    if (!tasks.length) {
      $("tasks").innerHTML = '<p class="muted">В этом рабочем пространстве пока нет сохранённых автоматизаций.</p>';
      return;
    }
    $("tasks").innerHTML = tasks.map(task => {
      const active = Boolean(task.execution_enabled);
      const schedule = task.next_run_at ? " · следующее выполнение: " + new Date(task.next_run_at).toLocaleString() : "";
      const lastRun = task.last_run_at ? " · последнее выполнение: " + new Date(task.last_run_at).toLocaleString() : "";
      const state = active ? "Работает" : task.status === "paused" ? "На паузе" : task.failure_count >= 3 ? "Автоматически приостановлена после ошибок" : "Сохранена, не запущена";
      const failures = task.failure_count ? " · ошибок подряд: " + task.failure_count : "";
      return `
      <article class="task-row" data-task-card="${task.id}">
        <div>
          <h3>${escapeHtml(task.name)}</h3>
          <div class="task-meta">${state} · Telegram-напоминание · интервал ${task.interval_minutes} мин${schedule}${lastRun}${failures}</div>
          <div class="task-meta">${escapeHtml(task.message)}</div>
        </div>
        <div class="task-actions">
          <button class="small-btn" data-customer-action="test" data-id="${task.id}">Тест</button>
          <button class="small-btn" data-customer-action="${active ? "pause" : "activate"}" data-id="${task.id}">${active ? "Пауза" : "Запустить"}</button>
          <button class="small-btn" data-customer-action="runs" data-id="${task.id}">История</button>
          <button class="small-btn" data-customer-action="delete" data-id="${task.id}">Удалить</button>
        </div>
      </article>`;
    }).join("");
  }

  async function loadTasks() {
    if (customerToken) return loadCustomerTasks();
    if (apiKey) return loadLegacyTasks();
    $("tasks").innerHTML = '<p class="muted">Войди в аккаунт, чтобы управлять автоматизациями компании.</p>';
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


  function csrfToken() {
    const match = document.cookie.match(/(?:^|; )taskpilot_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  async function customerApi(path, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = {
      "Content-Type": "application/json",
      ...(method !== "GET" && method !== "HEAD" ? {"X-CSRF-Token": csrfToken()} : {}),
      ...(options.headers || {})
    };
    const response = await fetch(path, {...options, credentials:"same-origin", headers});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Ошибка запроса: " + response.status);
    return data;
  }

  async function refreshAccount() {
    try {
      const me = await customerApi("/api/auth/me");
      const workspaces = await customerApi("/api/workspaces");
      customerWorkspaces = workspaces;
      if (!customerWorkspaces.some(item => item.id === activeWorkspaceId)) activeWorkspaceId = customerWorkspaces[0]?.id || "";
      if (activeWorkspaceId) sessionStorage.setItem("taskpilot_workspace_id", activeWorkspaceId);
      else sessionStorage.removeItem("taskpilot_workspace_id");
      $("account-status").textContent = "Вы вошли как " + me.email;
      $("workspace-list").innerHTML = workspaces.map(workspace => `
        <div class="workspace-card"><div><strong>${escapeHtml(workspace.name)}</strong><span>${escapeHtml(workspace.role)}</span></div></div>`).join("") || '<p class="muted">Рабочих пространств пока нет.</p>';
      $("workspace-picker-wrap").hidden = !workspaces.length;
      $("workspace-picker").innerHTML = workspaces.map(workspace =>
        `<option value="${escapeHtml(workspace.id)}" ${workspace.id === activeWorkspaceId ? "selected" : ""}>${escapeHtml(workspace.name)} · ${escapeHtml(workspace.role)}</option>`).join("");
      $("workspace-form").hidden = false;
      $("logout-btn").hidden = false;
      await loadWorkspacePlan();
      await loadCatalog();
      await loadCustomerTasks();
      await loadTeam();
      await loadTelegramConnection();
      await loadWebhooks();
      await loadWorkflows();
      await loadConnections();
      await loadPlannerAIStatus();
      await loadAIUsage();
      await loadAuditLog();
    } catch (error) {
      customerToken = "";
      $("account-status").textContent = "Вы не вошли в аккаунт. " + error.message;
      $("workspace-list").innerHTML = "";
      $("plan-panel").hidden = true;
      $("workspace-picker-wrap").hidden = true;
      $("workspace-form").hidden = true;
      $("team-panel").hidden = true;
      $("telegram-panel").hidden = true;
      $("webhook-panel").hidden = true;
      $("workflow-panel").hidden = true;
      $("connections-panel").hidden = true;
      $("audit-panel").hidden = true;
      $("logout-btn").hidden = true;
    }
  }

  $("register-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("register-form").querySelector("button");
    button.disabled = true;
    try {
      await customerApi("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          email: $("register-email").value,
          password: $("register-password").value,
          workspace_name: $("register-workspace").value
        })
      });
      $("register-form").reset();
      $("account-status").textContent = "Аккаунт создан. Проверь почту и подтверди email, затем войди.";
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
      await customerApi("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: $("login-email").value,
          password: $("login-password").value
        })
      });
      customerToken = "cookie-session";
      $("login-form").reset();
      await refreshAccount();
    } catch (error) {
      $("account-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("resend-verification-btn").addEventListener("click", async () => {
    const email = $("login-email").value.trim();
    if (!email) { $("account-status").textContent = "Сначала укажи email в поле входа."; return; }
    try {
      const result = await customerApi("/api/auth/verification/resend", {method:"POST",body:JSON.stringify({email})});
      $("account-status").textContent = result.message;
    } catch (error) { $("account-status").textContent = error.message; }
  });

  $("password-reset-btn").addEventListener("click", async () => {
    const email = $("login-email").value.trim();
    if (!email) { $("account-status").textContent = "Сначала укажи email в поле входа."; return; }
    try {
      const result = await customerApi("/api/auth/password-reset/request", {method:"POST",body:JSON.stringify({email})});
      $("account-status").textContent = result.message;
    } catch (error) { $("account-status").textContent = error.message; }
  });

  $("workspace-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("workspace-form").querySelector("button");
    button.disabled = true;
    try {
      const created = await customerApi("/api/workspaces", {
        method: "POST",
        body: JSON.stringify({name: $("workspace-name").value})
      });
      activeWorkspaceId = created.id;
      sessionStorage.setItem("taskpilot_workspace_id", activeWorkspaceId);
      $("workspace-form").reset();
      await refreshAccount();
    } catch (error) {
      $("account-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("workspace-picker").addEventListener("change", async event => {
    activeWorkspaceId = event.target.value;
    sessionStorage.setItem("taskpilot_workspace_id", activeWorkspaceId);
    try { await loadWorkspacePlan(); await loadCustomerTasks(); await loadTeam(); await loadTelegramConnection(); await loadWebhooks(); await loadWorkflows(); await loadConnections(); await loadAIUsage(); await loadPlannerAIStatus(); await loadAuditLog(); }
    catch (error) { setStatus($("account-status"), error.message, "error"); }
  });


  $("telegram-pair-btn").addEventListener("click", async () => {
    const button = $("telegram-pair-btn");
    button.disabled = true;
    try {
      const pairing = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/telegram/pairing", {method: "POST"});
      $("telegram-pair-command").textContent = "/connect " + pairing.code;
      $("telegram-pair-result").hidden = false;
      setStatus($("telegram-status"), "Код создан. Подключи Telegram в течение 10 минут.", "ok");
    } catch (error) { setStatus($("telegram-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("copy-telegram-pair-btn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("telegram-pair-command").textContent);
      $("copy-telegram-pair-btn").textContent = "Скопировано";
    } catch (_) { $("copy-telegram-pair-btn").textContent = "Выдели команду и скопируй вручную"; }
  });

  $("telegram-disconnect-btn").addEventListener("click", async () => {
    if (!confirm("Отключить Telegram? Все автоматизации компании будут приостановлены.")) return;
    const button = $("telegram-disconnect-btn");
    button.disabled = true;
    try {
      await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/telegram", {method: "DELETE"});
      await loadTelegramConnection();
      await loadCustomerTasks();
    } catch (error) { setStatus($("telegram-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("connection-provider").addEventListener("change", toggleConnectionProvider);
  toggleConnectionProvider();

  $("connection-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("connection-create-btn");
    const provider = $("connection-provider").value;
    button.disabled = true;
    setStatus($("connections-status"), "Сохраняю подключение...");
    try {
      let payload;
      if (provider === "smtp") {
        payload = {
          provider,
          name: $("connection-name").value,
          config: {
            host: $("connection-smtp-host").value,
            port: Number($("connection-smtp-port").value),
            sender_email: $("connection-smtp-sender").value,
            use_tls: true
          },
          secrets: {
            username: $("connection-smtp-user").value,
            password: $("connection-smtp-pass").value
          }
        };
      } else {
        payload = {
          provider,
          name: $("connection-name").value,
          config: {base_url: $("connection-http-url").value},
          secrets: {token: $("connection-http-token").value}
        };
      }
      await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/connections", {
        method: "POST", body: JSON.stringify(payload)
      });
      $("connection-form").reset();
      toggleConnectionProvider();
      await loadConnections();
      setStatus($("connections-status"), "Подключение сохранено. Секреты зашифрованы и скрыты.", "ok");
    } catch (error) {
      setStatus($("connections-status"), error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  $("connections-list").addEventListener("click", async event => {
    const button = event.target.closest("button[data-connection-delete]");
    if (!button) return;
    if (!confirm("Удалить подключение и сохранённые зашифрованные секреты?")) return;
    button.disabled = true;
    try {
      await customerApi(
        "/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/connections/" + encodeURIComponent(button.dataset.connectionDelete),
        {method: "DELETE"}
      );
      await loadConnections();
      setStatus($("connections-status"), "Подключение удалено.", "ok");
    } catch (error) {
      setStatus($("connections-status"), error.message, "error");
      button.disabled = false;
    }
  });

  $("webhook-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("webhook-create-btn");
    button.disabled = true;
    try {
      const hook = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/webhooks", {
        method: "POST", body: JSON.stringify({name: $("webhook-name").value})
      });
      const endpoint = window.location.origin + hook.endpoint;
      const auth = "Authorization: Bearer " + hook.secret;
      const curl = "curl -X POST '" + endpoint + "' \\\n  -H '" + auth + "' \\\n  -H 'Content-Type: application/json' \\\n  -H 'Idempotency-Key: crm-event-001' \\\n  -d '{\"type\":\"lead.created\",\"customer\":\"Example\",\"source\":\"CRM\"}'";
      $("webhook-endpoint").textContent = endpoint;
      $("webhook-auth").textContent = auth;
      $("webhook-curl").textContent = curl;
      $("webhook-created").hidden = false;
      $("webhook-form").reset();
      await loadWebhooks(); await loadWorkflows();
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("copy-webhook-config-btn").addEventListener("click", async () => {
    const value = $("webhook-endpoint").textContent + "\n" + $("webhook-auth").textContent + "\n\n" + $("webhook-curl").textContent;
    try { await navigator.clipboard.writeText(value); $("copy-webhook-config-btn").textContent = "Скопировано"; }
    catch (_) { $("copy-webhook-config-btn").textContent = "Скопируй настройки вручную"; }
  });

  $("webhook-list").addEventListener("click", async event => {
    const eventsButton = event.target.closest("button[data-webhook-events]");
    const revokeButton = event.target.closest("button[data-webhook-revoke]");
    const saveButton = event.target.closest("button[data-webhook-save]");
    const id = eventsButton?.dataset.webhookEvents || revokeButton?.dataset.webhookRevoke || saveButton?.dataset.webhookSave;
    if (!id) return;
    try {
      if (saveButton) {
        const row = saveButton.closest(".webhook-row");
        let filters;
        try { filters = JSON.parse(row.querySelector("[data-webhook-filters]").value || "{}"); }
        catch (_) { throw new Error("Фильтры должны быть корректным JSON-объектом."); }
        if (!filters || Array.isArray(filters) || typeof filters !== "object") throw new Error("Фильтры должны быть JSON-объектом.");
        saveButton.disabled = true;
        await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/webhooks/" + encodeURIComponent(id), {
          method: "PATCH",
          body: JSON.stringify({filters, message_template: row.querySelector("[data-webhook-template]").value})
        });
        await loadWebhooks();
        setStatus($("account-status"), "Настройки webhook сохранены.", "ok");
      } else if (eventsButton) {
        const row = eventsButton.closest(".webhook-row");
        const existing = row.querySelector(".task-run-list");
        if (existing) { existing.remove(); eventsButton.textContent = "Журнал событий"; return; }
        const events = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/webhooks/" + encodeURIComponent(id) + "/events");
        const block = document.createElement("div");
        block.className = "task-run-list";
        block.innerHTML = events.length ? events.map(item => "<p>" + escapeHtml(new Date(item.received_at).toLocaleString()) + " · " + escapeHtml(item.outcome === "filtered" ? "Отфильтровано" : item.status) + " · " + escapeHtml(item.preview) + (item.error ? " · " + escapeHtml(item.error) : "") + "</p>").join("") : "<p>Событий пока нет.</p>";
        row.appendChild(block);
        eventsButton.textContent = "Скрыть журнал";
      } else if (revokeButton) {
        if (!confirm("Отключить webhook? Внешние запросы больше не будут приниматься.")) return;
        revokeButton.disabled = true;
        await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/webhooks/" + encodeURIComponent(id), {method: "DELETE"});
        await loadWebhooks();
      }
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
  });
  $("workflow-trigger").addEventListener("change", toggleWorkflowSchedule);
  $("add-workflow-action").addEventListener("click", () => {
    try { addWorkflowAction({type: "telegram_message"}); }
    catch (error) { setStatus($("account-status"), error.message, "error"); }
  });
  $("workflow-actions").addEventListener("change", event => {
    if (!event.target.matches("[data-action-type]")) return;
    renderWorkflowActionRow(event.target.closest(".workflow-action-row"), {type: event.target.value});
    refreshWorkflowActionOrder();
  });
  $("workflow-actions").addEventListener("click", event => {
    const row = event.target.closest(".workflow-action-row");
    if (!row) return;
    if (event.target.closest("[data-action-remove]")) {
      if ($("workflow-actions").children.length > 1) row.remove();
    } else if (event.target.closest("[data-action-up]") && row.previousElementSibling) {
      $("workflow-actions").insertBefore(row, row.previousElementSibling);
    } else if (event.target.closest("[data-action-down]") && row.nextElementSibling) {
      $("workflow-actions").insertBefore(row.nextElementSibling, row);
    }
    refreshWorkflowActionOrder();
  });
  $("workflow-cancel-edit").addEventListener("click", resetWorkflowEditor);
  $("add-condition-btn").addEventListener("click", addConditionRow);
  $("workflow-condition-builder").addEventListener("click", event => {
    const button = event.target.closest("[data-remove-condition]");
    if (button) button.closest(".condition-row").remove();
  });
  toggleWorkflowSchedule();
  $("workflow-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("workflow-create-btn");
    button.disabled = true;
    try {
      const conditions = readWorkflowConditions();
      const triggerType = $("workflow-trigger").value;
      const trigger = {type: triggerType};
      if (triggerType === "schedule") trigger.interval_minutes = Number($("workflow-interval").value);
      const config = {
        trigger,
        conditions,
        condition_mode: $("workflow-condition-mode").value,
        actions: readWorkflowActions()
      };
      const body = {
        name: $("workflow-name").value.trim(),
        description: $("workflow-description").value.trim(),
        config
      };
      const wasEditing = Boolean(editingWorkflowId);
      if (editingWorkflowId) {
        body.expected_version = editingWorkflowVersion;
        await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/workflows/" + encodeURIComponent(editingWorkflowId), {
          method: "PUT", body: JSON.stringify(body)
        });
      } else {
        await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/workflows", {
          method: "POST", body: JSON.stringify(body)
        });
      }
      resetWorkflowEditor();
      await loadWorkflows();
      setStatus($("account-status"), wasEditing ? "Изменения сохранены." : "Черновик сценария сохранён. Проверь его перед активацией.", "ok");
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("workflow-list").addEventListener("click", async event => {
    const button = event.target.closest("button[data-workflow-action]");
    if (!button) return;
    const action = button.dataset.workflowAction, id = button.dataset.id;
    button.disabled = true;
    const base = "/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/workflows/" + encodeURIComponent(id);
    try {
      if (action === "edit") {
        const items = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/workflows");
        const item = items.find(candidate => candidate.id === id);
        if (!item) throw new Error("Сценарий не найден. Обнови список.");
        openWorkflowEditor(item);
      } else if (action === "activate" || action === "pause") {
        await customerApi(base, {method: "PATCH", body: JSON.stringify({status: action === "activate" ? "active" : "paused"})});
        await loadWorkflows();
      } else if (action === "test" || action === "run") {
        let payload;
        try { payload = JSON.parse($("workflow-test-payload").value || "{}"); }
        catch (_) { throw new Error("Тестовые данные должны быть корректным JSON."); }
        if (!payload || Array.isArray(payload) || typeof payload !== "object") throw new Error("Тестовые данные должны быть JSON-объектом.");
        const result = await customerApi(base + (action === "test" ? "/test" : "/run"), {method: "POST", body: JSON.stringify(payload)});
        if (action === "test") {
          const details = (result.actions || []).map((step, index) =>
            (index + 1) + ". " + (step.type || "Действие") + " — " + (step.status || "готово")
          ).join("\\n");
          alert("Результат проверки: " + result.status + ".\\n" +
            (details || "Условия не совпали или действий нет.") +
            "\\n\\nРеальные сообщения и запросы не отправлялись.");
        } else {
          alert("Задание принято в очередь: " + result.status + ". ID: " + result.job_id + ". Выполнение происходит в фоне.");
        }
      } else if (action === "runs") {
        const existing = button.closest(".webhook-row").querySelector(".task-run-list");
        if (existing) { existing.remove(); button.textContent = "История"; return; }
        const [runs, jobs, unresolved] = await Promise.all([
          customerApi(base + "/runs"),
          customerApi(base + "/jobs"),
          customerApi(base + "/action-executions")
        ]);
        const block = document.createElement("div");
        block.className = "task-run-list";
        const runHtml = runs.length
          ? "<p><strong>Результаты выполнения</strong></p>" + runs.map(run =>
              "<p>" + escapeHtml(new Date(run.started_at).toLocaleString()) + " · " +
              escapeHtml(run.status) + (run.error ? " · " + escapeHtml(run.error) : "") + "</p>"
            ).join("")
          : "<p>Завершённых запусков пока нет.</p>";
        const jobLabels = {pending:"В очереди / повтор",running:"Выполняется",succeeded:"Успешно",dead:"Остановлено после ошибок"};
        const jobHtml = jobs.length
          ? "<p><strong>Очередь заданий</strong></p>" + jobs.map(job => {
              const when = new Date(job.created_at).toLocaleString();
              const label = jobLabels[job.status] || job.status;
              const attempts = "попытка " + job.attempts + "/" + job.max_attempts;
              const error = job.last_error ? " · код: " + job.last_error : "";
              const resumeButton = job.status === "dead" && job.resume_supported
                ? " <button type=\"button\" class=\"resume-dead-job\" data-job-id=\"" +
                  escapeHtml(job.id) + "\">Безопасно продолжить</button>"
                : "";
              return "<p>" + escapeHtml(when) + " · " + escapeHtml(label) + " · " +
                escapeHtml(attempts) + escapeHtml(error) + resumeButton + "</p>";
            }).join("")
          : "<p>Заданий в очереди пока нет.</p>";
        const unresolvedHtml = unresolved.length
          ? "<p><strong>Требуют ручной проверки</strong></p>" + unresolved.map(item =>
              "<p data-recovery-row=\"" + escapeHtml(item.execution_id) + "-" + item.step_index + "\">" +
              "Запуск " + escapeHtml(item.execution_id.slice(0, 8)) + " · шаг " + (item.step_index + 1) +
              " · " + (item.state === "started" ? "результат неизвестен после сбоя" : "внешний результат не подтверждён") +
              " <button type=\"button\" class=\"resolve-uncertain-action\" data-execution-id=\"" +
              escapeHtml(item.execution_id) + "\" data-step-index=\"" + item.step_index +
              "\">Подтвердить успешное выполнение</button></p>"
            ).join("")
          : "<p>Неопределённых внешних действий нет.</p>";
        block.innerHTML = runHtml + jobHtml + unresolvedHtml;
        block.querySelectorAll(".resolve-uncertain-action").forEach(resolveButton => {
          resolveButton.addEventListener("click", async () => {
            if (!confirm("Подтверди, что внешнее действие действительно выполнено. Повторной отправки не будет.")) return;
            resolveButton.disabled = true;
            try {
              await customerApi(base + "/action-executions/" +
                encodeURIComponent(resolveButton.dataset.executionId) + "/" +
                encodeURIComponent(resolveButton.dataset.stepIndex) + "/resolve", {
                  method: "POST",
                  body: JSON.stringify({resolution: "confirmed_succeeded"})
                });
              const row = resolveButton.closest("p");
              row.textContent = "Запуск " + resolveButton.dataset.executionId.slice(0, 8) +
                " · шаг " + (Number(resolveButton.dataset.stepIndex) + 1) + " · подтверждено администратором";
            } catch (error) {
              resolveButton.disabled = false;
              setStatus($("account-status"), error.message, "error");
            }
          });
        });
        block.querySelectorAll(".resume-dead-job").forEach(resumeButton => {
          resumeButton.addEventListener("click", async () => {
            if (!confirm("Продолжить этот запуск с сохранением уже выполненных шагов? Неопределённые внешние действия должны быть сначала подтверждены администратором.")) return;
            resumeButton.disabled = true;
            try {
              await customerApi(base + "/jobs/" + encodeURIComponent(resumeButton.dataset.jobId) + "/resume", {
                method: "POST"
              });
              resumeButton.textContent = "Возобновлено · в очереди";
              setStatus($("account-status"), "Запуск поставлен в очередь. Уже выполненные действия повторно отправляться не должны.", "success");
            } catch (error) {
              resumeButton.disabled = false;
              setStatus($("account-status"), error.message, "error");
            }
          });
        });
        button.closest(".webhook-row").appendChild(block);
        button.textContent = "Скрыть историю";
      }
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("invite-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("invite-form").querySelector("button");
    button.disabled = true;
    try {
      const invite = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/invites", {
        method: "POST",
        body: JSON.stringify({email: $("invite-email").value, role: $("invite-role").value})
      });
      $("invite-token").textContent = invite.token;
      $("invite-result").hidden = false;
      $("invite-form").reset();
      await loadTeam();
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("copy-invite-btn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("invite-token").textContent);
      $("copy-invite-btn").textContent = "Скопировано";
    } catch (_) {
      $("copy-invite-btn").textContent = "Выдели токен и скопируй вручную";
    }
  });

  $("accept-invite-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("accept-invite-form").querySelector("button");
    button.disabled = true;
    try {
      await customerApi("/api/workspaces/invites/accept", {
        method: "POST",
        body: JSON.stringify({token: $("accept-invite-token").value.trim()})
      });
      $("accept-invite-form").reset();
      await refreshAccount();
      setStatus($("account-status"), "Ты присоединился к рабочему пространству.", "ok");
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("team-members").addEventListener("change", async event => {
    const select = event.target.closest("select[data-member-role]");
    if (!select) return;
    select.disabled = true;
    try {
      await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/members/" + encodeURIComponent(select.dataset.memberRole), {
        method: "PATCH", body: JSON.stringify({role: select.value})
      });
      await loadTeam();
    } catch (error) { setStatus($("account-status"), error.message, "error"); await loadTeam(); }
  });

  $("team-members").addEventListener("click", async event => {
    const button = event.target.closest("button[data-member-remove]");
    if (!button || !confirm("Удалить участника из рабочего пространства?")) return;
    button.disabled = true;
    try {
      await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/members/" + encodeURIComponent(button.dataset.memberRemove), {method: "DELETE"});
      await loadTeam();
    } catch (error) { setStatus($("account-status"), error.message, "error"); }
    finally { button.disabled = false; }
  });

  $("audit-refresh-btn").addEventListener("click", async () => {
    try { await loadAuditLog(); } catch (error) { $("audit-events").textContent = error.message; }
  });

  $("logout-btn").addEventListener("click", async () => {
    try { await customerApi("/api/auth/logout", {method: "POST"}); }
    catch (_) {}
    customerToken = "";
    activeWorkspaceId = "";
    sessionStorage.removeItem("taskpilot_customer_token");
    sessionStorage.removeItem("taskpilot_workspace_id");
    await refreshAccount();
    await loadTasks();
  });

  $("catalog-search").addEventListener("input", event => {
    catalogQuery = event.target.value;
    renderCatalog();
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

  $("planner-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!customerToken || !activeWorkspaceId) {
      setStatus($("account-status"), "Сначала войди в аккаунт и выбери рабочее пространство.", "error");
      $("planner-result").hidden = false;
      $("planner-result").textContent = "Для создания плана нужен аккаунт компании.";
      return;
    }
    const button = $("planner-submit");
    const result = $("planner-result");
    button.disabled = true;
    result.hidden = false;
    result.textContent = "Разбираю задачу...";
    lastPlan = null;
    try {
      const plan = await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/plan", {
        method: "POST",
        body: JSON.stringify({request: $("planner-request").value})
      });
      lastPlan = plan;
      await loadAIUsage();
      const plannerLabel = plan.planner && plan.planner.startsWith("llm_") ? "Ответ настоящего ИИ" : plan.planner === "rules_fallback" ? "Резервный разбор" : "Разбор по правилам";
      const questions = (plan.questions || []).map(question => "<li>" + escapeHtml(question) + "</li>").join("");
      const config = plan.config;
      result.innerHTML = `
        <div class="plan-heading"><strong>${escapeHtml(plan.title)}</strong><span class="tag ${plan.status === "ready" ? "" : "planned"}">${plan.status === "ready" ? "Черновик готов" : plan.status === "planned" ? "Пока не реализовано" : "Нужно уточнение"}</span></div>
        <p class="muted">${escapeHtml(plannerLabel)}</p>
        <p>${escapeHtml(plan.summary)}</p>
        ${questions ? "<h4>Что ещё нужно уточнить</h4><ul>" + questions + "</ul>" : ""}
        <p class="planner-notice">${escapeHtml(plan.notice || "")}</p>
        ${config ? "<div class='plan-config'><span>Тип: регулярное напоминание</span><span>Интервал: " + escapeHtml(String(config.interval_minutes)) + " мин.</span></div><button id='save-plan-btn' class='button secondary' type='button'>Сохранить черновик в компании</button>" : ""}
      `;
    } catch (error) {
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("planner-result").addEventListener("click", async event => {
    const button = event.target.closest("#save-plan-btn");
    if (!button || !lastPlan || !lastPlan.config) return;
    button.disabled = true;
    try {
      await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/tasks", {
        method: "POST",
        body: JSON.stringify(lastPlan.config)
      });
      button.textContent = "Черновик сохранён";
      const notice = document.createElement("p");
      notice.className = "status-text ok";
      notice.textContent = "Черновик сохранён. Чтобы включить отправку по расписанию, нажми «Запустить» в списке задач.";
      button.insertAdjacentElement("afterend", notice);
      await loadCustomerTasks();
    } catch (error) {
      button.disabled = false;
      alert(error.message);
    }
  });

  $("task-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!customerToken && !apiKey) {
      setStatus($("form-status"), "Сначала войдите в аккаунт.", "error");
      return;
    }
    if (customerToken && !activeWorkspaceId) {
      setStatus($("form-status"), "Сначала создайте или выберите рабочее пространство.", "error");
      return;
    }
    const button = $("task-form").querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const payload = {
        name: $("task-name").value,
        message: $("task-message").value,
        interval_minutes: Number($("task-interval").value),
        task_type: "telegram_reminder"
      };
      if (customerToken) {
        await customerApi("/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/tasks", {
          method: "POST", body: JSON.stringify(payload)
        });
        setStatus($("form-status"), "Напоминание сохранено как черновик. Нажми «Запустить» в списке задач, чтобы включить отправку по расписанию.", "ok");
      } else {
        await api("/api/tasks", {method: "POST", body: JSON.stringify(payload)});
        setStatus($("form-status"), "Задача создана в старом режиме разработчика.", "ok");
      }
      $("task-form").reset();
      await loadTasks();
    } catch (error) {
      setStatus($("form-status"), error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  $("tasks").addEventListener("click", async event => {
    const customerButton = event.target.closest("button[data-customer-action]");
    if (customerButton) {
      const action = customerButton.dataset.customerAction;
      const id = customerButton.dataset.id;
      customerButton.disabled = true;
      try {
        const path = "/api/workspaces/" + encodeURIComponent(activeWorkspaceId) + "/tasks/" + encodeURIComponent(id);
        if (action === "delete") {
          if (!confirm("Удалить автоматизацию и её историю?")) return;
          await customerApi(path, {method: "DELETE"});
          await loadCustomerTasks();
        } else if (action === "test") {
          await customerApi(path + "/test", {method: "POST"});
          alert("Тестовое уведомление отправлено в Telegram компании.");
          await loadCustomerTasks();
        } else if (action === "activate") {
          await customerApi(path + "/activate", {method: "POST"});
          await loadCustomerTasks();
        } else if (action === "pause") {
          await customerApi(path + "/pause", {method: "POST"});
          await loadCustomerTasks();
        } else if (action === "runs") {
          const existing = customerButton.closest(".task-row").querySelector(".task-run-list");
          if (existing) { existing.remove(); customerButton.textContent = "История"; }
          else {
            const runs = await customerApi(path + "/runs");
            const block = document.createElement("div");
            block.className = "task-run-list";
            block.innerHTML = runs.length ? runs.map(run => {
              const when = new Date(run.started_at).toLocaleString();
              const label = run.status === "success" ? "Отправлено" : run.status === "failed" ? "Ошибка" : "Выполняется";
              const className = run.status === "success" ? "task-run-success" : run.status === "failed" ? "task-run-failed" : "";
              return "<p class='" + className + "'>" + escapeHtml(when) + " · " + label + (run.error ? " · " + escapeHtml(run.error) : "") + "</p>";
            }).join("") : "<p>Запусков пока нет.</p>";
            customerButton.closest(".task-row").appendChild(block);
            customerButton.textContent = "Скрыть историю";
          }
        }
      } catch (error) { alert(error.message); }
      finally { customerButton.disabled = false; }
      return;
    }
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
  customerToken = "cookie-session";
  const authParams = new URLSearchParams(location.hash.replace(/^#/, ""));
  const verifyToken = authParams.get("verify_token");
  const resetToken = authParams.get("reset_token");
  if (verifyToken) {
    customerApi("/api/auth/verify", {method:"POST",body:JSON.stringify({token:verifyToken})})
      .then(() => { history.replaceState({}, "", location.pathname); $("account-status").textContent = "Email подтверждён. Теперь войди."; })
      .catch(error => $("account-status").textContent = error.message);
  }
  if (resetToken) {
    const newPassword = prompt("Новый пароль (минимум 12 символов):");
    if (newPassword) customerApi("/api/auth/password-reset/confirm", {method:"POST",body:JSON.stringify({token:resetToken,password:newPassword})})
      .then(() => { history.replaceState({}, "", location.pathname); $("account-status").textContent = "Пароль изменён. Войди снова."; })
      .catch(error => $("account-status").textContent = error.message);
  }
  refreshAccount();
})();
