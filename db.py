"""
BUG 回報工具 — 資料層（web 與 CLI 的唯一共用契約）

設計約束：
- 只用 stdlib sqlite3，不引入 ORM
- WAL 模式，因為 app.py（web）與 bugcli.py（CLI）會同時開同一個 db 檔
- set_status() 是唯一改狀態的入口，且只有 web 會呼叫。bugcli 沒有對應指令。
"""
import json
import sqlite3
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "bugs.db"
CONFIG_PATH = ROOT / "config.json"

# AI 留言一律用這個 author，--unhandled 靠它判斷哪些 BUG 還沒被 AI 處理過
AI_AUTHOR = "claude"

STATUSES = ("open", "fixed", "verified", "wontfix")
STATUS_LABELS = {
    "open": "待修",
    "fixed": "已修",
    "verified": "已驗收",
    "wontfix": "不修",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}

# 文字／資料類 —— Claude 可以直接 Read。企劃丟 log、封包 dump、設定檔上來時
# 這些是修 bug 最有用的東西，比截圖更精確。
TEXT_EXTS = {
    ".txt", ".md", ".json", ".jsonl", ".csv", ".tsv", ".log", ".xml", ".yaml", ".yml",
    ".ini", ".cfg", ".conf", ".properties", ".env",
    ".lua", ".ts", ".tsx", ".js", ".jsx", ".py", ".cs", ".cpp", ".h", ".java", ".sql",
    ".css", ".scss", ".sh", ".diff", ".patch", ".atlas",
}

# 二進位文件與壓縮檔 —— 存得下、載得回來，但 Claude 讀不了內容
BINARY_DOC_EXTS = {
    ".pdf", ".zip", ".7z", ".rar", ".gz", ".tar",
    ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt",
    ".skel", ".prefab", ".fbx", ".psd", ".wav", ".mp3", ".ogg",
}

