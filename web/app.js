const $ = (s) => document.querySelector(s),
  main = $("main"),
  dialog = $("#panel");
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const dates = (t) => new Date(t).toLocaleString("zh-CN", { hour12: false });
const paths = {
  groups: "M3 5h7l2 3h9v12H3z M3 11h18",
  templates: "M3 4h6v6H3z M15 14h6v6h-6z M9 7h7q2 0 2 2v5",
  verify: "m7 3-4 2v7q1 6 9 10 8-4 9-10V5l-9-3-5 1 M8 11l3 3 5-6",
  archive: "M3 4h18v4H3z M5 8v12h14V8 M10 12h4",
  wake: "M5 10a7 7 0 1 1 14 0v4l2 3H3l2-3z M10 20q2 3 4 0",
  feedback: "M4 4h16v12H9l-5 4z M8 9h8M8 12h5",
  events: "M5 3h14v18H5z M9 8h6M9 12h6M9 16h4",
  prompts: "M4 3h11l5 5v13H4z M14 3v6h6 M8 13h8 M8 17h6",
  settings: "M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z",
  search: "M17 17l5 5M18 10.5a7.5 7.5 0 1 0-15 0 7.5 7.5 0 1 0 15 0",
  menu: "M3 6h18M3 12h18M3 18h18",
  close: "M5 5l14 14M5 19L19 5",
  refresh: "M20 10a8 8 0 1 0-1 7M20 4v6h-6",
  active: "M10 8l6 4-6 4z",
  checking: "M12 6v6l4 2",
  done: "M7 12l3 3 7-7",
  paused: "M9 8v8m6-8v8",
  fail: "M8 8l8 8M8 16l8-8",
  wait: "M8 12h8",
  archived: "M8 12h8",
};
Object.assign(paths,{products:paths.groups,study:paths.prompts,compare:paths.verify});
const labels = {
  products:"产品资料库", study:"产品了解引擎",compare:"产品验收引擎",
  groups: "任务组",
  templates: "流水线模板",
  verify: "验收记录",
  archive: "归档记录",
  wake: "唤醒记录",
  feedback: "系统反馈",
  events: "运行日志",
  prompts: "提示词",
  settings: "系统设置",
};
const states = {
  active: "执行中",
  checking: "验收中",
  completed: "已结束",
  done: "已通过",
  fail: "未通过",
  wait: "等待中",
  paused: "已暂停",
  archived: "已归档",
};
const kinds = {
  ...labels,
  verify: "验收",
  archive: "归档",
  wake: "唤醒",
  create: "创建",
  pause: "暂停",
  sleep: "定时休眠",
  resume: "恢复",
  restart: "重做",
  error: "执行异常",
  gate: "申请审核",
};
const icon = (k) =>
  `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linejoin="round" stroke-linecap="round">${states[k] ? '<circle cx="12" cy="12" r="10"/>' : ""}<path d="${paths[k]}"/></svg>`;
const badge = (k, label) =>
  `<span class="badge ${k === "completed" ? "done" : k}">${icon(k === "completed" ? "done" : k)}${label || states[k]}</span>`;
const btn = (name, action, style = "") =>
  `<button class="${style}" data-do="${action}">${name}</button>`;
