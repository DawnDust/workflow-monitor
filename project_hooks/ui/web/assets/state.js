export function text(value, fallback = "—") {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

export function escapeHtml(value) {
  return text(value, "").replace(/[&<>'"]/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[char]);
}

export function filterRecords(records, query, fields = []) {
  const needle = String(query || "").trim().toLocaleLowerCase();
  if (!needle) return records;
  return records.filter(record => fields.some(field =>
    text(record?.[field], "").toLocaleLowerCase().includes(needle)));
}

export function paginate(records, requestedPage, pageSize) {
  const pages = Math.max(1, Math.ceil(records.length / pageSize));
  const page = Math.min(pages, Math.max(1, Number(requestedPage) || 1));
  return {page, pages, total: records.length, items: records.slice((page - 1) * pageSize, page * pageSize)};
}

export const DISPOSITIONS = {
  catalog_active:["有效","Available"], catalog_missing:["文件缺失","Missing file"],
  archived:["已归档","Archived"], active:["进行中","In progress"],
  abandoned:["已遗弃","Abandoned"], merged:["已合并","Merged"],
  merge_unknown:["合并状态未知","Merge status unknown"], pending_merge:["待合并","Pending merge"],
  pending_archive:["待归档","Pending archive"], undisposed:["未处置","Not disposed"],
  unspecified:["未标注","Unspecified"],
};

export const ARCHIVE_STATUSES = {
  archived:["已归档","Archived"], unarchived:["未归档","Not archived"],
  unknown:["归档状态未知","Archive status unknown"], not_applicable:["不适用","Not applicable"],
};
export const MERGE_STATUSES = {
  merged:["已合并","Merged"], pending_merge:["待合并","Pending merge"],
  merge_unknown:["合并状态未知","Merge status unknown"], not_applicable:["不适用","Not applicable"],
};

export function dispositionCode(record) {
  if (record.status_code) return record.status_code;
  if (record.status === "archived" || record.status === "已归档") return "archived";
  return Object.keys(DISPOSITIONS).find(code => DISPOSITIONS[code].includes(record.status)) || "unspecified";
}

export function archiveStatusCode(record) {
  if (record.archive_status_code) return record.archive_status_code;
  return dispositionCode(record) === "archived" ? "archived" : "unarchived";
}

export function mergeStatusCode(record) {
  if (record.merge_status_code) return record.merge_status_code;
  const legacy = dispositionCode(record);
  return ["merged","pending_merge","merge_unknown"].includes(legacy) ? legacy : "not_applicable";
}

function statusOptions(records, kind, field, base) {
  const typed = kind === "all" ? records : records.filter(x => x.kind === kind);
  const codes = new Set(typed.map(field));
  return [...base, ...Object.keys(field === archiveStatusCode ? ARCHIVE_STATUSES : MERGE_STATUSES)
    .filter(code => !base.includes(code) && codes.has(code))];
}

export function archiveStatusOptions(records, kind) {
  return statusOptions(records, kind, archiveStatusCode, ["unarchived","all","archived"]);
}

export function mergeStatusOptions(records, kind) {
  return statusOptions(records, kind, mergeStatusCode, ["all"]);
}

export function searchRecords(records, {kind="catalog", archive="unarchived", merge="all", query=""} = {}) {
  const archiveOptions = archiveStatusOptions(records, kind);
  const mergeOptions = mergeStatusOptions(records, kind);
  if (!archiveOptions.includes(archive)) archive = "unarchived";
  if (kind !== "exploration" && kind !== "all") merge = "all";
  if (!mergeOptions.includes(merge)) merge = "all";
  const statusRows = records.filter(record => {
    const archiveCode = archiveStatusCode(record), mergeCode = mergeStatusCode(record);
    return (archive === "all" || (archive === "unarchived" ? archiveCode !== "archived" : archiveCode === archive))
      && (merge === "all" || mergeCode === merge);
  });
  const searchable = statusRows.map(record => ({...record, search_status_text: [
    ...(ARCHIVE_STATUSES[archiveStatusCode(record)] || []),
    ...(MERGE_STATUSES[mergeStatusCode(record)] || []),
    ...(DISPOSITIONS[dispositionCode(record)] || []),
  ].join(" ")}));
  const scoped = filterRecords(searchable, query, ["title","summary","search_text","branch","kind_label","status","status_code","archive_status","merge_status","search_status_text"]);
  const typed = kind === "all" ? scoped : scoped.filter(x => x.kind === kind);
  return {archive, merge, archiveOptions, mergeOptions, scoped, hasCriteria: true, items: typed};
}

function resourceEntryKey(entry) {
  return entry?.path || entry?.item_id || entry?.name || "";
}

function isMissingResourceEntry(entry) {
  return entry?.exists === false || entry?.status === "missing";
}

function isUnregisteredResourceFile(entry) {
  // Optional spark files remain unregistered by design (OPTIONAL_CATALOG_KINDS = {"spark"}).
  return entry?.entry_type !== "directory"
    && entry?.registration === "unregistered"
    && entry?.kind !== "spark"
    && !isMissingResourceEntry(entry);
}

function isUnregisteredResourceFolder(folder) {
  return folder?.registration === "unregistered";
}

function isResourceIssueEntry(entry) {
  if (!entry) return false;
  if (entry.entry_type === "directory") {
    return isUnregisteredResourceFolder(entry)
      || (entry.registration === "bundle" && isMissingResourceEntry(entry));
  }
  return isMissingResourceEntry(entry) || isUnregisteredResourceFile(entry);
}

export function collectResourceIssues(index) {
  const unregisteredFiles = [];
  const missingFiles = [];
  const unregisteredFolders = [];
  const seenFiles = new Set();
  const seenFolders = new Set();

  for (const folder of index?.folders || []) {
    if (!folder) continue;
    const key = folder.path || folder.folder_id || folder.name;
    if (!key || seenFolders.has(key)) continue;
    seenFolders.add(key);
    if (isUnregisteredResourceFolder(folder)) unregisteredFolders.push(folder);
  }

  for (const group of Object.values(index?.entries || {})) {
    for (const entry of group || []) {
      if (!entry) continue;
      if (entry.entry_type === "directory" && entry.registration !== "bundle") continue;
      const key = resourceEntryKey(entry);
      if (!key || seenFiles.has(key)) continue;
      seenFiles.add(key);
      if (isMissingResourceEntry(entry)) missingFiles.push(entry);
      else if (isUnregisteredResourceFile(entry)) unregisteredFiles.push(entry);
    }
  }

  return {
    unregisteredFiles,
    missingFiles,
    unregisteredFolders,
    total: unregisteredFiles.length + missingFiles.length + unregisteredFolders.length,
  };
}

export function filterResourceEntries(index, {query="", issuesOnly=false} = {}) {
  const needle = String(query || "").trim().toLocaleLowerCase();
  const seen = new Set();
  const flat = [];

  for (const group of Object.values(index?.entries || {})) {
    for (const entry of group || []) {
      if (!entry) continue;
      const key = resourceEntryKey(entry);
      const dedupKey = `${entry.entry_type === "directory" ? "dir" : "file"}:${key}`;
      if (!key || seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      flat.push(entry);
    }
  }

  for (const folder of index?.folders || []) {
    if (!folder || folder.path === "resources") continue;
    const dedupKey = `dir:${folder.path}`;
    if (!folder.path || seen.has(dedupKey)) continue;
    seen.add(dedupKey);
    flat.push({...folder, entry_type: "directory", name: folder.name || folder.label});
  }

  const fields = ["name", "title", "path", "tags", "summary", "kind_label", "description"];
  return flat.filter(entry => {
    if (issuesOnly && !isResourceIssueEntry(entry)) return false;
    if (!needle) return true;
    return fields.some(field => {
      const value = entry?.[field];
      if (Array.isArray(value)) return value.join(" ").toLocaleLowerCase().includes(needle);
      return text(value, "").toLocaleLowerCase().includes(needle);
    });
  });
}

export async function copyText(value) {
  const payload = String(value ?? "");
  if (!payload) return false;
  try {
    if (globalThis.navigator?.clipboard?.writeText) {
      await globalThis.navigator.clipboard.writeText(payload);
      return true;
    }
  } catch {
    // Fall back to hidden textarea + execCommand when Clipboard API is restricted.
  }
  try {
    const doc = globalThis.document;
    if (!doc?.createElement || !doc?.body?.appendChild) return false;
    const area = doc.createElement("textarea");
    area.value = payload;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    area.style.top = "-9999px";
    area.style.opacity = "0";
    doc.body.appendChild(area);
    area.select?.();
    area.setSelectionRange?.(0, payload.length);
    const ok = Boolean(doc.execCommand?.("copy"));
    area.remove?.();
    return ok;
  } catch {
    return false;
  }
}

export function renderCopyButton(command, label, l, extraClass = "") {
  const cmd = String(command ?? "").trim();
  if (!cmd) return "";
  const copyLabel = label || l("复制命令", "Copy");
  const doneLabel = l("已复制", "Copied");
  const failLabel = l("复制失败", "Copy failed");
  return `<button type="button" class="copy-btn${extraClass ? ` ${extraClass}` : ""}" data-copy-text="${escapeHtml(cmd)}" data-copy-label="${escapeHtml(copyLabel)}" data-copy-done="${escapeHtml(doneLabel)}" data-copy-fail="${escapeHtml(failLabel)}">${escapeHtml(copyLabel)}</button>`;
}

export function formatElapsed(seconds, l) {
  const num = Number(seconds);
  if (!Number.isFinite(num) || num < 0) return "—";
  const total = Math.floor(num);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) return l(`${hours} 小时 ${minutes} 分钟`, `${hours}h ${minutes}m`);
  if (minutes > 0) return l(`${minutes} 分 ${String(secs).padStart(2, "0")} 秒`, `${minutes}m ${String(secs).padStart(2, "0")}s`);
  return l(`${secs} 秒`, `${secs}s`);
}
