const CORE_UPDATE_POLL_INTERVAL_MS = 2000;
const CORE_UPDATE_POLL_LIMIT = 300;
const RESOURCE_UPDATE_POLL_INTERVAL_MS = 3000;
let lastResourceJobId = "";

function renderUpdateSection() {
  const isGithub = SETTINGS_STATE.updateSource === "Github";
  const isMirror = SETTINGS_STATE.updateSource === "MirrorChyan";
  const busy = Boolean(SETTINGS_STATE.updateBusy);
  const status = updateStatusText();
  return settingsColumn(`
    <p class="settingsGlobalTip">此选项页为全局配置。核心与资源更新沿用原版 MAA 更新逻辑。</p>
    <div class="settingsSplit settingsUpdateGrid">
      <div class="settingsColumn">
        ${checkLine("启动时检查更新", true, "", "startupUpdateCheck")}
        ${checkLine("定时检查更新", false, "鹰角历 0:00 / 18:00 检查更新。", "scheduledUpdateCheck")}
        ${checkLine("自动下载更新包", true, "", "autoDownloadUpdatePackage")}
        ${checkLine("自动安装更新包", false, "", "autoInstallUpdatePackage")}
        ${checkLine("显示 MAA.Updater 控制台输出", false, "", "showUpdaterConsole")}
        ${isGithub ? checkLine("强制使用 GitHub", false, "忽略 Maa API 返回的镜像下载地址。", "forceGithubGlobalSource") : ""}
        ${fieldRow("更新渠道", selectBox([
          { label: "稳定版", value: "stable" },
          { label: "公测版", value: "beta" },
          { label: "内测版", value: "alpha" }
        ], SETTINGS_STATE.updateChannel, "updateChannel", "settingsControlL"))}
        ${fieldRow("更新源", selectBox([
          { label: "GitHub", value: "Github" },
          { label: "Mirror酱", value: "MirrorChyan" }
        ], SETTINGS_STATE.updateSource, "updateSource", "settingsControlL"))}
        ${isMirror ? fieldRow("Mirror酱 CDK", textBox(SETTINGS_STATE.mirrorChyanCdk, "settingsControlL", "mirrorChyanCdk", ' type="password" autocomplete="off"'), "CDK 只保存在服务端 data/update.json，不写入浏览器本地存储。") : ""}
        ${fieldRow("Proxy 类型", selectBox([
          { label: "不使用", value: "" },
          { label: "HTTP Proxy", value: "http" },
          { label: "SOCKS5 Proxy", value: "socks5" }
        ], SETTINGS_STATE.proxyType, "proxyType"))}
        ${SETTINGS_STATE.proxyType ? fieldRow("Proxy 地址", textBox(SETTINGS_STATE.proxyAddress, "settingsControlL", "proxyAddress")) : ""}
      </div>
      <div class="settingsColumn">
        ${badgeRow("Web 版本", SETTINGS_STATE.webVersion)}
        ${badgeRow("核心版本", SETTINGS_STATE.coreVersion || SETTINGS_STATE.maaVersion)}
        ${badgeRow("资源版本", SETTINGS_STATE.resourceVersion)}
        ${SETTINGS_STATE.resourceTime ? `<p class="settingsLineText">资源时间：${escapeHtml(SETTINGS_STATE.resourceTime)}</p>` : ""}
        <p class="settingsLineText updateStatusLine ${SETTINGS_STATE.updateStatusLevel || ""}">${escapeHtml(status)}</p>
        <div class="settingsInlinePair">
          <button class="settingsButtonSmall" type="button" data-settings-action="checkUpdate"${busy ? " disabled" : ""}>检查更新</button>
          <button class="settingsButtonSmall" type="button" data-settings-action="coreUpdate"${busy ? " disabled" : ""}>核心更新</button>
        </div>
        <button class="settingsButtonSmall" type="button" data-settings-action="resourceUpdate"${busy ? " disabled" : ""}>资源更新</button>
      </div>
    </div>
  `);
}

async function loadVersionInfo() {
  if (typeof api !== "function") return;
  try {
    const data = await api(`/api/version?client_type=${encodeURIComponent(updateClientType())}`);
    applyVersionInfo(data);
    const resource = data.update?.resource_action;
    if (!SETTINGS_STATE.updateBusy && resource?.job_id && resource.job_id !== lastResourceJobId) {
      void followResourceUpdate(resource);
    }
    renderSettingsView();
  } catch (e) { /* ignore */ }
}

async function loadUpdateConfig() {
  if (typeof api !== "function") return;
  try {
    const data = await api("/api/update/config");
    applyUpdateConfig(data);
    renderSettingsView();
  } catch (e) { /* ignore */ }
}

