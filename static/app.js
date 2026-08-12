// 狀態標籤來自 index.html 注入的 window.STATUS_LABELS（源頭是 db.STATUS_LABELS）。
// 不要在這裡另寫一份中文標籤 —— 網頁和 CLI 對同一個狀態叫不同名字是踩過的坑。
const STATUS_LABELS = window.STATUS_LABELS || {};
const KIND_LABELS = { image: "截圖", video: "影片", frame: "關鍵幀", other: "檔案" };

const $ = (id) => document.getElementById(id);
let currentBugId = null;
let pollTimer = null;
let searchTimer = null;

function show(view) {
  ["list-view", "report-view", "detail-view"].forEach((id) => $(id).classList.toggle("hidden", id !== view));
}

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

function savedName() {
  return localStorage.getItem("bugreport-reporter") || "";
}

function rememberName(name) {
  if (name && name.trim()) localStorage.setItem("bugreport-reporter", name.trim());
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

function statusCell(bug) {
  // open + 已有 AI 留言 ＝ 等你驗收，這是使用者真正的待辦佇列
  const awaiting = bug.status === "open" && bug.has_ai_comment;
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
  if (bug.status === "open" && bug.has_ai_comment) row.className = "needs-review";
  // 走 hash 而不是直接 openDetail：每筆 BUG 因此有固定網址可以貼給同事
  row.onclick = () => { location.hash = String(bug.id); };

  const cells = [
    ["id", `#${bug.id}`],
    ["status", statusCell(bug)],
    ["title-cell", bug.title],
    ["tag", tagCell(bug.tags)],
    ["reporter", bug.reporter],
    ["time", dateText(bug.updated_at)],
    ["num", String(bug.attachment_count)],
    ["num", String(bug.comment_count)],
  ];
  cells.forEach(([cls, content]) => {
    const td = document.createElement("td");
    td.className = cls === "tag" || cls === "status" || cls === "reporter" ? "" : cls;
    if (content instanceof Node) td.appendChild(content);
    else td.textContent = content;
    row.appendChild(td);
  });
  return row;
}

async function loadList() {
  const params = new URLSearchParams();
  [["project", "filter-project"], ["status", "filter-status"], ["q", "filter-q"]].forEach(([key, id]) => {
    if ($(id).value) params.set(key, $(id).value);
  });
  $("list-message").textContent = "載入中…";
  try {
    const bugs = await request(`/api/bugs?${params}`);
    const list = $("bug-list");
    list.replaceChildren(...bugs.map(bugRow));
    const awaiting = bugs.filter((b) => b.status === "open" && b.has_ai_comment).length;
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
    const link = document.createElement("a");
    link.href = attachment.url;
    link.textContent = attachment.filename;
    box.appendChild(link);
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

  const authorLabel = document.createElement("label");
  authorLabel.htmlFor = "detail-author";
  authorLabel.textContent = "操作人";
  const author = document.createElement("input");
  author.id = "detail-author";
  author.placeholder = "你的名字";
  author.value = savedName();

  const msg = document.createElement("span");
  msg.className = "inline-msg";

  select.onchange = async () => {
    const name = author.value.trim();
    if (!name) {
      // 不用 alert：瀏覽器 modal 會卡住整個頁面，訊息就地顯示
      setMessage(msg, "請先填操作人", "error");
      select.value = bug.status;
      author.focus();
      return;
    }
    select.disabled = true;
    try {
      rememberName(name);
      await request(`/api/bugs/${bug.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: select.value, author: name }),
      });
      await openDetail(bug.id);
      await loadList();
    } catch (error) {
      setMessage(msg, `更新失敗：${error.message}`, "error");
      select.value = bug.status;
      select.disabled = false;
    }
  };

  box.append(statusLabel, select, authorLabel, author, msg);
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
    section.appendChild(comment);
  });

  const form = document.createElement("form");
  form.id = "comment-form";
  const author = document.createElement("input");
  author.placeholder = "留言人";
  author.value = savedName();
  const body = document.createElement("textarea");
  body.rows = 3;
  body.placeholder = "新增留言";
  const actions = document.createElement("div");
  actions.className = "form-actions";
  const button = document.createElement("button");
  button.type = "submit";
  button.textContent = "留言";
  const msg = document.createElement("span");
  msg.className = "inline-msg";
  actions.append(button, msg);
  form.append(author, body, actions);

  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!author.value.trim() || !body.value.trim()) {
      setMessage(msg, "留言人和內容都要填", "error");
      return;
    }
    button.disabled = true;
    try {
      rememberName(author.value);
      await request(`/api/bugs/${bug.id}/comments`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ author: author.value, body: body.value }),
      });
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
  meta.textContent = `${bug.project}　|　${bug.reporter} 回報　|　建立 ${dateText(bug.created_at)}`
    + (bug.tags ? `　|　${bug.tags}` : "");
  content.append(meta, statusEditor(bug));

  const body = document.createElement("div");
  body.className = "detail-body detail-section";
  body.textContent = bug.body || "（沒有填寫內容）";
  content.appendChild(body);

  if (bug.attachments.length) {
    const section = document.createElement("div");
    section.className = "detail-section";
    const heading = document.createElement("h3");
    heading.textContent = `附件（${bug.attachments.length}）`;
    const grid = document.createElement("div");
    grid.className = "attachments";
    let frameIndex = 0;
    bug.attachments.forEach((item) => {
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
    renderDetail(bug);
    // failed 是終止狀態，不然轉檔失敗會永久輪詢
    if (!bug.attachments.some((item) => item.state === "processing")) stopPolling();
  } catch (_) { /* 下一輪重試 */ }
}

/* ---------------------------------------------------------------- 綁定 */

$("new-bug").onclick = () => {
  if (location.hash) { history.replaceState(null, "", location.pathname); }
  $("reporter").value = savedName();
  setMessage($("upload-message"), "");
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

// #12 直接開第 12 筆的詳情。網址可分享，重新整理也還在同一筆。
function route() {
  const id = parseInt(location.hash.replace("#", ""), 10);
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

$("filter-project").onchange = loadList;
$("filter-status").onchange = loadList;
$("filter-q").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 250); };

$("report-form").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $("submit-bug");
  const msg = $("upload-message");
  button.disabled = true;
  setMessage(msg, "上傳中，請稍候…");
  try {
    rememberName(form.reporter.value);
    const bug = await request("/api/bugs", { method: "POST", body: new FormData(form) });
    form.reset();
    setMessage(msg, "");
    await loadList();
    location.hash = String(bug.id);   // 送出後直接跳到剛建立的那筆
  } catch (error) {
    setMessage(msg, `回報失敗：${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
};

route();
