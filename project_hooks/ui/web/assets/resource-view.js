import { collectResourceIssues, escapeHtml as esc, filterResourceEntries, paginate, renderCopyButton } from "./state.js";

const englishKinds = {
  literature: "Literature", data: "Data", theory: "Theory", simulation: "Analysis & programs",
  output: "Output", other: "Other", report: "Report", spark: "Spark",
  tutorial: "Tutorial", translation: "Translation", plan: "Plan",
};
const englishPurposes = {
  literature: "Original literature and source evidence", data: "Raw and processed data",
  theory: "Hypotheses, definitions and derivations", simulation: "Analysis code, notebooks and experiments",
  output: "Program outputs", other: "Materials awaiting classification", report: "Project reports",
  spark: "Ideas and questions", tutorial: "Literature tutorials and learning materials",
  translation: "Literature translations", plan: "Next actions from Sparks",
};
export const resourceName = (folder, language) =>
  language === "en" && folder.registration === "preset"
    ? (folder.path === "resources" ? "Resources" : englishKinds[folder.kind] || folder.label)
    : folder.label || folder.name;
const purpose = (folder, language) =>
  language === "en" && folder.registration === "preset"
    ? (folder.path === "resources" ? "Place materials by folder purpose and keep their registration current" : englishPurposes[folder.kind] || folder.description)
    : folder.description || "";
const timestamp = (value, language) =>
  value
    ? new Date(value).toLocaleString(language === "en" ? "en-GB" : "zh-CN", {
      timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    })
    : "—";

export function resourceIndex(snapshot) {
  if (snapshot.resource_index) return snapshot.resource_index;
  const folders = [
    { path: "resources", label: "资料", registration: "preset", exists: true, status: "ok", kind: "other", description: "按用途存放资料" },
    ...(snapshot.resource_directories || []).map(d => ({ ...d, registration: d.registration || "preset", exists: d.exists ?? d.status !== "missing" })),
  ];
  const entries = {};
  folders.forEach(d => {
    entries[d.path] = [];
    if (d.path !== "resources") (entries[d.path.slice(0, d.path.lastIndexOf("/"))] ??= []).push({ ...d, entry_type: "directory", name: d.label });
  });
  (snapshot.catalog_items || []).filter(i => i.path && i.status !== "archived").forEach(i =>
    (entries[i.path.slice(0, i.path.lastIndexOf("/"))] ??= []).push({ ...i, name: i.path.split("/").pop(), entry_type: "file", registration: "registered", exists: i.status !== "missing" }));
  return { folders, entries };
}

function entryIssueRank(entry) {
  if (!entry) return 3;
  if (entry.status === "missing" || entry.exists === false) return 0;
  if (entry.entry_type !== "directory" && entry.registration === "unregistered" && entry.kind !== "spark") return 1;
  if (entry.entry_type === "directory" && entry.registration === "unregistered") return 1;
  return 2;
}

