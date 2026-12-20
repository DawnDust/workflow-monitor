import { copyText, escapeHtml as esc, formatElapsed, paginate, renderCopyButton } from "./state.js";
import { renderResourceView, resourceDetails } from "./resource-view.js";
import { loadLanguage, saveLanguage } from "./i18n.js";
import { createWorkspacePage, workspaceSummary } from "./workspace-view.js";

const pages = [
  ["overview", "◫", "概览", "Overview"],
  ["workspaces", "⑂", "工作区", "Workspaces"],
  ["resources", "◇", "资料", "Resources"],
  ["settings", "⚙", "设置", "Settings"],
];
const state = {
  page: "overview",
  settingsSection: "language",
  language: loadLanguage(),
  snapshot: null,
  runtime: { version: "", build_identity: {} },
  resourceQuery: "",
  resourceIssuesOnly: false,
  resourceComposing: false,
  pendingResourceRender: false,
  selectedResourcePath: null,
  folderOpen: new Set(["resources"]),
  resourceNavOpen: !matchMedia("(max-width:950px)").matches,
  resourcePage: 1,
  eventPage: 1,
  advancedOpen: new Set(),
  records: new Map(),
};
const productLinks = {
  repository: "https://github.com/DawnDust/workflow-monitor",
  manual: "https://dawndust.github.io/workflow-monitor/",
  license: "https://github.com/DawnDust/workflow-monitor/blob/main/LICENSE",
  security: "https://github.com/DawnDust/workflow-monitor/security/advisories/new",
};
const $ = q => document.querySelector(q), bridge = () => window.pywebview?.api;
const l = (zh, en) => state.language === "en" ? en : zh;
const workspaces = createWorkspacePage({
  container: () => $("#content"), onOpenFolder: openFolder, l, language: () => state.language,
});
const snapshots = new Map();
const viewErrors = new Map();
const requests = new Map();
let connected = false;
let resourceSearchTimer = null;

