import { escapeHtml as esc, filterRecords, paginate } from "./state.js";

const runningStates = new Set(["starting", "active", "finishing"]);
const labels = {
  starting: ["启动中", "Starting"], active: ["进行中", "In progress"], finishing: ["收尾中", "Finishing"],
  paused: ["已暂停", "Paused"], blocked: ["受阻", "Blocked"], idle: ["空闲", "Idle"],
  closing: ["待归档", "Closing"], archived: ["已归档", "Archived"], completed: ["已完成", "Completed"],
  abandoned: ["已放弃", "Abandoned"], historical: ["历史记录", "Historical"],
  failed: ["失败", "Failed"], indeterminate: ["待判定", "Indeterminate"],
  pending: ["待处理", "Pending"], resolved: ["已处理", "Resolved"],
};

const statusText = (status, l) => l(...(labels[status] || [status, status]));

export function workspaceSummary(monitor, l) {
  const groups = (monitor?.workflows || []).filter(item => item.status !== "archived");
  const running = groups.filter(item => runningStates.has(item.current_status)).length;
  const counts = [
    [groups.filter(item => item.current_status === "paused").length, l("暂停", "Paused")],
    [groups.filter(item => item.current_status === "blocked").length, l("受阻", "Blocked")],
    [groups.filter(item => item.issues?.length).length, l("待核实", "Needs verification")],
    [(monitor?.conflicts || []).filter(item => item.status === "pending").length, l("待处理冲突", "Open conflicts")],
    [monitor?.pending_events, l("待同步事件", "Pending audit events")],
    [monitor?.migration_conflicts?.length, l("迁移冲突", "Migration conflicts")],
    [monitor?.sync_failures?.length, l("同步失败", "Sync failures")],
  ];
  return '<b class="workspace-running"><span class="pulse" aria-hidden="true"></span>'+
    esc(l("进行中", "In progress"))+' '+running+'</b>'+
    counts.filter(([count]) => count).map(([count, label]) =>
      '<span class="workspace-alert">'+esc(label)+' <b>'+esc(count)+'</b></span>').join("");
}

function timestamp(value, language) {
  if (!value) return "";
  const date = new Date(value);
  const display = Number.isNaN(date.getTime()) ? value : date.toLocaleString(language);
  return '<time datetime="'+esc(value)+'">'+esc(display)+'</time>';
}

function statusBadge(status, l) {
  const style = ["paused","blocked","closing","failed","indeterminate"].includes(status)
    ? "warn-label" : runningStates.has(status) ? "" : "muted-label";
  return '<span class="badge '+style+'">'+esc(statusText(status,l))+'</span>';
}

