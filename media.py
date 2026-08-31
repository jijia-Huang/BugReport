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


def _ffprobe(config: dict) -> str:
    if config.get("ffprobe"):
        return config["ffprobe"]
    ffmpeg = Path(config.get("ffmpeg", "ffmpeg"))
    return str(ffmpeg.with_name("ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe"))


def process_video(bug_id, attachment_id, filename, comment_id=None):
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
    probe = _run([
        _ffprobe(config), "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(output),
    ])
    try:
        duration = float(probe.stdout.strip()) if probe else 0
    except (TypeError, ValueError):
        duration = 0
    times = [duration * ratio for ratio in (0.25, 0.5, 0.75)] if duration >= 1 else [0]
    for index, timestamp in enumerate(times, 1):
        frame_name = _unique_name(directory, f"{stem}_frame_{index}.jpg")
        frame = directory / frame_name
        if _run([
            ffmpeg, "-y", "-ss", str(timestamp), "-i", str(output), "-frames:v", "1",
            "-vf", "scale='min(1280,iw)':-2", str(frame),
        ]) is not None and frame.exists():
            db.add_attachment(
                bug_id, frame_name, "frame", frame.stat().st_size, "ready",
                comment_id=comment_id,
            )
    db.update_attachment(attachment_id, filename=output_name, state="ready", size_bytes=output.stat().st_size)
