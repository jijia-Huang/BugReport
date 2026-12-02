// 狀態標籤來自 index.html 注入的 window.STATUS_LABELS（源頭是 db.STATUS_LABELS）。
// 不要在這裡另寫一份中文標籤 —— 網頁和 CLI 對同一個狀態叫不同名字是踩過的坑。
const STATUS_LABELS = window.STATUS_LABELS || {};
// 分類清單：初值由 index.html 注入，在「專案／分類」頁改動後由 loadCategories() 更新
let CATEGORIES = window.CATEGORIES || [];

// bug.category 可複選，存成 "client,server"
function splitCategories(value) {
  return (value || "").split(",").map((s) => s.trim()).filter(Boolean);
}

function categoryName(value) {
  const keys = splitCategories(value);
  if (!keys.length) return "未分類";
  return keys.map((key) => {
    const found = CATEGORIES.find((c) => c.key === key);
    return found ? found.name : key;
  }).join("、");
}

function sameCategories(a, b) {
  return splitCategories(a).sort().join(",") === splitCategories(b).sort().join(",");
}

// 分類勾選框。getValue() 回傳逗號分隔的 key；分類被刪掉但單子上還有的，也要列出來（不然一存就默默消失）
function fillCategoryPicker(wrap, selected) {
  const chosen = new Set(splitCategories(selected));
  const items = CATEGORIES.map((c) => [c.key, c.name]);
  chosen.forEach((key) => { if (!items.some(([k]) => k === key)) items.push([key, key]); });
  wrap.replaceChildren(...items.map(([key, name]) => {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = key;
    box.checked = chosen.has(key);
    label.append(box, name);
    return label;
  }));
  if (!items.length) {
    const empty = document.createElement("span");
    empty.className = "hint";
    empty.textContent = "（還沒有分類，可在「專案／分類」頁新增）";
    wrap.appendChild(empty);
  }
  wrap.getValue = () => [...wrap.querySelectorAll("input:checked")].map((i) => i.value).join(",");
  return wrap;
}
const KIND_LABELS = {
  image: "截圖", video: "影片", frame: "關鍵幀",
  doc: "文字檔（Claude 讀得懂）", file: "檔案", other: "檔案",
};

function sizeText(bytes) {
  if (!bytes) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function extOf(filename) {
  const dot = filename.lastIndexOf(".");
  return dot > 0 ? filename.slice(dot + 1).toUpperCase() : "檔案";
}

const $ = (id) => document.getElementById(id);
let currentBugId = null;
let pollTimer = null;
let searchTimer = null;

function show(view) {
  ["list-view", "report-view", "projects-view", "detail-view"]
    .forEach((id) => $(id).classList.toggle("hidden", id !== view));
}

/* ---------------------------------------------------------------- 深淺色 */
// 三種狀態：未設定＝跟隨系統、"light"、"dark"。
// 未設定時不要在 <html> 上留 data-theme，CSS 的 prefers-color-scheme 才能生效。
function currentTheme() {
  return localStorage.getItem("bugreport-theme") || "auto";
}

function systemPrefersDark() {
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function applyTheme(theme) {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  const dark = theme === "dark" || (theme === "auto" && systemPrefersDark());
  const button = $("theme-toggle");
  button.textContent = dark ? "☀" : "☾";
  button.title = theme === "auto"
    ? `跟隨系統（目前${dark ? "深色" : "淺色"}），點一下切換`
    : `目前手動${dark ? "深色" : "淺色"}，點一下切換`;
}

$("theme-toggle").onclick = () => {
  // 從 auto 起跳時，第一下切到與現在相反的顏色，符合直覺
  const now = currentTheme();
  const dark = now === "dark" || (now === "auto" && systemPrefersDark());
  const next = dark ? "light" : "dark";
  localStorage.setItem("bugreport-theme", next);
  applyTheme(next);
};

if (window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", () => { if (currentTheme() === "auto") applyTheme("auto"); });
}
applyTheme(currentTheme());

function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

function dateText(value) {
  if (!value) return "";
  return new Date(value).toLocaleString("zh-TW", {
    month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,   // 「下午04:26」佔空間又難掃，用 24 小時制
  });
}

function setMessage(el, text, kind) {
  el.textContent = text;
  el.className = `inline-msg${kind ? " " + kind : ""}`;
}

/* ---------------------------------------------------------------- 身分
   開頭問一次就記住。回報／留言／改狀態都用這個名字，不再逐張表單要人填。
   內網信任環境，這只是「誰做的」的標記，不是驗證。 */

function savedName() {
  return localStorage.getItem("bugreport-reporter") || "";
}

function rememberName(name) {
  if (name && name.trim()) {
    localStorage.setItem("bugreport-reporter", name.trim());
    registerName();
  }
}

// 把名字登記到伺服器（以這台電腦的 IP 為準）。同一台電腦上的 AI 外掛會用它當身分，
// 使用者就不必在外掛裡再填一次名字。失敗不影響網頁本身。
function registerName() {
  const name = savedName();
  if (!name) return;
  fetch("/api/whoami", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  }).catch(() => {});
}

function paintWhoami() {
  const name = savedName();
  const button = $("whoami");
  button.textContent = name || "設定名字";
  button.title = name ? `目前是「${name}」，點一下換人` : "還沒設定名字，點一下設定";
}

function openNameGate() {
  $("name-input").value = savedName();
  setMessage($("name-msg"), "");
  $("name-gate").classList.remove("hidden");
  $("name-input").focus();
  $("name-input").select();
}

function closeNameGate() {
  $("name-gate").classList.add("hidden");
}

$("name-form").onsubmit = (event) => {
  event.preventDefault();
  const name = $("name-input").value.trim();
  if (!name) {
    setMessage($("name-msg"), "還是要有個名字，程式才知道是誰回報的", "error");
    return;
  }
  rememberName(name);
  paintWhoami();
  closeNameGate();
  route();          // 重新畫目前的畫面，讓帶入名字的地方跟著更新
};

$("whoami").onclick = openNameGate;

// 名字不存在時擋下動作並要求先設定。回傳名字或 null。
function needName() {
  const name = savedName();
  if (!name) openNameGate();
  return name || null;
}

async function request(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || `HTTP ${response.status}`);
  }
  return response.json();
}