const table = (head, rows) =>
  `<div class="table"><table><thead><tr>${head
    .split("|")
    .map((t) => `<th>${t}</th>`)
    .join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const empty = (title, sub = "") =>
  `<div class="empty"><svg viewBox="0 0 158 65" fill="none" aria-hidden="true"><path d="M27 32H130M70 32h-6q-8 0-8 8v7q0 9 10 9h44" stroke="#a7acd0" stroke-width="2"/><rect x="4" y="13" rx="11" width="38" height="38" fill="#eceaff" stroke="#998de1"/><path d="m16 32 5 5 10-11" stroke="#5747b4" stroke-width="3"/><circle cx="79" cy="32" r="14" fill="#f6f6ff" stroke="#998de1"/><path d="m76 26 9 6-9 6Z" fill="#7262c9"/><circle cx="114" cy="56" r="5" fill="#b5aef0"/><circle cx="137" cy="32" r="16" stroke="#aaaac6" fill="#f1f2f8" stroke-dasharray="4 3"/><path d="M131 32h12" stroke="#aaaac6" stroke-width="2"/></svg><h2>${title}</h2><p>${sub}</p></div>`;
let token = sessionStorage.getItem("verifier") || "",
  data,
  route,
  tab = "all",
  filter = "",
  part = "all",
  rev = 0,
  stamp = "",
  timer;
if (location.hash.startsWith("#access=")) {
  const [access, target] = location.hash.slice(8).split("/");
  token = access;
  sessionStorage.setItem("verifier", token);
  history.replaceState(
    null,
    "",
    target === "prompts" ? "/#prompts" : "/#groups",
  );
}
$("#refresh").innerHTML = icon("refresh") + "刷新";
$("#menu").innerHTML = icon("menu");
$("#close").innerHTML = $("#dismiss").innerHTML = icon("close");
$("#close").onclick = () => dialog.close();
$("#dismiss").onclick = () => $("#viewer").close();
$("#large").onclick = (e) => e.target.classList.toggle("zoom");
$("#menu").onclick = () => document.body.classList.toggle("open");
$("#refresh").onclick = () => load();
dialog.addEventListener("click", (e) => {
  if (e.clientX < dialog.getBoundingClientRect().left) dialog.close();
});
const nav = (k) =>
  `<a href="#${k}" class="${route === k ? "on" : ""}">${icon(k)}${labels[k]}</a>`;
function error(e) {
  const box = $("#error");
  (dialog.open ? dialog : document.body).append(box);
  box.hidden = false;
  box.textContent = e.message;
  clearTimeout(timer);
  timer = setTimeout(() => (box.hidden = true), 5500);
}
async function api(path, body, method = "POST", image = false) {
  const res = await fetch((token ? "/admin/" : "/view/") + path, {
    method: body ? method : "GET",
    headers: {
      Authorization: "Bearer " + token,
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw Error((await res.json()).detail || "请求失败");
  return image ? URL.createObjectURL(await res.blob()) : res.json();
}
function panel(title, html) {
  $("#panel h2").textContent = title;
  $("#panel section").innerHTML = html;
  dialog.showModal();
  dialog.scrollTop = 0;
}
function tabs(items, sel) {
  return (
    '<div class="tabs">' +
    items
      .map(([k, t, n]) =>
        btn(
          t + (n != null ? " <span>" + n + "</span>" : ""),
          "tab:" + k,
          k === sel ? "sel" : "",
        ),
      )
      .join("") +
    "</div>"
  );
}
function showGroups() {
  const groups = data.groups;
  const chosen = groups.filter(
    (g) =>
      (tab === "all" || g.status === tab) &&
      (!filter ||
        (g.title + g.id + g.flow).toLowerCase().includes(filter.toLowerCase())),
  );
  main.innerHTML = `<div class="head"><h1>任务组</h1><a href="#templates">查看流水线模板</a></div>
 ${tabs([["all", "全部", groups.length], ...["active", "checking", "paused", "completed"].map((k) => [k, states[k], groups.filter((g) => g.status === k).length])], tab)}
 <div class="search"><div class="query">${icon("search")}<input id="search" aria-label="搜索" placeholder="搜索对话、编号或流水线" value="${esc(filter)}"></div>
 <small>按最近更新排序</small></div>${
   chosen.length
     ? table(
         "状态|对话|当前流水线|当前节点|进度|最近更新",
         chosen.map(
           (g) => `<tr>
 <td>${badge(g.status)}</td><td><a href="#groups/${g.id}"><strong>${esc(g.title)}</strong></a><small>#${g.id}</small></td>
 <td>${esc(g.flow) || "—"}</td><td>${esc(g.node) || "—"}</td>
 <td>${g.total ? g.step + " / " + g.total : "—"}</td><td><time>${dates(g.updated)}</time></td></tr>`,
         ),
       )
     : empty(
         groups.length ? "没有匹配的任务组" : "尚未创建任务组",
         groups.length
           ? "调整筛选条件后再试。"
           : "在 DSH 对话里创建第一条流水线后，就能在这里跟踪进度。普通聊天不会显示。",
       )
 }`;
  $("#search").oninput = (e) => {
    filter = e.target.value;
    const pos = e.target.selectionStart;
    showGroups();
    $("#search").focus();
    $("#search").setSelectionRange(pos, pos);
  };
}
// Logs are newest first. A rollback changes the cursor, not the rejected step.
function rejectedStep(g, p) {
  if (p.state !== "open") return null;
  for (const log of g.logs) {
    if (log.run !== p.id) continue;
    if (log.kind === "restart") break;
    if (log.kind !== "verify" || log.passed !== false) continue;
    if (log.step > p.at || (log.step === p.at && p.result === "FAIL"))
      return log.step;
    break;
  }
  return null;
}
function stageState(g, p, i, rejected) {
  if (i < p.at) return "done";
  if (p.state === "archived") return "archived";
  if (i === p.at && g.current === p.id) {
    if (g.pause) return "paused";
    if (g.status === "checking") return "checking";
    return i === rejected ? "fail" : "active";
  }
  return i === rejected ? "fail" : "wait";
}
function detail() {
  const g = data;
  const runs = [...g.runs].sort(
    (a, b) => a.priority - b.priority || a.id - b.id,
  );
  main.innerHTML = `<div class="head"><h1>#${g.id}　${esc(g.title)}</h1><div class="actions">${!token ? "" : g.status === "paused" ? btn("恢复任务组", "resume", "primary") : g.status === "active" ? btn("暂停任务组", "pause") : ""}</div></div>
 <div class="hint">${badge(g.status)}　创建于 ${dates(g.created)}　·　已唤醒 ${g.logs.filter((l) => l.kind === "wake" && l.sent).length} 次</div>
 ${g.sleep_until ? "<p>定时休眠至 " + new Date(g.sleep_until).toLocaleString() + "</p>" : ""}
 ${g.pause ? "<p>暂停原因　" + esc(g.pause) + "</p>" : ""}
 ${tabs(
   [
     ["all", "流水线", runs.length],
     ["verify", "验收记录"],
     ["failed", "失败记录"],
     ["wake", "唤醒记录"],
     ["archive", "归档记录"],
     ["events", "全部日志"],
   ],
   tab,
 )}
 ${
   tab === "all"
     ? '<div class="board">' +
       runs
         .map((p) => {
           const rejected = rejectedStep(g, p),
             broken = rejected !== null;
           return `<div class="rail ${broken ? "broken" : ""}"><div class="rail-title"><strong><small title="锁定版本 ${esc((p.version||"legacy").slice(0,12))}">${esc(p.code || String(p.priority))}</small> ${esc(p.name)}</strong>
 ${p.state === "open" ? (!token ? "" : btn("归档", "archive:" + p.id, "flat")) : badge(p.state)}</div>
 <div class="nodes">${p.nodes
   .map((n, i) => {
     const k = stageState(g, p, i, rejected);
     return btn(
       icon(k) +
         "<span>" +
         esc(n.name) +
         "</span><small>" +
         states[k] +
         "</small>",
       "node:" + p.id + ":" + i,
       "stage " + k,
     );
   })
   .join("")}</div></div>`;
         })
         .join("") +
       '</div><p class="hint">最近动态　' +
       esc(g.last) +
       "</p>"
     : logs(
         g.logs.filter(
           (l) =>
             tab === "events" ||
             l.kind === tab ||
             (tab === "failed" && (l.passed === false || l.kind === "error")),
         ),
       )
 }`;
}
const logs = (items) =>
  items.length
    ? table(
        "时间|任务组|操作|流水线 / 节点|结果|详情",
        items.map(
          (l) =>
            `<tr><td><time>${dates(l.time)}</time></td><td><a href="#groups/${l.gid}">#${l.gid}</a></td><td>${kinds[l.kind]}</td><td>${esc([l.flow, l.name].filter(Boolean).join(" / ")) || "—"}</td><td class="wrap">${l.passed != null ? badge(l.passed ? "done" : "fail", l.passed ? "PASS" : "FAIL") + "　" : ""}${esc(l.message)}</td><td>${btn("查看", "log:" + l.log_id)}</td></tr>`,
        ),
      )
    : empty("暂无相关记录");