function renderWorkflowLifecycle(item, actionMatrix, l, lang) {
  if (item.status === "archived") return "";
  const isMain = item.workflow_id === "main" || item.track === "stable";
  const matrixState = isMain && actionMatrix?.state ? actionMatrix.state : null;
  const step = (matrixState && matrixState.lifecycle_step) ? matrixState.lifecycle_step : (item.lifecycle_step || {});
  const activeTaskId = (matrixState ? matrixState.active_task?.task_id : null) || item.task_id || null;
  const currentStepText = (matrixState
    ? (matrixState.active_task?.current_step || matrixState.active_task?.checkpoint?.current_step || matrixState.checkpoint?.current_step)
    : null) || item.current_step || "";
  const hasActive = Boolean(
    activeTaskId
    || (item.current_status && item.current_status !== "idle")
    || (step.key && !["idle", "completed"].includes(step.key))
    || (typeof step.index === "number" && step.index >= 1 && step.index <= 6)
  );
  const hasCompleted = Boolean(item.has_completed || step.key === "completed" || step.index === 7);

  if (!hasActive) {
    const parts = [esc(l("实时周期：空闲", "Live cycle: Idle"))];
    if (isMain && matrixState) {
      const writer = matrixState.writer_lock || {};
      parts.push(
        writer.status === "active"
          ? esc(l("写锁占用（", "Write lock active (") + (writer.command || "write") + " / PID " + (writer.pid || "—") + l("）", ")"))
          : esc(l("写锁空闲", "Write lock idle"))
      );
    }
    if (item.dirty === true) parts.push(esc(l("有未提交改动", "Uncommitted changes")));
    else if (item.dirty === false) parts.push(esc(l("工作区干净", "Clean workspace")));
    if (hasCompleted) parts.push(esc(l("上次任务已完成", "Last task completed")));
    return '<div class="workspace-lifecycle idle" aria-label="'+esc(l("实时任务周期","Live task cycle"))+'">'+
      '<span class="lifecycle-dot" aria-hidden="true"></span>'+
      '<span class="lifecycle-idle-text">'+parts.join(" · ")+'</span></div>';
  }

  const stepLabels = lang === "en"
    ? ["Not started","Cycle started","Working","Progress recorded","Verification or review required","Gates passed","Finishing","Completed"]
    : ["未开始","周期已建立","工作中","进展已记录","待验证或审阅","门禁已通过","正在收尾","已完成"];
  const activeIndex = typeof step.index === "number" ? step.index : (activeTaskId ? -1 : 0);
  const steps = stepLabels.map((label, i) => '<span class="'+(i===activeIndex ? 'current' : '')+'">'+esc(label)+'</span>').join("<i>→</i>");
  const warning = step.warning
    ? '<div class="notice warn lifecycle-warning"><b>'+esc(l("进展记录需要更新","Progress checkpoint needs updating"))+
      '</b><br>'+esc(l("Checkpoint 已过期，请重新记录进展。","Checkpoint is stale. Record progress again."))+
      ' <code>'+esc(step.warning.next_action || "state update")+'</code></div>'
    : "";
  const metaParts = [];
  if (activeTaskId) metaParts.push('<span>'+esc(l("任务","Task"))+': <code>'+esc(activeTaskId)+'</code></span>');
  if (currentStepText) metaParts.push('<span>'+esc(l("进展","Step"))+': '+esc(currentStepText)+'</span>');
  if (step.needs_recovery) metaParts.push('<span class="badge warn-label">'+esc(l("待恢复","Needs recovery"))+'</span>');
  if (isMain && matrixState) {
    const writer = matrixState.writer_lock || {};
    const lockText = writer.status === "active"
      ? esc(writer.command || "write")+' / PID '+esc(writer.pid || "—")
      : esc(l("空闲", "Idle"));
    metaParts.push('<span>'+esc(l("写锁","Write lock"))+': '+lockText+'</span>');
    metaParts.push('<span>'+esc(l("变化","Changes"))+': '+(matrixState.changed_paths || []).length+' '+esc(l("个文件","files"))+'</span>');
    metaParts.push('<span>'+esc(l("工作树稳定","Quiet"))+': '+esc(matrixState.worktree_quiet_seconds || 0)+'s</span>');
  } else {
    if (item.dirty === true) metaParts.push('<span>'+esc(l("有未提交改动","Uncommitted changes"))+'</span>');
    else if (item.dirty === false) metaParts.push('<span>'+esc(l("工作区干净","Clean workspace"))+'</span>');
    if (item.issues?.length) metaParts.push('<span class="badge warn-label">'+esc(l("待核实","Needs verification"))+' ('+esc(item.issues.length)+')</span>');
  }
  return '<div class="workspace-lifecycle" aria-label="'+esc(l("实时任务周期","Live task cycle"))+'">'+
    '<div class="lifecycle-steps">'+steps+'</div>'+warning+
    (metaParts.length ? '<div class="workspace-lifecycle-meta">'+metaParts.join("")+'</div>' : '')+
    '</div>';
}

function workspaceRow(item, open, body, actionMatrix, l, language) {
  const status = item.status === "open" ? item.current_status || "idle" : item.status;
  const title = item.track === "stable" ? l("主线维护", "Main maintenance") : item.topic || item.branch;
  const issues = item.issues || [];
  const dirty = item.dirty;
  const summaryFocus = esc("row:" + item.workflow_id);
  const lifecycle = renderWorkflowLifecycle(item, actionMatrix, l, language);
  return '<article class="stage-card workspace-row'+(open ? ' current' : '')+'">'+
    '<div class="workspace-row-summary" role="button" tabindex="0" aria-expanded="'+(open ? 'true' : 'false')+'" data-workspace-row="'+esc(item.workflow_id)+'" data-workspace-focus="'+summaryFocus+'">'+
      '<span class="stage-heading"><b>'+esc(title)+'</b><code>'+esc(item.branch)+'</code>'+
      '</span>'+
      '<span class="workspace-row-meta"><span class="workspace-tags">'+statusBadge(status,l)+
      (dirty === true ? '<span class="badge warn-label">'+l("有未提交改动","Uncommitted changes")+'</span>' : '')+
      (issues.length ? '<span class="badge warn-label">'+l("状态待核实","Needs verification")+'</span>' : '')+'</span>'+
      (dirty === false && !issues.length ? '<small>'+l("工作区干净","Clean workspace")+'</small>' : '')+
      timestamp(item.updated_at,language)+'</span></div>'+
    lifecycle+
    (open ? '<div class="stage-body workspace-body">'+body+'</div>' : '')+'</article>';
}

