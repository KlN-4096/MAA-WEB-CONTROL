function syncTaskFormOptions() {
  if (typeof setTaskFormOptions === "function") {
    setTaskFormOptions({ ...(state.options || {}), capabilities: state.capabilities });
  }
}

function wireEnabledFeatures() {
  window.MaaFeatures?.list().forEach((feature) => {
    if (wiredFeatureIds.has(feature.id)) return;
    window.MaaFeatures.wire(feature.id, FEATURE_CONTEXT);
    wiredFeatureIds.add(feature.id);
  });
}

async function loadCapabilities() {
  try {
    const result = await api("/api/capabilities");
    state.capabilities = result && typeof result === "object" && !Array.isArray(result) ? result : null;
    if (!state.capabilities) throw new Error("无效的 capabilities 响应");
    window.MaaFeatures?.configure(state.capabilities);
    if (!window.MaaFeatures?.isEnabled(state.currentView)) {
      state.currentView = window.MaaFeatures?.firstId() || DEFAULT_VIEW;
      persistCurrentView();
    }
  } catch (error) {
    state.capabilities = null;
    window.MaaFeatures?.configure(null);
    addLocalLog("warning", "ui.capabilities", "能力配置加载失败，已回退到内置功能。");
  }
  syncTaskFormOptions();
  wireEnabledFeatures();
}

async function loadOptions() {
  try {
    state.options = await api("/api/options");
  } catch (error) {
    state.options = null;
    addLocalLog("warning", "ui.options", "动态选项加载失败，已使用内置选项。");
  }
  syncTaskFormOptions();
  window.MaaFeatures?.call("copilot", "setOptions", state.options);
}

async function loadProfiles() {
  const result = await api("/api/profiles");
  state.profiles = Array.isArray(result.profiles) ? result.profiles : [];
  if (!state.profile && state.profiles.length) await loadProfile(state.profiles[0]);
  renderProfiles();
}

async function loadLogCards() {
  try {
    const logView = getMaaLogView();
    if (!logView) return;
    const result = await api("/api/logs/cards?run_id=current");
    const cards = Array.isArray(result.cards) ? result.cards : [];
    cards.forEach((card) => logView.upsertLogCard(state.logCards, card));
  } catch (error) {
    state.logCards = [];
    addLocalLog("warning", "ui.logs", "卡片日志加载失败，已回退到事件列表。");
  }
}

function renderAll() {
  if (typeof applyAppearance === "function") applyAppearance();
  renderWindowTitle();
  renderView();
}

function renderMainNav() {
  const nav = document.querySelector(".mainNav");
  if (!nav) return;
  nav.innerHTML = window.MaaFeatures?.list().map((feature) => {
    const active = feature.id === state.currentView;
    return `<button class="navButton${active ? " active" : ""}" type="button" role="tab" aria-selected="${active}" data-view="${escapeHtml(feature.id)}">${escapeHtml(feature.title)}</button>`;
  }).join("") || "";
}

// 标题栏之前是硬编码的假信息（版本/设备/服务器都可能是错的）。
function renderWindowTitle() {
  const el = $("windowTitleText");
  if (!el) return;
  const version = SETTINGS_STATE?.webVersion && SETTINGS_STATE.webVersion !== "—" ? ` - v${String(SETTINGS_STATE.webVersion).replace(/^v/, "")}` : "";
  const client = typeof activeClientType === "function" ? activeClientType() : "";
  const clientLabel = { Official: "官服", Bilibili: "B服", txwy: "繁中服", YoStarEN: "国际服", YoStarJP: "日服", YoStarKR: "韩服" }[client] || client;
  const profile = state.profile?.name ? ` - ${state.profile.name}` : "";
  el.textContent = `MAA Web${version}${profile}${clientLabel ? ` - ${clientLabel}` : ""}`;
}

function renderView() {
  if (!window.MaaFeatures?.isEnabled(state.currentView) || !window.MaaFeatures?.has(state.currentView) || !$(`view-${state.currentView}`)) {
    state.currentView = window.MaaFeatures?.firstId() || DEFAULT_VIEW;
    persistCurrentView();
  }
  document.querySelectorAll(".view").forEach((view) => view.classList.remove("active"));
  document.querySelectorAll(".navButton").forEach((button) => {
    button.classList.remove("active");
    button.setAttribute("aria-selected", "false");
  });
  $(`view-${state.currentView}`).classList.add("active");
  const activeNav = document.querySelector(`[data-view="${state.currentView}"]`);
  activeNav?.classList.add("active");
  activeNav?.setAttribute("aria-selected", "true");
  setText("viewTitle", window.MaaFeatures?.title(state.currentView) || state.currentView);
  setText("viewSubtitle", state.profile?.name || "");
  window.MaaFeatures?.render(state.currentView, FEATURE_CONTEXT);
  renderLogs();
}

function switchView(event) {
  const button = event.target.closest("[data-view]");
  if (!button) return;
  closeTaskMenus();
  // 离开小工具页要停掉截图流，否则后端会一直抓屏。
  if (state.currentView === "tools" && button.dataset.view !== "tools" && typeof stopPeepStream === "function") {
    stopPeepStream();
  }
  state.currentView = button.dataset.view;
  persistCurrentView();
  renderView();
}