function renderHealthBar(snapshot, issues, issuesOnly, l) {
  const health = snapshot?.catalog_health || null;
  const unregisteredCount = health ? (health.unregistered_files || []).length : issues.unregisteredFiles.length;
  const missingCount = health ? (health.missing_files || []).length : issues.missingFiles.length;
  const registeredCount = health ? (health.registered_count ?? (snapshot.catalog_items || []).length) : (snapshot.catalog_items || []).length;
  const acknowledged = health ? (health.acknowledged_missing_count || 0) : 0;
  const allOk = health
    ? Boolean(health.all_registered && missingCount === 0)
    : (issues.total === 0);

  if (allOk) {
    const ackNote = acknowledged > 0
      ? ` <small class="muted">${esc(l(`（另已确认缺失 ${acknowledged} 份）`, `(${acknowledged} acknowledged missing)`))}</small>`
      : "";
    return `<div class="resource-health-bar clear"><span class="resource-health-summary">${esc(l(`全部资料已登记 (${registeredCount} 份)`, `All resources registered (${registeredCount})`))}${ackNote}</span><div class="resource-health-actions">${issuesOnly ? `<button id="resource-issues-toggle" type="button">${esc(l("返回目录浏览", "Back to folders"))}</button>` : ""}</div></div>`;
  }

  const parts = [];
  if (unregisteredCount) parts.push(l(`未登记 ${unregisteredCount}`, `Unregistered ${unregisteredCount}`));
  if (missingCount) parts.push(l(`缺失 ${missingCount}`, `Missing ${missingCount}`));
  if (!health && issues.unregisteredFolders.length) parts.push(l(`待登记目录 ${issues.unregisteredFolders.length}`, `Unregistered folders ${issues.unregisteredFolders.length}`));
  const summary = l(`资料登记需处理：${parts.join(" · ")}`, `Catalog health needs attention: ${parts.join(" · ")}`);
  const toggleLabel = issuesOnly ? l("返回目录浏览", "Back to folders") : l("只看未登记/缺失", "Show issues first");
  const openBtn = `<button type="button" data-open-folder="resources">${esc(l("打开目录", "Open folder"))}</button>`;
  const fixes = [];
  for (const item of health?.unregistered_commands || []) {
    fixes.push(`<div class="cmd-row"><code class="cmd-code">${esc(item.command)}</code>${renderCopyButton(item.command, l("复制登记", "Copy add"), l)}</div>`);
  }
  for (const item of health?.missing_commands || []) {
    if (item.ack_command) fixes.push(`<div class="cmd-row"><code class="cmd-code">${esc(item.ack_command)}</code>${renderCopyButton(item.ack_command, l("复制确认缺失", "Copy ack"), l)}</div>`);
    if (item.reconcile_command) fixes.push(`<div class="cmd-row"><code class="cmd-code">${esc(item.reconcile_command)}</code>${renderCopyButton(item.reconcile_command, l("复制核对", "Copy reconcile"), l)}</div>`);
  }
  const fixesHtml = fixes.length
    ? `<details class="resource-health-fixes"><summary>${esc(l(`快速修复命令 (${fixes.length})`, `Quick fix commands (${fixes.length})`))}</summary>${fixes.join("")}</details>`
    : "";
  return `<div class="resource-health-bar alert"><span class="resource-health-summary">${esc(summary)}</span><div class="resource-health-actions">${openBtn}<button id="resource-issues-toggle" type="button" class="${issuesOnly ? "active" : ""}" aria-pressed="${Boolean(issuesOnly)}">${esc(toggleLabel)}</button></div></div>${fixesHtml}`;
}

function renderIgnoreNote(snapshot, l) {
  const dirs = Array.isArray(snapshot?.ignore_dir_globs) ? snapshot.ignore_dir_globs : [];
  const exts = Array.isArray(snapshot?.ignore_extensions) ? snapshot.ignore_extensions : [];
  if (!dirs.length && !exts.length) return "";
  const dirHtml = dirs.length
    ? `${esc(l("目录", "Folders"))}: ${dirs.map(g => `<code>${esc(g)}</code>`).join(" ")}`
    : "";
  const extHtml = exts.length
    ? `${esc(l("后缀", "Extensions"))}: ${exts.map(e => `<code>${esc(e)}</code>`).join(" ")}`
    : "";
  return `<p class="resource-ignore-note">${esc(l("已自动忽略（不计入未登记提示）：", "Automatically ignored from registration alerts: "))}${[dirHtml, extHtml].filter(Boolean).join(" · ")}</p>`;
}