function entry(l) {
  return `<article><small>${dates(l.time)}　${kinds[l.kind]} ${l.elapsed != null ? "· " + (l.elapsed / 1000).toFixed(1) + " 秒" : ""}</small>
 <p>${l.passed != null ? badge(l.passed ? "done" : "fail", l.passed ? "PASS" : "FAIL") + "　" : ""}${esc(l.message)}</p>
 ${l.phase ? "<p>" + (l.phase === "ai" ? "AI 审核" : "程序检查") + "</p>" : ""}
 ${l.rollback != null ? "<p>" + (l.rollback === l.step ? "当前节点重试" : "回退到第 " + (l.rollback + 1) + " 个节点") + "</p>" : ""}
 ${l.note ? "<p>提交说明　" + esc(l.note) + "</p>" : ""}${l.goal ? "<p>" + esc(l.goal) + "</p>" : ""}
 ${l.path ? "<small>文件　" + esc(l.path) + "</small>" : ""}
 ${l.scores?.map(c=>"<details><summary>"+esc(c.area)+" · "+c.score+" 分</summary><p>"+esc(c.summary)+"</p>"+c.findings.map(x=>"<p>"+esc([x.code,x.points,x.location,x.reason].join(" · "))+"</p>").join("")+"</details>").join("")||""}
 ${l.sha256 ? "<details><summary>SHA-256</summary>" + esc(l.sha256) + "</details>" : ""}
 ${l.model ? "<small>模型　" + esc(l.model) + "　用量 " + esc(l.tokens ?? "未知") + "</small>" : ""}
 ${l.document ? "<details><summary>提交文档</summary>" + esc(l.document) + "</details>" : ""}
 ${l.history?.length ? "<details><summary>用户发言 · 第 " + l.attempt + " 次申请</summary>" + l.history.map((m) => "<p>" + esc(m.text) + "</p>").join("") + "</details>" : ""}
 ${l.origin ? "<small>路径来源　" + esc(l.origin) + "</small>" : ""}
 ${l.folder ? '<div class="shots" data-frames="' + esc(JSON.stringify(l.frames || [])) + '" data-img="' + (l.source || l.folder) + '"></div>' : ""}</article>`;
}
async function images() {
  for (const el of dialog.querySelectorAll(".shots")) {
    const path = "images/" + el.dataset.img;
    for (const file of await api(path)) {
      const url = await api(path + "/" + file, null, null, true);
      if (!el.isConnected || !dialog.open) {
        URL.revokeObjectURL(url);
        return;
      }
      const img = new Image();
      img.src = url;
      const labels = JSON.parse(el.dataset.frames || "[]");
      img.alt = labels[Number(file.slice(7, -4))] || "查看实际截图";
      img.onclick = () => {
        $("#large").src = url;
        $("#large").className = "";
        $("#viewer").showModal();
      };
      const figure = document.createElement("figure");
      const caption = document.createElement("figcaption");
      caption.textContent = img.alt;
      figure.append(img, caption);
      el.append(figure);
    }
  }
}
dialog.onclose = () => {
  dialog.querySelectorAll("img").forEach((x) => URL.revokeObjectURL(x.src));
  document.body.append($("#error"));
};