async function saveUpdateConfig() {
  if (typeof api !== "function") return;
  try {
    const result = await api("/api/update/config", {
      method: "PUT",
      body: JSON.stringify(updateConfigPayload())
    });
    applyUpdateConfig(result);
    SETTINGS_STATE.updateStatus = "更新设置已保存";
    SETTINGS_STATE.updateStatusLevel = "ok";
  } catch (e) {
    SETTINGS_STATE.updateStatus = `更新设置保存失败：${e.message || "请求错误"}`;
    SETTINGS_STATE.updateStatusLevel = "err";
    showError(e);
  }
  // 只刷状态行：整页重渲染会销毁正在输入的 CDK / Proxy 输入框。
  refreshUpdateStatusLine();
}

function refreshUpdateStatusLine() {
  const line = document.querySelector(".updateStatusLine");
  const text = updateStatusText();
  if (!line) {
    if (typeof state !== "undefined" && state.currentView === "settings") renderSettingsView();
    return;
  }
  line.textContent = text;
  line.classList.toggle("ok", SETTINGS_STATE.updateStatusLevel === "ok");
  line.classList.toggle("err", SETTINGS_STATE.updateStatusLevel === "err");
}

async function checkUpdateNow() {
  if (typeof api !== "function" || SETTINGS_STATE.updateBusy) return;
  SETTINGS_STATE.updateBusy = "check";
  SETTINGS_STATE.updateStatus = "正在检查更新……";
  SETTINGS_STATE.updateStatusLevel = "";
  renderSettingsView();
  try {
    const result = await api("/api/update/check", {
      method: "POST",
      body: JSON.stringify({ client_type: updateClientType() })
    });
    applyUpdateResult("check", result);
    await loadVersionInfo();
  } catch (e) {
    SETTINGS_STATE.updateStatus = `检查失败：${e.message || "请求错误"}`;
    SETTINGS_STATE.updateStatusLevel = "err";
  } finally {
    SETTINGS_STATE.updateBusy = "";
    renderSettingsView();
  }
}

async function updateCoreNow() {
  if (typeof api !== "function" || SETTINGS_STATE.updateBusy) return;
  const previousVersion = SETTINGS_STATE.coreVersion;
  SETTINGS_STATE.updateBusy = "core";
  SETTINGS_STATE.updateStatus = "正在启动核心更新……";
  SETTINGS_STATE.updateStatusLevel = "";
  renderSettingsView();
  try {
    const result = await api("/api/update/core", {
      method: "POST",
      body: JSON.stringify({ client_type: updateClientType() })
    });
    if (result?.accepted === false) throw new Error(result.message || "无法启动核心更新");
    applyUpdateResult("core", result);
    await waitForCoreUpdate(previousVersion);
  } catch (e) {
    SETTINGS_STATE.updateStatus = `更新失败：${e.message || "请求错误"}`;
    SETTINGS_STATE.updateStatusLevel = "err";
  }
  SETTINGS_STATE.updateBusy = "";
  renderSettingsView();
}

async function updateResourceNow() {
  return followResourceUpdate();
}

async function followResourceUpdate(action) {
  if (typeof api !== "function" || SETTINGS_STATE.updateBusy) return;
  const versionAlreadyLoaded = action?.state === "completed";
  SETTINGS_STATE.updateBusy = "resource";
  SETTINGS_STATE.updateStatus = "资源正在后台更新……";
  SETTINGS_STATE.updateStatusLevel = "";
  renderSettingsView();
  try {
    if (!action) {
      action = await api("/api/update/resource", {
        method: "POST",
        body: JSON.stringify({ client_type: updateClientType() })
      });
    }
    const jobId = action.job_id;
    while (action.state === "running") {
      await new Promise((resolve) => setTimeout(resolve, RESOURCE_UPDATE_POLL_INTERVAL_MS));
      const result = await api("/api/update/state");
      action = result?.resource_action;
      if (!jobId || action?.job_id !== jobId) {
        throw new Error("资源更新任务已变化，请刷新确认结果");
      }
    }
    if (jobId) lastResourceJobId = jobId;
    if (action.state !== "completed" || !action.ok) {
      throw new Error(action.message || "资源更新未完成");
    }
    SETTINGS_STATE.updateStatus = action.message || "资源已更新";
    SETTINGS_STATE.updateStatusLevel = "ok";
    if (!versionAlreadyLoaded) await loadVersionInfo();
    if (typeof loadOptions === "function") await loadOptions();
    if (typeof renderAll === "function") renderAll();
  } catch (e) {
    SETTINGS_STATE.updateStatus = e.message || "无法获取资源更新结果，请刷新确认";
    SETTINGS_STATE.updateStatusLevel = "err";
  } finally {
    SETTINGS_STATE.updateBusy = "";
    renderSettingsView();
  }
}

