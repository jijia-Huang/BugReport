from pathlib import Path
import shutil
import uuid

from fastapi.testclient import TestClient

import db


def form(project="aladdin", title="輪盤跳電", reporter="小王", **extra):
    data = {"project": project, "title": title, "body": "重現步驟", "tags": "UI,問題", "reporter": reporter}
    data.update(extra)
    return data


def main():
    old_db_path, old_upload_dir = db.DB_PATH, db.UPLOAD_DIR
    old_config_path = db.CONFIG_PATH
    root = Path(__file__).parent / f".test-{uuid.uuid4().hex}"
    root.mkdir()
    try:
        db.DB_PATH = root / "bugs.db"
        db.UPLOAD_DIR = root / "uploads"
        db.CONFIG_PATH = root / 'missing-config.json'
        import app as web
        with TestClient(web.app) as client:
            db.create_project('aladdin', 'Aladdin', db_path=db.DB_PATH)

            project = client.post(
                '/api/projects',
                json={'key': 'portal', 'name': 'Portal', 'repo': 'D:/portal'},
            )
            assert project.status_code == 201, project.text
            assert project.json()['key'] == 'portal'
            assert any(p['key'] == 'portal' for p in client.get('/api/projects').json())
            home = client.get('/')
            assert home.status_code == 200 and 'Portal' in home.text
            assert client.post(
                '/api/projects', json={'key': 'portal', 'name': 'Duplicate'}
            ).status_code == 400
            for key in ('Bad Key', '-dash', ''):
                assert client.post(
                    '/api/projects', json={'key': key, 'name': 'Invalid'}
                ).status_code == 400
            assert client.post(
                '/api/projects', json={'key': 'blank-name', 'name': '   '}
            ).status_code == 400
            patched = client.patch('/api/projects/portal', json={'repo': 'D:/new-portal'})
            assert patched.status_code == 200, patched.text
            assert patched.json()['name'] == 'Portal'
            assert client.patch(
                '/api/projects/nope', json={'name': 'Missing'}
            ).status_code == 404
            db.create_project('delete-me', 'Delete me', db_path=db.DB_PATH)
            deleted = client.delete('/api/projects/delete-me')
            assert deleted.status_code == 200
            assert deleted.json() == {'deleted': 'delete-me'}
            db.create_bug('aladdin', 'Attached bug', 'tester', db_path=db.DB_PATH)
            assert client.delete('/api/projects/aladdin').status_code == 400

            created = client.post("/api/bugs", data=form(), files=[("files", ("screen.png", b"png", "image/png"))])
            assert created.status_code == 201, created.text
            bug_id = created.json()["id"]
            assert client.get("/api/bugs").json()[0]["status"] == "open"
            changed = client.patch(f"/api/bugs/{bug_id}", json={"status": "fixed", "author": "小李", "note": "已修正"})
            assert changed.status_code == 200, changed.text
            details = client.get(f"/api/bugs/{bug_id}").json()
            assert any(f"{db.STATUS_LABELS['open']} → {db.STATUS_LABELS['fixed']}" in item["body"] for item in details["comments"])
            comment = client.post(f"/api/bugs/{bug_id}/comments", json={"author": "小王", "body": "收到，謝謝"})
            assert comment.status_code == 200, comment.text
            assert any(item["body"] == "收到，謝謝" for item in comment.json()["comments"])
            assert client.post("/api/bugs", data=form(project="nope")).status_code == 400
            assert client.patch(f"/api/bugs/{bug_id}", json={"status": "done", "author": "小李"}).status_code == 400
            # status=all 是 CLI 的「不篩選」寫法，API 要接受同一個詞（不然照 CLI 習慣打 API 會 400）
            all_status = client.get("/api/bugs?status=all")
            assert all_status.status_code == 200, all_status.text
            assert any(item["id"] == bug_id for item in all_status.json())
            assert client.get("/api/bugs?status=done").status_code == 400  # 真的非法值仍要擋
            assert client.post("/api/bugs", data=form(title="   ")).status_code == 400
            traversal = client.post("/api/bugs", data=form(title="路徑測試"), files=[("files", ("../../evil.png", b"png", "image/png"))])
            assert traversal.status_code == 201, traversal.text
            traversal_bug = db.get_bug(traversal.json()["id"])
            filename = traversal_bug["attachments"][0]["filename"]
            assert filename == "evil.png" and Path(filename).name == filename
            assert (db.UPLOAD_DIR / str(traversal_bug["id"]) / filename).is_file()
            # 非媒體格式要能上傳，且分類正確（doc = Claude 讀得懂的文字檔）
            docs = client.post("/api/bugs", data=form(title="附件格式測試"), files=[
                ("files", ("packet.json", b'{"spin": 1}', "application/json")),
                ("files", ("note.md", "# 重現步驟\n1. 轉三次".encode("utf-8"), "text/markdown")),
                ("files", ("game.log", b"ERROR reel stuck", "text/plain")),
                ("files", ("spec.pdf", b"%PDF-1.4", "application/pdf")),
            ])
            assert docs.status_code == 201, docs.text
            kinds = {a["filename"]: a["kind"] for a in docs.json()["attachments"]}
            assert kinds == {"packet.json": "doc", "note.md": "doc",
                             "game.log": "doc", "spec.pdf": "file"}, kinds

            # 可執行檔與會執行 script 的格式一律擋掉（.svg/.html 從同源送出等於儲存型 XSS）
            for bad in ("bad.exe", "bad.bat", "bad.ps1", "bad.jar",
                        "bad.html", "bad.svg", "noextension"):
                blocked = client.post("/api/bugs", data=form(title="擋擋看"),
                                      files=[("files", (bad, b"x", "application/octet-stream"))])
                assert blocked.status_code == 400, f"{bad} 應該被擋掉，實際 {blocked.status_code}"
            # 沒選檔案也要能送出。完全不帶 files 欄位：
            no_files = client.post("/api/bugs", data=form(title="無附件：不帶 files"))
            assert no_files.status_code == 201, no_files.text
            assert no_files.json()["attachments"] == []

            # 瀏覽器對「沒選檔案」的 file input 仍會送出一個 filename="" 的空 part。
            # 這裡必須手組 multipart —— httpx 的 files= 在 filename 為空字串時不會輸出
            # filename 屬性，那個 part 會被當成普通文字欄位（422），無法重現瀏覽器行為。
            boundary = "----testboundary"
            def part(name, value):
                return f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            body = "".join([
                part("project", "aladdin"),
                part("title", "無附件：空的 file part"),
                part("reporter", "小王"),
                f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename=""\r\n'
                f'Content-Type: application/octet-stream\r\n\r\n\r\n',
                f'--{boundary}--\r\n',
            ]).encode("utf-8")
            empty_part = client.post(
                "/api/bugs", content=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            assert empty_part.status_code == 201, f"空 file part -> {empty_part.status_code} {empty_part.text}"
            assert empty_part.json()["attachments"] == [], "空 file part 不該產生附件"
            assert client.get("/api/bugs/999").status_code == 404
        print("SKIP ffmpeg tests: 轉檔依賴外部 ffmpeg，避免測試啟動實際轉檔。")
        print("test_bugreport.py OK")
    finally:
        db.DB_PATH, db.UPLOAD_DIR = old_db_path, old_upload_dir
        db.CONFIG_PATH = old_config_path
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