/* ---------------------------------------------------------------- 清單 */

// 等人驗收的單：AI／程式修完會改成「已修」；舊流程留下的「待修 + 有 claude 留言」也算
function isAwaiting(bug) {
  return bug.status === "fixed" || (bug.status === "open" && bug.has_ai_comment);
}

function statusCell(bug) {
  const awaiting = isAwaiting(bug);
  const span = document.createElement("span");
  span.className = `badge ${awaiting ? "review" : bug.status}`;
  span.textContent = awaiting ? "待驗收" : (STATUS_LABELS[bug.status] || bug.status);
  if (awaiting) span.title = "已經有處理紀錄，等你確認後標記狀態";
  return span;
}

function tagCell(tags) {
  const wrap = document.createElement("div");
  wrap.className = "tags";
  (tags || "").split(",").filter(Boolean).forEach((t) => {
    const chip = document.createElement("span");
    chip.className = "tag";
    chip.textContent = t;
    wrap.appendChild(chip);
  });
  return wrap;
}

function bugRow(bug) {
  const row = document.createElement("tr");
  if (isAwaiting(bug)) row.className = "needs-review";
  // 走 hash 而不是直接 openDetail：每筆 BUG 因此有固定網址可以貼給同事
  row.onclick = () => { location.hash = String(bug.id); };

  const cells = [
    ["id", `#${bug.id}`],
    ["status", statusCell(bug)],
    ["category", categoryName(bug.category)],
    ["title-cell", bug.title],
    ["tag", tagCell(bug.tags)],
    ["reporter", bug.reporter],
    ["assignee", bug.assignee || "—"],
    ["time", dateText(bug.updated_at)],
    ["num", String(bug.attachment_count)],
    ["num", String(bug.comment_count)],
  ];
  cells.forEach(([cls, content]) => {
    const td = document.createElement("td");
    td.className = ["tag", "status", "reporter", "category", "assignee"].includes(cls) ? "" : cls;
    if ((cls === "category" && !bug.category) || (cls === "assignee" && !bug.assignee)) {
      td.className = "muted";
    }
    if (content instanceof Node) td.appendChild(content);
    else td.textContent = content;
    row.appendChild(td);
  });
  return row;
}

async function loadList() {
  const params = new URLSearchParams();
  [["project", "filter-project"], ["category", "filter-category"],
   ["status", "filter-status"], ["q", "filter-q"]].forEach(([key, id]) => {
    if ($(id).value) params.set(key, $(id).value);
  });
  const who = $("filter-assignee").value;
  if (who === "mine") {
    const name = needName();
    if (!name) return;
    params.set("assignee", name);
  } else if (who === "unassigned") {
    params.set("unassigned", "true");
  }
  $("list-message").textContent = "載入中…";
  try {
    const bugs = await request(`/api/bugs?${params}`);
    const list = $("bug-list");
    list.replaceChildren(...bugs.map(bugRow));
    const awaiting = bugs.filter(isAwaiting).length;
    $("list-message").textContent = bugs.length
      ? (awaiting ? `共 ${bugs.length} 筆，其中 ${awaiting} 筆待你驗收` : `共 ${bugs.length} 筆`)
      : "目前沒有符合條件的 BUG";
  } catch (error) {
    $("list-message").textContent = `載入失敗：${error.message}`;
  }
}

/* ---------------------------------------------------------------- 詳情 */

