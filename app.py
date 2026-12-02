from datetime import datetime
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote
import logging
import time

from fastapi import BackgroundTasks, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import db
import media


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    force=True,
)
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="BUG 回報工具")
templates = Jinja2Templates(directory=str(ROOT / "templates"))

# 改了 .py 卻忘記重啟，症狀是「行為完全沒變」或「API 回 404」，而且沒有任何提示。
# 記下啟動時各 .py 的最新修改時間，之後拿來跟磁碟上比對，過期就在畫面上示警。
# （不用 uvicorn --reload：實測它會說重啟了卻沒真的換 worker，反而更難查。）
def _newest_py_mtime() -> float:
    return max((f.stat().st_mtime for f in ROOT.glob("*.py")), default=0.0)


CODE_MTIME_AT_START = _newest_py_mtime()
STARTED_AT = time.time()


class DynamicUploadFiles(StaticFiles):
    async def __call__(self, scope, receive, send):
        self.directory = Path(db.UPLOAD_DIR)
        return await super().__call__(scope, receive, send)


Path(db.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
class NoCacheStaticFiles(StaticFiles):
    """網頁的 JS/CSS 每次都向伺服器確認有沒有新版（沒變只回 304，很便宜）。
    否則瀏覽器可能沿用舊的 app.js，伺服器更新後新功能（例如登記名字給 AI 外掛）不會生效。"""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", NoCacheStaticFiles(directory=str(ROOT / "static")), name="static")
app.mount(
    "/files",
    DynamicUploadFiles(directory=str(db.UPLOAD_DIR), check_dir=False),
    name="files",
)


class BugPatch(BaseModel):
    status: Optional[str] = None
    author: str
    note: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    tags: Optional[str] = None
    category: Optional[str] = None   # 可複選，逗號分隔；"" = 改回未分類
    assignee: Optional[str] = None   # 人工指派／清除（"" = 清掉），不檢查原本是誰


class ClaimRequest(BaseModel):
    author: str
    force: bool = False


class CategoryCreate(BaseModel):
    key: str
    name: str


class CategoryPatch(BaseModel):
    name: Optional[str] = None


class ProjectCreate(BaseModel):
    key: str
    name: str
    repo: str = ''


class ProjectPatch(BaseModel):
    name: Optional[str] = None
    repo: Optional[str] = None


@app.on_event("startup")
async def startup() -> None:
    Path(db.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    db.init_db()


@app.exception_handler(db.BadInput)
async def bad_input_handler(request: Request, exc: db.BadInput):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(db.NotFound)
async def not_found_handler(request: Request, exc: db.NotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(db.Conflict)
async def conflict_handler(request: Request, exc: db.Conflict):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(media.UploadTooLarge)
async def upload_too_large_handler(request: Request, exc: media.UploadTooLarge):
    return JSONResponse(status_code=413, content={"detail": "附件超過大小限制"})


def _check_project(project: Optional[str]) -> None:
    if project and project not in db.project_keys():
        raise ValueError(f"無效專案：{project}")


def _check_category(category: Optional[str], allow_none: bool = False) -> None:
    """
    寫入時 category 可複選（逗號分隔），每一個都要在分類清單內；空字串＝未分類。
    allow_none：篩選時只吃單一 key，另外接受 CATEGORY_NONE 表示「未分類」。
    """
    if not category:
        return
    if allow_none:
        if category != db.CATEGORY_NONE and category not in db.category_keys():
            raise ValueError(f"無效分類：{category}")
        return
    valid = set(db.category_keys())
    bad = [c for c in db.split_categories(category) if c not in valid]
    if bad:
        raise ValueError(f"無效分類：{', '.join(bad)}")


def _bug_with_urls(bug: dict) -> dict:
    for attachment in bug.get("attachments", []):
        attachment["url"] = f"/files/{bug['id']}/{quote(attachment['filename'], safe='')}"
    return bug


def _get_project(key: str) -> dict:
    project = next((p for p in db.list_projects() if p['key'] == key), None)
    if project is None:
        raise db.NotFound(f'找不到專案 {key!r}')
    return project


def _validate_uploads(files: List[UploadFile]) -> None:
    for upload in files:
        filename = db.safe_filename(upload.filename or "")
        if Path(filename).suffix.lower() not in db.ALLOWED_EXTS:
            raise ValueError(f"不支援的附件格式：{upload.filename}")


def _bad_value(error: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    # statuses 一定要從 db.STATUS_LABELS 出去，不要在前端另寫一份中文標籤。
    # 同一個工具裡「已驗收」被寫成「已驗證」是 RedmineUpdate 已經踩過的坑
    # （那邊有三份互相矛盾的狀態清單），這裡靠單一來源避免。
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "projects": db.list_projects(),
            "categories": db.list_categories(),
            "statuses": db.STATUS_LABELS,
        },
    )


class WhoAmI(BaseModel):
    name: str


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


@app.post("/api/whoami")
async def register_whoami(request: Request, body: WhoAmI):
    """網頁打開時登記「這台電腦用的名字」。同一台電腦上的 AI 外掛靠 GET 查回來，不必再填一次。"""
    db.remember_client(_client_ip(request), body.name)
    return {"ip": _client_ip(request), "name": body.name.strip()}


@app.get("/api/whoami")
async def get_whoami(request: Request):
    ip = _client_ip(request)
    found = db.client_name(ip)
    return {"ip": ip, "name": found["name"] if found else "", "updated_at": found and found["updated_at"]}


@app.get("/api/health")
async def health():
    """stale=true 代表磁碟上的 .py 比這個行程載入的新 —— 該重啟服務了。"""
    return {
        "stale": _newest_py_mtime() > CODE_MTIME_AT_START + 1,   # 1 秒容差，避開檔案系統的時間精度誤差
        "started_at": datetime.fromtimestamp(STARTED_AT).isoformat(timespec="seconds"),
    }


@app.get('/api/projects')
async def list_projects():
    return db.list_projects()


@app.post('/api/projects', status_code=201)
async def create_project(project: ProjectCreate):
    key = db.create_project(project.key, project.name, project.repo)
    return _get_project(key)


@app.patch('/api/projects/{key}')
async def patch_project(key: str, patch: ProjectPatch):
    db.update_project(key, **patch.model_dump(exclude_unset=True))
    return _get_project(key)


@app.delete('/api/projects/{key}')
async def delete_project(key: str):
    db.delete_project(key)
    return {'deleted': key}


@app.get('/api/categories')
async def list_categories():
    return db.list_categories()


@app.post('/api/categories', status_code=201)
async def create_category(category: CategoryCreate):
    key = db.create_category(category.key, category.name)
    return _get_category(key)


@app.patch('/api/categories/{key}')
async def patch_category(key: str, patch: CategoryPatch):
    db.update_category(key, **patch.model_dump(exclude_unset=True))
    return _get_category(key)


@app.delete('/api/categories/{key}')
async def delete_category(key: str):
    db.delete_category(key)
    return {'deleted': key}


def _get_category(key: str) -> dict:
    category = next((c for c in db.list_categories() if c['key'] == key), None)
    if category is None:
        raise db.NotFound(f'找不到分類 {key!r}')
    return category


@app.get("/api/bugs")
async def list_bugs(
    project: Optional[str] = None,
    status: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
    unhandled: bool = False,
    category: Optional[str] = None,
    assignee: Optional[str] = None,
    unassigned: bool = False,
    reporter: Optional[str] = None,
    me: Optional[str] = None,
):
    """
    category=none 篩未分類。unhandled 是 me 的待處理佇列（open、沒被別人認領、me 還沒碰過），
    多人協作時一定要帶 me，否則會用預設的 claude 身分判斷。
    """
    # CLI 用 --status all 表示不篩選，API 也接受同一個詞，否則照 CLI 習慣打 API 會拿到 400。
    # db 層只認四個合法狀態，"全部" 的表達方式是不傳。
    if status == "all":
        status = None
    try:
        _check_project(project)
        _check_category(category, allow_none=True)
        return db.list_bugs(project, status, tag, q, unhandled, category=category,
                            assignee=assignee, unassigned=unassigned,
                            reporter=reporter, me=me)
    except ValueError as error:
        return _bad_value(error)


@app.get("/api/bugs/{bug_id}")
async def get_bug(bug_id: int):
    return _bug_with_urls(db.get_bug(bug_id))


@app.post("/api/bugs", status_code=201)
async def create_bug(
    background_tasks: BackgroundTasks,
    project: str = Form(...),
    title: str = Form(...),
    body: str = Form(""),
    tags: str = Form(""),
    reporter: str = Form(...),
    category: str = Form(""),        # 可複選，逗號分隔
    files: Optional[List[UploadFile]] = File(None),
):
    # 沒選檔案的 file input，瀏覽器（new FormData(form)）仍然會送出一個 filename="" 的
    # 空 part。不濾掉的話副檔名白名單會把它當成不支援的格式，整筆回報被 400 擋掉 ——
    # 也就是「沒有圖片影片就送不出去」。
    uploads = [f for f in (files or []) if (f.filename or "").strip()]
    try:
        _check_project(project)
        _check_category(category)
        _validate_uploads(uploads)
    except ValueError as error:
        return _bad_value(error)
    bug_id = db.create_bug(project, title, reporter, body, tags, category=category)
    max_bytes = int(db.load_config().get("max_upload_mb", 500)) * (1 << 20)
    for upload in uploads:
        filename, kind, size = await media.save_upload(bug_id, upload, max_bytes)
        state = "processing" if kind == "video" else "ready"
        attachment_id = db.add_attachment(bug_id, filename, kind, size, state)
        if kind == "video":
            background_tasks.add_task(
                media.process_video, bug_id, attachment_id, filename
            )
        await upload.close()
    return _bug_with_urls(db.get_bug(bug_id))


@app.patch("/api/bugs/{bug_id}")
async def patch_bug(bug_id: int, patch: BugPatch):
    values = patch.model_dump(exclude_unset=True)
    if not patch.author.strip():
        raise db.BadInput("操作人不可為空")
    if values.get("status") is not None and values["status"] not in db.STATUSES:
        raise db.BadInput(f"無效狀態：{values['status']}")
    if values.get("title") is not None and not values["title"].strip():
        raise db.BadInput("標題不可為空")
    if values.get("category") is not None:
        try:
            _check_category(values["category"])
        except ValueError as error:
            return _bad_value(error)
        db.set_category(bug_id, values["category"], patch.author)
    if values.get("assignee") is not None:
        db.set_assignee(bug_id, values["assignee"], patch.author)
    if values.get("status") is not None:
        db.set_status(bug_id, values["status"], patch.author, values.get("note"))
    fields = {key: values[key] for key in ("title", "body", "tags") if key in values}
    if fields:
        db.update_bug(bug_id, **fields)
    return _bug_with_urls(db.get_bug(bug_id))


@app.get("/api/bugs/{bug_id}/preview/{filename}")
def preview_attachment(bug_id: int, filename: str, max_px: int = Query(1280, alias="max")):
    """
    圖片附件的縮圖（JPEG）。給 MCP 回傳圖片用：原圖可能好幾 MB，縮過才塞得進回應。
    刻意用同步 def：ffmpeg 會卡幾百毫秒，FastAPI 會把它丟到 threadpool，不擋其他請求。
    """
    bug = db.get_bug(bug_id)
    att = next((a for a in bug["attachments"] if a["filename"] == filename), None)
    if att is None or att["kind"] not in ("image", "frame") or att["state"] != "ready":
        raise db.NotFound(f"BUG #{bug_id} 沒有圖片附件 {filename!r}")
    path = media.image_preview(bug_id, filename, max_px=min(max(max_px, 200), 2000))
    if path is None:
        raise db.NotFound("縮圖產生失敗，請改用原圖網址")
    return FileResponse(path, media_type="image/jpeg")


@app.post("/api/bugs/{bug_id}/claim")
async def claim_bug(bug_id: int, req: ClaimRequest):
    """認領。已被別人認領回 409；force=true 才會搶過來（並留歷程）。"""
    db.claim(bug_id, req.author, force=req.force)
    return _bug_with_urls(db.get_bug(bug_id))


@app.post("/api/bugs/{bug_id}/release")
async def release_bug(bug_id: int, req: ClaimRequest):
    """放棄認領。不是自己的回 409；force=true 可解除別人的（處理卡住的認領）。"""
    db.release(bug_id, req.author, force=req.force)
    return _bug_with_urls(db.get_bug(bug_id))


@app.post("/api/bugs/{bug_id}/comments")
async def add_comment(
    background_tasks: BackgroundTasks,
    bug_id: int,
    author: str = Form(...),
    body: str = Form(""),
    files: Optional[List[UploadFile]] = File(None),
):
    uploads = [f for f in (files or []) if (f.filename or "").strip()]
    try:
        _validate_uploads(uploads)
    except ValueError as error:
        return _bad_value(error)
    text = (body or "").strip()
    if not text and uploads:
        text = "（附件）"
    comment_id = db.add_comment(bug_id, author, text)
    max_bytes = int(db.load_config().get("max_upload_mb", 500)) * (1 << 20)
    for upload in uploads:
        filename, kind, size = await media.save_upload(bug_id, upload, max_bytes)
        state = "processing" if kind == "video" else "ready"
        attachment_id = db.add_attachment(
            bug_id, filename, kind, size, state, comment_id=comment_id
        )
        if kind == "video":
            background_tasks.add_task(
                media.process_video, bug_id, attachment_id, filename
            )
        await upload.close()
    return _bug_with_urls(db.get_bug(bug_id))


if __name__ == "__main__":
    import uvicorn

    # 刻意不提供 uvicorn --reload。實測（Windows / 這個環境）它會印出
    # "Reloading..." 但不換掉 worker 行程，等於繼續跑舊程式碼，還會留下
    # 孤兒 worker 霸佔 port。那讓「我忘了重啟」變成「我以為重啟了」，
    # 比沒有 reload 更難查。改用 /api/health 的 stale 偵測讓過期的 server 現形。
    port = int(db.load_config().get("port", 8100))
    uvicorn.run(app, host="0.0.0.0", port=port)