export function renderResourceView(snapshot, state, l) {
  const index = resourceIndex(snapshot), dirs = index.folders;
  if (!state.selectedResourcePath) state.selectedResourcePath = "resources";
  if (!dirs.some(d => d.path === state.selectedResourcePath) && !Object.hasOwn(index.entries, state.selectedResourcePath)) {
    state.selectedResourcePath = "resources";
  }
  const selected = dirs.find(d => d.path === state.selectedResourcePath) || {
    path: state.selectedResourcePath,
    label: state.selectedResourcePath.split("/").pop(),
    registration: "bundle-content",
    exists: true,
    description: l("资料包内目录", "Folder inside a material bundle"),
  };
  const badge = e =>
    e.status === "missing" || e.exists === false
      ? `<span class="badge missing">${esc(l("缺失", "Missing"))}</span>`
      : (e.registration === "unregistered" && e.kind !== "spark") || (e.registration === "unregistered" && e.entry_type === "directory")
        ? `<span class="badge warn">${esc(l("待登记", "Unregistered"))}</span>`
        : "";
  const tree = parent => dirs.filter(d => {
    const ancestors = dirs.filter(a => d.path.startsWith(a.path + "/")).sort((a, b) => b.path.length - a.path.length);
    return (ancestors[0]?.path || null) === parent;
  }).map(d => {
    const children = dirs.some(c => c.path.startsWith(d.path + "/")), count = d.indexed_items || 0;
    const row = `<button class="folder-select ${d.path === state.selectedResourcePath ? "active" : ""}" data-resource-path="${esc(d.path)}" data-resource-focus="tree:${esc(d.path)}" aria-pressed="${d.path === state.selectedResourcePath}"><span>▱ ${esc(resourceName(d, state.language))}</span>${count ? `<small>${count}</small>` : ""}${badge(d)}</button>`;
    return children
      ? `<details class="folder-group" data-folder-path="${esc(d.path)}" ${state.folderOpen.has(d.path) ? "open" : ""}><summary data-resource-focus="expand:${esc(d.path)}">${row}</summary><div class="folder-children">${tree(d.path)}</div></details>`
      : row;
  }).join("");

  const issues = collectResourceIssues(index);
  const query = String(state.resourceQuery || "");
  const issuesOnly = Boolean(state.resourceIssuesOnly);
  const filtering = Boolean(query.trim() || issuesOnly);
  const rawValues = filtering
    ? filterResourceEntries(index, { query, issuesOnly })
    : (index.entries[selected.path] || []);
  // Prioritize missing & unregistered items first.
  const values = [...rawValues].sort((a, b) => {
    const rankDiff = entryIssueRank(a) - entryIssueRank(b);
    if (rankDiff !== 0) return rankDiff;
    return String(a.name || a.path || "").localeCompare(String(b.name || b.path || ""));
  });
  const page = paginate(values, state.resourcePage, 15);
  state.resourcePage = page.page;
  const parts = selected.path.split("/");
  const breadcrumbs = parts.map((name, i) => {
    const path = parts.slice(0, i + 1).join("/");
    const directory = dirs.find(d => d.path === path);
    return `<button data-resource-path="${esc(path)}" data-resource-focus="crumb:${esc(path)}">${esc(directory ? resourceName(directory, state.language) : name)}</button>`;
  }).join('<span aria-hidden="true">/</span>');
  const registered = values.filter(e => e.entry_type === "file" && e.registration === "registered" && e.exists).length;
  const unregistered = values.filter(e => e.entry_type === "file" && e.registration === "unregistered" && e.kind !== "spark" && e.exists).length;
  const missing = values.filter(e => e.exists === false).length;
  const counts = filtering
    ? `${issuesOnly ? `${l("仅看异常项", "Issues only")} · ` : ""}${query.trim() ? `“${esc(query.trim())}” · ` : ""}${values.length} ${l("条匹配结果", "matching entries")}`
    : [
      registered ? `${registered} ${l("已登记", "registered")}` : "",
      unregistered ? `${unregistered} ${l("待登记", "unregistered")}` : "",
      missing ? `${missing} ${l("缺失", "missing")}` : "",
    ].filter(Boolean).join(" · ");
  const rows = page.items.map(e => {
    state.records.set("resource:" + e.path, e);
    const dir = e.entry_type === "directory";
    const kind = dir
      ? l(e.item_id ? "资料包" : "文件夹", e.item_id ? "Bundle" : "Folder")
      : state.language === "en" ? (englishKinds[e.kind] || e.kind) : e.kind_label || e.kind;
    const pathHint = filtering ? `<small class="muted resource-path-hint">${esc(e.path)}</small>` : "";
    const rowIssue = entryIssueRank(e) < 2 ? ' class="resource-row-issue"' : "";
    return `<tr${rowIssue} tabindex="0" data-resource-focus="row:${esc(e.path)}" data-resource-entry="${esc(e.path)}"><td><button class="resource-entry-name" ${dir ? `data-resource-path="${esc(e.path)}"` : `data-resource-detail="${esc(e.path)}"`} data-resource-focus="entry:${esc(e.path)}">${dir ? "▱" : "▤"} ${esc(dir ? resourceName(e, state.language) : e.name)}</button>${badge(e)}${e.registration === "bundle-content" ? `<small class="muted">${l("包内内容", "Bundle content")}</small>` : ""}${pathHint}</td><td>${esc(kind)}</td><td>${esc(timestamp(e.modified_at, state.language))}</td></tr>`;
  }).join("");
  const canOpen = selected.exists && ["preset", "registered", "bundle"].includes(selected.registration);
  const emptyText = filtering
    ? (issuesOnly && !query.trim() ? l("当前没有未登记或缺失项。", "No unregistered or missing items found.") : l("没有找到匹配的资料。", "No matching resources found."))
    : l("当前目录暂无资料。按上方用途存放文件，再让 AI 登记。", "This folder is empty. Place files according to its purpose, then ask the AI to register them.");
  return `<div class="resource-layout"><details class="resource-navigation" open><summary>${esc(l("目录用途索引", "Folder guide"))}</summary><nav class="folder-list" aria-label="${esc(l("资料目录", "Resource folders"))}">${tree(null)}</nav></details><section class="resource-content">${renderHealthBar(snapshot, issues, issuesOnly, l)}${renderIgnoreNote(snapshot, l)}<div class="resource-search-bar"><label class="searchbox"><span>⌕</span><input id="resource-search-input" type="search" value="${esc(query)}" placeholder="${esc(l("在全部资料目录中搜索名称、标题、路径、标签或摘要…", "Search names, titles, paths, tags, or summaries across all folders…"))}" aria-label="${esc(l("搜索全部资料", "Search all resources"))}"></label><button id="resource-search-clear" type="button">${esc(l("清除", "Clear"))}</button></div><header class="resource-heading"><div><nav class="resource-breadcrumbs" aria-label="${esc(l("目录位置", "Folder location"))}">${breadcrumbs}</nav><h3>${esc(resourceName(selected, state.language))}</h3><p>${esc(purpose(selected, state.language))}</p><code>${esc(selected.path)}</code></div><button data-open-resource="${esc(selected.path)}" ${canOpen ? "" : "disabled"} title="${canOpen ? "" : esc(l("请先登记目录或核对缺失位置", "Register the folder or reconcile its missing path first"))}">${esc(l("打开目录", "Open folder"))}</button></header>${counts ? `<p class="count">${counts}</p>` : ""}${values.length ? `<div class="table-wrap"><table><thead><tr><th>${esc(l("名称", "Name"))}</th><th>${esc(l("类型", "Type"))}</th><th>${esc(l("修改时间", "Modified"))}</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<div class="empty">${esc(emptyText)}</div>`}${page.pages > 1 ? `<div class="pagination"><button id="resource-prev" ${page.page <= 1 ? "disabled" : ""}>${esc(l("上一页", "Previous"))}</button><span>${page.page}/${page.pages}</span><button id="resource-next" ${page.page >= page.pages ? "disabled" : ""}>${esc(l("下一页", "Next"))}</button></div>` : ""}</section></div>`;
}

