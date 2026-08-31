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
            comment = client.post(
                f"/api/bugs/{bug_id}/comments",
                data={"author": "小王", "body": "收到，謝謝"},
            )
            assert comment.status_code == 200, comment.text
            assert any(item["body"] == "收到，謝謝" for item in comment.json()["comments"])
            with_file = client.post(
                f"/api/bugs/{bug_id}/comments",
                data={"author": "小王", "body": "看圖"},
                files=[("files", ("reply.png", b"png", "image/png"))],
            )
            assert with_file.status_code == 200, with_file.text
            payload = with_file.json()
            new_cmt = [c for c in payload["comments"] if c["body"] == "看圖"][-1]
            cmt_atts = [a for a in payload["attachments"] if a["comment_id"] == new_cmt["id"]]
            assert len(cmt_atts) == 1, cmt_atts
            assert cmt_atts[0]["filename"] == "reply.png"
            assert cmt_atts[0]["url"]
            assert any(a["comment_id"] is None for a in payload["attachments"])
            only_file = client.post(
                f"/api/bugs/{bug_id}/comments",
                data={"author": "小王", "body": ""},
                files=[("files", ("shot.jpg", b"jpg", "image/jpeg"))],
            )
            assert only_file.status_code == 200, only_file.text
            assert any(c["body"] == "（附件）" for c in only_file.json()["comments"])
            empty = client.post(
                f"/api/bugs/{bug_id}/comments",
                data={"author": "小王", "body": ""},
            )
            assert empty.status_code == 400, empty.text
            before = len(client.get(f"/api/bugs/{bug_id}").json()["comments"])
            blocked = client.post(
                f"/api/bugs/{bug_id}/comments",
                data={"author": "小王", "body": "不該留下"},
                files=[("files", ("reply.exe", b"x", "application/octet-stream"))],
            )
            assert blocked.status_code == 400, blocked.text
            after = client.get(f"/api/bugs/{bug_id}").json()
            assert len(after["comments"]) == before
            assert not any(c["body"] == "不該留下" for c in after["comments"])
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

            # 留言影片抽幀要繼承 comment_id。mock _run，不要真的啟動 ffmpeg。
            import media
            class _FakeRun:
                stdout = "2.0"
            def _fake_run(command):
                out = Path(command[-1])
                if out.suffix.lower() in {".mp4", ".jpg"}:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"x")
                return _FakeRun()
            old_run = media._run
            media._run = _fake_run
            try:
                video_cmt = client.post(
                    f"/api/bugs/{bug_id}/comments",
                    data={"author": "小王", "body": "看影片"},
                    files=[("files", ("clip.mp4", b"fake-mp4", "video/mp4"))],
                )
                assert video_cmt.status_code == 200, video_cmt.text
                got = client.get(f"/api/bugs/{bug_id}").json()
                cmt = [c for c in got["comments"] if c["body"] == "看影片"][-1]
                frames = [a for a in got["attachments"] if a["kind"] == "frame"]
                assert frames, got["attachments"]
                assert all(a["comment_id"] == cmt["id"] for a in frames), frames
            finally:
                media._run = old_run
        print("SKIP ffmpeg tests: 轉檔依賴外部 ffmpeg，避免測試啟動實際轉檔。")
        print("test_bugreport.py OK")
    finally:
        db.DB_PATH, db.UPLOAD_DIR = old_db_path, old_upload_dir
        db.CONFIG_PATH = old_config_path
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
