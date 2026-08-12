from pathlib import Path
from typing import List, Optional
from urllib.parse import quote
import logging

from fastapi import BackgroundTasks, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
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


class DynamicUploadFiles(StaticFiles):
    async def __call__(self, scope, receive, send):
        self.directory = Path(db.UPLOAD_DIR)
        return await super().__call__(scope, receive, send)


Path(db.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")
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


class CommentCreate(BaseModel):
    author: str
    body: str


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


@app.exception_handler(media.UploadTooLarge)
async def upload_too_large_handler(request: Request, exc: media.UploadTooLarge):
    return JSONResponse(status_code=413, content={"detail": "附件超過大小限制"})


def _check_project(project: Optional[str]) -> None:
    if project and project not in db.project_keys():
        raise ValueError(f"無效專案：{project}")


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
            "statuses": db.STATUS_LABELS,
        },
    )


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


@app.get("/api/bugs")
async def list_bugs(
    project: Optional[str] = None,
    status: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
    unhandled: bool = False,
):
    try:
        _check_project(project)
        return db.list_bugs(project, status, tag, q, unhandled)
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
    files: Optional[List[UploadFile]] = File(None),
):
    uploads = files or []
    try:
        _check_project(project)
        _validate_uploads(uploads)
    except ValueError as error:
        return _bad_value(error)
    bug_id = db.create_bug(project, title, reporter, body, tags)
    max_bytes = int(db.load_config().get("max_upload_mb", 500)) * (1 << 20)
    for upload in uploads:
        filename, kind, size = await media.save_upload(bug_id, upload, max_bytes)
        state = "processing" if kind == "video" else "ready"
        attachment_id = db.add_attachment(bug_id, filename, kind, size, state)
        if kind == "video":
            background_tasks.add_task(media.process_video, bug_id, attachment_id, filename)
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
    if values.get("status") is not None:
        db.set_status(bug_id, values["status"], patch.author, values.get("note"))
    fields = {key: values[key] for key in ("title", "body", "tags") if key in values}
    if fields:
        db.update_bug(bug_id, **fields)
    return _bug_with_urls(db.get_bug(bug_id))


@app.post("/api/bugs/{bug_id}/comments")
async def add_comment(bug_id: int, comment: CommentCreate):
    db.add_comment(bug_id, comment.author, comment.body)
    return _bug_with_urls(db.get_bug(bug_id))


if __name__ == "__main__":
    import uvicorn

    port = int(db.load_config().get("port", 8100))
    uvicorn.run(app, host="0.0.0.0", port=port)
