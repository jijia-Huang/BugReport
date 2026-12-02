#!/usr/bin/env python3
"""
BUG 回報工具 — CLI（給 AI 用，不是給人類用）

寫入操作：留言（comment）、認領／放棄（claim／release）、改狀態（status）。
每一次寫入都會在留言串留下「誰、做了什麼」，所以身分很重要：
多人協作時用 --as 名字 或環境變數 BUGREPORT_USER，不要大家都叫 claude。
專案的新增／修改／刪除、分類的改名／刪除不在這裡，那是人在網頁上決定的事（新增分類可以：add-category）。
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import db
import media

EXIT_SUCCESS = 0
EXIT_RUNTIME = 1
EXIT_INVALID_ARGS = 2
EXIT_CONFLICT = 3

EPILOG = """
Exit codes:
  0  成功
  1  執行期錯誤（找不到 id、db 讀不到）
  2  參數錯誤（未知子指令、缺必填、非法 status／分類）
  3  衝突（要認領的 BUG 已被別人認領）
"""


def _me(args) -> str:
    """身分：--as > 環境變數 BUGREPORT_USER > 預設 claude。"""
    return (getattr(args, "who", None) or os.environ.get("BUGREPORT_USER", "")
            or db.AI_AUTHOR).strip()


def _configure_stdout() -> None:
    # stderr 也要，否則中文錯誤訊息在 Windows console 是亂碼
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def _print_json(obj) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _status_label(status: str) -> str:
    return db.STATUS_LABELS.get(status, status)


def _bug_with_label(bug: dict) -> dict:
    out = dict(bug)
    out["status_label"] = _status_label(bug["status"])
    return out


def _split_attachments(bug_id: int, attachments: list) -> dict:
    """
    照「AI 能不能讀」分堆，這是這支 CLI 最重要的一件事：
      images  jpg/png                          -> 用 Read 打開
      texts   log/json/lua/md 等文字檔        -> 用 Read 打開（常比截圖更精確）
      videos  mp4                             -> 直接把路徑給 AI，讓它自己想辦法讀
      files   pdf/zip/xlsx 等二進位            -> 讀不了，只能請人看
    """
    images, videos, texts, files, pending = [], [], [], [], []
    for att in attachments:
        kind, state = att["kind"], att["state"]
        path = str(db.attachment_path(bug_id, att["filename"]))
        if state != "ready":
            pending.append(dict(att))
        elif kind in ("image", "frame"):
            images.append(path)
        elif kind == "video":
            videos.append(path)
        elif kind == "doc":
            texts.append(path)
        else:
            files.append(path)
    return {"images": images, "texts": texts, "videos": videos,
            "files": files, "pending": pending}


def _comment_with_attachments(bug_id, comment, attachments) -> dict:
    """每則留言帶自己的附件清單。path 一律絕對路徑，方便 AI 直接 Read。"""
    item = dict(comment)
    item["attachments"] = [
        {
            "filename": a["filename"],
            "kind": a["kind"],
            "state": a["state"],
            "path": str(db.attachment_path(bug_id, a["filename"])),
        }
        for a in attachments
        if a.get("comment_id") == comment["id"]
    ]
    return item


def _bug_as_json(bug: dict) -> dict:
    out = dict(bug)
    attachments = out.pop("attachments", [])
    out.update(_split_attachments(bug["id"], attachments))
    out["status_label"] = _status_label(bug["status"])
    out["comments"] = [
        _comment_with_attachments(bug["id"], c, attachments)
        for c in (out.get("comments") or [])
    ]
    return out


def _show_json(bug: dict) -> None:
    _print_json(_bug_as_json(bug))


def _show_human(bug: dict) -> None:
    print(f"#{bug['id']}  {_status_label(bug['status'])}  {bug['title']}")
    print(f"專案：{bug['project']}  回報人：{bug['reporter']}")
    if bug.get("tags"):
        print(f"標籤：{bug['tags']}")
    print()
    print(bug.get("body") or "(無內容)")
    print()
    attachments = bug.get("attachments") or []
    bug_atts = [a for a in attachments if not a.get("comment_id")]
    if bug_atts:
        print("附件：")
        for att in bug_atts:
            state_note = "" if att["state"] == "ready" else f" [{att['state']}]"
            print(f"  - {att['filename']} ({att['kind']}){state_note}")
        print()
    comments = bug.get("comments") or []
    if comments:
        print("留言：")
        for c in comments:
            print(f"  [{c['created_at']}] {c['author']}: {c['body']}")
            for att in attachments:
                if att.get("comment_id") == c["id"]:
                    state_note = "" if att["state"] == "ready" else f" [{att['state']}]"
                    print(f"    附件：{att['filename']} ({att['kind']}){state_note}")
    else:
        print("留言：（無）")


def _list_human(bugs: list) -> None:
    # ponytail: 用字元數對齊，中文寬度會略歪。主要消費者是 --json，人類模式夠讀就好
    if not bugs:
        return
    rows = [{
        "id": b["id"],
        "status": _status_label(b["status"]),
        "title": b["title"],
        "reporter": b["reporter"],
        "date": (b.get("created_at") or "")[:10],
        "att": b.get("attachment_count", 0),
        "cmt": b.get("comment_count", 0),
    } for b in bugs]
    w_id = max(len(str(r["id"])) for r in rows)
    w_status = max(len(r["status"]) for r in rows)
    w_title = max(len(r["title"]) for r in rows)
    w_reporter = max(len(r["reporter"]) for r in rows)
    for r in rows:
        print(
            f"#{r['id']:<{w_id}}  "
            f"{r['status']:<{w_status}}  "
            f"{r['title']:<{w_title}}  "
            f"{r['reporter']:<{w_reporter}}  "
            f"{r['date']}  "
            f"[附{r['att']}] [言{r['cmt']}]"
        )


def cmd_list(args) -> int:
    category = getattr(args, "category", None)
    if category and category != db.CATEGORY_NONE and category not in db.category_keys():
        print(f"錯誤：未知分類 {category!r}（用 categories 查合法值，none = 未分類）",
              file=sys.stderr)
        return EXIT_INVALID_ARGS
    assignee = _me(args) if getattr(args, "mine", False) else getattr(args, "assignee", None)
    common = dict(
        project=args.project, tag=args.tag, q=args.q, category=category,
        assignee=assignee, unassigned=getattr(args, "unassigned", False),
        reporter=getattr(args, "reporter", None), me=_me(args),
    )
    if args.unhandled:
        bugs = db.list_bugs(unhandled=True, **common)
    elif args.status == "all":
        bugs = db.list_bugs(**common)
    else:
        bugs = db.list_bugs(status=args.status or "open", **common)
    if args.json:
        _print_json([_bug_with_label(b) for b in bugs])
    else:
        _list_human(bugs)
    return EXIT_SUCCESS


def cmd_show(args) -> int:
    bug = db.get_bug(args.id)
    if args.json:
        _show_json(bug)
    else:
        _show_human(bug)
    return EXIT_SUCCESS


def cmd_comment(args) -> int:
    paths = [Path(p) for p in (getattr(args, "file", None) or [])]
    message = args.message or ""
    if not message.strip() and not paths:
        print("錯誤：留言內容不能空白", file=sys.stderr)
        return EXIT_INVALID_ARGS

    for path in paths:
        if not path.is_file():
            print(f"錯誤：找不到檔案 {path}", file=sys.stderr)
            return EXIT_RUNTIME
    for path in paths:
        name = db.safe_filename(path.name)
        if Path(name).suffix.lower() not in db.ALLOWED_EXTS:
            print(f"錯誤：不支援的附件格式：{path.name}", file=sys.stderr)
            return EXIT_INVALID_ARGS

    author = getattr(args, "author", None) or _me(args)
    body = message.strip() or "（附件）"
    comment_id = db.add_comment(args.id, author, body)

    written = []
    dest_dir = db.UPLOAD_DIR / str(args.id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        for path in paths:
            name = db.safe_filename(path.name)
            dest, handle = media._new_file(dest_dir, name)
            try:
                with handle:
                    with path.open("rb") as src:
                        shutil.copyfileobj(src, handle)
            except Exception:
                dest.unlink(missing_ok=True)
                raise
            db.add_attachment(
                args.id, dest.name, db.classify(dest.name), dest.stat().st_size,
                "ready", comment_id=comment_id,
            )
            written.append(dest.name)
    except OSError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return EXIT_RUNTIME

    bug = db.get_bug(args.id)
    label = _status_label(bug["status"])
    print(f"已以「{author}」留言於 BUG #{args.id}（目前狀態：{label}）。")
    if written:
        print("附件：" + "、".join(written))
        if any(db.classify(n) == "video" for n in written):
            print("注意：CLI 上傳的影片不會轉檔壓縮，原檔直接存。")
    return EXIT_SUCCESS


def cmd_claim(args) -> int:
    who = _me(args)
    r = db.claim(args.id, who, force=args.force)
    print(f"BUG #{args.id} 已由「{who}」認領。" if r["changed"]
          else f"BUG #{args.id} 本來就是「{who}」認領的。")
    return EXIT_SUCCESS


def cmd_release(args) -> int:
    who = _me(args)
    r = db.release(args.id, who, force=args.force)
    print(f"BUG #{args.id} 已放棄認領。" if r["changed"]
          else f"BUG #{args.id} 本來就沒人認領。")
    return EXIT_SUCCESS


def cmd_status(args) -> int:
    if args.status not in db.STATUSES:
        print(f"錯誤：未知狀態 {args.status!r}，合法值：{', '.join(db.STATUSES)}",
              file=sys.stderr)
        return EXIT_INVALID_ARGS
    if not (args.message or "").strip():
        # 改狀態一定要說為什麼。企劃在網頁上只看得到這段，「已修」兩個字沒有資訊量。
        print("錯誤：改狀態必須用 -m 說明原因（改了哪些檔案、為什麼）", file=sys.stderr)
        return EXIT_INVALID_ARGS
    who = _me(args)
    r = db.set_status(args.id, args.status, who, note=args.message)
    label = _status_label(args.status)
    print(f"BUG #{args.id} 已由「{who}」改為「{label}」。" if r["changed"]
          else f"BUG #{args.id} 本來就是「{label}」，沒有變更。")
    return EXIT_SUCCESS


def cmd_categories(args) -> int:
    categories = db.list_categories()
    if args.json:
        _print_json(categories)
    else:
        for c in categories:
            print(f"{c['key']}\t{c['name']}\t{c['bug_count']}")
    return EXIT_SUCCESS


def cmd_add_category(args) -> int:
    # 名稱重複會被 db 擋下（BadInput → exit 2），訊息會指出既有的代號，直接用那個就好
    key = db.create_category(args.key, args.name)
    print(f"已新增分類 {key}（{args.name.strip()}）。")
    return EXIT_SUCCESS


def cmd_projects(args) -> int:
    projects = db.list_projects()
    if args.json:
        _print_json(projects)
    else:
        for p in projects:
            print(f"{p['key']}\t{p['name']}\t{p.get('repo', '')}")
    return EXIT_SUCCESS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="BUG 回報工具 CLI（AI 用）。每次寫入都會留下操作者名字，多人協作請用 --as。",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command")

    # 每個子指令都吃 --as，放在子指令後面（bugcli list --as 小明 --mine）
    who = argparse.ArgumentParser(add_help=False)
    who.add_argument(
        "--as", dest="who", metavar="NAME",
        help="以誰的身分操作（預設：環境變數 BUGREPORT_USER，再沒有就是 claude）",
    )

    p_list = sub.add_parser("list", help="列出 BUG", parents=[who])
    p_list.add_argument("--project", help="依專案 key 篩選")
    p_list.add_argument(
        "--status", default="open",
        help="狀態篩選（open/fixed/verified/wontfix/all，預設 open）",
    )
    p_list.add_argument("--tag", help="依標籤篩選")
    p_list.add_argument("--q", help="關鍵字（標題或內容）")
    p_list.add_argument(
        "--unhandled", action="store_true",
        help="我的待處理佇列：open、沒被別人認領、我還沒碰過（優先於 --status）",
    )
    p_list.add_argument("--category", help="依分類 key 篩選（none = 未分類）")
    p_list.add_argument("--mine", action="store_true", help="只列我認領的")
    p_list.add_argument("--assignee", help="依負責人篩選")
    p_list.add_argument("--unassigned", action="store_true", help="只列沒人認領的")
    p_list.add_argument("--reporter", help="依回報人篩選")
    p_list.add_argument("--json", action="store_true", help="JSON 輸出")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="顯示單一 BUG 詳情", parents=[who])
    p_show.add_argument("id", type=int, help="BUG id")
    p_show.add_argument("--json", action="store_true", help="JSON 輸出")
    p_show.set_defaults(func=cmd_show)

    p_comment = sub.add_parser("comment", help="新增留言（可附檔）", parents=[who])
    p_comment.add_argument("id", type=int, help="BUG id")
    p_comment.add_argument("-m", "--message", default="", help="留言內容")
    p_comment.add_argument(
        "-f", "--file", action="append", metavar="PATH",
        help="附加檔案（可重複）",
    )
    p_comment.add_argument("--author", help="舊參數，等同 --as")
    p_comment.set_defaults(func=cmd_comment)

    p_claim = sub.add_parser("claim", help="認領（動手修之前先認領，避免兩個人修同一筆）",
                             parents=[who])
    p_claim.add_argument("id", type=int, help="BUG id")
    p_claim.add_argument("--force", action="store_true", help="搶別人已認領的（會留歷程）")
    p_claim.set_defaults(func=cmd_claim)

    p_release = sub.add_parser("release", help="放棄認領", parents=[who])
    p_release.add_argument("id", type=int, help="BUG id")
    p_release.add_argument("--force", action="store_true", help="解除別人的認領")
    p_release.set_defaults(func=cmd_release)

    p_status = sub.add_parser("status", help="改狀態（必須用 -m 說明原因）", parents=[who])
    p_status.add_argument("id", type=int, help="BUG id")
    p_status.add_argument("status", help=f"新狀態：{'/'.join(db.STATUSES)}")
    p_status.add_argument("-m", "--message", default="", help="原因（必填）")
    p_status.set_defaults(func=cmd_status)

    p_categories = sub.add_parser("categories", help="列出分類", parents=[who])
    p_categories.add_argument("--json", action="store_true", help="JSON 輸出")
    p_categories.set_defaults(func=cmd_categories)

    p_add_cat = sub.add_parser(
        "add-category", help="新增分類（先用 categories 確認沒有同義的；改名／刪除請到網頁）",
        parents=[who],
    )
    p_add_cat.add_argument("key", help="代號：小寫英數、底線、減號，之後不能改")
    p_add_cat.add_argument("name", help="顯示名稱，不能和既有分類重複")
    p_add_cat.set_defaults(func=cmd_add_category)

    p_projects = sub.add_parser("projects", help="列出專案與 repo 路徑", parents=[who])
    p_projects.add_argument("--json", action="store_true", help="JSON 輸出")
    p_projects.set_defaults(func=cmd_projects)

    return parser


# ---------------------------------------------------------------- 自檢
# 刻意藏在 --selftest 旗標後面，正常啟動路徑上不准有 assert。

def _selftest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "t.db"
        db.init_db(db_path)

        open_id = db.create_bug("g1", "open bug", "tester", db_path=db_path)
        fixed_id = db.create_bug("g1", "fixed bug", "tester", db_path=db_path)
        # 造一筆 fixed 的 fixture，確認 --status open 不會撈到它
        db.set_status(fixed_id, "fixed", "tester", db_path=db_path)

        open_only = db.list_bugs(status="open", db_path=db_path)
        assert [b["id"] for b in open_only] == [open_id], open_only

        unhandled = db.list_bugs(unhandled=True, db_path=db_path)
        assert [b["id"] for b in unhandled] == [open_id], unhandled
        db.add_comment(open_id, db.AI_AUTHOR, "done", db_path=db_path)
        assert db.list_bugs(unhandled=True, db_path=db_path) == []
        # 留言後仍在 open 清單裡 —— 那就是「等人工驗收」的佇列
        all_open = db.list_bugs(status="open", db_path=db_path)
        assert any(b["id"] == open_id for b in all_open)

        vid_id = db.create_bug("g1", "video bug", "tester", db_path=db_path)
        for name, kind in (("clip.mp4", "video"), ("shot.png", "image"),
                           ("frame_001.jpg", "frame"), ("game.log", "doc"),
                           ("packet.json", "doc"), ("spec.pdf", "file")):
            db.add_attachment(vid_id, name, kind, db_path=db_path)
        db.add_attachment(vid_id, "processing.mov", "video", state="processing", db_path=db_path)
        bug = db.get_bug(vid_id, db_path=db_path)
        split = _split_attachments(vid_id, bug["attachments"])
        assert len(split["images"]) == 2, split["images"]
        assert all("frame_001.jpg" in p or "shot.png" in p for p in split["images"])
        assert len(split["videos"]) == 1 and split["videos"][0].endswith("clip.mp4")
        # 文字檔要和二進位分開 —— AI 讀得了前者，讀不了後者
        assert sorted(p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in split["texts"]) \
               == ["game.log", "packet.json"], split["texts"]
        assert len(split["files"]) == 1 and split["files"][0].endswith("spec.pdf")
        assert len(split["pending"]) == 1 and split["pending"][0]["filename"] == "processing.mov"
        assert all(p not in split["images"] for p in split["texts"])

        class Args:
            id = open_id
            message = "   "
            author = db.AI_AUTHOR
            file = None
        assert cmd_comment(Args()) == EXIT_INVALID_ARGS

        old_db, old_upload = db.DB_PATH, db.UPLOAD_DIR
        db.DB_PATH = db_path
        db.UPLOAD_DIR = Path(tmp) / "uploads"
        try:
            png = Path(tmp) / "reply.png"
            png.write_bytes(b"png")

            class FileArgs:
                id = open_id
                message = "see screenshot"
                author = db.AI_AUTHOR
                file = [str(png)]
            assert cmd_comment(FileArgs()) == EXIT_SUCCESS
            got = db.get_bug(open_id, db_path=db_path)
            new_comments = [c for c in got["comments"] if c["body"] == "see screenshot"]
            assert len(new_comments) == 1, got["comments"]
            cid = new_comments[0]["id"]
            shot = [a for a in got["attachments"] if a["filename"] == "reply.png"]
            assert len(shot) == 1 and shot[0]["comment_id"] == cid, shot
            assert (db.UPLOAD_DIR / str(open_id) / "reply.png").is_file()
            shown = _bug_as_json(got)
            see = [c for c in shown["comments"] if c["body"] == "see screenshot"][0]
            assert len(see["attachments"]) == 1, see
            att = see["attachments"][0]
            assert att["filename"] == "reply.png"
            assert Path(att["path"]).is_absolute()
            assert att["path"].endswith("reply.png")
            assert Path(att["path"]).is_file()
            assert any(p.endswith("reply.png") for p in shown["images"])
            done = [c for c in shown["comments"] if c["body"] == "done"][0]
            assert done["attachments"] == []

            class EmptyMsgArgs:
                id = open_id
                message = "  "
                author = db.AI_AUTHOR
                file = [str(png)]
            assert cmd_comment(EmptyMsgArgs()) == EXIT_SUCCESS
            got = db.get_bug(open_id, db_path=db_path)
            assert any(c["body"] == "（附件）" for c in got["comments"])

            exe = Path(tmp) / "bad.exe"
            exe.write_bytes(b"x")
            before = len(db.get_bug(open_id, db_path=db_path)["comments"])

            class BadExtArgs:
                id = open_id
                message = "nope"
                author = db.AI_AUTHOR
                file = [str(png), str(exe)]
            assert cmd_comment(BadExtArgs()) == EXIT_INVALID_ARGS
            after = db.get_bug(open_id, db_path=db_path)
            assert len(after["comments"]) == before

            class MissingArgs:
                id = open_id
                message = "nope"
                author = db.AI_AUTHOR
                file = [str(Path(tmp) / "nope.png")]
            assert cmd_comment(MissingArgs()) == EXIT_RUNTIME
            assert len(db.get_bug(open_id, db_path=db_path)["comments"]) == before
        finally:
            db.DB_PATH, db.UPLOAD_DIR = old_db, old_upload

        try:
            db.get_bug(99999, db_path=db_path)
        except db.NotFound:
            pass
        else:
            raise AssertionError("不存在的 id 應拋 NotFound")

        # 權限邊界的自我驗證：專案寫入、分類改名／刪除是人的事，CLI 不能有
        checked = False
        parser = _build_parser()
        args = parser.parse_args(["comment", "1", "-f", "a.png"])
        assert args.file == ["a.png"], args.file
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                assert set(action.choices) == {
                    "list", "show", "comment", "claim", "release", "status",
                    "categories", "add-category", "projects",
                }, set(action.choices)
                checked = True
        assert checked, "沒找到 subparser，權限邊界檢查等於沒跑"

        # 身分：--as 優先於環境變數，兩者都沒有才是 claude
        old_env = os.environ.pop("BUGREPORT_USER", None)
        try:
            assert _me(parser.parse_args(["list"])) == db.AI_AUTHOR
            os.environ["BUGREPORT_USER"] = "dev-env"
            assert _me(parser.parse_args(["list"])) == "dev-env"
            assert _me(parser.parse_args(["list", "--as", "dev-a"])) == "dev-a"
        finally:
            os.environ.pop("BUGREPORT_USER", None)
            if old_env is not None:
                os.environ["BUGREPORT_USER"] = old_env

        # 認領／改狀態走 main()（含 exit code 對應），要接正式的 DB 路徑
        old_db, old_upload = db.DB_PATH, db.UPLOAD_DIR
        db.DB_PATH = db_path
        db.UPLOAD_DIR = Path(tmp) / "uploads"
        try:
            target = db.create_bug("g1", "claim me", "tester", db_path=db_path)
            assert main(["claim", str(target), "--as", "dev-a"]) == EXIT_SUCCESS
            assert main(["claim", str(target), "--as", "dev-b"]) == EXIT_CONFLICT
            assert main(["status", str(target), "fixed", "--as", "dev-a"]) == EXIT_INVALID_ARGS
            assert main(["status", str(target), "done", "-m", "x", "--as", "dev-a"]) == EXIT_INVALID_ARGS
            assert main(["status", str(target), "fixed", "-m", "改了 A.ts:1",
                         "--as", "dev-a"]) == EXIT_SUCCESS
            got = db.get_bug(target, db_path=db_path)
            assert got["status"] == "fixed" and got["assignee"] == "dev-a"
            assert any(c["author"] == "dev-a" and "改了 A.ts:1" in c["body"]
                       for c in got["comments"])
            assert main(["list", "--category", "nope"]) == EXIT_INVALID_ARGS
            assert main(["release", str(target), "--as", "dev-b"]) == EXIT_CONFLICT
            assert main(["release", str(target), "--as", "dev-a"]) == EXIT_SUCCESS
        finally:
            db.DB_PATH, db.UPLOAD_DIR = old_db, old_upload

    print("bugcli.py selftest OK")


def main(argv=None) -> int:
    _configure_stdout()
    if argv is None:
        argv = sys.argv[1:]
    if "--selftest" in argv:
        _selftest()
        return EXIT_SUCCESS

    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return EXIT_INVALID_ARGS

    # CLI 的設計前提是「web server 沒開也能用」，所以不能假設網站已經建過表。
    # CREATE TABLE IF NOT EXISTS，跑第二次是 no-op。
    db.init_db()

    if args.command == "list" and not args.unhandled:
        status = args.status
        if status != "all" and status not in db.STATUSES:
            print(
                f"錯誤：未知狀態 {status!r}，"
                f"合法值：{', '.join(db.STATUSES)} 或 all",
                file=sys.stderr,
            )
            return EXIT_INVALID_ARGS

    try:
        return args.func(args)
    except db.NotFound as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return EXIT_RUNTIME
    except db.BadInput as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return EXIT_INVALID_ARGS
    except db.Conflict as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return EXIT_CONFLICT


if __name__ == "__main__":
    sys.exit(main())