function section(label, content) {
  return '<section class="workspace-section"><h3>'+esc(label)+'</h3>'+content+'</section>';
}

function conflictList(conflicts, l) {
  return '<div class="stage-records">'+conflicts.map(conflict=>'<article><header><b>'+esc(conflict.object)+'</b>'+
    '<span class="badge '+(conflict.status==="pending" ? 'warn-label' : 'muted-label')+'">'+
    esc(statusText(conflict.status,l))+'</span></header>'+
    '<ul class="workspace-list">'+(conflict.sources||[]).map(source=>'<li><code>'+esc(source.branch)+'</code>'+
      '</li>').join("")+'</ul></article>').join("")+'</div>';
}

function projectAlerts(monitor, open, l) {
  const conflicts = (monitor.conflicts || []).filter(item => item.status === "pending");
  const migration = monitor.migration_conflicts || [];
  const failures = monitor.sync_failures || [];
  const total = conflicts.length + migration.length + failures.length;
  if (!total) {
    return '<div class="attention-status clear workspace-alerts"><span>'+
      l("冲突与同步","Conflicts & sync")+'</span><b>'+
      l("无异常（0 待处理冲突 · 0 迁移冲突 · 0 同步失败）","Clear (0 conflicts · 0 migration issues · 0 sync failures)")+
      '</b></div>';
  }
  const notes = [
    ...migration.map(item => [l("迁移冲突", "Migration conflict"), item]),
    ...failures.map(item => [l("同步失败", "Sync failure"), item]),
  ];
  return '<details class="attention-status needs-attention workspace-alerts"'+(open ? ' open' : '')+
    '><summary data-workspace-focus="alerts"><span>'+l("需要关注","Needs attention")+'</span><b>'+total+'</b></summary>'+
    '<div class="workspace-alert-body">'+(conflicts.length ? conflictList(conflicts,l) : '')+
    notes.map(([label,item])=>'<p><b>'+esc(label)+'</b> '+esc(item.reason||item.error||item.kind)+' '+
      esc(item.path||(item.paths||[]).join(" · "))+'</p>').join("")+'</div></details>';
}

function workspaceDetail(item, monitor, l) {
  const path = item.path ? '<code>'+esc(item.path)+'</code>' :
    '<span class="muted">'+l("工作区已清理或暂不可用","Workspace removed or unavailable")+'</span>';
  const notes = item.issues?.length ? section(l("待核实原因","Needs verification"),
    '<ul class="workspace-list workspace-issues">'+item.issues.map(issue=>'<li>'+esc(issue)+'</li>').join("")+'</ul>') : '';
  const conflicts = (monitor.conflicts || []).filter(conflict => conflict.sources.some(
    source => source.workflow_id === item.workflow_id || source.branch === item.branch));
  return '<dl class="details workspace-path"><dt>'+l("工作区","Workspace")+'</dt><dd>'+path+'</dd></dl>'+
    notes+(conflicts.length ? section(l("关联冲突","Related conflicts"),conflictList(conflicts,l)) : '')+
    '<div class="button-row"><button type="button" data-workspace-focus="search" data-workspace-id="'+
    esc(item.workflow_id)+'" data-archived="'+(item.status==="archived")+'">'+l("搜索此工作区","Search this workspace")+'</button></div>';
}

