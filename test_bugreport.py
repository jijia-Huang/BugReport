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

            # ---- 身分：網頁登記名字，同一台電腦的外掛查得回來 ----
            assert client.get("/api/whoami").json()["name"] == ""
            assert client.post("/api/whoami", json={"name": " 企劃小美 "}).status_code == 200
            assert client.get("/api/whoami").json()["name"] == "企劃小美"
            assert client.post("/api/whoami", json={"name": "  "}).status_code == 400

            # ---- 分類／認領／AI 改狀態（多人協作）----
            cat = client.post("/api/categories", json={"key": "client", "name": "程式"})
            assert cat.status_code == 201, cat.text
            assert client.post("/api/categories", json={"key": "none", "name": "x"}).status_code == 400
            assert [c["key"] for c in client.get("/api/categories").json()] == ["client"]
            assert "程式" in client.get("/").text
            bad_cat = client.post("/api/bugs", data=form(category="nope"))
            assert bad_cat.status_code == 400, bad_cat.text
            catbug = client.post("/api/bugs", data=form(title="分類測試", category="client")).json()
            assert catbug["category"] == "client" and catbug["assignee"] == ""
            cid = catbug["id"]
            listed = client.get("/api/bugs", params={"category": "client"}).json()
            assert [b["id"] for b in listed] == [cid], listed
            uncategorized = client.get("/api/bugs", params={"category": "none"}).json()
            assert cid not in [b["id"] for b in uncategorized] and uncategorized
            assert client.get("/api/bugs", params={"category": "nope"}).status_code == 400
            # 複選：同一筆同時出現在兩個分類
            assert client.post("/api/categories", json={"key": "server", "name": "Server"}).status_code == 201
            dual = client.post("/api/bugs", data=form(title="前後端", category="client, server")).json()
            assert dual["category"] == "client,server", dual
            for key in ("client", "server"):
                assert dual["id"] in [b["id"] for b in client.get("/api/bugs", params={"category": key}).json()]
            assert client.post("/api/bugs", data=form(category="client,nope")).status_code == 400
            assert client.patch(f"/api/bugs/{dual['id']}", json={
                "author": "主管", "category": ""}).json()["category"] == ""
            assert client.get("/api/bugs", params={"reporter": "小王"}).json()

            def queue(me):
                got = client.get("/api/bugs", params={"unhandled": "true", "me": me})
                assert got.status_code == 200, got.text
                return [b["id"] for b in got.json()]
            assert cid in queue("dev-a") and cid in queue("dev-b")
            claimed = client.post(f"/api/bugs/{cid}/claim", json={"author": "dev-a"})
            assert claimed.status_code == 200 and claimed.json()["assignee"] == "dev-a"
            stolen = client.post(f"/api/bugs/{cid}/claim", json={"author": "dev-b"})
            assert stolen.status_code == 409, stolen.text
            assert "dev-a" in stolen.json()["detail"]
            assert cid not in queue("dev-b")
            assert [b["id"] for b in client.get("/api/bugs", params={"assignee": "dev-a"}).json()] == [cid]
            assert client.post(f"/api/bugs/{cid}/release", json={"author": "dev-b"}).status_code == 409
            assert client.post(f"/api/bugs/999/claim", json={"author": "dev-a"}).status_code == 404

            # AI 改狀態：走同一個 PATCH，歷程留言記下是誰
            fixed = client.patch(f"/api/bugs/{cid}", json={
                "status": "fixed", "author": "dev-a", "note": "改了 Button.ts:12"})
            assert fixed.status_code == 200 and fixed.json()["status"] == "fixed"
            assert any(c["author"] == "dev-a" and "待修 → 已修" in c["body"]
                       for c in fixed.json()["comments"])

            # 人工在網頁上改分類、清掉負責人
            moved = client.patch(f"/api/bugs/{cid}", json={
                "author": "主管", "category": "", "assignee": ""})
            assert moved.status_code == 200, moved.text
            assert moved.json()["category"] == "" and moved.json()["assignee"] == ""
            assert client.patch(f"/api/bugs/{cid}", json={
                "author": "主管", "category": "nope"}).status_code == 400
            assert client.delete("/api/categories/client").status_code == 200
            assert client.delete("/api/categories/server").status_code == 200

            # 留言影片：轉檔完要掛在同一則留言上、變成 ready，而且不再抽幀（AI 直接看影片）。
            # mock _run，不要真的啟動 ffmpeg。
            import media
            class _FakeRun:
                stdout = ""
            def _fake_run(command):
                out = Path(command[-1])
                if out.suffix.lower() == ".mp4":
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
                videos = [a for a in got["attachments"]
                          if a["kind"] == "video" and a["comment_id"] == cmt["id"]]
                assert len(videos) == 1 and videos[0]["state"] == "ready", got["attachments"]
                assert videos[0]["filename"].endswith(".mp4"), videos
                assert not [a for a in got["attachments"] if a["kind"] == "frame"], \
                    "影片不該再自動抽幀"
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