export function resourceDetails(entry, snapshot, l) {
  const labels = {
    registered: l("已登记", "Registered"),
    unregistered: l("待登记", "Unregistered"),
    "bundle-content": l("资料包整体登记", "Managed by its bundle"),
  };
  const fields = [
    [l("路径", "Path"), entry.path],
    [l("登记", "Registration"), entry.exists === false ? l("已登记资料缺失，请先核对移动位置", "Registered material is missing; reconcile its location first") : labels[entry.registration] || entry.registration],
    [l("登记标题", "Registered title"), entry.title],
    [l("大小", "Size"), entry.size == null ? null : `${entry.size.toLocaleString()} bytes`],
    [l("标签", "Tags"), (entry.tags || []).join(" · ")],
    [l("来源", "Source"), entry.source],
    [l("摘要", "Summary"), entry.summary],
  ];
  const names = new Map((snapshot.catalog_items || []).map(i => [i.item_id, i.title]));
  const relations = (snapshot.catalog_relations || [])
    .filter(r => r.source_id === entry.item_id || r.target_id === entry.item_id)
    .map(r => `${names.get(r.source_id) || r.source_id} · ${r.relation_type} → ${names.get(r.target_id) || r.target_id}`);
  if (relations.length) fields.push([l("关联", "Relationships"), relations.join("\n")]);
  const actions = [];
  if (entry.item_id && entry.exists !== false) {
    actions.push(`<button class="primary-button" data-open-resource-file="${esc(entry.item_id)}">${esc(l("打开文件", "Open file"))}</button>`);
    actions.push(`<button data-reveal-resource-file="${esc(entry.item_id)}">${esc(l("定位位置", "Reveal location"))}</button>`);
  }
  const parentDir = entry.path && entry.path.includes("/") ? entry.path.slice(0, entry.path.lastIndexOf("/")) : "";
  if (parentDir) {
    const folder = resourceIndex(snapshot).folders.find(d => d.path === parentDir);
    if (folder && folder.exists !== false && folder.status !== "missing" && ["preset", "registered", "bundle"].includes(folder.registration)) {
      actions.push(`<button data-open-resource="${esc(parentDir)}">${esc(l("打开所在目录", "Open folder"))}</button>`);
    }
  }
  const actionBar = actions.length ? `<div class="button-row resource-drawer-actions">${actions.join("")}</div>` : "";
  return `<h2 id="drawer-title">${esc(entry.name)}</h2>${actionBar}<dl class="details resource-details">${fields.filter(([, v]) => v != null && v !== "").map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
}