export function createWorkspacePage({container, onSearch, l, language}) {
  let monitor = {};
  let actionMatrix = null;
  let currentBranch = null;
  let scope = "current";
  let query = "";
  let draft = "";
  let composing = false;
  let page = 1;
  let openId = null;
  let alertsOpen = false;
  let lastMarkup;

  function render() {
    if (composing) return;
    const root = container();
    const workflows = monitor.workflows || [];
    const archived = workflows.filter(item=>item.status==="archived");
    const current = workflows.filter(item=>item.status!=="archived");
    const rows = filterRecords(scope==="archived" ? archived : current,query,["workflow_id","branch","topic","path"]);
    const results = paginate(rows,page,12);
    page = results.page;
    if (!results.items.some(item=>item.workflow_id===openId)) openId = null;
    const html = '<section class="panel workspace-monitor" aria-label="'+l("工作区列表","Workspace list")+'">'+
      '<form class="workspace-filters"><label class="workspace-field"><span>'+l("范围","Scope")+'</span>'+
      '<select data-workspace-focus="scope"><option value="current">'+l("当前工作流","Current workflows")+' · '+current.length+
      '</option><option value="archived"'+(scope==="archived" ? ' selected' : '')+'>'+l("已归档","Archived")+' · '+archived.length+
      '</option></select></label><label class="workspace-field workspace-query"><span>'+l("工作流或分支","Workflow or branch")+'</span>'+
      '<input type="search" data-workspace-focus="query" value="'+esc(draft)+'"></label>'+
      '<button type="submit" data-workspace-focus="filter">'+l("筛选","Filter")+'</button></form>'+
      '<div class="stage-list">'+(results.items.length ? results.items.map(item=>{
        const open = item.workflow_id===openId;
        return workspaceRow(item,open,open ? workspaceDetail(item,monitor,l) : "",actionMatrix,l,language());
      }).join("") : '<p class="empty compact">'+l("没有符合条件的工作流","No matching workflows")+'</p>')+'</div>'+
      (results.pages>1 ? '<div class="pagination">'+
        '<button type="button" data-workspace-focus="previous"'+(page===1 ? ' disabled' : '')+'>'+l("上一页","Previous")+'</button>'+
        '<span>'+page+' / '+results.pages+'</span><button type="button" data-workspace-focus="next"'+
        (page===results.pages ? ' disabled' : '')+'>'+l("下一页","Next")+'</button></div>' : '')+
      projectAlerts(monitor,alertsOpen,l)+'</section>';

    if (html===lastMarkup) return;
    lastMarkup = html;
    const focused = document.activeElement;
    const focusKey = focused?.dataset.workspaceFocus;
    const selection = focused?.type==="search" ? [focused.selectionStart,focused.selectionEnd,focused.selectionDirection] : null;
    const {scrollX,scrollY} = window;
    root.innerHTML = html;
    bind(root);
    if (focusKey) {
      const focus = Array.from(root.querySelectorAll("[data-workspace-focus]")).find(node=>node.dataset.workspaceFocus===focusKey);
      const fallback = openId && Array.from(root.querySelectorAll("[data-workspace-row]")).find(node=>node.dataset.workspaceRow===openId);
      (focus || fallback)?.focus({preventScroll:true});
      if (selection && focus) focus.setSelectionRange(...selection);
    }
    window.scrollTo(scrollX,scrollY);
  }

  function bind(root) {
    const control = name => root.querySelector('[data-workspace-focus="'+name+'"]');
    root.querySelectorAll("[data-workspace-row]").forEach(summary=>{
      const toggle = event => {
        if (event.type==="keydown" && event.key!=="Enter" && event.key!==" ") return;
        event.preventDefault();
        if (event.repeat) return;
        const id = summary.dataset.workspaceRow;
        openId = openId===id ? null : id;
        render();
      };
      summary.addEventListener("click",toggle);
      summary.addEventListener("keydown",toggle);
    });
    root.querySelector(".workspace-filters").addEventListener("submit",event=>{
      event.preventDefault();
      query = control("query").value;
      draft = query;
      page = 1;
      render();
    });
    const search = control("query");
    search.addEventListener("input",event=>{draft = event.target.value;});
    search.addEventListener("compositionstart",()=>{composing = true;});
    search.addEventListener("compositionend",()=>{composing = false;draft = search.value;render();});
    control("scope").addEventListener("change",event=>{
      scope = event.target.value;
      page = 1;
      render();
    });
    for (const [name, delta] of [["previous",-1],["next",1]]) {
      control(name)?.addEventListener("click",()=>{page += delta; render();});
    }
    control("search")?.addEventListener("click",event=>{
      const {workspaceId,archived} = event.currentTarget.dataset;
      onSearch(workspaceId,archived==="true");
    });
    const alerts = root.querySelector(".workspace-alerts");
    if (alerts && alerts.tagName === "DETAILS") {
      alerts.addEventListener("toggle",()=>{if (alerts.isConnected) alertsOpen = alerts.open;});
    }
  }

  return {
    show(snapshot, matrix, branch) {
      monitor = snapshot || {};
      actionMatrix = matrix ?? null;
      currentBranch = branch ?? null;
      render();
    },
    leave() {
      composing = false;
      lastMarkup = null;
    },
  };
}