async function waitForCoreUpdate(previousVersion) {
  for (let attempt = 0; attempt < CORE_UPDATE_POLL_LIMIT; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, CORE_UPDATE_POLL_INTERVAL_MS));
    let data;
    try {
      data = await api(`/api/version?client_type=${encodeURIComponent(updateClientType())}`);
    } catch (e) {
      SETTINGS_STATE.updateStatus = "核心已安装，等待服务重启……";
      refreshUpdateStatusLine();
      continue;
    }
    applyVersionInfo(data);
    const action = data.update?.core_action;
    if (action?.state === "failed") {
      throw new Error(action.message || "核心更新失败");
    }
    if (action?.state === "completed") {
      SETTINGS_STATE.updateStatus = action.message || "核心更新完成";
      SETTINGS_STATE.updateStatusLevel = "ok";
      return;
    }
    if (data.core_version && previousVersion && data.core_version !== previousVersion) {
      SETTINGS_STATE.updateStatus = `核心已更新到 ${data.core_version}`;
      SETTINGS_STATE.updateStatusLevel = "ok";
      return;
    }
    SETTINGS_STATE.updateStatus = action?.state === "restarting"
      ? "核心已安装，等待服务重启……"
      : "核心正在后台更新……";
    refreshUpdateStatusLine();
  }
  throw new Error("等待核心更新结果超时");
}

function applyVersionInfo(data) {
  if (!data || typeof data !== "object") return;
  if (data.web_version) SETTINGS_STATE.webVersion = data.web_version;
  if (data.core_version) SETTINGS_STATE.coreVersion = data.core_version;
  if (data.maa_version) SETTINGS_STATE.maaVersion = data.maa_version;
  if (data.resource_version) SETTINGS_STATE.resourceVersion = data.resource_version;
  if (data.resource_time) SETTINGS_STATE.resourceTime = data.resource_time;
  if (data.update && typeof data.update === "object") SETTINGS_STATE.updateState = data.update;
}

function applyUpdateConfig(data) {
  if (!data || typeof data !== "object") return;
  SETTINGS_STATE.startupUpdateCheck = Boolean(data.startup_update_check);
  SETTINGS_STATE.scheduledUpdateCheck = Boolean(data.scheduled_update_check);
  SETTINGS_STATE.autoDownloadUpdatePackage = data.auto_download_update_package !== false;
  SETTINGS_STATE.autoInstallUpdatePackage = Boolean(data.auto_install_update_package);
  SETTINGS_STATE.showUpdaterConsole = Boolean(data.show_updater_console);
  SETTINGS_STATE.updateChannel = data.update_channel || "stable";
  SETTINGS_STATE.updateSource = data.update_source === "MirrorChyan" ? "MirrorChyan" : "Github";
  SETTINGS_STATE.forceGithubGlobalSource = Boolean(data.force_github_global_source);
  SETTINGS_STATE.forceGithub = SETTINGS_STATE.forceGithubGlobalSource;
  SETTINGS_STATE.mirrorChyanCdk = data.mirror_chyan_cdk || "";
  SETTINGS_STATE.proxyType = data.proxy_type || "";
  SETTINGS_STATE.proxyAddress = data.proxy || "";
  persistSettingsState();
}

function updateConfigPayload() {
  return {
    startup_update_check: Boolean(SETTINGS_STATE.startupUpdateCheck),
    scheduled_update_check: Boolean(SETTINGS_STATE.scheduledUpdateCheck),
    auto_download_update_package: Boolean(SETTINGS_STATE.autoDownloadUpdatePackage),
    auto_install_update_package: Boolean(SETTINGS_STATE.autoInstallUpdatePackage),
    show_updater_console: Boolean(SETTINGS_STATE.showUpdaterConsole),
    update_channel: SETTINGS_STATE.updateChannel || "stable",
    update_source: SETTINGS_STATE.updateSource === "MirrorChyan" ? "MirrorChyan" : "Github",
    force_github_global_source: Boolean(SETTINGS_STATE.forceGithubGlobalSource || SETTINGS_STATE.forceGithub),
    mirror_chyan_cdk: SETTINGS_STATE.mirrorChyanCdk || "",
    proxy_type: SETTINGS_STATE.proxyType || "",
    proxy: SETTINGS_STATE.proxyAddress || ""
  };
}

function applyUpdateResult(kind, result) {
  if (kind === "check") {
    SETTINGS_STATE.updateState = result;
    SETTINGS_STATE.updateStatus = updateCheckSummary(result);
    return;
  }
  if (result && typeof result === "object") {
    SETTINGS_STATE.updateStatus = result.message || "更新请求已完成";
  }
}

function updateCheckSummary(result) {
  const core = result?.core;
  const resource = result?.resource;
  if (!core && !resource) return "";
  const parts = [];
  if (core?.has_update) parts.push(`新核心：${core.latest || ""}`.trim());
  if (resource?.has_update) parts.push(`新资源：${resource.release_note || resource.latest || ""}`.trim());
  return parts.length ? parts.join("；") : "核心和资源均为最新";
}

function updateStatusText() {
  if (SETTINGS_STATE.updateStatus) return SETTINGS_STATE.updateStatus;
  return updateCheckSummary(SETTINGS_STATE.updateState);
}

function updateClientType() {
  return typeof canonicalClientType === "function" ? canonicalClientType(SETTINGS_STATE.clientType) : SETTINGS_STATE.clientType;
}