function wireLayoutToggle() {
  const button = $("layoutToggle");
  const shell = document.querySelector(".windowShell");
  const key = "maa-web.pageFit";
  function apply(fit) {
    shell.classList.toggle("pageFit", fit);
    button.title = fit ? "恢复居中" : "铺满页面";
    button.setAttribute("aria-label", button.title);
  }
  apply(MaaStorage.get(key) === "true");
  button.addEventListener("click", () => {
    const fit = !shell.classList.contains("pageFit");
    apply(fit);
    MaaStorage.set(key, String(fit));
  });
}

function wireHelpTooltips() {
  // 表单、设置、作业各自滚动，提示放在页面上层，避免被任一面板裁切。
  const tooltip = document.createElement("div");
  tooltip.className = "helpTooltip";
  tooltip.setAttribute("role", "tooltip");
  const margin = 8;
  let owner = null;
  function show(event) {
    const icon = event.target.closest("[data-tip]");
    if (!icon) return;
    owner = icon;
    tooltip.textContent = icon.dataset.tip;
    document.body.appendChild(tooltip);
    const rect = icon.getBoundingClientRect();
    const { width, height } = tooltip.getBoundingClientRect();
    const left = rect.left + (rect.width - width) / 2;
    const above = rect.top - height - margin;
    const top = above >= margin ? above : rect.bottom + margin;
    tooltip.style.left = `${Math.max(margin, Math.min(left, innerWidth - width - margin))}px`;
    tooltip.style.top = `${Math.max(margin, Math.min(top, innerHeight - height - margin))}px`;
  }
  function hide() {
    owner = null;
    tooltip.remove();
  }
  function leave(event) {
    if (owner === event.target) hide();
  }
  // 问号可能嵌在 label 或操作按钮里：触摸查看说明不能同时触发父控件。
  document.addEventListener("click", event => {
    if (!event.target.closest("[data-tip]")) {
      hide();
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    show(event);
  }, true);
  document.addEventListener("pointerover", show);
  document.addEventListener("pointerout", leave);
  document.addEventListener("focusin", show);
  document.addEventListener("focusout", leave);
  document.addEventListener("scroll", event => {
    if (owner && (!owner.isConnected || event.target.contains(owner))) hide();
  }, true);
  window.addEventListener("resize", hide);
  document.addEventListener("keydown", event => { if (event.key === "Escape") hide(); });
}

function wireEvents() {
  wireLayoutToggle();
  wireHelpTooltips();
  document.querySelector(".mainNav").addEventListener("click", switchView);
  $("refreshButton").addEventListener("click", () => boot().catch(showError));
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onDocumentKeyDown);
  wireSettingsContentScroll();
}

function wireSettingsContentScroll() {
  const content = document.querySelector(".content");
  if (content && typeof onSettingsScroll === "function") {
    content.addEventListener("scroll", onSettingsScroll, { passive: true });
  }
}

function onDocumentClick(event) {
  const thumbnail = event.target.closest("[data-log-thumbnail]");
  if (thumbnail) {
    openLogThumbnail(thumbnail.dataset.logThumbnail);
    return;
  }

  const tooltipBtn = event.target.closest("[data-log-tooltip]");
  if (tooltipBtn) {
    toggleLogTooltipPopup(tooltipBtn);
    return;
  }

  if (!event.target.closest(".maaLogTooltipPopup")) {
    closeLogTooltipPopup();
  }

  const addType = event.target.closest("[data-task-add-type]");
  if (addType) {
    if (!isProfileEditingLocked()) {
      runFeatureAction("basement", "addTask", { type: addType.dataset.taskAddType });
    }
    closeTaskTypeMenu();
    return;
  }

  const contextAction = event.target.closest("[data-task-context-action]");
  if (contextAction) {
    if (!isProfileEditingLocked()) {
      runTaskContextAction(contextAction.dataset.taskContextAction);
    }
    closeTaskContextMenu();
    return;
  }

  if (!event.target.closest("#taskTypeMenu") && !event.target.closest("#addTaskButton")) closeTaskTypeMenu();
  if (!event.target.closest("#taskContextMenu")) closeTaskContextMenu();
}

function onDocumentKeyDown(event) {
  if (event.key !== "Escape") return;
  closeLogThumbnail();
  closeLogTooltipPopup();
  closeTaskMenus();
}

function connectEvents() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${location.host}/api/events`);
  socket.onmessage = (message) => {
    try {
      addLogItem(JSON.parse(message.data));
    } catch (error) {
      addLocalLog("error", "ui.websocket", "事件解析失败", { message: error.message || String(error) });
    }
    scheduleRefreshStatus();
  };
  socket.onclose = () => setTimeout(connectEvents, 2000);
}

async function boot() {
  await ensureMaaLogView();
  await loadCapabilities();
  renderMainNav();
  await loadOptions();
  await loadProfiles();
  await refreshStatus();
  await loadLogCards();
  if (typeof loadSchedulerConfig === "function") await loadSchedulerConfig();
  await loadPostActionConfig();
  if (typeof loadUpdateConfig === "function") await loadUpdateConfig();
  if (typeof loadVersionInfo === "function") await loadVersionInfo();
  if (typeof loadAdapterConfig === "function") await loadAdapterConfig();
  if (typeof loadNotificationConfig === "function") loadNotificationConfig();
  if (typeof loadInferenceConfig === "function") loadInferenceConfig();
  if (typeof loadRemoteConfig === "function") loadRemoteConfig();
  if (typeof loadRunnerConfig === "function") loadRunnerConfig();
  renderAll();
}

patchSettingsInternalScroll();
registerAppFeatures();
wireEvents();
connectEvents();
boot().catch(showError);