function attachmentView(attachment, frameIndex) {
  const box = document.createElement("div");
  box.className = "attachment";

  if (attachment.state === "processing") {
    box.classList.add("state");
    box.textContent = `轉檔中… ${attachment.filename}`;
    return box;
  }
  if (attachment.state === "failed") {
    box.classList.add("state", "failed");
    box.append("轉檔失敗，原檔仍可下載　");
    const link = document.createElement("a");
    link.href = attachment.url;
    link.textContent = attachment.filename;
    link.download = attachment.filename;
    box.appendChild(link);
    return box;
  }

  if (attachment.kind === "image" || attachment.kind === "frame") {
    const image = document.createElement("img");
    image.src = attachment.url;
    image.alt = attachment.filename;
    image.loading = "lazy";
    box.appendChild(image);
  } else if (attachment.kind === "video") {
    const video = document.createElement("video");
    video.controls = true;
    video.preload = "metadata";
    video.src = attachment.url;
    box.appendChild(video);
  } else {
    // 非媒體檔案：給一張看得懂的卡片（副檔名 + 大小 + 開啟／下載），不要只丟一條裸連結
    const card = document.createElement("a");
    card.className = "file-card";
    card.href = attachment.url;
    card.target = "_blank";
    card.rel = "noopener";
    const badge = document.createElement("span");
    badge.className = "file-ext";
    badge.textContent = extOf(attachment.filename);
    const size = document.createElement("span");
    size.className = "file-size";
    size.textContent = sizeText(attachment.bytes);
    card.append(badge, size);
    box.appendChild(card);
  }

  // 三張抽幀長得很像，不標就分不出哪個是原始影片、哪個是自動抽出來的
  const label = document.createElement("div");
  label.className = "att-label";
  const kind = KIND_LABELS[attachment.kind] || attachment.kind;
  const suffix = attachment.kind === "frame" ? `關鍵幀 ${frameIndex}（影片自動抽出）` : kind;
  label.innerHTML = `<b></b> ｜ <span></span>`;
  label.querySelector("b").textContent = suffix;
  label.querySelector("span").textContent = attachment.filename;
  box.appendChild(label);
  return box;
}