const viewName = () => state.page === "settings" && state.settingsSection !== "advanced" ? "overview" : state.page;
const pageLabel = page => state.language === "en" ? page[3] : page[2];
function notice(message, tone = "info") {
  const n = $("#notice");
  if (!n) return;
  n.textContent = message;
  n.className = `notice ${tone}`;
  clearTimeout(notice.timer);
  notice.timer = setTimeout(() => n.classList.add("hidden"), 6000);
}
async function invoke(method, ...args) {
  const api = bridge();
  if (!api || typeof api[method] !== "function") throw new Error(l("本地桥接尚未就绪", "The local bridge is not ready"));
  return api[method](...args);
}
async function openFolder(path) {
  if (!path) return;
  try {
    const r = await invoke("open_folder", path);
    notice(r.ok ? l(`已打开 ${r.data?.path || path}`, `Opened ${r.data?.path || path}`) : r.error.message, r.ok ? "info" : "error");
  } catch (err) {
    notice(err.message, "error");
  }
}
function panel(title, body, kicker = "LOCAL SNAPSHOT", extra = "", extraClass = "") {
  return `<article class="panel${extraClass ? ` ${extraClass}` : ""}"><header><div><small>${kicker}</small><h2>${esc(title)}</h2></div>${extra}</header>${body}</article>`;
}
function table(records, columns, kind = "") {
  if (!records.length) return `<div class="empty">${l("暂无记录", "No records")}</div>`;
  return `<div class="table-wrap"><table><thead><tr>${columns.map(x => `<th>${esc(l(x[1], x[2] || x[1]))}</th>`).join("")}</tr></thead><tbody>${records.map((record, i) => {
    const key = `${kind}:${record.event_id || record.item_id || record.record_id || record.task_id || i}`;
    state.records.set(key, record);
    return `<tr ${kind ? `data-record-key="${esc(key)}" data-kind="${kind}" tabindex="0"` : ""}>${columns.map(x => `<td>${esc(record[x[0]] ?? "—")}</td>`).join("")}</tr>`;
  }).join("")}</tbody></table></div>`;
}
function dbReasonLabel(reason) {
  const map = {
    missing: ["SQLite 索引文件缺失", "SQLite index file is missing"],
    outdated_schema: ["SQLite 索引结构版本过期", "SQLite index schema is outdated"],
    journal_mismatch: ["账本与索引不一致（已显示只读数据）", "Journal and index are out of sync (showing read-only rows)"],
    integrity_failed: ["SQLite 完整性校验失败", "SQLite integrity check failed"],
    unreadable: ["SQLite 索引暂时无法读取", "SQLite index is unreadable"],
  };
  return map[reason] ? l(...map[reason]) : l("本地索引需要重建", "Local index needs rebuild");
}
function renderDbRebuildBanner(s) {
  const banner = $("#db-rebuild-banner");
  if (!banner) return;
  if (!s?.db_needs_rebuild) {
    banner.className = "db-rebuild-banner hidden";
    banner.innerHTML = "";
    return;
  }
  const cmd = s.remediation_command || "workflow-monitor db rebuild";
  banner.className = "db-rebuild-banner";
  banner.innerHTML = `<div class="db-rebuild-body"><b>${esc(l("需要重建本地索引（非阻塞只读模式）", "Local index needs rebuild (non-blocking read-only mode)"))}</b><span>${esc(dbReasonLabel(s.db_reason))}</span></div><div class="db-rebuild-actions"><code class="db-rebuild-cmd">${esc(cmd)}</code>${renderCopyButton(cmd, l("复制重建命令", "Copy command"), l)}</div>`;
}
function renderNavigation() {
  const navigation = $("#navigation");
  if (!navigation) return;
  if (navigation.dataset.language !== state.language) {
    navigation.dataset.language = state.language;
    navigation.innerHTML = pages.map(page => {
      const label = esc(pageLabel(page));
      return '<button data-page="' + page[0] + '" title="' + label + '"><span aria-hidden="true">' + page[1] + "</span>" + label + "</button>";
    }).join("");
    navigation.querySelectorAll("button").forEach(button => button.onclick = () => {
      state.page = button.dataset.page;
      render();
    });
  }
  navigation.querySelectorAll("button").forEach(button => {
    const active = button.dataset.page === state.page;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const refreshBtn = $("#refresh-button");
  if (refreshBtn) refreshBtn.disabled = requests.has(viewName());
}
function applyChromeLanguage() {
  document.documentElement.lang = state.language;
  $("#navigation")?.setAttribute("aria-label", l("主导航", "Main navigation"));
  const crumb = $("#crumb");
  if (crumb) crumb.textContent = l("本地科研工作区", "LOCAL RESEARCH WORKSPACE");
  const themeToggle = $("#theme-toggle");
  if (themeToggle) {
    themeToggle.title = l("切换主题", "Toggle theme");
    themeToggle.setAttribute("aria-label", l("切换主题", "Toggle theme"));
  }
  const refreshBtn = $("#refresh-button");
  if (refreshBtn) refreshBtn.textContent = l("↻ 刷新快照", "↻ Refresh snapshot");
  $("#drawer-close")?.setAttribute("aria-label", l("关闭", "Close"));
}
function statusStrip(s) {
  const strip = $("#status-strip");
  if (!strip) return;
  if (state.page === "workspaces") {
    strip.className = "status-strip workspaces-status";
    strip.innerHTML = workspaceSummary(s?.project_monitor, l);
    return;
  }
  strip.className = "status-strip hidden";
  strip.innerHTML = "";
}

function catalogHealthCard(s) {
  const health = s.catalog_health || {};
  const unregisteredFiles = Array.isArray(health.unregistered_files) ? health.unregistered_files : [];
  const missingFiles = Array.isArray(health.missing_files) ? health.missing_files : [];
  const unregisteredCmds = Array.isArray(health.unregistered_commands) ? health.unregistered_commands : [];
  const missingCmds = Array.isArray(health.missing_commands) ? health.missing_commands : [];
  const registeredCount = health.registered_count ?? (s.catalog_items || []).length;
  const acknowledged = Number(health.acknowledged_missing_count || 0);
  const allClean = Boolean(health.all_registered) && missingFiles.length === 0;
  const openResourcesBtn = `<button type="button" data-open-folder="resources">${esc(l("打开目录", "Open folder"))}</button>`;
  const jumpResourcesBtn = `<button type="button" id="overview-open-resources">${esc(l("前往资料页 →", "Open Resources →"))}</button>`;

  if (allClean) {
    const ackNote = acknowledged > 0
      ? `<p class="catalog-health-note">${esc(l(`另有 ${acknowledged} 份历史缺失文件已确认忽略。`, `${acknowledged} missing file(s) already acknowledged.`))}</p>`
      : "";
    return panel(
      l("资料登记健康", "Catalog Registration Health"),
      `<div class="catalog-health-status">✓ ${esc(l(`全部资料已登记 (${registeredCount} 份)`, `All resources registered (${registeredCount})`))}</div><p class="catalog-health-note">${esc(l("resources/ 下所有需登记资料均已入册且路径有效。", "All tracked files under resources/ are registered with valid paths."))}</p>${ackNote}<div class="catalog-health-actions">${openResourcesBtn}${jumpResourcesBtn}</div>`,
      "CATALOG HEALTH · READ ONLY",
      "",
      "catalog-health-card healthy",
    );
  }

  const toneClass = missingFiles.length > 0 ? "danger" : "warning";
  const summaryParts = [];
  if (unregisteredFiles.length) summaryParts.push(l(`${unregisteredFiles.length} 份未登记`, `${unregisteredFiles.length} unregistered`));
  if (missingFiles.length) summaryParts.push(l(`${missingFiles.length} 份缺失`, `${missingFiles.length} missing`));
  const statusLine = `<div class="catalog-health-status">! ${esc(l(`需处理资料登记：${summaryParts.join(" · ") || "请检查"}`, `Catalog action needed: ${summaryParts.join(" · ") || "review required"}`))}</div>`;

  const unregByPath = new Map(unregisteredCmds.map(item => [item.path, item.command]));
  const unregBlock = unregisteredFiles.length
    ? `<div class="catalog-health-group"><h3>${esc(l(`未登记文件 (${unregisteredFiles.length})`, `Unregistered files (${unregisteredFiles.length})`))}</h3><div class="catalog-health-list">${unregisteredFiles.map((filePath, idx) => {
      const cmd = unregByPath.get(filePath) || unregisteredCmds[idx]?.command || "";
      return `<div class="catalog-health-item"><div class="catalog-health-item-head"><code>${esc(filePath)}</code><span class="badge paused">${esc(l("未登记", "Unregistered"))}</span></div>${cmd ? `<div class="cmd-row"><code class="cmd-code">${esc(cmd)}</code>${renderCopyButton(cmd, l("复制登记命令", "Copy add"), l)}</div>` : ""}</div>`;
    }).join("")}</div></div>`
    : "";

  const missByPath = new Map(missingCmds.map(item => [item.path, item]));
  const missBlock = missingFiles.length
    ? `<div class="catalog-health-group"><h3>${esc(l(`缺失文件 (${missingFiles.length})`, `Missing files (${missingFiles.length})`))}</h3><div class="catalog-health-list">${missingFiles.map((entry, idx) => {
      const filePath = typeof entry === "string" ? entry : (entry?.path || entry?.item_id || "");
      const info = missByPath.get(filePath) || missingCmds[idx] || {};
      const ackCmd = info.ack_command || "";
      const reconcileCmd = info.reconcile_command || health.reconcile_command || "";
      return `<div class="catalog-health-item"><div class="catalog-health-item-head"><code>${esc(filePath)}</code><span class="badge negative">${esc(l("缺失", "Missing"))}</span></div><div class="catalog-health-cmd-pair">${ackCmd ? `<div class="cmd-row"><span class="catalog-health-cmd-label">${esc(l("确认缺失", "Ack"))}</span><code class="cmd-code">${esc(ackCmd)}</code>${renderCopyButton(ackCmd, l("复制", "Copy"), l)}</div>` : ""}${reconcileCmd ? `<div class="cmd-row"><span class="catalog-health-cmd-label">${esc(l("核对迁移", "Reconcile"))}</span><code class="cmd-code">${esc(reconcileCmd)}</code>${renderCopyButton(reconcileCmd, l("复制", "Copy"), l)}</div>` : ""}</div></div>`;
    }).join("")}</div></div>`
    : "";

  const ackNote = acknowledged > 0
    ? `<p class="catalog-health-note">${esc(l(`另有 ${acknowledged} 份历史缺失文件已确认忽略。`, `${acknowledged} missing file(s) already acknowledged.`))}</p>`
    : "";

  return panel(
    l("资料登记健康", "Catalog Registration Health"),
    `${statusLine}<div class="catalog-health-groups">${unregBlock}${missBlock}</div>${ackNote}<div class="catalog-health-actions">${openResourcesBtn}${jumpResourcesBtn}</div>`,
    "CATALOG HEALTH · READ ONLY",
    "",
    `catalog-health-card ${toneClass}`,
  );
}

function activeTaskAndWorkspacesCard(s) {
  const task = s.active_task || null;
  const ws = s.workspace_summary || {};
  let taskBody;
  if (!task) {
    taskBody = `<div class="empty compact">${esc(l("当前无活动任务（工作区空闲）", "No active task (workspace is idle)"))}</div>`;
  } else {
    const statusBadgeClass = task.status === "blocked" ? "negative" : task.status === "paused" ? "paused" : "";
    const elapsed = formatElapsed(task.elapsed_seconds, l);
    const changedPaths = Array.isArray(task.changed_paths) ? task.changed_paths : [];
    const changedCount = task.changed_paths_count ?? changedPaths.length;
    const cmds = Array.isArray(task.remediation_commands) ? task.remediation_commands : [];
    taskBody = `<div class="active-task-head"><b>${esc(task.scope || task.task_id || l("活动任务", "Active task"))}</b><span class="badge ${statusBadgeClass}">${esc(task.status || "active")}</span></div>` +
      `<div class="active-task-meta"><span>${esc(l("分支", "Branch"))}: <code>${esc(task.branch || s.branch || "—")}</code></span><span>${esc(l("耗时", "Elapsed"))}: ${esc(elapsed)}</span><span>${esc(l("改动", "Changes"))}: ${esc(changedCount)} ${esc(l("个文件", "files"))}</span></div>` +
      (task.current_step ? `<p class="muted">${esc(l("当前步骤", "Step"))}: ${esc(task.current_step)}</p>` : "") +
      (task.blocker ? `<div class="active-task-blocker"><b>${esc(l("受阻原因", "Blocker"))}:</b> ${esc(task.blocker)}</div>` : "") +
      (changedPaths.length ? `<ul class="active-task-files">${changedPaths.slice(0, 8).map(p => `<li>${esc(p)}</li>`).join("")}</ul>` : "") +
      (cmds.length ? cmds.map(cmd => `<div class="cmd-row"><code class="cmd-code">${esc(cmd)}</code>${renderCopyButton(cmd, l("复制", "Copy"), l)}</div>`).join("") : "");
  }

  const wsChips = [
    [l("纳管", "Managed"), ws.managed_count ?? 0, ""],
    [l("外部", "External"), ws.external_count ?? 0, (ws.external_count || 0) > 0 ? "accent" : ""],
    [l("开放", "Open"), ws.open_count ?? 0, ""],
    [l("活动任务", "Active"), ws.active_task_count ?? (task ? 1 : 0), (ws.active_task_count || 0) > 0 ? "accent" : ""],
    [l("受阻", "Blocked"), ws.blocked_count ?? 0, (ws.blocked_count || 0) > 0 ? "warn" : ""],
    [l("失效目录", "Stale"), ws.stale_count ?? 0, (ws.stale_count || 0) > 0 ? "warn" : ""],
  ].map(([label, value, cls]) => `<div class="ws-summary-chip ${cls}"><span>${esc(label)}</span><b>${esc(value)}</b></div>`).join("");

  const wsJump = `<button type="button" id="overview-open-workspaces" class="ws-jump-btn">${esc(l("查看工作区 →", "View Workspaces →"))}</button>`;
  return `<div class="grid two">${panel(l("当前任务状态", "Current Task"), taskBody, "ACTIVE TASK")}${panel(l("工作区概览", "Workspaces Summary"), `<div class="ws-summary-grid">${wsChips}</div><p class="muted">${esc(l("多工作树并行时，可在工作区页查看实时改动、失效目录与恢复命令。", "Inspect live changes, stale worktree warnings, and recovery commands on the Workspaces page."))}</p>`, "WORKTREES", wsJump)}</div>`;
}

function recentTasksCard(s) {
  const rows = Array.isArray(s.recent_tasks) ? s.recent_tasks : [];
  return panel(
    l("最近任务动态", "Recent Tasks"),
    table(rows, [
      ["time", "时间", "Time"],
      ["branch", "分支", "Branch"],
      ["kind", "类型", "Kind"],
      ["result", "结果", "Result"],
      ["summary", "摘要", "Summary"],
    ], "recent_task"),
    "HISTORY · READ ONLY",
  );
}

function overview(s) {
  return catalogHealthCard(s) + activeTaskAndWorkspacesCard(s) + recentTasksCard(s);
}

function resources(s) {
  return panel(l("目录与登记", "Folders & registration"), renderResourceView(s, state, l), "READ ONLY");
}

function disclosure(id, title, count) {
  return `<details class="panel disclosure" data-lazy="${id}" ${state.advancedOpen.has(id) ? "open" : ""}><summary><span><small>ADVANCED</small><b>${esc(title)}</b></span><em>${esc(count)}</em></summary><div class="lazy-body empty">${esc(l("展开后读取", "Expand to load"))}</div></details>`;
}
function advanced(s) {
  const c = s.context || {}, issues = s.diagnostics?.issues || s.diagnostics?.active || [], sourceCount = Object.keys(c.field_sources || {}).length, eventsCount = s.events_count ?? (s.events || []).length;
  return disclosure("verification", l("验收门禁", "Verification gate"), esc(c.verification?.status || "not-applicable")) +
    disclosure("field-sources", l("字段来源", "Field sources"), `${sourceCount} ${l("项", "items")}`) +
    disclosure("runtime", l("版本与运行状态", "Version and runtime"), l("按需", "On demand")) +
    disclosure("diagnostics", l("诊断", "Diagnostics"), `${issues.length} ${l("个问题", "issues")}`) +
    disclosure("events", l("原始事件", "Raw events"), `${eventsCount} ${l("条", "records")}`);
}
function fillDisclosure(node, s, force = false) {
  const id = node.dataset.lazy, body = node.querySelector(".lazy-body");
  if (!body || (body.dataset.loaded && !force)) return;
  body.dataset.loaded = "1";
  body.classList.remove("empty");
  const c = s.context || {};
  if (id === "verification") {
    const v = c.verification || {};
    body.innerHTML = `<dl class="details"><dt>${esc(l("验证档位", "Profile"))}</dt><dd>${esc(v.profile || "not-applicable")}</dd><dt>${esc(l("当前指纹", "Current fingerprint"))}</dt><dd><code>${esc(v.fingerprint || "-")}</code></dd><dt>${esc(l("要求套件", "Required suites"))}</dt><dd>${esc((v.required_suites || []).join(", ") || l("仅内置仓库检查", "Built-in repository check only"))}</dd><dt>${esc(l("测试回执", "Test receipts"))}</dt><dd>${esc(v.status || "not-applicable")}</dd><dt>${esc(l("待处理", "Required actions"))}</dt><dd>${esc((c.required_actions || []).join("；") || l("无", "None"))}</dd></dl>`;
  }
  if (id === "field-sources") {
    const rows = Object.entries(c.field_sources || {}).map(([field, source]) => `<dt>${esc(field)}</dt><dd>${esc(source?.event_type || "-")} · ${esc(source?.event_id || "-")} · task=${esc(source?.task_id || "-")}</dd>`).join("");
    body.innerHTML = `<dl class="details">${rows || `<dt>-</dt><dd>${esc(l("暂无来源", "No sources"))}</dd>`}</dl>`;
  }
  if (id === "runtime") {
    body.innerHTML = `<div class="button-row"><button id="check-updates" class="primary-button">${esc(l("检查更新", "Check for updates"))}</button><button id="software-refresh">${esc(l("刷新软件交付状态", "Refresh software delivery"))}</button></div><pre>${esc(JSON.stringify({ branch: s.branch, health: s.health, db_needs_rebuild: s.db_needs_rebuild, db_reason: s.db_reason, ignore_dir_globs: s.ignore_dir_globs, ignore_extensions: s.ignore_extensions }, null, 2))}</pre>`;
  }
  if (id === "diagnostics") {
    const d = s.diagnostics || {}, issues = d.issues || d.active || [];
    body.innerHTML = `<div class="button-row"><button id="export-diagnostics" class="primary-button">${esc(l("导出脱敏 ZIP", "Export redacted ZIP"))}</button><button id="report-bug">${esc(l("报告 Bug", "Report bug"))}</button></div>${table(issues, [["occurred_at", "时间", "Time"], ["code", "代码", "Code"], ["summary", "摘要", "Summary"]], "diagnostic")}`;
  }
  if (id === "events") {
    const renderEvents = list => {
      const page = paginate([...list].reverse(), state.eventPage, 50);
      state.eventPage = page.page;
      body.innerHTML = `<p class="count">${esc(l(`第 ${page.page}/${page.pages} 页`, `Page ${page.page}/${page.pages}`))}</p>${table(page.items, [["occurred_at", "时间", "Time"], ["event_type", "类型", "Type"], ["task_id", "任务", "Task"], ["branch", "分支", "Branch"]], "event")}<div class="pagination"><button id="event-prev" ${page.page <= 1 ? "disabled" : ""}>${esc(l("上一页", "Previous"))}</button><button id="event-next" ${page.page >= page.pages ? "disabled" : ""}>${esc(l("下一页", "Next"))}</button></div>`;
      bindDynamic(s);
    };
    const existing = s.events || [];
    if (existing.length || !bridge()?.load_events) {
      renderEvents(existing);
      return;
    }
    body.innerHTML = `<div class="empty">${esc(l("正在加载原始事件…", "Loading raw events…"))}</div>`;
    invoke("load_events", 200).then(r => {
      if (!node.isConnected) return;
      if (!r.ok) {
        body.dataset.loaded = "";
        body.innerHTML = `<div class="empty">${esc(r.error?.message || l("无法加载原始事件", "Failed to load raw events"))}</div>`;
        return;
      }
      s.events = r.data?.events || [];
      renderEvents(s.events);
    }).catch(err => {
      if (!node.isConnected) return;
      body.dataset.loaded = "";
      body.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
    });
    return;
  }
  bindDynamic(s);
}
function languageSettings() {
  return panel(l("界面语言", "Interface language"), `<p class="muted">${esc(l("语言选择只保存在本机，不会写入项目文件、事件日志或数据库。", "The language preference is stored only on this device and never written to project files, events, or the database."))}</p><div class="language-options" role="radiogroup" aria-label="${esc(l("界面语言", "Interface language"))}"><label><input type="radio" name="language" value="zh-CN" ${state.language === "zh-CN" ? "checked" : ""}>简体中文</label><label><input type="radio" name="language" value="en" ${state.language === "en" ? "checked" : ""}>English</label></div>`, "LOCAL PREFERENCE");
}
function productLink(key, label) {
  return `<a class="about-link" href="${productLinks[key]}" target="_blank" rel="noopener noreferrer">${esc(label)} <span aria-hidden="true">↗</span></a>`;
}
function briefContextSnippet(s) {
  const overviewSnap = snapshots.get("overview")?.snapshot || {};
  const health = s?.catalog_health || overviewSnap.catalog_health || {};
  const ws = s?.workspace_summary || overviewSnap.workspace_summary || {};
  const branch = s?.branch || overviewSnap.branch || "—";
  const needsRebuild = Boolean(s?.db_needs_rebuild ?? overviewSnap.db_needs_rebuild);
  const rebuildCmd = s?.remediation_command || overviewSnap.remediation_command || "workflow-monitor db rebuild";
  return [
    `Branch: ${branch}`,
    `Catalog: ${health.registered_count ?? 0} registered, ${(health.unregistered_files || []).length} unregistered, ${(health.missing_files || []).length} missing`,
    `Workspaces: ${ws.open_count ?? 0} open, ${ws.active_task_count ?? 0} active, ${ws.blocked_count ?? 0} blocked, ${ws.stale_count ?? 0} stale`,
    needsRebuild ? `DB: needs rebuild (${rebuildCmd})` : "DB: read-only ok",
  ].join("\n");
}
function aboutSettings(s) {
  const identity = state.runtime.build_identity || {};
  const commit = String(identity.source_commit || "").slice(0, 12) || l("未知", "Unknown");
  const version = state.runtime.display_version || identity.display_version || state.runtime.version || l("未知", "Unknown");
  const build = identity.build_id || l("未知", "Unknown");
  const aboutPanel = panel(
    l("关于 Workflow Monitor", "About Workflow Monitor"),
    `<div class="about-hero"><img src="workflow-monitor-mark.svg" alt=""><div><h3>Workflow Monitor</h3><p>${esc(l("面向 Windows 科研与开发 Git 项目的本地优先工作流工具。", "A local-first workflow tool for Git projects on Windows."))}</p></div></div><div class="about-links">${productLink("repository", l("打开 GitHub 仓库", "Open GitHub repository"))}${productLink("manual", l("查看用户手册", "Read the user manual"))}${productLink("license", l("查看 MIT License", "View MIT License"))}${productLink("security", l("私密报告安全漏洞", "Privately report a vulnerability"))}<button id="about-report-bug">${esc(l("报告问题", "Report an issue"))}</button></div><div class="button-row about-copy-row"><button id="show-build-notes" class="copy-btn">${esc(l("查看测试版说明", "View test build notes"))}</button>${renderCopyButton(briefContextSnippet(s), l("复制当前状态摘要", "Copy status brief"), l)}</div><dl class="details about-details"><dt>${esc(l("作者", "Author"))}</dt><dd>DawnDust</dd><dt>${esc(l("版本", "Version"))}</dt><dd><code>v${esc(version)}</code></dd><dt>${esc(l("构建提交", "Build commit"))}</dt><dd><code>${esc(commit)}</code></dd><dt>${esc(l("构建标识", "Build ID"))}</dt><dd><code>${esc(build)}</code></dd><dt>${esc(l("许可证", "License"))}</dt><dd>MIT</dd><dt>${esc(l("项目仓库", "Repository"))}</dt><dd><code>${esc(productLinks.repository)}</code></dd></dl><p class="muted">${esc(l("外部链接仅在你点击后打开；程序不会自动上传项目内容或诊断数据。", "External links open only after you click them. The application never uploads project content or diagnostic data automatically."))}</p>`,
    "OPEN SOURCE · LOCAL FIRST",
  );
  const safetyPanel = panel(
    l("只读安全边界", "Read-only safety boundary"),
    `<p class="muted">${esc(l("Dashboard 严格保持业务只读：只读取账本、只读 SQLite 与本地 Git 状态，不创建或重建数据库。所有写入均通过结构化 CLI 完成。", "The Dashboard stays strictly read-only: it inspects the ledger, read-only SQLite, and local Git state without creating or rebuilding databases. All writes go through the structured CLI."))}</p><div class="boundary"><b>${esc(l("允许", "Allowed"))}</b><span>${esc(l("刷新 · 更新检查 · 诊断导出 · 打开仓库/资料目录 · 复制命令与摘要", "Refresh · update checks · diagnostics export · open repo/resource folders · copy commands & brief"))}</span><b>${esc(l("禁止", "Blocked"))}</b><span>${esc(l("任意命令 · 任意文件读取 · SQLite 写入/重建", "Arbitrary commands · arbitrary file reads · SQLite writes/rebuilds"))}</span></div>`,
    "READ ONLY",
  );
  return aboutPanel + safetyPanel;
}
function settings(s) {
  const sections = [
    ["language", l("语言", "Language")],
    ["advanced", l("高级查看", "Advanced")],
    ["about", l("关于", "About")],
  ];
  const content = state.settingsSection === "language"
    ? languageSettings()
    : state.settingsSection === "advanced"
      ? advanced(s)
      : aboutSettings(s);
  return `<div class="settings-layout"><nav class="settings-nav" aria-label="${esc(l("设置分类", "Settings sections"))}">${sections.map(([id, label]) => `<button data-settings-section="${id}" class="${state.settingsSection === id ? "active" : ""}" aria-current="${state.settingsSection === id ? "page" : "false"}">${esc(label)}</button>`).join("")}</nav><section>${content}</section></div>`;
}
function render() {
  renderNavigation();
  const activeEl = document.activeElement;
  const activeId = activeEl?.id;
  const preserveInput = activeId === "resource-search-input"
    ? { id: activeId, start: activeEl.selectionStart, end: activeEl.selectionEnd, dir: activeEl.selectionDirection }
    : null;
  const resourceFocus = activeEl?.dataset?.resourceFocus;
  rememberResourceNavigation();
  state.records.clear();
  const scope = viewName(), previous = snapshots.get(scope);
  const s = state.snapshot = previous?.snapshot || null, p = pages.find(x => x[0] === state.page);
  const pageTitle = $("#page-title");
  if (pageTitle) pageTitle.textContent = p ? pageLabel(p) : l("概览", "Overview");
  if (state.page !== "workspaces") workspaces.leave?.();
  renderDbRebuildBanner(s);
  if (!s) {
    const strip = $("#status-strip");
    if (strip) {
      if (state.page === "workspaces") {
        strip.className = "status-strip loading";
        strip.textContent = l("正在读取快照…", "Loading snapshot…");
      } else {
        strip.className = "status-strip hidden";
        strip.innerHTML = "";
      }
    }
    const error = viewErrors.get(scope);
    const content = $("#content");
    if (content) {
      content.innerHTML = '<div class="loading-card">' + (error ? esc(error) : "<span></span>" +
        l("正在准备本地只读快照…", "Preparing the local read-only snapshot…")) + "</div>";
    }
    if (connected && !requests.has(scope) && !error) void refresh();
    return;
  }
  statusStrip(s);
  if (state.page === "workspaces") {
    workspaces.show(s.project_monitor, s.action_matrix);
    return;
  }
  const views = { overview, resources, settings };
  const content = $("#content");
  if (content) content.innerHTML = (views[state.page] || overview)(s);
  bindDynamic(s);
  if (preserveInput) {
    const input = document.getElementById(preserveInput.id);
    if (input) {
      input.focus({ preventScroll: true });
      if (typeof preserveInput.start === "number" && typeof preserveInput.end === "number") {
        try {
          input.setSelectionRange(preserveInput.start, preserveInput.end, preserveInput.dir || "none");
        } catch {}
      }
    }
  } else if (resourceFocus) {
    restoreResourceFocus(resourceFocus);
  }
}
function rememberResourceNavigation() {
  const navigation = $(".resource-navigation");
  if (navigation) state.resourceNavOpen = navigation.open;
  document.querySelectorAll("details[data-folder-path]").forEach(n => {
    if (n.open) state.folderOpen.add(n.dataset.folderPath);
    else state.folderOpen.delete(n.dataset.folderPath);
  });
}
function restoreResourceFocus(key) {
  const node = [...document.querySelectorAll("[data-resource-focus]")].find(n => n.dataset.resourceFocus === key) ||
    [...document.querySelectorAll(".folder-select")].find(n => n.dataset.resourcePath === state.selectedResourcePath);
  node?.focus();
}
function selectResource(path) {
  state.selectedResourcePath = path;
  state.resourcePage = 1;
  render();
  document.querySelectorAll("details[data-folder-path]").forEach(n => {
    if (path.startsWith(n.dataset.folderPath + "/")) {
      n.open = true;
      state.folderOpen.add(n.dataset.folderPath);
    }
  });
  restoreResourceFocus("tree:" + path);
}
function bindResourceActions(root) {
  if (!root) return;
  root.querySelectorAll("[data-open-resource]").forEach(n => n.onclick = async e => {
    e.stopPropagation();
    try {
      const r = await invoke("open_resource_directory", n.dataset.openResource);
      notice(r.ok ? l(`已打开 ${r.data.path}`, `Opened ${r.data.path}`) : r.error.message, r.ok ? "info" : "error");
    } catch (err) {
      notice(err.message, "error");
    }
  });
  root.querySelectorAll("[data-open-resource-file]").forEach(n => n.onclick = async e => {
    e.stopPropagation();
    try {
      const r = await invoke("open_resource_file", n.dataset.openResourceFile);
      notice(r.ok ? l(`已打开 ${r.data.path}`, `Opened ${r.data.path}`) : r.error.message, r.ok ? "info" : "error");
    } catch (err) {
      notice(err.message, "error");
    }
  });
  root.querySelectorAll("[data-reveal-resource-file]").forEach(n => n.onclick = async e => {
    e.stopPropagation();
    try {
      const r = await invoke("reveal_resource_file", n.dataset.revealResourceFile);
      notice(r.ok ? l(`已定位 ${r.data.path}`, `Revealed ${r.data.path}`) : r.error.message, r.ok ? "info" : "error");
    } catch (err) {
      notice(err.message, "error");
    }
  });
}
function openResourceDetail(path) {
  const entry = state.records.get("resource:" + path);
  if (!entry) return;
  state.drawerReturnFocus = document.activeElement?.dataset.resourceFocus;
  const drawerBody = $("#drawer-body");
  drawerBody.innerHTML = resourceDetails(entry, state.snapshot, l);
  bindResourceActions(drawerBody);
  $("#drawer").classList.remove("hidden");
  $("#drawer-close").focus();
}
function closeDrawer() {
  $("#drawer")?.classList.add("hidden");
  if (state.drawerReturnFocus) restoreResourceFocus(state.drawerReturnFocus);
  state.drawerReturnFocus = null;
}
function openDrawer(title, value) {
  $("#drawer-body").innerHTML = `<small>DETAIL</small><h2 id="drawer-title">${esc(title)}</h2><pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
  $("#drawer").classList.remove("hidden");
}
function bindDynamic(s) {
  $("#overview-open-workspaces")?.addEventListener("click", () => {
    state.page = "workspaces";
    render();
  });
  $("#overview-open-resources")?.addEventListener("click", () => {
    state.page = "resources";
    const health = s?.catalog_health || {};
    if ((health.unregistered_files || []).length || (health.missing_files || []).length) {
      state.resourceIssuesOnly = true;
      state.resourcePage = 1;
    }
    render();
  });

  const resourceSearchInput = $("#resource-search-input");
  resourceSearchInput?.addEventListener("compositionstart", () => state.resourceComposing = true);
  resourceSearchInput?.addEventListener("compositionend", e => {
    state.resourceComposing = false;
    state.resourceQuery = e.target.value;
    state.resourcePage = 1;
    clearTimeout(resourceSearchTimer);
    state.pendingResourceRender = false;
    render();
  });
  resourceSearchInput?.addEventListener("input", e => {
    state.resourceQuery = e.target.value;
    if (state.resourceComposing) return;
    clearTimeout(resourceSearchTimer);
    resourceSearchTimer = setTimeout(() => {
      if (state.resourceComposing || state.page !== "resources") return;
      state.resourcePage = 1;
      state.pendingResourceRender = false;
      render();
    }, 150);
  });
  resourceSearchInput?.addEventListener("keydown", e => {
    if (e.key === "Enter") {
      e.preventDefault();
      clearTimeout(resourceSearchTimer);
      state.resourceQuery = resourceSearchInput.value;
      state.resourcePage = 1;
      state.pendingResourceRender = false;
      render();
    }
  });
  resourceSearchInput?.addEventListener("blur", () => {
    if (state.pendingResourceRender && !state.resourceComposing) {
      state.pendingResourceRender = false;
      render();
    }
  });
  $("#resource-search-clear")?.addEventListener("click", () => {
    clearTimeout(resourceSearchTimer);
    state.resourceQuery = "";
    state.resourcePage = 1;
    state.pendingResourceRender = false;
    render();
    $("#resource-search-input")?.focus({ preventScroll: true });
  });
  $("#resource-issues-toggle")?.addEventListener("click", () => {
    state.resourceIssuesOnly = !state.resourceIssuesOnly;
    state.resourcePage = 1;
    render();
  });

  const navigation = $(".resource-navigation");
  if (navigation) {
    navigation.open = state.resourceNavOpen;
    navigation.addEventListener("toggle", () => {
      if (navigation.isConnected) state.resourceNavOpen = navigation.open;
    });
  }
  document.querySelectorAll("[data-resource-path]").forEach(n => n.onclick = e => {
    e.preventDefault();
    e.stopPropagation();
    selectResource(n.dataset.resourcePath);
  });
  document.querySelectorAll("[data-resource-detail]").forEach(n => n.onclick = e => {
    e.stopPropagation();
    openResourceDetail(n.dataset.resourceDetail);
  });
  document.querySelectorAll("tr[data-resource-entry]").forEach(row => {
    const open = () => {
      const entry = state.records.get("resource:" + row.dataset.resourceEntry);
      if (entry?.entry_type === "directory") selectResource(entry.path);
      else openResourceDetail(row.dataset.resourceEntry);
    };
    row.onclick = open;
    row.onkeydown = e => {
      if (e.target === row && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        open();
      }
    };
  });
  document.querySelectorAll("details[data-folder-path]").forEach(n => n.addEventListener("toggle", () => {
    if (!n.isConnected) return;
    if (n.open) state.folderOpen.add(n.dataset.folderPath);
    else state.folderOpen.delete(n.dataset.folderPath);
  }));
  bindResourceActions($("#content"));
  $("#show-build-notes")?.addEventListener("click", async () => {
    const r = await invoke("get_test_build_notes");
    if (!r.ok) { notice(r.error.message, "error"); return; }
    $("#drawer-body").innerHTML = `<small>TEST BUILD</small><h2 id="drawer-title">${esc(l("测试版说明", "Test build notes"))}</h2><pre>${esc(r.data.markdown)}</pre>`;
    $("#drawer").classList.remove("hidden");
  });
  $("#resource-prev")?.addEventListener("click", () => { state.resourcePage--; render(); });
  $("#resource-next")?.addEventListener("click", () => { state.resourcePage++; render(); });
  document.querySelectorAll("tr[data-record-key]").forEach(row => {
    const open = async () => {
      const record = state.records.get(row.dataset.recordKey);
      openDrawer(l("记录详情", "Record details"), record);
    };
    row.onclick = open;
    row.onkeydown = e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        open();
      }
    };
  });
  document.querySelectorAll("[data-settings-section]").forEach(n => n.onclick = () => {
    state.settingsSection = n.dataset.settingsSection;
    render();
  });
  document.querySelectorAll('input[name="language"]').forEach(n => n.onchange = () => {
    state.language = saveLanguage(n.value);
    applyChromeLanguage();
    renderNavigation();
    if (state.snapshot) statusStrip(state.snapshot);
    render();
  });
  $("#about-report-bug")?.addEventListener("click", async () => {
    const r = await invoke("report_bug");
    notice(r.ok && r.data.opened ? l("已打开问题反馈页面", "Opened the issue report page") : l("无法打开问题反馈页面", "Could not open the issue report page"), r.ok ? "info" : "error");
  });
  document.querySelectorAll("details[data-lazy]").forEach(n => {
    if (!n.dataset.bound) {
      n.dataset.bound = "1";
      n.addEventListener("toggle", () => {
        if (n.open) { state.advancedOpen.add(n.dataset.lazy); fillDisclosure(n, state.snapshot); }
        else state.advancedOpen.delete(n.dataset.lazy);
      });
    }
    if (n.open) fillDisclosure(n, s);
  });
  $("#export-diagnostics")?.addEventListener("click", async () => {
    const r = await invoke("export_diagnostics", null);
    notice(r.ok ? l(`诊断包已保存：${r.data.output}`, `Diagnostics bundle saved: ${r.data.output}`) : r.error.message, r.ok ? "info" : "error");
  });
  $("#report-bug")?.addEventListener("click", async () => {
    const r = await invoke("report_bug");
    notice(r.ok && r.data.opened ? l("已打开 Bug 报告页面", "Opened the bug report page") : l("无法打开 Bug 报告页面", "Could not open the bug report page"), r.ok ? "info" : "error");
  });
  $("#check-updates")?.addEventListener("click", async () => openDrawer(l("更新检查", "Update check"), await invoke("check_updates")));
  $("#software-refresh")?.addEventListener("click", async () => openDrawer(l("软件交付状态", "Software delivery status"), await invoke("refresh_software_delivery", {})));
  $("#event-prev")?.addEventListener("click", () => { state.eventPage--; const n = document.querySelector('[data-lazy="events"]'); n.querySelector(".lazy-body").dataset.loaded = ""; fillDisclosure(n, s); });
  $("#event-next")?.addEventListener("click", () => { state.eventPage++; const n = document.querySelector('[data-lazy="events"]'); n.querySelector(".lazy-body").dataset.loaded = ""; fillDisclosure(n, s); });
}
async function handleCopyClick(btn) {
  const value = btn.dataset.copyText || "";
  if (!value) return;
  const original = btn.dataset.copyLabel || btn.textContent;
  const ok = await copyText(value);
  btn.textContent = ok ? (btn.dataset.copyDone || l("已复制", "Copied")) : (btn.dataset.copyFail || l("复制失败", "Copy failed"));
  btn.classList.toggle("copied", ok);
  btn.classList.toggle("failed", !ok);
  if (ok) notice(l("已复制到剪贴板", "Copied to clipboard"), "info");
  else notice(l("复制失败，请手动选择命令", "Copy failed; please copy the command manually"), "error");
  clearTimeout(btn._copyTimer);
  btn._copyTimer = setTimeout(() => {
    btn.textContent = original;
    btn.classList.remove("copied", "failed");
  }, 1800);
}
async function refresh(force = false) {
  if (!connected || requests.has(viewName())) return;
  const view = viewName(), previous = snapshots.get(view), button = $("#refresh-button");
  requests.set(view, true);
  const returnFocus = document.activeElement === button;
  button.disabled = true;
  try {
    const reply = bridge().refresh_view
      ? await invoke("refresh_view", view, previous?.snapshot_revision || null, force)
      : await invoke("refresh", previous?.snapshot_revision || null, force);
    const data = reply.data || {};
    if (data.snapshot) snapshots.set(view, { snapshot: data.snapshot, snapshot_revision: data.state_token, time: data.updated_at });
    else if (previous && data.updated_at) previous.time = data.updated_at;
    if (view !== viewName()) return;
    if (!reply.ok) {
      const last = data.updated_at || previous?.time;
      const message = l("刷新失败", "Refresh failed") + " · " + reply.error.message +
        (last ? " · " + l("上次更新", "Last updated") + " " + new Date(last).toLocaleString(state.language) : "");
      viewErrors.set(view, message);
      notice(message, "error");
      if (!previous) render();
      return;
    }
    viewErrors.delete(view);
    if (previous && !force && !data.changed_sections?.length) return;
    if (view === "resources" && (state.resourceComposing || document.activeElement?.id === "resource-search-input")) {
      state.pendingResourceRender = true;
      return;
    }
    render();
  } catch (error) {
    if (view === viewName()) {
      const last = previous?.time;
      const message = error.message + (last ? " · " + l("上次更新", "Last updated") + " " + new Date(last).toLocaleString(state.language) : "");
      viewErrors.set(view, message);
      notice(message, "error");
      if (!previous) render();
    }
  } finally {
    requests.delete(view);
    button.disabled = requests.has(viewName());
    if (returnFocus && view === viewName() && document.activeElement === document.body) button.focus({ preventScroll: true });
    const next = viewName();
    if (next !== view && !snapshots.has(next) && !viewErrors.has(next)) void refresh();
  }
}
function initialize() {
  const requested = new URLSearchParams(location.hash.slice(1)).get("theme"), preferred = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  $("#app").dataset.theme = ["light", "dark"].includes(requested) ? requested : preferred;
  applyChromeLanguage();
  renderNavigation();
  render();
  $("#refresh-button").onclick = () => refresh(true);
  $("#theme-toggle").onclick = () => { const a = $("#app"); a.dataset.theme = a.dataset.theme === "dark" ? "light" : "dark"; };
  $("#drawer-close").onclick = closeDrawer;
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });
  document.addEventListener("click", e => {
    const copyBtn = e.target?.closest?.("[data-copy-text]");
    if (copyBtn) {
      e.stopPropagation();
      void handleCopyClick(copyBtn);
      return;
    }
    const folderBtn = e.target?.closest?.("[data-open-folder]");
    if (folderBtn) {
      e.stopPropagation();
      void openFolder(folderBtn.dataset.openFolder);
    }
  });
  window.addEventListener("pywebviewready", async () => {
    const ready = await invoke("ready");
    state.runtime = ready.data || state.runtime;
    connected = true;
    $("#runtime-version").textContent = `v${ready.data.version} · bridge ready`;
    await refresh(true);
    if (ready.data.refresh_seconds > 0) setInterval(() => { if (!document.hidden) refresh(false); }, ready.data.refresh_seconds * 1000);
  });
}
initialize();