# 刻意不放行的三類，別為了方便就加進去：
#   1. 可執行檔／安裝檔／腳本宿主（.exe .msi .bat .cmd .ps1 .vbs .reg .lnk .jar …）
#      —— 伺服器不會執行它們，但下載後雙擊就跑，沒必要用 BUG 附件當散佈途徑。
#   2. .html / .htm / .xhtml / .svg —— 由我們自己的網域送出時會執行 script
#      （SVG 裡可以塞 JS），等於在同源上開一個儲存型 XSS。真的需要的話要先改成
#      強制 Content-Disposition: attachment 再放行，不要只把副檔名加上去。
#   3. 沒有副檔名的檔案 —— 無法判斷型別，也不會有人真的需要。
ALLOWED_EXTS = IMAGE_EXTS | VIDEO_EXTS | TEXT_EXTS | BINARY_DOC_EXTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS bugs (
  id INTEGER PRIMARY KEY,
  project     TEXT NOT NULL,
  title       TEXT NOT NULL,
  body        TEXT NOT NULL DEFAULT '',
  tags        TEXT NOT NULL DEFAULT '',
  reporter    TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'open',
  redmine_issue_id INTEGER,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bugs_status  ON bugs(status);
CREATE INDEX IF NOT EXISTS idx_bugs_project ON bugs(project);

CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY,
  bug_id     INTEGER NOT NULL REFERENCES bugs(id) ON DELETE CASCADE,
  filename   TEXT NOT NULL,
  kind       TEXT NOT NULL,
  bytes      INTEGER NOT NULL DEFAULT 0,
  state      TEXT NOT NULL DEFAULT 'ready',
  comment_id INTEGER REFERENCES comments(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_att_bug ON attachments(bug_id);

CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY,
  bug_id     INTEGER NOT NULL REFERENCES bugs(id) ON DELETE CASCADE,
  author     TEXT NOT NULL,
  body       TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cmt_bug ON comments(bug_id);

-- 專案清單放 DB 而不是 config.json：要能在網頁上新增，而 config.json 同時被
-- web 與 CLI 讀，從網頁寫檔會有 race。config.json 只留 port/ffmpeg/上限。
CREATE TABLE IF NOT EXISTS projects (
  key        TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  repo       TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
"""

# 專案代號會被寫進 bugs.project、被 CLI 當篩選參數、出現在網址裡，所以限英數
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class NotFound(Exception):
    """指定 id 的 BUG 不存在。"""


class BadInput(Exception):
    """呼叫端給了不合法的值（非法 status、空標題、不存在的專案）。"""


# ---------------------------------------------------------------- 連線與設定

def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(db_path=None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def _tx(db_path=None):
    """
    交易 + 關連線。

    注意 `with sqlite3.connect(...)` 只做 commit/rollback，**不會 close**。
    少了這層每次呼叫都漏一個檔案 handle，Windows 上會累積檔案鎖
    （實測症狀：暫存資料夾刪不掉 WinError 32；長跑的 web server 會更慘）。
    所有讀寫都必須走這個 helper，不要直接 `with connect(...)`。
    """
    conn = connect(db_path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db(db_path=None) -> None:
    # 只有正式資料庫才做 config.json 搬遷。傳了 db_path 的呼叫端（測試、腳本）
    # 拿到的是乾淨的空庫，不會被使用者的專案清單污染。
    is_real_db = db_path is None or Path(db_path) == DB_PATH
    with _tx(db_path) as conn:
        conn.executescript(SCHEMA)
        # CREATE TABLE IF NOT EXISTS 對既有表不會加欄。舊庫要靠這步補 comment_id。
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(attachments)")}
        if "comment_id" not in cols:
            conn.execute(
                "ALTER TABLE attachments ADD COLUMN comment_id INTEGER "
                "REFERENCES comments(id) ON DELETE CASCADE"
            )
        # 一次性搬遷：專案本來寫在 config.json，第一次跑到有 projects 表時把它們搬進來，
        # 這樣既有設定不會掉。表裡已經有資料就不再碰 config。
        empty = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        if is_real_db and empty:
            for p in load_config().get("projects", []):
                key = str(p.get("key", "")).strip().lower()
                if not KEY_RE.match(key):
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO projects (key,name,repo,created_at) VALUES (?,?,?,?)",
                    (key, p.get("name") or key, p.get("repo") or "", now()),
                )


def load_config() -> dict:
    """讀 config.json；不存在就回預設值（讓工具在沒設定檔時也不會炸）。"""
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"port": 8100, "max_upload_mb": 500, "ffmpeg": "ffmpeg", "projects": []}


# ---------------------------------------------------------------- 專案

def list_projects(db_path=None) -> list:
    """含 bug_count，讓 UI 能說明「這個專案還有 N 筆 BUG，不能刪」。"""
    with _tx(db_path) as conn:
        rows = conn.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM bugs b WHERE b.project = p.key) AS bug_count"
            " FROM projects p ORDER BY p.name COLLATE NOCASE"
        ).fetchall()
    return [dict(r) for r in rows]


def project_keys(db_path=None) -> list:
    return [p["key"] for p in list_projects(db_path)]


def create_project(key, name, repo="", db_path=None) -> str:
    key = (key or "").strip().lower()
    name = (name or "").strip()
    if not KEY_RE.match(key):
        raise BadInput("專案代號只能用小寫英數、底線與減號，開頭需為英數，最長 32 字")
    if not name:
        raise BadInput("專案名稱不能空白")
    with _tx(db_path) as conn:
        if conn.execute("SELECT 1 FROM projects WHERE key=?", (key,)).fetchone():
            raise BadInput(f"專案代號 {key!r} 已經存在")
        conn.execute(
            "INSERT INTO projects (key,name,repo,created_at) VALUES (?,?,?,?)",
            (key, name, (repo or "").strip(), now()),
        )
    return key


def update_project(key, name=None, repo=None, db_path=None) -> None:
    """只能改名稱與 repo 路徑。key 是 bugs.project 的參照，不給改。"""
    sets, params = [], {"key": key}
    if name is not None:
        if not name.strip():
            raise BadInput("專案名稱不能空白")
        sets.append("name=:name")
        params["name"] = name.strip()
    if repo is not None:
        sets.append("repo=:repo")
        params["repo"] = repo.strip()
    if not sets:
        _require_row("SELECT 1 FROM projects WHERE key=?", (key,),
                     f"找不到專案 {key!r}", db_path)
        return
    with _tx(db_path) as conn:
        cur = conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE key=:key", params)
        if cur.rowcount == 0:
            raise NotFound(f"找不到專案 {key!r}")


def delete_project(key, db_path=None) -> None:
    """還有 BUG 掛在上面就不准刪 —— 否則那些 BUG 會變成孤兒，篩選也選不到。"""
    with _tx(db_path) as conn:
        used = conn.execute("SELECT COUNT(*) FROM bugs WHERE project=?", (key,)).fetchone()[0]
        if used:
            raise BadInput(f"專案還有 {used} 筆 BUG，不能刪除")
        cur = conn.execute("DELETE FROM projects WHERE key=?", (key,))
        if cur.rowcount == 0:
            raise NotFound(f"找不到專案 {key!r}")


# ---------------------------------------------------------------- 輸入正規化

def normalize_tags(raw) -> str:
    """'UI, 數值 ,,音效' -> 'UI,數值,音效'。逗號分隔字串存法，見計畫的 ponytail 註記。"""
    if not raw:
        return ""
    parts = raw.split(",") if isinstance(raw, str) else list(raw)
    seen, out = set(), []
    for p in parts:
        t = p.strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return ",".join(out)


# Windows 的保留裝置名。叫 CON.png 的檔案在 Windows 上會出事，前面加底線避開。
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str) -> str:
    """
    砍掉所有路徑成分，移除控制字元與 Windows 不允許的字元，但**保留中文**。

    原本是 [A-Za-z0-9._-] 白名單，結果實際使用時「螢幕擷取畫面 2026-08-12 192428.png」
    整段變成「_______2026-08-12_192428.png」——檔名完全看不出是什麼。改成只擋真正
    危險的字元。絕不信任上傳端給的檔名：'../../x.png' 必須變成無路徑的安全字串。
    """
    base = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", base)
    base = base.replace("‮", "_")          # RTL override：會讓檔名在檔案總管裡顯示成反向
    base = base.strip().strip(".").strip()      # 前後空白與點（Windows 會吃掉，造成紀錄與實際檔名不一致）
    if not base:
        return "file"
    if base.rsplit(".", 1)[0].upper() in _WIN_RESERVED:
        base = "_" + base
    return base[:150]


def classify(filename: str) -> str:
    """
    副檔名 -> kind：image / video / doc（文字類，Claude 可 Read）/ file（二進位）/ other。
    frame（影片抽幀）由 media.py 明確指定，不從副檔名推。
    """
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in TEXT_EXTS:
        return "doc"
    if ext in BINARY_DOC_EXTS:
        return "file"
    return "other"


# ---------------------------------------------------------------- 讀

def _row_sql(where: str) -> str:
    return f"""
      SELECT b.*,
        (SELECT COUNT(*) FROM comments   c WHERE c.bug_id = b.id) AS comment_count,
        (SELECT COUNT(*) FROM attachments a WHERE a.bug_id = b.id) AS attachment_count,
        EXISTS(SELECT 1 FROM comments c
               WHERE c.bug_id = b.id AND c.author = :ai_author) AS has_ai_comment
      FROM bugs b
      {where}
      ORDER BY b.id DESC
    """


def list_bugs(project=None, status=None, tag=None, q=None, unhandled=False, db_path=None) -> list:
    """
    status=None 代表不過濾（等同 CLI 的 --status all）。
    unhandled=True 代表 status='open' 且沒有任何 AI 留言 —— AI 的待處理佇列。
    """
    where, params = [], {"ai_author": AI_AUTHOR}
    if project:
        where.append("b.project = :project")
        params["project"] = project
    if status:
        if status not in STATUSES:
            raise BadInput(f"未知狀態 {status!r}，合法值：{', '.join(STATUSES)}")
        where.append("b.status = :status")
        params["status"] = status
    if tag:
        where.append("(',' || b.tags || ',') LIKE :tag")
        params["tag"] = f"%,{tag},%"
    if q:
        where.append("(b.title LIKE :q OR b.body LIKE :q)")
        params["q"] = f"%{q}%"
    if unhandled:
        where.append("b.status = 'open'")
        where.append(
            "NOT EXISTS(SELECT 1 FROM comments c "
            "WHERE c.bug_id = b.id AND c.author = :ai_author)"
        )
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with _tx(db_path) as conn:
        rows = conn.execute(_row_sql(clause), params).fetchall()
    return [dict(r) for r in rows]


def get_bug(bug_id: int, db_path=None) -> dict:
    with _tx(db_path) as conn:
        row = conn.execute(
            _row_sql("WHERE b.id = :id"), {"id": bug_id, "ai_author": AI_AUTHOR}
        ).fetchone()
        if row is None:
            raise NotFound(f"找不到 BUG #{bug_id}")
        bug = dict(row)
        bug["attachments"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM attachments WHERE bug_id=? ORDER BY id", (bug_id,)
            )
        ]
        bug["comments"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM comments WHERE bug_id=? ORDER BY id", (bug_id,)
            )
        ]
    return bug


def _require_row(conn_sql: str, args: tuple, missing: str, db_path=None) -> None:
    """給「沒有欄位要更新」的路徑用：確認目標存在，不存在就拋 NotFound。"""
    with _tx(db_path) as conn:
        if conn.execute(conn_sql, args).fetchone() is None:
            raise NotFound(missing)


def attachment_path(bug_id: int, filename: str) -> Path:
    """附件的絕對路徑。CLI 的 --json 靠這個給 Claude 可直接 Read 的路徑。"""
    return UPLOAD_DIR / str(bug_id) / filename


# ---------------------------------------------------------------- 寫

def create_bug(project, title, reporter, body="", tags="", db_path=None) -> int:
    title = (title or "").strip()
    reporter = (reporter or "").strip()
    project = (project or "").strip()
    if not title:
        raise BadInput("標題不能空白")
    if not reporter:
        raise BadInput("回報人不能空白")
    if not project:
        raise BadInput("專案不能空白")
    # 「project 必須在 config 的專案清單內」這條在 app.py 驗（trust boundary 在 HTTP 層），
    # 不在這裡驗，否則自檢就得綁死 config.json 的內容。
    ts = now()
    with _tx(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO bugs (project,title,body,tags,reporter,status,created_at,updated_at)"
            " VALUES (?,?,?,?,?,'open',?,?)",
            (project, title, body or "", normalize_tags(tags), reporter, ts, ts),
        )
        return cur.lastrowid


def add_comment(bug_id, author, body, db_path=None) -> int:
    author = (author or "").strip()
    body = (body or "").strip()
    if not author:
        raise BadInput("留言者不能空白")
    if not body:
        raise BadInput("留言內容不能空白")
    with _tx(db_path) as conn:
        if conn.execute("SELECT 1 FROM bugs WHERE id=?", (bug_id,)).fetchone() is None:
            raise NotFound(f"找不到 BUG #{bug_id}")
        cur = conn.execute(
            "INSERT INTO comments (bug_id,author,body,created_at) VALUES (?,?,?,?)",
            (bug_id, author, body, now()),
        )
        conn.execute("UPDATE bugs SET updated_at=? WHERE id=?", (now(), bug_id))
        return cur.lastrowid


def set_status(bug_id, status, author, note=None, db_path=None) -> dict:
    """
    改狀態並自動留一筆歷程留言。**只有 web 的 PATCH 會呼叫這個函式**；
    bugcli 刻意不提供對應指令，狀態必須人工在網頁確認。
    """
    if status not in STATUSES:
        raise BadInput(f"未知狀態 {status!r}，合法值：{', '.join(STATUSES)}")
    author = (author or "").strip()
    if not author:
        raise BadInput("操作者不能空白")
    with _tx(db_path) as conn:
        row = conn.execute("SELECT status FROM bugs WHERE id=?", (bug_id,)).fetchone()
        if row is None:
            raise NotFound(f"找不到 BUG #{bug_id}")
        old = row["status"]
        if old == status:
            return {"id": bug_id, "status": status, "changed": False}
        ts = now()
        conn.execute("UPDATE bugs SET status=?, updated_at=? WHERE id=?", (status, ts, bug_id))
        history = f"狀態：{STATUS_LABELS[old]} → {STATUS_LABELS[status]}"
        if note and note.strip():
            history += f"\n{note.strip()}"
        conn.execute(
            "INSERT INTO comments (bug_id,author,body,created_at) VALUES (?,?,?,?)",
            (bug_id, author, history, ts),
        )
    return {"id": bug_id, "status": status, "changed": True, "previous": old}


def update_bug(bug_id, title=None, body=None, tags=None, db_path=None) -> None:
    """編輯欄位。狀態不走這裡，狀態只走 set_status。"""
    sets, params = [], {"id": bug_id}
    if title is not None:
        if not title.strip():
            raise BadInput("標題不能空白")
        sets.append("title=:title")
        params["title"] = title.strip()
    if body is not None:
        sets.append("body=:body")
        params["body"] = body
    if tags is not None:
        sets.append("tags=:tags")
        params["tags"] = normalize_tags(tags)
    if not sets:
        # 沒有要改的欄位也不能靜默成功 —— 契約說不存在就拋 NotFound，
        # 否則打錯 id 的呼叫端會以為改成功了。
        _require_row("SELECT 1 FROM bugs WHERE id=?", (bug_id,),
                     f"找不到 BUG #{bug_id}", db_path)
        return
    sets.append("updated_at=:ts")
    params["ts"] = now()
    with _tx(db_path) as conn:
        cur = conn.execute(f"UPDATE bugs SET {', '.join(sets)} WHERE id=:id", params)
        if cur.rowcount == 0:
            raise NotFound(f"找不到 BUG #{bug_id}")


def add_attachment(bug_id, filename, kind, size_bytes=0, state="ready",
                   comment_id=None, db_path=None) -> int:
    with _tx(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO attachments (bug_id,filename,kind,bytes,state,comment_id)"
            " VALUES (?,?,?,?,?,?)",
            (bug_id, filename, kind, size_bytes, state, comment_id),
        )
        return cur.lastrowid


def update_attachment(att_id, filename=None, state=None, size_bytes=None, kind=None, db_path=None) -> None:
    sets, params = [], {"id": att_id}
    for col, val in (("filename", filename), ("state", state), ("bytes", size_bytes), ("kind", kind)):
        if val is not None:
            sets.append(f"{col}=:{col}")
            params[col] = val
    if not sets:
        _require_row("SELECT 1 FROM attachments WHERE id=?", (att_id,),
                     f"找不到附件 #{att_id}", db_path)
        return
    with _tx(db_path) as conn:
        cur = conn.execute(f"UPDATE attachments SET {', '.join(sets)} WHERE id=:id", params)
        # 背景轉檔完成／失敗都靠這裡回寫 state。id 不存在時不能靜默成功，
        # 否則附件會永遠卡在 processing 而沒人知道為什麼。
        if cur.rowcount == 0:
            raise NotFound(f"找不到附件 #{att_id}")


# ---------------------------------------------------------------- 自檢
# 刻意藏在 --selftest 旗標後面，不放在任何啟動路徑上。

def _selftest() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        init_db(p)

        bug = create_bug("g1", " 輪盤跳電 ", "小王", body="轉三次就黑畫面",
                         tags="UI, 數值 ,,UI", db_path=p)
        assert bug == 1
        got = get_bug(bug, db_path=p)
        assert got["title"] == "輪盤跳電", got["title"]
        assert got["tags"] == "UI,數值", got["tags"]          # 去空白、去重、保序
        assert got["status"] == "open"
        assert got["has_ai_comment"] == 0

        # 篩選
        assert len(list_bugs(status="open", db_path=p)) == 1
        assert len(list_bugs(status="fixed", db_path=p)) == 0
        assert len(list_bugs(tag="UI", db_path=p)) == 1
        assert len(list_bugs(tag="U", db_path=p)) == 0        # 標籤要整段比對，不是 substring
        assert len(list_bugs(q="黑畫面", db_path=p)) == 1
        assert len(list_bugs(project="nope", db_path=p)) == 0

        # unhandled：AI 留言前後的差別，就是 CLI --unhandled 的核心行為
        assert [b["id"] for b in list_bugs(unhandled=True, db_path=p)] == [1]
        add_comment(bug, AI_AUTHOR, "改了 SlotView.ts:120", db_path=p)
        assert list_bugs(unhandled=True, db_path=p) == []
        assert list_bugs(status="open", db_path=p)[0]["has_ai_comment"] == 1  # 仍在待驗收佇列

        # 狀態流轉 + 自動歷程留言
        r = set_status(bug, "fixed", "小王", note="驗過了", db_path=p)
        assert r["changed"] is True and r["previous"] == "open"
        bodies = [c["body"] for c in get_bug(bug, db_path=p)["comments"]]
        assert any("待修 → 已修" in b for b in bodies), bodies
        assert set_status(bug, "fixed", "小王", db_path=p)["changed"] is False  # 同狀態不重複留言

        # 檔名消毒：路徑穿越一定要擋掉，但中文要留著
        assert safe_filename("../../evil.png") == "evil.png"
        assert safe_filename(r"..\..\evil.png") == "evil.png"
        assert safe_filename("/etc/passwd") == "passwd"
        assert "/" not in safe_filename("a/b/c.mp4") and "\\" not in safe_filename(r"a\b.mp4")
        assert safe_filename("") == "file"
        assert safe_filename("...") == "file"
        assert safe_filename("   ") == "file"
        # 中文要原封不動保留 —— 舊版白名單會把它變成一串底線
        assert safe_filename("螢幕擷取畫面 2026-08-12 192428.png") == "螢幕擷取畫面 2026-08-12 192428.png"
        assert safe_filename("我的 截圖.PNG") == "我的 截圖.PNG"
        # 危險字元與 Windows 保留名
        assert safe_filename('a<b>c:"d|e?f*.png') == "a_b_c__d_e_f_.png"
        assert safe_filename("a\x00b.png") == "a_b.png"
        assert safe_filename("CON.png") == "_CON.png"
        assert safe_filename("nul") == "_nul"
        assert safe_filename("con.txt.png") == "con.txt.png"   # 只有 stem 是保留字才算
        assert safe_filename("x" * 300).__len__() == 150
        assert safe_filename("  空白.png  ") == "空白.png"

        # 不合法輸入
        for bad in (lambda: create_bug("g1", "  ", "小王", db_path=p),
                    lambda: create_bug("g1", "t", "", db_path=p),
                    lambda: set_status(bug, "done", "小王", db_path=p),
                    lambda: list_bugs(status="done", db_path=p),
                    lambda: add_comment(bug, AI_AUTHOR, "   ", db_path=p)):
            try:
                bad()
            except BadInput:
                pass
            else:
                raise AssertionError("應該要拒絕的輸入卻通過了")
        try:
            get_bug(999, db_path=p)
        except NotFound:
            pass
        else:
            raise AssertionError("不存在的 id 應該拋 NotFound")

        assert classify("a.PNG") == "image" and classify("a.mp4") == "video"
        assert classify("a.txt") == "doc" and classify("packet.json") == "doc"
        assert classify("game.log") == "doc" and classify("SpinAck.lua") == "doc"
        assert classify("spec.pdf") == "file" and classify("assets.zip") == "file"
        assert classify("weird.xyz") == "other"

        # 舊庫沒有 comment_id 時，init_db 必須 ALTER 補上
        old = Path(tmp) / "old.db"
        _conn = sqlite3.connect(old)
        _conn.executescript(
            "CREATE TABLE bugs (id INTEGER PRIMARY KEY, project TEXT, title TEXT, body TEXT,"
            " tags TEXT, reporter TEXT, status TEXT, redmine_issue_id INTEGER,"
            " created_at TEXT, updated_at TEXT);"
            "CREATE TABLE comments (id INTEGER PRIMARY KEY, bug_id INTEGER, author TEXT,"
            " body TEXT, created_at TEXT);"
            "CREATE TABLE attachments (id INTEGER PRIMARY KEY, bug_id INTEGER, filename TEXT,"
            " kind TEXT, bytes INTEGER, state TEXT);"
            "CREATE TABLE projects (key TEXT PRIMARY KEY, name TEXT, repo TEXT, created_at TEXT);"
        )
        _conn.close()
        init_db(old)
        with _tx(old) as conn:
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(attachments)")}
        assert "comment_id" in cols, cols

        # 留言附件：comment_id 掛在同一張 attachments 表，沒帶的維持 NULL
        cid = add_comment(bug, "小王", "配圖說明", db_path=p)
        aid = add_attachment(bug, "shot.png", "image", comment_id=cid, db_path=p)
        got_att = next(a for a in get_bug(bug, db_path=p)["attachments"] if a["id"] == aid)
        assert got_att["comment_id"] == cid, got_att
        aid_bug = add_attachment(bug, "bug.png", "image", db_path=p)
        got_bug_att = next(a for a in get_bug(bug, db_path=p)["attachments"] if a["id"] == aid_bug)
        assert got_bug_att["comment_id"] is None, got_bug_att

        # 這幾類刻意不放行，改動白名單時這幾條會擋住手滑
        for banned in ("a.exe", "a.bat", "a.ps1", "a.msi", "a.vbs", "a.reg", "a.lnk", "a.jar",
                       "a.html", "a.htm", "a.svg", "a.xhtml", "noext"):
            assert Path(banned).suffix.lower() not in ALLOWED_EXTS, f"{banned} 不該被放行"

        # ---- 專案 CRUD ----
        create_project("aladdin2", " Aladdin 2 ", "D:/TMD/Aladdin2", db_path=p)
        create_project("boxer2", "Boxer 2", db_path=p)
        names = [x["name"] for x in list_projects(db_path=p)]
        assert names == ["Aladdin 2", "Boxer 2"], names       # 去空白、依名稱排序
        assert set(project_keys(db_path=p)) == {"aladdin2", "boxer2"}
        assert all(x["bug_count"] == 0 for x in list_projects(db_path=p))

        update_project("boxer2", name="Boxer II", repo="D:/TMD/Boxer2", db_path=p)
        got_p = [x for x in list_projects(db_path=p) if x["key"] == "boxer2"][0]
        assert got_p["name"] == "Boxer II" and got_p["repo"] == "D:/TMD/Boxer2"

        # 有 BUG 掛著就不准刪
        create_bug("boxer2", "掛在 boxer2 的 bug", "小王", db_path=p)
        assert [x for x in list_projects(db_path=p) if x["key"] == "boxer2"][0]["bug_count"] == 1
        for bad in (lambda: delete_project("boxer2", db_path=p),          # 還有 BUG
                    lambda: create_project("aladdin2", "重複", db_path=p),  # key 重複
                    lambda: create_project("Bad Key", "大寫與空白", db_path=p),
                    lambda: create_project("-dash", "開頭不是英數", db_path=p),
                    lambda: create_project("ok", "  ", db_path=p)):       # 名稱空白
            try:
                bad()
            except BadInput:
                pass
            else:
                raise AssertionError("應該要拒絕的專案操作卻通過了")
        # 不存在就要拋 NotFound —— 連「沒有欄位要改」的空呼叫也不能靜默成功，
        # 否則打錯 key 的呼叫端會以為改成功了（Codex 在 code review 抓到的）
        for missing_call in (lambda: update_project("nope", name="x", db_path=p),
                             lambda: update_project("nope", db_path=p),
                             lambda: update_bug(9999, db_path=p),
                             lambda: update_attachment(9999, db_path=p)):
            try:
                missing_call()
            except NotFound:
                pass
            else:
                raise AssertionError("目標不存在時應該拋 NotFound")
        # 存在但沒欄位要改：安靜成功，不該拋
        update_project("boxer2", db_path=p)

        # 沒 BUG 的可以刪
        delete_project("aladdin2", db_path=p)
        assert project_keys(db_path=p) == ["boxer2"]
    print("db.py selftest OK")


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        _selftest()
    else:
        init_db()
        print(f"initialized {DB_PATH}")