let promptGroup = "DSH 插件",
  promptQuery = "",
  promptId = "dsh.system";
const promptSections = [
  "DSH 插件",
  "工具说明",
  "流水线节点",
  "AI 审核",
  "申请审批",
  "反馈与报错",
  "完整指令",
];
function prompts() {
  const all = data.items,
    count = all.filter((r) => r.default !== undefined).length;
  main.innerHTML = `<div class="head"><h1>提示词</h1><span class="prompt-mode">${token ? "可编辑" : "只读浏览"} · ${count} 条原文</span></div>
    <p class="hint">${token ? "保存后按条目注明的时间生效。编辑提示语不会改变程序限制。" : "如需修改，请双击项目目录中的「打开提示词.cmd」，或从管理台进入。"} </p>
    <div class="tabs prompt-tabs" aria-label="提示词分类"></div>
    <div class="search"><div class="query">${icon("search")}<input type="search" id="prompt-query" aria-label="搜索全部提示词" placeholder="搜索全部编号、工具或正文" value="${esc(promptQuery)}"></div>
    <small id="prompt-count"></small></div>
    <div class="prompt-grid"><div class="prompt-list" aria-label="提示词列表"></div><section class="prompt-detail" aria-live="polite"></section></div>`;
  const q = $("#prompt-query"),
    list = $(".prompt-list"),
    bar = $(".prompt-tabs"),
    detail = $(".prompt-detail");
  function choose(row) {
    promptId = row.id;
    list
      .querySelectorAll("button")
      .forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.key === promptId)),
      );
    const changed = row.default != null && row.default !== row.text;
    const routes = Object.entries(row.routes || {})
      .map(([id, pos]) => esc(id) + " → 第 " + pos + " 步")
      .join("　");
    detail.innerHTML = `<div class="prompt-meta"><code>${esc(row.id)}</code><small>${esc(row.section)}${changed ? " · 已修改" : ""}</small></div>
      <div class="head"><h2>${esc(row.name)}</h2><div class="actions"><button id="prompt-copy">复制</button>
      ${token && row.default !== undefined ? '<button class="primary" id="prompt-edit">编辑原文</button>' : ""}</div></div>
      <pre>${esc(row.text)}</pre>
      ${routes ? '<p class="prompt-routes">' + routes + "</p>" : ""}
      <div class="prompt-foot"><span>${esc(row.effect)}</span><span>${row.text.length} 字符</span></div>
      ${changed ? "<details><summary>查看内置原文</summary><pre>" + esc(row.default) + "</pre></details>" : ""}`;
    $("#prompt-copy").onclick = async (e) => {
      try {
        await navigator.clipboard.writeText(row.text);
        e.target.textContent = "已复制";
      } catch {
        error(new Error("浏览器未允许复制，请选中原文复制"));
      }
    };
    if ($("#prompt-edit")) $("#prompt-edit").onclick = () => editPrompt(row);
  }
  function render() {
    const needle = q.value.trim().toLowerCase();
    bar.innerHTML = promptSections
      .map(
        (k, i) =>
          `<button data-section="${i}" class="${!needle && k === promptGroup ? "sel" : ""}">${k}<span>${all.filter((r) => r.section === k).length}</span></button>`,
      )
      .join("");
    const found = all.filter((r) =>
      needle
        ? [r.id, r.name, r.text, r.section]
            .join(" ")
            .toLowerCase()
            .includes(needle)
        : r.section === promptGroup,
    );
    $("#prompt-count").textContent =
      (needle ? "全部分类" : promptGroup) + " · " + found.length + " 条";
    list.innerHTML = found
      .map(
        (row) =>
          `<button data-key="${esc(row.id)}"><small>${esc(row.id)}${row.default != null && row.default !== row.text ? " · 已修改" : ""}</small><strong>${esc(row.name)}</strong></button>`,
      )
      .join("");
    if (!found.length) {
      detail.innerHTML = empty(
        "没有匹配的提示词",
        "试试工具名、规则编号或正文中的词语",
      );
      return;
    }
    choose(found.find((r) => r.id === promptId) || found[0]);
    list
      .querySelector('[aria-pressed="true"]')
      .scrollIntoView({ block: "nearest" });
  }
  bar.onclick = (e) => {
    const b = e.target.closest("[data-section]");
    if (!b) return;
    promptGroup = promptSections[+b.dataset.section];
    promptQuery = q.value = "";
    render();
  };
  list.onclick = (e) => {
    const b = e.target.closest("[data-key]");
    if (b) choose(all.find((r) => r.id === b.dataset.key));
  };
  q.oninput = () => {
    promptQuery = q.value;
    render();
  };
  render();
}
function editPrompt(row) {
  const vars = row.text.match(/\{\w+\}/g) || [];
  panel(
    "编辑原文",
    `<form id="prompt-form"><div class="prompt-meta"><code>${esc(row.id)}</code></div>
     <label>${esc(row.name)}<textarea id="prompt-input" spellcheck="false" required maxlength="12000">${esc(row.text)}</textarea></label>
     <p class="hint">${esc(row.effect)}${vars.length ? " 请保留 " + esc(vars.join(" ")) : ""}${row.routes && Object.keys(row.routes).length ? " 每行一条，保留原编号。" : ""}</p>
     <div class="head"><button type="button" id="prompt-reset" ${row.default == null ? "disabled" : ""}>填入内置原文</button>
     <div class="actions"><button type="button" id="prompt-cancel">取消</button><button id="prompt-save" class="primary" disabled>保存修改</button></div></div></form>`,
  );
  const input = $("#prompt-input"),
    save = $("#prompt-save");
  input.oninput = () => {
    save.disabled = !input.value.trim() || input.value === row.text;
  };
  $("#prompt-reset").onclick = () => {
    input.value = row.default;
    input.oninput();
    input.focus();
  };
  $("#prompt-cancel").onclick = () => dialog.close();
  $("#prompt-form").onsubmit = async (e) => {
    e.preventDefault();
    save.disabled = true;
    const revision = data.revision;
    try {
      const updated = await api(
        "prompts",
        { id: row.id, revision, text: input.value },
        "PUT",
      );
      if (route !== "prompts") return;
      data = updated;
      dialog.close();
      if (
        promptQuery &&
        ![row.id, row.name, input.value, row.section]
          .join(" ")
          .toLowerCase()
          .includes(promptQuery.trim().toLowerCase())
      ) {
        promptQuery = "";
        promptGroup = row.section;
      }
      prompts();
      $("#prompt-count").textContent = "已保存 · " + row.id;
    } catch (err) {
      error(err);
      save.disabled = false;
    }
  };
  input.focus();
}

