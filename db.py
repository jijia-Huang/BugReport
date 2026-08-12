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

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
ALLOWED_EXTS = IMAGE_EXTS | VIDEO_EXTS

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
  bug_id   INTEGER NOT NULL REFERENCES bugs(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  kind     TEXT NOT NULL,
  bytes    INTEGER NOT NULL DEFAULT 0,
  state    TEXT NOT NULL DEFAULT 'ready'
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
"""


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
    with _tx(db_path) as conn:
        conn.executescript(SCHEMA)


def load_config() -> dict:
    """讀 config.json；不存在就回預設值（讓工具在沒設定檔時也不會炸）。"""
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"port": 8100, "max_upload_mb": 500, "ffmpeg": "ffmpeg", "projects": []}


def project_keys() -> list:
    return [p["key"] for p in load_config().get("projects", [])]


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


def safe_filename(name: str) -> str:
    """
    只保留 [A-Za-z0-9._-]，其餘轉底線，並砍掉所有路徑成分。
    絕不信任上傳端給的檔名 —— '../../x.png' 必須變成無路徑的安全字串。
    """
    base = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    return base or "file"


def classify(filename: str) -> str:
    """副檔名 -> kind。frame（影片抽幀）由 media.py 明確指定，不從副檔名推。"""
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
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
        return
    sets.append("updated_at=:ts")
    params["ts"] = now()
    with _tx(db_path) as conn:
        cur = conn.execute(f"UPDATE bugs SET {', '.join(sets)} WHERE id=:id", params)
        if cur.rowcount == 0:
            raise NotFound(f"找不到 BUG #{bug_id}")


def add_attachment(bug_id, filename, kind, size_bytes=0, state="ready", db_path=None) -> int:
    with _tx(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO attachments (bug_id,filename,kind,bytes,state) VALUES (?,?,?,?,?)",
            (bug_id, filename, kind, size_bytes, state),
        )
        return cur.lastrowid


def update_attachment(att_id, filename=None, state=None, size_bytes=None, kind=None, db_path=None) -> None:
    sets, params = [], {"id": att_id}
    for col, val in (("filename", filename), ("state", state), ("bytes", size_bytes), ("kind", kind)):
        if val is not None:
            sets.append(f"{col}=:{col}")
            params[col] = val
    if not sets:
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

        # 檔名消毒
        assert safe_filename("../../evil.png") == "evil.png"
        assert safe_filename("我的 截圖.PNG").endswith(".PNG")
        assert "/" not in safe_filename("a/b/c.mp4") and "\\" not in safe_filename(r"a\b.mp4")
        assert safe_filename("") == "file"
        assert safe_filename("...") == "file"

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
        assert classify("a.txt") == "other"
    print("db.py selftest OK")


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        _selftest()
    else:
        init_db()
        print(f"initialized {DB_PATH}")
