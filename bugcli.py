#!/usr/bin/env python3
"""
BUG 回報工具 — CLI（給 AI 用，不是給人類用）

唯一寫入權限：db.add_comment()。不提供任何改狀態的指令。
狀態流轉一律由人在網頁上確認 —— AI 自己標「已修」等於自己給自己驗收。
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

import db

EXIT_SUCCESS = 0
EXIT_RUNTIME = 1
EXIT_INVALID_ARGS = 2

EPILOG = """
Exit codes:
  0  成功
  1  執行期錯誤（找不到 id、db 讀不到）
  2  參數錯誤（未知子指令、缺必填、非法 status）
"""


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
      images  jpg/png，以及影片抽出的 frame  -> 用 Read 打開
      texts   log/json/lua/md 等文字檔        -> 用 Read 打開（常比截圖更精確）
      videos  mp4                             -> 讀不了，改看同一筆的 frame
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


def _show_json(bug: dict) -> None:
    out = dict(bug)
    attachments = out.pop("attachments", [])
    out.update(_split_attachments(bug["id"], attachments))
    out["status_label"] = _status_label(bug["status"])
    _print_json(out)


def _show_human(bug: dict) -> None:
    print(f"#{bug['id']}  {_status_label(bug['status'])}  {bug['title']}")
    print(f"專案：{bug['project']}  回報人：{bug['reporter']}")
    if bug.get("tags"):
        print(f"標籤：{bug['tags']}")
    print()
    print(bug.get("body") or "(無內容)")
    print()
    attachments = bug.get("attachments") or []
    if attachments:
        print("附件：")
        for att in attachments:
            state_note = "" if att["state"] == "ready" else f" [{att['state']}]"
            print(f"  - {att['filename']} ({att['kind']}){state_note}")
        print()
    comments = bug.get("comments") or []
    if comments:
        print("留言：")
        for c in comments:
            print(f"  [{c['created_at']}] {c['author']}: {c['body']}")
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
    if args.unhandled:
        bugs = db.list_bugs(project=args.project, tag=args.tag, q=args.q, unhandled=True)
    elif args.status == "all":
        bugs = db.list_bugs(project=args.project, tag=args.tag, q=args.q)
    else:
        bugs = db.list_bugs(
            project=args.project, status=args.status or "open",
            tag=args.tag, q=args.q,
        )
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
    if not args.message or not args.message.strip():
        print("錯誤：留言內容不能空白", file=sys.stderr)
        return EXIT_INVALID_ARGS
    author = args.author or db.AI_AUTHOR
    db.add_comment(args.id, author, args.message)
    bug = db.get_bug(args.id)
    port = db.load_config().get("port", 8100)
    label = _status_label(bug["status"])
    print(
        f"已留言於 BUG #{args.id}。"
        f"狀態仍為「{label}」，"
        f"請到 http://localhost:{port} 人工確認後標記。"
    )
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
        description="BUG 回報工具 CLI（AI 用）。刻意沒有改狀態的指令：狀態一律人工在網頁確認。",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", help="列出 BUG")
    p_list.add_argument("--project", help="依專案 key 篩選")
    p_list.add_argument(
        "--status", default="open",
        help="狀態篩選（open/fixed/verified/wontfix/all，預設 open）",
    )
    p_list.add_argument("--tag", help="依標籤篩選")
    p_list.add_argument("--q", help="關鍵字（標題或內容）")
    p_list.add_argument(
        "--unhandled", action="store_true",
        help="僅 open 且尚無 AI 留言（優先於 --status）",
    )
    p_list.add_argument("--json", action="store_true", help="JSON 輸出")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="顯示單一 BUG 詳情")
    p_show.add_argument("id", type=int, help="BUG id")
    p_show.add_argument("--json", action="store_true", help="JSON 輸出")
    p_show.set_defaults(func=cmd_show)

    p_comment = sub.add_parser("comment", help="新增留言（唯一寫入操作）")
    p_comment.add_argument("id", type=int, help="BUG id")
    p_comment.add_argument("-m", "--message", required=True, help="留言內容")
    p_comment.add_argument(
        "--author", default=db.AI_AUTHOR,
        help=f"留言者（預設 {db.AI_AUTHOR}）",
    )
    p_comment.set_defaults(func=cmd_comment)

    p_projects = sub.add_parser("projects", help="列出專案與 repo 路徑")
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
        # 這裡呼叫 set_status 只是為了造出一筆 fixed 的 fixture。
        # 權限邊界是「沒有任何子指令能走到 set_status」——由本函式最後的
        # subparser choices assert 保證，不是靠 bugcli.py 完全不 import 它。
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
        assert cmd_comment(Args()) == EXIT_INVALID_ARGS

        try:
            db.get_bug(99999, db_path=db_path)
        except db.NotFound:
            pass
        else:
            raise AssertionError("不存在的 id 應拋 NotFound")

        # 權限邊界的自我驗證：子指令裡不能出現 fix / status
        checked = False
        parser = _build_parser()
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                assert "fix" not in action.choices
                assert "status" not in action.choices
                assert set(action.choices) == {"list", "show", "comment", "projects"}
                checked = True
        assert checked, "沒找到 subparser，權限邊界檢查等於沒跑"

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


if __name__ == "__main__":
    sys.exit(main())