function templates(summary) {
  main.innerHTML = `<div class="head"><h1>流水线模板</h1>${token ? btn("新增模板", "new", "primary") : ""}</div>
 <p class="hint">按编号升序执行。保存立即生效，仅影响新建和追加的流水线 · ${esc(summary.git_status || "")}</p>
 ${Object.entries(summary.package_errors || {}).map(([k,v]) => `<p>${esc(k)} · ${esc(v)}</p>`).join("")}
 ${table(
   "编号|状态|流水线|节点顺序|操作",
   data.map(
     (t, i) =>
       `<tr><td>${t.code}</td><td>${({enabled:"已启用",disabled:"已停用",development:"开发中"})[t.state] || "已启用"}</td><td><b>${esc(t.name)}</b><small>${esc(t.scope||"")}</small></td><td class="wrap">${esc(t.nodes.map((n) => n.name).join(" → "))}</td><td>${btn(token ? "查看与编辑" : "查看", "edit:" + i)}${token&&summary.version!=="0.7.0"?btn("说明与脚本","source:"+i):""}</td></tr>`,
   ),
 )}`;
}
function products(){
  main.innerHTML='<h1>产品资料库</h1>'+(data.length?data.map(p=>
    '<fieldset><h2><a href="#groups/'+p.id+'">'+esc(p.title)+'</a></h2><small>生效版本 · '+esc(p.revision.slice(0,10))+'</small><p>'+esc(p.source)+'</p>'+
    p.files.map((f,i)=>'<button type="button" data-file="'+p.id+','+i+'">'+(f.type==="text"?"文档":"图片")+" · "+esc(f.name)+'</button>').join('')+
    '<details><summary>变更记录</summary>'+p.changes.map(c=>'<p>'+dates(c.time)+' · '+esc(c.reason)+'</p>').join('')+'</details></fieldset>').join(''):empty('暂无生效资料','首次通过标杆产品了解节点后展示。'));
  main.querySelectorAll('[data-file]').forEach(b=>b.onclick=async()=>{
    const [id,i]=b.dataset.file.split(',').map(Number),f=data.find(p=>p.id===id).files[i];
    try{
      const image=f.type==="image",item=await api("products/"+id+"?name="+encodeURIComponent(f.name),null,null,image);
      panel(f.name,image?'<img style="max-width:100%" src="'+item+'">':'<pre style="white-space:pre-wrap">'+esc(item.text)+'</pre>');
      if(image)dialog.addEventListener("close",()=>URL.revokeObjectURL(item),{once:true});
    }catch(e){error(e)}
  });
}
function scoring(){
  const fields=[];
  function field(obj,key){
    fields.push([obj,key]);
    const v=obj[key];
    return typeof v==="number"?'<input required type="number" value="'+v+'" style="width:90px">':'<textarea required rows="2">'+esc(v)+'</textarea>';
  }
  const target=route;
  main.innerHTML='<h1>'+labels[target]+'</h1><p>五项独立评分 · 单项 ≥ 70 · 平均 ≥ 85</p><form id="score-form"><fieldset '+(token?"":"disabled")+'><label>审核提示词'+field(data,"prompt")+'</label><label>交付要求'+field(data,"delivery")+'</label>'+
    Object.entries(data.rules).map(([k,r])=>'<label class="score-rule"><b>'+esc(k)+'</b>'+field(r,0)+field(r,1)+'</label>').join('')+
    ["game","app"].filter(k=>data[k]).map(k=>'<details><summary>'+(k==="game"?"游戏":"APP")+'文档要求</summary>'+Object.keys(data[k]).map(id=>'<label>'+id+field(data[k],id)+'</label>').join('')+'</details>').join('')+
    (token?'<button class="primary">保存规则</button>':'<p>只读 · 使用打开管理台.cmd 编辑</p>')+'</fieldset></form>';
  $("#score-form").onsubmit=async e=>{
    e.preventDefault();
    e.target.querySelectorAll("input,textarea").forEach((el,i)=>{const [obj,key]=fields[i];obj[key]=el.type==="number"?Number(el.value):el.value});
    try{await api("scoring/"+target,data,"PUT"); e.target.querySelector("button").textContent="已保存"}catch(ex){error(ex)}
  };
}
function settings() {
  main.innerHTML = `<h1>系统设置</h1><form id="settings"><fieldset><h2>独立评审模型</h2>
 <p class="hint">使用兼容 OpenAI 的接口。配置后会将相关用户发言、提交材料和截图发送给指定模型。每次验收独立请求。</p>
 <label>接口根地址<input name="endpoint" type="url" placeholder="http://127.0.0.1:11434/v1" value="${esc(data.endpoint)}"></label>
 <label>上下文窗口（token）<input name="context" type="number" min="16384" max="4000000" value="${data.context||1048576}"></label>
 <label>视觉模型名称<input name="model" value="${esc(data.model)}"></label>
 <label>API Key<input name="key" type="password" autocomplete="new-password" placeholder="${data.has_key ? "已配置，留空保留原值，变更地址需重填" : "本地免密服务可留空"}"></label>
 <div class="row"></div><h2>运行环境</h2>
 <small>DSH 自选工具、提交实操证据。时间按本机时区计算，起止时间相同表示不限时。</small>
 <label>空闲唤醒时间（秒）<input type="number" min="120" max="86400" name="idle" value="${data.idle}"></label>
 <label>禁止申请暂停开始<input type="time" name="quiet_start" required value="${esc(data.quiet_start)}"></label>
 <label>禁止申请暂停结束<input type="time" name="quiet_end" required value="${esc(data.quiet_end)}"></label>
 ${token ? '<button class="primary">保存设置</button>' : '<p class="hint">本机只读浏览 · 修改设置请通过「打开管理台.cmd」进入</p>'}</fieldset></form>`;
  if (!token) {
    $("#settings fieldset").disabled = true;
    return;
  }
  $("#settings").onsubmit = async (e) => {
    e.preventDefault();
    try {
      data = await api(
        "settings",
        Object.fromEntries(new FormData(e.target)),
        "PUT",
      );
      settings();
      $("#settings button").textContent = "已保存";
      setTimeout(() => {
        if ($("#settings button"))
          $("#settings button").textContent = "保存设置";
      }, 1800);
    } catch (e) {
      error(e);
    }
  };
}
async function action(el) {
  const [op, id, i] = el.dataset.do.split(":");
  if (op === "source") {
    const pack=data[+id], prefix="source/"+pack.code+"/";
    const files=[["README.md","流水线说明 · README.md"],...pack.nodes.map((n,j)=>{
      const key=String(j+1).padStart(2,"0")+".py";
      return [key,key+" · "+n.name];
    })];
    panel(pack.code+" · "+pack.name,`<label>维护文件<select id="srcfile">${files.map(([k,v])=>'<option value="'+k+'">'+esc(v)+'</option>').join("")}</select></label>
      <p class="hint">Python 节点以本机用户权限运行。仅保存可信代码，已有任务继续使用原版本。</p>
      <textarea id="srcbody" rows="21" spellcheck="false" style="font:14px/1.6 Consolas,monospace;white-space:pre;tab-size:4"></textarea>
      <button id="srcsave" type="button" class="primary">保存</button> <span id="srcstate" role="status"></span>`);
    const pick=$("#srcfile"),body=$("#srcbody"),save=$("#srcsave"),state=$("#srcstate");
    let file,doc;
    async function load(){
      if(doc&&doc.source!==body.value&&!confirm("放弃当前未保存的修改？")){pick.value=file;return}
      pick.disabled=save.disabled=body.disabled=true;
      try{const src=await api(prefix+pick.value);file=pick.value;doc=src;body.value=doc.source;state.textContent="";body.disabled=save.disabled=false}
      catch(e){state.textContent=e.message;pick.value=file||""}
      finally{pick.disabled=false}
    }
    pick.onchange=load;
    body.oninput=()=>{state.textContent="未保存"};
    save.onclick=async()=>{
      save.disabled=pick.disabled=body.disabled=true;
      try{doc=await api(prefix+file,{source:body.value,sha256:doc.sha256},"PUT");state.textContent="已保存"}
      catch(e){state.textContent=e.message}
      finally{save.disabled=pick.disabled=body.disabled=false}
    };
    return load();
  }
  if (op === "tab") {
    tab = id;
    return data.runs ? detail() : showGroups();
  }
  if (op === "log") {
    let l = (data.logs || data).find((x) => x.log_id === +id);
    panel(kinds[l.kind] + "记录", entry(l));
    return images();
  }
  if (op === "node") {
    const p = data.runs.find((x) => x.id === +id),
      n = p.nodes[i],
      ls = data.logs.filter((x) => x.run === p.id && x.step === +i),
      rejected = rejectedStep(data, p),
      status = stageState(data, p, +i, rejected);
    panel(
      n.name,
      `<p class="hint">${esc(p.name)}　·　第 ${+i + 1} 个节点　${badge(status)}</p>
   ${+i === p.at && rejected > p.at ? `<p>「${esc(p.nodes[rejected].name)}」未通过，已退回本节点。</p>` : ""}
   <h3>任务目标</h3><p>${esc(p.goal)}</p><br><h3>任务要求</h3><p>${esc(n.task)}</p><br><h3>内部规则 · ${n.check}</h3><p>${esc(n.rule)}</p><p class="hint">驳回后返回第 ${n.rollback} 个节点</p>
   <h3>提交记录 · ${ls.length}</h3>${ls.length > 1 && ["prototype", "device", "visual"].includes(n.check) ? '<div class="compare">' + [ls.at(-1), ls[0]].map((item, index) => "<div><small>" + (index ? "最近提交" : "首次提交") + '</small><div class="shots" data-img="' + (item.source || item.folder) + '"></div></div>').join("") + "</div>" : ""}${ls.map(entry).join("")}`,
    );
    return images();
  }
  if (["edit", "new"].includes(op)) {
    const value =
      op === "new"
        ? {
            code: "1600",
            priority: 1600,
            state: "development",
            scope: "",
            name: "新流程",
            nodes: [
              {
                name: "成果核验",
                task: "提交文本文件",
                check: "file",
                pattern: "",
                rule: "核对指定文本",
                rollback: 1,
              },
            ],
          }
        : data[id];
    panel(
      token ? "编辑流水线模板" : "查看流水线模板",
      `<p>routes 按规则编号指定回退节点，从 1 开始，多项命中取最早。无分支时用 rollback，材料错误在本节点重试。state 可填 enabled（启用）、development（开发中）或 disabled（停用）。stage 节点的 materials 定义材料，links 关联规则。程序逻辑由本机节点脚本维护。</p>
   <p class="hint">原型节点可在 steps 中填写 ["click 新增", "expect 保存"]。留空时使用清单中的 journey 路径。两处都为空时只检查首屏。</p>
   <label>模板 JSON<textarea class="code" id="json" ${token ? "" : "readonly"} spellcheck="false">${esc(JSON.stringify(value, null, 2))}</textarea></label>${token ? btn("保存模板", "save:" + value.code + ":" + op, "primary") : ""}`,
    );
    return;
  }
  if (op === "save") {
    const value = JSON.parse($("#json").value);
    if (i === "edit" && value.code !== id) throw Error("原模板编号不可更改");
    if (i === "new" && data.some((t) => t.code === value.code))
      throw Error("该编号已使用");
    await api("templates", value, "PUT");
  } else {
    if (op === "pause" || op === "archive") {
      const title = op === "pause" ? "暂停整个任务组" : "归档这条流水线";
      panel(
        title,
        `<p>${op === "pause" ? "暂停后将停止自动提醒。" : "管理员直接归档将移出任务组，保留记录，不计为验收通过。"}</p><label>操作理由<textarea id="note"></textarea></label>${btn("确认" + title, "confirm:" + op + ":" + (id || 0), "primary")}`,
      );
      return;
    }
    if (op === "resume") await api("groups/" + data.id + "/resume", {});
    else if (op === "confirm")
      await api("groups/" + data.id + "/" + id, {
        run: +i,
        note: $("#note").value,
      });
  }
  dialog.close();
  await load();
}
document.addEventListener("click", async (e) => {
  if (!e.target.closest("#menu")) document.body.classList.remove("open");
  const el = e.target.closest("[data-do]");
  if (!el) return;
  el.disabled = true;
  try {
    await action(el);
  } catch (e) {
    error(e);
  } finally {
    el.disabled = false;
  }
});
async function load(quiet = false) {
  const seq = ++rev;
  const [r, id] = location.hash.slice(1).split("/");
  route = Object.hasOwn(labels, r) ? r : "groups";
  $("nav").innerHTML =
    "<small>工作区</small>" +
    nav("groups") +
    nav("templates") +
    nav("prompts") + nav("products") + nav("study") + nav("compare") +
    "<small>审计</small>" +
    ["verify", "archive", "wake", "feedback", "events"].map(nav).join("") +
    "<small>管理</small>" +
    nav("settings");
  $("#crumb").innerHTML =
    `<a href="#groups">工作区</a><span>/</span>${labels[route]}${id ? "<span>/</span>#" + esc(id) : ""}`;
  try {
    const summary = await api("groups");
    const obj =
      route === "groups"
        ? id
          ? await api("groups/" + Number(id))
          : summary
        : ["study","compare"].includes(route) ? await api("scoring/"+route) : ["products","settings", "templates", "prompts"].includes(route)
          ? await api(route)
          : await api("events" + (route === "events" ? "" : "?kind=" + route));
    if (seq !== rev) return;
    $("#connection").textContent = summary.connected
      ? "DSH 已连接"
      : "等待 DSH 连接";
    $("#connection").className = summary.connected ? "online" : "";
    $("footer small").textContent = "本机服务 · v" + summary.version;
    const key = JSON.stringify(route==="templates"?[obj,summary.git_status,summary.package_errors]:obj);
    if (quiet && key === stamp) return;
    data = obj;
    stamp = key;
    if (route === "groups") id ? detail() : showGroups();
    else if (route === "products") products();
    else if (["study","compare"].includes(route)) scoring();
    else if (route === "templates") templates(summary);
    else if (route === "settings") settings();
    else if (route === "prompts") prompts();
    else main.innerHTML = "<h1>" + labels[route] + "</h1>" + logs(data);
  } catch (e) {
    if (!quiet) {
      main.innerHTML = empty("未能加载数据", esc(e.message));
      error(e);
    }
    $("#connection").textContent = "服务未连接";
    $("#connection").className = "";
  }
}
window.onhashchange = () => {
  tab = "all";
  filter = "";
  dialog.close();
  load();
};
setInterval(() => {
  if (
    !document.hidden &&
    !dialog.open &&
    !["settings","study","compare","products"].includes(route) &&
    route !== "prompts" &&
    !$("#search:focus")
  )
    load(true);
}, 5000);
load();
