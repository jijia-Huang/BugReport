from pathlib import Path
import logging
import subprocess

import db


logger = logging.getLogger(__name__)
FFMPEG_TIMEOUT = 3600


class UploadTooLarge(Exception):
    pass


def _new_file(directory: Path, filename: str):
    path = directory / filename
    stem, suffix = path.stem, path.suffix
    index = 0
    while True:
        candidate = path if index == 0 else directory / f"{stem}_{index}{suffix}"
        try:
            return candidate, candidate.open("xb")
        except FileExistsError:
            index += 1


async def save_upload(bug_id, upload, max_bytes):
    filename = db.safe_filename(upload.filename or "")
    if Path(filename).suffix.lower() not in db.ALLOWED_EXTS:
        raise ValueError(f"不支援的附件格式：{upload.filename}")
    directory = Path(db.UPLOAD_DIR) / str(bug_id)
    directory.mkdir(parents=True, exist_ok=True)
    path, handle = _new_file(directory, filename)
    total = 0
    try:
        with handle:
            while chunk := await upload.read(1 << 20):
                total += len(chunk)
                if total > max_bytes:
                    raise UploadTooLarge
                handle.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path.name, db.classify(path.name), total


def _run(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.error("media command failed: %s", exc)
        return None
    if result.returncode:
        logger.error("media command failed: %s", result.stderr[-4000:])
        return None
    return result


def _unique_name(directory: Path, filename: str) -> str:
    path = directory / filename
    if not path.exists():
        return filename
    for index in range(1, 1000000):
        candidate = directory / f"{path.stem}_{index}{path.suffix}"
        if not candidate.exists():
            return candidate.name
    raise RuntimeError("附件檔名太多，無法產生唯一檔名")


PREVIEW_DIR = ".preview"


def image_preview(bug_id, filename, max_px=1280):
    """
    給 AI 看的縮圖（JPEG，長邊不超過 max_px）。原圖可能是好幾 MB 的 4K 截圖，
    直接塞進 MCP 回應會撐爆輸出上限；縮過的通常 100~300 KB，細節仍看得清楚。
    快取在 uploads/<bug_id>/.preview/，原檔比快取新才重做。失敗回 None（呼叫端改給原圖網址）。
    """
    directory = Path(db.UPLOAD_DIR) / str(bug_id)
    source = directory / db.safe_filename(filename)
    if not source.is_file():
        return None
    out_dir = directory / PREVIEW_DIR
    out_dir.mkdir(exist_ok=True)
    # 用完整檔名當 key：a.png 和 a.jpg 是兩張不同的圖，不能共用一份縮圖
    out = out_dir / f"{source.name}_{max_px}.jpg"
    if out.exists() and out.stat().st_mtime >= source.stat().st_mtime:
        return out
    ffmpeg = db.load_config().get("ffmpeg", "ffmpeg")
    scale = f"scale='if(gt(iw,ih),min({max_px},iw),-2)':'if(gt(iw,ih),-2,min({max_px},ih))'"
    if _run([ffmpeg, "-y", "-loglevel", "error", "-i", str(source),
             "-vf", scale, "-frames:v", "1", "-q:v", "4", str(out)]) is None or not out.exists():
        return None
    return out


def process_video(bug_id, attachment_id, filename):
    directory = Path(db.UPLOAD_DIR) / str(bug_id)
    source = directory / filename
    stem = Path(filename).stem
    output_name = f"{stem}.mp4" if Path(filename).suffix.lower() != ".mp4" else f"{stem}_converted.mp4"
    output_name = _unique_name(directory, output_name)
    output = directory / output_name
    config = db.load_config()
    ffmpeg = config.get("ffmpeg", "ffmpeg")
    if _run([
        ffmpeg, "-y", "-i", str(source), "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "28", "-vf", "scale='min(1280,iw)':-2", "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart", str(output),
    ]) is None:
        db.update_attachment(attachment_id, state="failed")
        return

    source.unlink(missing_ok=True)
    db.update_attachment(attachment_id, filename=output_name, state="ready", size_bytes=output.stat().st_size)