function statusEditor(bug) {
  const box = document.createElement("div");
  box.className = "status-editor";

  const statusLabel = document.createElement("label");
  statusLabel.htmlFor = "detail-status";
  statusLabel.textContent = "狀態";
  const select = document.createElement("select");
  select.id = "detail-status";
  Object.entries(STATUS_LABELS).forEach(([key, text]) => {
    const option = document.createElement("option");
    option.value = key;
    option.textContent = text;
    select.appendChild(option);
  });
  select.value = bug.status;

  // 改下拉不會直接送出，要按確認。滑鼠滾輪滑過 select 在某些瀏覽器就會改值，
  // 沒有這道確認很容易誤觸。
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.textContent = "確認變更";
  confirm.disabled = true;

  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "link-button hidden";
  cancel.textContent = "取消";

  const msg = document.createElement("span");
  msg.className = "inline-msg";

  function refresh() {
    const changed = select.value !== bug.status;
    confirm.disabled = !changed;
    confirm.textContent = changed
      ? `確認改為「${STATUS_LABELS[select.value] || select.value}」`
      : "確認變更";
    cancel.classList.toggle("hidden", !changed);
    setMessage(msg, changed ? "尚未儲存，按確認才會送出" : "");
  }

  select.onchange = refresh;

  cancel.onclick = () => {
    select.value = bug.status;
    refresh();
  };

  confirm.onclick = async () => {
    // 操作人不再讓人填，用開頭記住的名字。沒有的話跳身分詢問。
    const name = needName();
    if (!name) return;
    const target = select.value;
    if (target === bug.status) return;
    confirm.disabled = true;
    select.disabled = true;
    setMessage(msg, "儲存中…");
    try {
      await request(`/api/bugs/${bug.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: target, author: name }),
      });
      await openDetail(bug.id);
      await loadList();
    } catch (error) {
      // 不用 alert：瀏覽器 modal 會卡住整個頁面，訊息就地顯示
      setMessage(msg, `更新失敗：${error.message}`, "error");
      select.disabled = false;
      confirm.disabled = false;
    }
  };

  box.append(statusLabel, select, confirm, cancel, msg);
  return box;
}

// 分類與負責人。改完一樣要按「儲存」，理由同狀態（滾輪滑過 select 會改值）。
// 「我來認領」走 /claim：已經被別人認領時伺服器回 409，不會默默蓋掉。
// 要解開別人卡住的認領，清空負責人欄位再儲存（走 PATCH，不檢查原本是誰）。
function assignEditor(bug) {
  const box = document.createElement("div");
  box.className = "status-editor assign-editor";

  const catLabel = document.createElement("span");
  catLabel.className = "field-title";
  catLabel.textContent = "分類";
  const cat = document.createElement("span");
  cat.id = "detail-category";
  cat.className = "cat-picker";
  fillCategoryPicker(cat, bug.category);

  const whoLabel = document.createElement("label");
  whoLabel.htmlFor = "detail-assignee";
  whoLabel.textContent = "負責人";
  const who = document.createElement("input");
  who.id = "detail-assignee";
  who.placeholder = "（沒人認領）";
  who.maxLength = 40;
  who.value = bug.assignee || "";

  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "儲存";
  save.disabled = true;

  const claimBtn = document.createElement("button");
  claimBtn.type = "button";
  claimBtn.className = "ghost-button";
  claimBtn.textContent = "我來認領";

  const msg = document.createElement("span");
  msg.className = "inline-msg";

  function refresh() {
    const changed = !sameCategories(cat.getValue(), bug.category)
      || who.value.trim() !== (bug.assignee || "");
    save.disabled = !changed;
    setMessage(msg, changed ? "尚未儲存，按儲存才會送出" : "");
    claimBtn.classList.toggle("hidden", bug.assignee === savedName());
  }
  cat.onchange = refresh;
  who.oninput = refresh;
  refresh();

  save.onclick = async () => {
    const name = needName();
    if (!name) return;
    const patch = { author: name };
    if (!sameCategories(cat.getValue(), bug.category)) patch.category = cat.getValue();
    if (who.value.trim() !== (bug.assignee || "")) patch.assignee = who.value.trim();
    save.disabled = true;
    setMessage(msg, "儲存中…");
    try {
      await request(`/api/bugs/${bug.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      await openDetail(bug.id);
      await loadList();
    } catch (error) {
      setMessage(msg, `儲存失敗：${error.message}`, "error");
      save.disabled = false;
    }
  };

  claimBtn.onclick = async () => {
    const name = needName();
    if (!name) return;
    claimBtn.disabled = true;
    try {
      await request(`/api/bugs/${bug.id}/claim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ author: name }),
      });
      await openDetail(bug.id);
      await loadList();
    } catch (error) {
      setMessage(msg, `認領失敗：${error.message}`, "error");
      claimBtn.disabled = false;
    }
  };

  box.append(catLabel, cat, whoLabel, who, save, claimBtn, msg);
  return box;
}

function commentList(bug) {
  const section = document.createElement("div");
  section.className = "detail-section";
  const heading = document.createElement("h3");
  heading.textContent = `留言（${bug.comments.length}）`;
  section.appendChild(heading);

  bug.comments.forEach((item) => {
    const comment = document.createElement("div");
    comment.className = "comment" + (item.author === "claude" ? " ai" : "");
    const meta = document.createElement("div");
    meta.className = "comment-meta";
    const who = document.createElement("span");
    who.className = "who";
    who.textContent = item.author;
    meta.append(who, `　${dateText(item.created_at)}`);
    const body = document.createElement("div");
    body.className = "comment-body";
    body.textContent = item.body;
    comment.append(meta, body);
    const commentAtts = (bug.attachments || []).filter((a) => a.comment_id === item.id);
    if (commentAtts.length) {
      const grid = document.createElement("div");
      grid.className = "attachments";
      let frameIndex = 0;
      commentAtts.forEach((att) => {
        if (att.kind === "frame") frameIndex += 1;
        grid.appendChild(attachmentView(att, frameIndex));
      });
      comment.appendChild(grid);
    }
    section.appendChild(comment);
  });

  const form = document.createElement("form");
  form.id = "comment-form";
  const body = document.createElement("textarea");
  body.rows = 3;
  body.placeholder = `以「${savedName() || "？"}」的身分留言…`;
  const fileLabel = document.createElement("label");
  fileLabel.append("附件");
  const fileInput = document.createElement("input");
  fileInput.type = "file";
  fileInput.multiple = true;
  fileInput.id = "comment-files";
  fileInput.name = "files";
  const hint = document.createElement("span");
  hint.className = "hint";
  hint.innerHTML = "<b>截圖可以直接按 Ctrl+V 貼上</b>";
  fileLabel.append(fileInput, hint);
  const preview = document.createElement("div");
  preview.id = "comment-attach-preview";
  preview.className = "attach-preview";
  fileInput.onchange = () => renderPreview(fileInput, preview);

  const actions = document.createElement("div");
  actions.className = "form-actions";
  const button = document.createElement("button");
  button.type = "submit";
  button.textContent = "留言";
  const msg = document.createElement("span");
  msg.className = "inline-msg";
  actions.append(button, msg);
  form.append(body, fileLabel, preview, actions);

  form.onsubmit = async (event) => {
    event.preventDefault();
    const name = needName();
    if (!name) return;
    const files = filesOf(fileInput);
    if (!body.value.trim() && !files.length) {
      setMessage(msg, "留言內容不能空白", "error");
      return;
    }
    button.disabled = true;
    try {
      const fd = new FormData();
      fd.append("author", name);
      fd.append("body", body.value);
      files.forEach((f) => fd.append("files", f));
      await request(`/api/bugs/${bug.id}/comments`, { method: "POST", body: fd });
      await openDetail(bug.id);
      await loadList();
    } catch (error) {
      setMessage(msg, `留言失敗：${error.message}`, "error");
      button.disabled = false;
    }
  };

  section.appendChild(form);
  return section;
}

function renderDetail(bug) {
  $("detail-title").textContent = `#${bug.id} ${bug.title}`;
  const content = $("detail-content");
  content.replaceChildren();

  const meta = document.createElement("div");
  meta.className = "detail-meta";
  meta.textContent = `${bug.project}　|　${categoryName(bug.category)}　|　${bug.reporter} 回報`
    + `　|　負責人 ${bug.assignee || "（無）"}　|　建立 ${dateText(bug.created_at)}`
    + (bug.tags ? `　|　${bug.tags}` : "");
  content.append(meta, statusEditor(bug), assignEditor(bug));

  const body = document.createElement("div");
  body.className = "detail-body detail-section";
  body.textContent = bug.body || "（沒有填寫內容）";
  content.appendChild(body);

  const bugAtts = (bug.attachments || []).filter((a) => !a.comment_id);
  if (bugAtts.length) {
    const section = document.createElement("div");
    section.className = "detail-section";
    const heading = document.createElement("h3");
    heading.textContent = `附件（${bugAtts.length}）`;
    const grid = document.createElement("div");
    grid.className = "attachments";
    let frameIndex = 0;
    bugAtts.forEach((item) => {
      if (item.kind === "frame") frameIndex += 1;
      grid.appendChild(attachmentView(item, frameIndex));
    });
    section.append(heading, grid);
    content.appendChild(section);
  }

  content.appendChild(commentList(bug));
}

async function openDetail(id) {
  currentBugId = id;
  stopPolling();
  show("detail-view");
  try {
    const bug = await request(`/api/bugs/${id}`);
    if (currentBugId !== id) return;          // 期間又點了別筆就不要蓋掉
    renderDetail(bug);
    if (bug.attachments.some((item) => item.state === "processing")) {
      stopPolling();                          // 確保只有一個 interval 在跑
      pollTimer = setInterval(() => pollDetail(id), 5000);
    }
  } catch (error) {
    $("detail-content").textContent = `載入失敗：${error.message}`;
  }
}

async function pollDetail(id) {
  if (id !== currentBugId) { stopPolling(); return; }
  try {
    const bug = await request(`/api/bugs/${id}`);
    if (id !== currentBugId) return;
    const draft = captureCommentDraft();
    renderDetail(bug);
    restoreCommentDraft(draft);
    // failed 是終止狀態，不然轉檔失敗會永久輪詢
    if (!bug.attachments.some((item) => item.state === "processing")) stopPolling();
  } catch (_) { /* 下一輪重試 */ }
}

function captureCommentDraft() {
  const form = $("comment-form");
  if (!form) return null;
  const textarea = form.querySelector("textarea");
  const input = $("comment-files");
  return {
    text: textarea ? textarea.value : "",
    files: input ? filesOf(input) : [],
  };
}

function restoreCommentDraft(draft) {
  if (!draft) return;
  const form = $("comment-form");
  if (!form) return;
  const textarea = form.querySelector("textarea");
  const input = $("comment-files");
  const preview = $("comment-attach-preview");
  if (textarea) textarea.value = draft.text;
  if (input && preview) setFiles(input, preview, draft.files);
}

/* ---------------------------------------------------------------- 專案管理 */

// 專案改動後兩個下拉都要跟著更新，否則新增完專案要重新整理才選得到
function refreshProjectSelects(projects) {
  const filter = $("filter-project");
  const report = $("report-project");
  const keptFilter = filter.value;
  const keptReport = report.value;

  filter.replaceChildren(new Option("全部專案", ""));
  report.replaceChildren();
  projects.forEach((p) => {
    filter.appendChild(new Option(p.name, p.key));
    report.appendChild(new Option(p.name, p.key));
  });
  // 選到的專案被刪掉時就退回「全部專案」，不要留一個選不到的值
  filter.value = projects.some((p) => p.key === keptFilter) ? keptFilter : "";
  if (projects.some((p) => p.key === keptReport)) report.value = keptReport;
}

function projectRow(project) {
  const row = document.createElement("tr");
  const msg = $("project-message");

  const keyCell = document.createElement("td");
  keyCell.className = "key";
  keyCell.textContent = project.key;

  const field = (value, patchKey, placeholder) => {
    const td = document.createElement("td");
    const input = document.createElement("input");
    input.value = value || "";
    input.placeholder = placeholder;
    // change 只在離開欄位且值真的變了才觸發，比每打一個字就送請求好
    input.onchange = async () => {
      const next = input.value.trim();
      if (patchKey === "name" && !next) {
        setMessage(msg, "名稱不能空白", "error");
        input.value = project.name;
        return;
      }
      try {
        await request(`/api/projects/${encodeURIComponent(project.key)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ [patchKey]: next }),
        });
        project[patchKey] = next;
        setMessage(msg, `已儲存 ${project.key}`, "ok");
        await loadProjects();
      } catch (error) {
        setMessage(msg, `儲存失敗：${error.message}`, "error");
        input.value = project[patchKey] || "";
      }
    };
    td.appendChild(input);
    return td;
  };

  const countCell = document.createElement("td");
  countCell.className = "num";
  countCell.textContent = String(project.bug_count);

  const actionCell = document.createElement("td");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger-button";
  remove.textContent = "刪除";
  if (project.bug_count > 0) {
    remove.disabled = true;
    remove.title = `還有 ${project.bug_count} 筆 BUG 掛在這個專案，不能刪除`;
  }
  remove.onclick = async () => {
    // 不用 confirm()：瀏覽器 modal 會卡住整頁。改成按兩下確認。
    if (remove.dataset.armed !== "1") {
      remove.dataset.armed = "1";
      remove.textContent = "再按一次確認";
      setTimeout(() => {
        if (remove.dataset.armed === "1") { remove.dataset.armed = ""; remove.textContent = "刪除"; }
      }, 4000);
      return;
    }
    remove.disabled = true;
    try {
      await request(`/api/projects/${encodeURIComponent(project.key)}`, { method: "DELETE" });
      setMessage(msg, `已刪除 ${project.key}`, "ok");
      await loadProjects();
    } catch (error) {
      setMessage(msg, `刪除失敗：${error.message}`, "error");
      remove.disabled = false;
      remove.dataset.armed = "";
      remove.textContent = "刪除";
    }
  };
  actionCell.appendChild(remove);

  row.append(keyCell, field(project.name, "name", "顯示名稱"),
             field(project.repo, "repo", "D:/TMD/專案目錄"), countCell, actionCell);
  return row;
}

async function loadProjects() {
  try {
    const projects = await request("/api/projects");
    $("project-list").replaceChildren(...projects.map(projectRow));
    refreshProjectSelects(projects);
  } catch (error) {
    setMessage($("project-message"), `讀取專案失敗：${error.message}`, "error");
  }
}

$("project-form").onsubmit = async (event) => {
  event.preventDefault();
  const msg = $("project-message");
  const key = $("p-key").value.trim().toLowerCase();
  const name = $("p-name").value.trim();
  const repo = $("p-repo").value.trim();
  if (!key || !name) { setMessage(msg, "代號與名稱都要填", "error"); return; }
  try {
    await request("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, name, repo }),
    });
    $("p-key").value = ""; $("p-name").value = ""; $("p-repo").value = "";
    setMessage(msg, `已新增 ${key}`, "ok");
    await loadProjects();
  } catch (error) {
    setMessage(msg, `新增失敗：${error.message}`, "error");
  }
};

$("manage-projects").onclick = () => { location.hash = "projects"; };

/* ---------------------------------------------------------------- 分類管理 */

function refreshCategorySelects() {
  const filter = $("filter-category");
  const report = $("report-category");
  const keptFilter = filter.value;
  const keptReport = report.getValue ? report.getValue() : "";
  filter.replaceChildren(new Option("全部分類", ""), new Option("未分類", "none"));
  CATEGORIES.forEach((c) => filter.appendChild(new Option(c.name, c.key)));
  const valid = (v) => v === "" || v === "none" || CATEGORIES.some((c) => c.key === v);
  filter.value = valid(keptFilter) ? keptFilter : "";
  // 回報表單已勾的保留，但被刪掉的分類不要留著
  const keep = splitCategories(keptReport).filter((k) => CATEGORIES.some((c) => c.key === k));
  fillCategoryPicker(report, keep.join(","));
}

function categoryRow(category) {
  const row = document.createElement("tr");
  const msg = $("category-message");

  const keyCell = document.createElement("td");
  keyCell.className = "key";
  keyCell.textContent = category.key;

  const nameCell = document.createElement("td");
  const input = document.createElement("input");
  input.value = category.name;
  input.onchange = async () => {
    const next = input.value.trim();
    if (!next) {
      setMessage(msg, "名稱不能空白", "error");
      input.value = category.name;
      return;
    }
    try {
      await request(`/api/categories/${encodeURIComponent(category.key)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: next }),
      });
      setMessage(msg, `已儲存 ${category.key}`, "ok");
      await loadCategories();
    } catch (error) {
      setMessage(msg, `儲存失敗：${error.message}`, "error");
      input.value = category.name;
    }
  };
  nameCell.appendChild(input);

  const countCell = document.createElement("td");
  countCell.className = "num";
  countCell.textContent = String(category.bug_count);

  const actionCell = document.createElement("td");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger-button";
  remove.textContent = "刪除";
  if (category.bug_count > 0) {
    remove.disabled = true;
    remove.title = `還有 ${category.bug_count} 筆 BUG 用這個分類，不能刪除`;
  }
  remove.onclick = async () => {
    if (remove.dataset.armed !== "1") {
      remove.dataset.armed = "1";
      remove.textContent = "再按一次確認";
      setTimeout(() => {
        if (remove.dataset.armed === "1") { remove.dataset.armed = ""; remove.textContent = "刪除"; }
      }, 4000);
      return;
    }
    remove.disabled = true;
    try {
      await request(`/api/categories/${encodeURIComponent(category.key)}`, { method: "DELETE" });
      setMessage(msg, `已刪除 ${category.key}`, "ok");
      await loadCategories();
    } catch (error) {
      setMessage(msg, `刪除失敗：${error.message}`, "error");
      remove.disabled = false;
      remove.dataset.armed = "";
      remove.textContent = "刪除";
    }
  };
  actionCell.appendChild(remove);

  row.append(keyCell, nameCell, countCell, actionCell);
  return row;
}

async function loadCategories() {
  try {
    CATEGORIES = await request("/api/categories");
    $("category-list").replaceChildren(...CATEGORIES.map(categoryRow));
    refreshCategorySelects();
  } catch (error) {
    setMessage($("category-message"), `讀取分類失敗：${error.message}`, "error");
  }
}

$("category-form").onsubmit = async (event) => {
  event.preventDefault();
  const msg = $("category-message");
  const key = $("c-key").value.trim().toLowerCase();
  const name = $("c-name").value.trim();
  if (!key || !name) { setMessage(msg, "代號與名稱都要填", "error"); return; }
  try {
    await request("/api/categories", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, name }),
    });
    $("c-key").value = ""; $("c-name").value = "";
    setMessage(msg, `已新增 ${key}`, "ok");
    await loadCategories();
  } catch (error) {
    setMessage(msg, `新增失敗：${error.message}`, "error");
  }
};

/* ---------------------------------------------------------------- 附件：貼上／拖放 */

// 唯一真實來源是 <input type="file"> 的 files。這樣送出的路徑完全不用改
// （FormData(form) 照樣把它撈出來），也不必自己維護一份平行清單。
// input.files 可以用 DataTransfer 產生的 FileList 覆寫，這是把貼上的圖塞進去的辦法。
// 回報表單與留言表單共用，差在傳進來的 input / preview。
function filesOf(input) {
  return [...(input.files || [])];
}

function renderPreview(input, preview) {
  preview.replaceChildren();
  filesOf(input).forEach((file, index) => {
    const item = document.createElement("div");
    item.className = "attach-item";

    if (file.type.startsWith("image/")) {
      const img = document.createElement("img");
      img.src = URL.createObjectURL(file);
      // 預覽用的 blob URL 載入後就可以釋放，不然離開頁面前都佔著記憶體
      img.onload = () => URL.revokeObjectURL(img.src);
      img.alt = file.name;
      item.appendChild(img);
    } else {
      const mark = document.createElement("div");
      mark.className = "video-mark";
      mark.textContent = file.type.startsWith("video/") ? "影片" : extOf(file.name);
      item.appendChild(mark);
    }

    const name = document.createElement("div");
    name.className = "att-name";
    name.textContent = file.name;
    name.title = `${file.name}（${(file.size / 1024).toFixed(0)} KB）`;

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "att-remove";
    remove.textContent = "×";
    remove.title = "移除這個附件";
    remove.onclick = () => setFiles(input, preview, filesOf(input).filter((_, i) => i !== index));

    item.append(name, remove);
    preview.appendChild(item);
  });
}

function setFiles(input, preview, files) {
  const dt = new DataTransfer();
  files.forEach((f) => dt.items.add(f));
  input.files = dt.files;
  renderPreview(input, preview);
}

function addFiles(input, preview, incoming) {
  const usable = [...incoming].filter((f) => f && f.size > 0);
  if (!usable.length) return 0;
  setFiles(input, preview, filesOf(input).concat(usable));
  return usable.length;
}

function setAttachFiles(files) {
  setFiles($("report-files"), $("attach-preview"), files);
}

function addAttachFiles(incoming) {
  return addFiles($("report-files"), $("attach-preview"), incoming);
}

// 貼上的圖瀏覽器一律叫 image.png，多貼幾張就分不出來（後端會變 image_1、image_2）。
// 給它帶時間的名字，附件清單和 Claude 讀到的檔名都比較有意義。
function namedPaste(file, index) {
  const ext = (file.type.split("/")[1] || "png").replace("jpeg", "jpg");
  const t = new Date();
  const stamp = `${String(t.getHours()).padStart(2, "0")}${String(t.getMinutes()).padStart(2, "0")}${String(t.getSeconds()).padStart(2, "0")}`;
  return new File([file], `paste-${stamp}${index ? "-" + index : ""}.${ext}`, { type: file.type });
}

$("report-files").onchange = () => renderPreview($("report-files"), $("attach-preview"));

// Ctrl+V 貼上截圖。回報表單與詳情留言表單都接手。
// 只有真的拿到圖片才 preventDefault，否則會擋掉在 textarea 裡貼文字。
// openDetail 會重建 DOM，所以 file input 要現查，不要閉包抓舊節點。
document.addEventListener("paste", (event) => {
  const inReport = !$("report-view").classList.contains("hidden");
  const inDetail = !$("detail-view").classList.contains("hidden");
  if (!inReport && !inDetail) return;
  const input = inDetail ? $("comment-files") : $("report-files");
  const preview = inDetail ? $("comment-attach-preview") : $("attach-preview");
  if (!input || !preview) return;
  const images = [...(event.clipboardData?.items || [])]
    .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
    .map((item) => item.getAsFile())
    .filter(Boolean)
    .map(namedPaste);
  if (!images.length) return;
  event.preventDefault();
  const n = addFiles(input, preview, images);
  const msg = inReport ? $("upload-message") : document.querySelector("#comment-form .inline-msg");
  if (msg) setMessage(msg, n ? `已貼上 ${n} 張圖片` : "", n ? "ok" : "");
});

// 拖放（和貼上共用同一條路徑）
const reportForm = $("report-form");
["dragenter", "dragover"].forEach((type) => reportForm.addEventListener(type, (event) => {
  if (![...(event.dataTransfer?.types || [])].includes("Files")) return;
  event.preventDefault();
  reportForm.classList.add("drop-active");
}));
["dragleave", "drop"].forEach((type) => reportForm.addEventListener(type, (event) => {
  if (type === "dragleave" && reportForm.contains(event.relatedTarget)) return;
  reportForm.classList.remove("drop-active");
}));
reportForm.addEventListener("drop", (event) => {
  if (!event.dataTransfer?.files?.length) return;
  event.preventDefault();
  const n = addAttachFiles(event.dataTransfer.files);
  setMessage($("upload-message"), n ? `已加入 ${n} 個檔案` : "", n ? "ok" : "");
});

/* ---------------------------------------------------------------- 綁定 */

$("new-bug").onclick = () => {
  if (!needName()) return;   // 不知道是誰就先問，別讓人填完一整張表才發現
  if (location.hash) { history.replaceState(null, "", location.pathname); }
  $("reporter").value = savedName();
  setMessage($("upload-message"), "");
  setAttachFiles([]);        // 清掉上一次留下的附件預覽
  stopPolling();
  currentBugId = null;
  show("report-view");
};

document.querySelectorAll("[data-close]").forEach((button) => {
  button.onclick = () => { backToList(); };
});

function backToList() {
  if (location.hash) location.hash = "";   // hashchange 會接手；沒有 hash 時自己收尾
  else route();
}

// #12 直接開第 12 筆的詳情，#projects 開專案管理。網址可分享，重新整理也還在同一頁。
function route() {
  checkStale();
  const hash = location.hash.replace("#", "");
  if (hash === "projects") {
    stopPolling();
    currentBugId = null;
    setMessage($("project-message"), "");
    setMessage($("category-message"), "");
    show("projects-view");
    loadProjects();
    loadCategories();
    return;
  }
  const id = parseInt(hash, 10);
  if (id > 0) {
    openDetail(id);
  } else {
    stopPolling();
    currentBugId = null;
    show("list-view");
    loadList();
  }
}

window.addEventListener("hashchange", route);

// 改了 .py 卻忘記重啟服務時，症狀是「行為完全沒變」或 API 突然 404，而且毫無提示。
// 每次換頁順手問一下，過期就把橫幅打開。失敗就當沒事，這只是輔助提示。
async function checkStale() {
  try {
    const health = await request("/api/health");
    $("stale-banner").classList.toggle("hidden", !health.stale);
  } catch (_) { /* 服務沒開的話清單本來就會報錯，不用在這裡多說一次 */ }
}

$("filter-project").onchange = loadList;
$("filter-status").onchange = loadList;
$("filter-category").onchange = loadList;
$("filter-assignee").onchange = loadList;
$("filter-q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 250); };

$("report-form").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $("submit-bug");
  const msg = $("upload-message");
  const name = needName();
  if (!name) return;
  form.reporter.value = name;      // hidden 欄位，送出前才確定填的是最新的名字
  $("report-category-value").value = $("report-category").getValue();
  button.disabled = true;
  setMessage(msg, "上傳中，請稍候…");
  try {
    const bug = await request("/api/bugs", { method: "POST", body: new FormData(form) });
    form.reset();
    setAttachFiles([]);               // form.reset() 清掉 input.files，預覽要自己清
    setMessage(msg, "");
    await loadList();
    location.hash = String(bug.id);   // 送出後直接跳到剛建立的那筆
  } catch (error) {
    setMessage(msg, `回報失敗：${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
};

fillCategoryPicker($("report-category"), "");
paintWhoami();
registerName();   // 已經有名字的人（升級前就設過）打開網頁也要登記一次
// 第一次打開（或清過瀏覽器資料）就先問名字，不要等到填完表單才發現
if (!savedName()) openNameGate();
route();
