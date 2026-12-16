"""BarConverter - локальный лёгкий конвертер фото, музыки и видео.

Сервер слушает только 127.0.0.1. Все файлы обрабатываются на этом же ПК,
никакие данные никуда не отправляются.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

FROZEN = getattr(sys, "frozen", False)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
APP_DIR = BUNDLE_DIR / "app"
BIN_DIR = BUNDLE_DIR / "bin"
RUNTIME = ROOT / "runtime"
UPLOADS = RUNTIME / "uploads"
CONFIG_PATH = ROOT / "config.json"
VENDOR = BUNDLE_DIR / "vendor"

for directory in (RUNTIME, UPLOADS):
    directory.mkdir(parents=True, exist_ok=True)

if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))


def find_ffmpeg() -> str | None:
    local = BIN_DIR / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if local.is_file():
        return str(local)
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


FFMPEG = find_ffmpeg()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

FORMATS = {
    "photo": ["jpg", "png", "webp", "gif", "bmp", "tiff", "ico"],
    "music": ["mp3", "wav", "flac", "m4a", "aac", "ogg", "opus"],
    "video": ["mp4", "mkv", "webm", "avi", "mov", "gif"],
    "tools": [],
}

EXTENSIONS = {
    "photo": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".ico", ".avif", ".heic", ".heif"},
    "music": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wma", ".aiff", ".aif", ".mp4"},
    "video": {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".flv", ".wmv", ".mpg", ".mpeg", ".ts", ".3gp", ".gif"},
}
EXTENSIONS["tools"] = set().union(*EXTENSIONS.values())

OPERATIONS = {
    "extract_audio": {
        "label": "Аудио из видео",
        "description": "Извлечь звуковую дорожку в отдельный файл",
        "icon": "i-music",
        "inputs": EXTENSIONS["video"] | {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"},
        "targets": FORMATS["music"],
        "multi": False,
    },
    "mute_video": {
        "label": "Убрать звук",
        "description": "Видео без аудиодорожки",
        "icon": "i-video",
        "inputs": EXTENSIONS["video"],
        "targets": ["mp4", "mkv", "webm", "mov"],
        "multi": False,
    },
    "extract_frames": {
        "label": "Кадры из видео",
        "description": "Снимки через интервал в ZIP-архиве",
        "icon": "i-image",
        "inputs": EXTENSIONS["video"],
        "targets": ["jpg", "png"],
        "multi": False,
    },
    "images_to_gif": {
        "label": "Фото → GIF",
        "description": "Собрать анимацию из нескольких фото",
        "icon": "i-spark",
        "inputs": EXTENSIONS["photo"],
        "targets": ["gif"],
        "multi": True,
    },
    "images_to_pdf": {
        "label": "Фото → PDF",
        "description": "Собрать фотографии в один PDF",
        "icon": "i-folder",
        "inputs": EXTENSIONS["photo"],
        "targets": ["pdf"],
        "multi": True,
    },
    "rotate_image": {
        "label": "Повернуть фото",
        "description": "Поворот на 90°, 180° или 270°",
        "icon": "i-refresh",
        "inputs": EXTENSIONS["photo"],
        "targets": ["jpg", "png", "webp"],
        "multi": False,
    },
}

CHUNK_SIZE = 4 * 1024 * 1024
MAX_FILE_SIZE = 4 * 1024 * 1024 * 1024


def load_config() -> dict:
    defaults = {"outputDir": str(default_output_dir()), "theme": "light"}
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            defaults.update({k: v for k, v in data.items() if k in defaults})
    except Exception:
        pass
    return defaults


def default_output_dir() -> Path:
    home = Path.home()
    for candidate in (
        home / "OneDrive" / "Desktop",
        home / "Desktop",
        home / "Рабочий стол",
    ):
        if candidate.is_dir():
            return candidate / "BarConverter"
    return home / "BarConverter"


CONFIG = load_config()
STATE = {"jobs": {}, "order": [], "uploads": {}}
LOCK = threading.RLock()
STOP = threading.Event()
TRAY_STATE = {"icon": None, "server": None, "port": 0}


def save_config() -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        print("config save error:", exc)


def safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "file"


def unique_path(directory: Path, name: str) -> Path:
    stem, ext = os.path.splitext(name)
    candidate = directory / name
    index = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({index}){ext}"
        index += 1
    return candidate


# ---------------------------------------------------------------------------
# Конвертация
# ---------------------------------------------------------------------------


def update_job(job: dict, **fields) -> None:
    with LOCK:
        job.update(fields)


def run_process(args: list[str], job: dict, duration: float = 0.0) -> bool:
    """Запуск FFmpeg с чтением прогресса, без открытия окна консоли."""
    if STOP.is_set() or job.get("cancelled"):
        return False
    command = [
        FFMPEG,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-progress",
        "pipe:1",
        "-nostats",
        *args,
    ]
    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        update_job(job, status="error", error=str(exc))
        return False

    us_factor = 1_000_000.0
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if job.get("cancelled"):
            proc.terminate()
            break
        if line.startswith("out_time_us="):
            try:
                seconds = int(line.split("=", 1)[1]) / us_factor
                if duration > 0:
                    progress = min(99, int(seconds / duration * 100))
                    update_job(job, progress=max(job.get("progress", 0), progress))
            except (ValueError, ZeroDivisionError):
                pass
    error_text = proc.stderr.read().decode("utf-8", "replace").strip()
    proc.wait()

    if job.get("cancelled"):
        update_job(job, status="cancelled", progress=0)
        return False
    if proc.returncode != 0:
        update_job(job, status="error", error=error_text[-400:] or f"FFmpeg: код {proc.returncode}")
        return False
    return True


def media_duration(path: str) -> float:
    if not FFMPEG:
        return 0.0
    try:
        result = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", path],
            capture_output=True,
            text=True,
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
            timeout=30,
        )
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
        if match:
            h, m, s = match.groups()
            return int(h) * 3600 + int(m) * 60 + float(s)
    except Exception:
        pass
    return 0.0


def convert_image(job: dict, options: dict) -> bool:
    try:
        from PIL import Image, ImageOps, ImageSequence
    except ImportError:
        update_job(job, status="error", error="Для фото нужна библиотека Pillow")
        return False
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except Exception:
        pass

    target = job["target"]
    quality = int(options.get("quality", 88))
    animated = bool(options.get("animated", True))
    scale = float(options.get("scale", 100) or 100)
    max_w = int(options.get("maxWidth", 0) or 0)
    max_h = int(options.get("maxHeight", 0) or 0)

    try:
        with Image.open(job["source"]) as original:
            original.load()
            original = ImageOps.exif_transpose(original)
            frame_count = getattr(original, "n_frames", 1)
            keep_animation = animated and frame_count > 1 and target in ("gif", "webp")
            iterator = ImageSequence.Iterator(original) if keep_animation else [original]
            frames = []
            durations = []
            for frame in iterator:
                if job.get("cancelled"):
                    update_job(job, status="cancelled")
                    return False
                image = frame.convert("RGBA") if target in ("png", "webp", "gif", "ico") else frame.convert("RGB")
                if max_w or max_h:
                    image.thumbnail((max_w or 100000, max_h or 100000), Image.Resampling.LANCZOS)
                elif scale and scale != 100:
                    size = (max(1, round(image.width * scale / 100)), max(1, round(image.height * scale / 100)))
                    image = image.resize(size, Image.Resampling.LANCZOS)
                frames.append(image.copy())
                durations.append(int(frame.info.get("duration", 100) or 100))

        update_job(job, progress=60)
        first = frames[0]
        out = job["outputPath"]

        if target in ("gif", "webp") and keep_animation and len(frames) > 1:
            kwargs = dict(
                format=target.upper(),
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=0,
                optimize=True,
            )
            if target == "webp":
                kwargs["quality"] = quality
                kwargs["method"] = 4
            first.save(out, **kwargs)
        elif target == "jpg":
            background = Image.new("RGB", first.size, (255, 255, 255))
            background.paste(first, mask=first.getchannel("A") if "A" in first.getbands() else None)
            background.save(out, format="JPEG", quality=quality, optimize=True)
        elif target == "png":
            first.save(out, format="PNG", optimize=True)
        elif target == "webp":
            first.save(out, format="WEBP", quality=quality, method=4)
        elif target == "gif":
            first.convert("RGB").save(out, format="GIF", optimize=True)
        elif target == "bmp":
            first.convert("RGB").save(out, format="BMP")
        elif target == "tiff":
            first.save(out, format="TIFF")
        elif target == "ico":
            sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256) if s <= max(first.size)]
            first.save(out, format="ICO", sizes=sizes or [(first.width, first.height)])
        else:
            raise ValueError(f"Неизвестный формат: {target}")

        update_job(job, progress=100, status="done")
        return True
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
        return False


def audio_codec_args(target: str, bitrate: str) -> list[str]:
    codecs = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", f"{bitrate}k"],
        "wav": ["-c:a", "pcm_s16le"],
        "flac": ["-c:a", "flac", "-compression_level", "5"],
        "m4a": ["-c:a", "aac", "-b:a", f"{bitrate}k"],
        "aac": ["-c:a", "aac", "-b:a", f"{bitrate}k", "-f", "adts"],
        "ogg": ["-c:a", "libvorbis", "-b:a", f"{bitrate}k"],
        "opus": ["-c:a", "libopus", "-b:a", f"{bitrate}k"],
    }
    return codecs.get(target, codecs["mp3"])


def without_audio(args: list[str]) -> list[str]:
    result = []
    skip = False
    for index, value in enumerate(args):
        if skip:
            skip = False
            continue
        if value in ("-c:a", "-b:a"):
            skip = True
            continue
        result.append(value)
    return result + ["-an"]


def convert_media(job: dict, options: dict) -> bool:
    if not FFMPEG:
        update_job(job, status="error", error="FFmpeg не найден")
        return False

    target = job["target"]
    source = job["source"]
    out = job["outputPath"]
    duration = media_duration(source)
    bitrate = str(options.get("bitrate", 192))
    quality = str(options.get("quality", "medium"))
    scale = float(options.get("scale", 100) or 100)
    threads = str(options.get("threads", 2))

    crf = {"high": "18", "medium": "23", "small": "28"}.get(quality, "23")
    speed = {"fast": "veryfast", "medium": "faster", "quality": "medium"}.get(
        str(options.get("speed", "fast")), "veryfast"
    )

    vf_parts = []
    if scale and scale != 100:
        vf_parts.append(
            f"scale=trunc(iw*{scale / 100}/2)*2:trunc(ih*{scale / 100}/2)*2"
        )

    if job["category"] == "music" or job.get("operation") == "extract_audio":
        args = ["-i", source, "-vn", *audio_codec_args(target, bitrate), "-threads", threads, out]
        return run_process(args, job, duration)

    if target == "gif":
        fps = str(options.get("fps", 12))
        base = f"fps={fps}" + ("," + vf_parts[0] if vf_parts else "")
        filter_chain = f"[{base}]split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
        args = [
            "-i", source,
            "-vf", filter_chain,
            "-loop", "0",
            "-an",
            "-threads", threads,
            out,
        ]
        return run_process(args, job, duration)

    video_codecs = {
        "mp4": ["-c:v", "libx264", "-preset", speed, "-crf", crf, "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-c:a", "aac", "-b:a", f"{bitrate}k"],
        "mkv": ["-c:v", "libx264", "-preset", speed, "-crf", crf, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{bitrate}k"],
        "mov": ["-c:v", "libx264", "-preset", speed, "-crf", crf, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", f"{bitrate}k"],
        "avi": ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "libmp3lame", "-b:a", f"{bitrate}k"],
        "webm": ["-c:v", "libvpx-vp9", "-crf", crf, "-b:v", "0", "-row-mt", "1", "-deadline", "realtime", "-cpu-used", "4", "-c:a", "libopus", "-b:a", f"{bitrate}k"],
    }
    codec_args = video_codecs.get(target, video_codecs["mp4"])
    if job.get("mute"):
        codec_args = without_audio(codec_args)

    args = ["-i", source]
    if vf_parts:
        args += ["-vf", ",".join(vf_parts)]
    args += codec_args + ["-threads", threads, out]
    return run_process(args, job, duration)


def open_image(path: str):
    from PIL import Image, ImageOps

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except Exception:
        pass
    with Image.open(path) as source:
        source.load()
        return ImageOps.exif_transpose(source)


def tool_extract_frames(job: dict, options: dict) -> bool:
    if not FFMPEG:
        update_job(job, status="error", error="FFmpeg не найден")
        return False
    target = job["target"]
    interval = max(0.1, float(options.get("interval", 1) or 1))
    scale = float(options.get("scale", 100) or 100)
    filters = [f"fps={1 / interval:.6f}"]
    if scale and scale != 100:
        filters.append(f"scale=trunc(iw*{scale / 100}/2)*2:trunc(ih*{scale / 100}/2)*2")

    folder = UPLOADS / f"frames_{job['id']}"
    folder.mkdir(parents=True, exist_ok=True)
    pattern = folder / f"frame_%04d.{target}"
    args = ["-i", job["source"], "-vf", ",".join(filters)]
    if target == "jpg":
        args += ["-q:v", "2"]
    result = run_process(args + [str(pattern)], job, media_duration(job["source"]))
    files: list[Path] = []

    try:
        files = sorted(folder.glob(f"frame_*.{target}"))
        if result and files:
            with zipfile.ZipFile(job["outputPath"], "w", zipfile.ZIP_DEFLATED) as archive:
                for file in files:
                    archive.write(file, file.name)
            update_job(job, progress=100, status="done")
        elif result:
            update_job(job, status="error", error="В видео не найдено кадров")
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return result and bool(files)


def tool_images_to_gif(job: dict, options: dict) -> bool:
    try:
        from PIL import Image
    except ImportError:
        update_job(job, status="error", error="Для фото нужна библиотека Pillow")
        return False
    try:
        width = int(options.get("width", 480) or 0)
        duration = max(20, int(options.get("duration", 200) or 200))
        sources = job["sources"]
        frames = []
        for index, source in enumerate(sources):
            image = open_image(source).convert("RGB")
            if width:
                image.thumbnail((width, width), Image.Resampling.LANCZOS)
            frames.append(image.copy())
            update_job(job, progress=min(85, int((index + 1) / len(sources) * 85)))
        frames[0].save(
            job["outputPath"],
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=duration,
            loop=0,
            optimize=True,
        )
        update_job(job, progress=100, status="done")
        return True
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
        return False


def tool_images_to_pdf(job: dict, options: dict) -> bool:
    try:
        images = [open_image(source).convert("RGB") for source in job["sources"]]
        images[0].save(
            job["outputPath"],
            format="PDF",
            save_all=True,
            append_images=images[1:],
            resolution=100,
        )
        update_job(job, progress=100, status="done")
        return True
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
        return False


def tool_rotate_image(job: dict, options: dict) -> bool:
    try:
        from PIL import Image
    except ImportError:
        update_job(job, status="error", error="Для фото нужна библиотека Pillow")
        return False
    angle = int(options.get("angle", 90) or 90)
    transpose = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    try:
        image = open_image(job["source"]).transpose(transpose.get(angle, transpose[90]))
        target = job["target"]
        quality = int(options.get("quality", 90))
        if target == "jpg":
            image = image.convert("RGB")
            image.save(job["outputPath"], format="JPEG", quality=quality, optimize=True)
        elif target == "png":
            image.save(job["outputPath"], format="PNG", optimize=True)
        else:
            image.save(job["outputPath"], format="WEBP", quality=quality, method=4)
        update_job(job, progress=100, status="done")
        return True
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
        return False


def process_tool(job: dict, options: dict) -> bool:
    operation = job.get("operation")
    if operation == "extract_audio":
        return convert_media(job, options)
    if operation == "mute_video":
        job["mute"] = True
        return convert_media(job, options)
    if operation == "extract_frames":
        return tool_extract_frames(job, options)
    if operation == "images_to_gif":
        return tool_images_to_gif(job, options)
    if operation == "images_to_pdf":
        return tool_images_to_pdf(job, options)
    if operation == "rotate_image":
        return tool_rotate_image(job, options)
    update_job(job, status="error", error="Неизвестная операция")
    return False


def process_job(job: dict) -> None:
    with LOCK:
        job["status"] = "working"
        job["progress"] = 2
        job["startedAt"] = time.time()
    options = job.get("options") or {}
    try:
        if job.get("operation"):
            process_tool(job, options)
        elif job["category"] == "photo":
            convert_image(job, options)
        else:
            convert_media(job, options)
    except Exception as exc:
        update_job(job, status="error", error=str(exc)[:400])
    finally:
        with LOCK:
            job["finishedAt"] = time.time()
            if job["status"] == "working":
                job["status"] = "done"
                job["progress"] = 100
        try:
            upload_ids = job.get("uploadIds") or ([job["uploadId"]] if job.get("uploadId") else [])
            for upload_id in upload_ids:
                upload = STATE["uploads"].pop(upload_id, None)
                if upload:
                    Path(upload["path"]).unlink(missing_ok=True)
        except Exception:
            pass


def worker() -> None:
    while not STOP.is_set():
        job = None
        with LOCK:
            for job_id in STATE["order"]:
                candidate = STATE["jobs"].get(job_id)
                if candidate and candidate["status"] == "queued":
                    job = candidate
                    break
        if job is None:
            time.sleep(0.2)
            continue
        process_job(job)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def bring_window_to_front(folder_name: str) -> None:
    """Вывести окно Проводника с нужной папкой поверх приложения."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        deadline = time.time() + 5
        while time.time() < deadline:
            found = []

            def callback(hwnd, _param):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length:
                        title = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, title, length + 1)
                        class_name = ctypes.create_unicode_buffer(256)
                        user32.GetClassNameW(hwnd, class_name, 256)
                        if class_name.value in ("CabinetWClass", "ExploreWClass") and folder_name.lower() in title.value.lower():
                            found.append(hwnd)
                return True

            user32.EnumWindows(enum_proc(callback), 0)
            if found:
                hwnd = found[-1]
                user32.ShowWindow(hwnd, 9)
                user32.keybd_event(0x12, 0, 0, 0)
                user32.SetForegroundWindow(hwnd)
                user32.keybd_event(0x12, 0, 2, 0)
                return
            time.sleep(0.2)
    except Exception:
        pass


def open_in_explorer(target: str) -> tuple[bool, str]:
    output_root = Path(CONFIG["outputDir"]).resolve()
    try:
        candidate = Path(os.path.expanduser(target)).resolve()
    except Exception:
        candidate = output_root
    if candidate != output_root and output_root not in candidate.parents:
        candidate = output_root
    try:
        explorer = Path(os.environ.get("WINDIR", r"C:\Windows")) / "explorer.exe"
        subprocess.Popen([str(explorer), f"/n,{candidate}"], creationflags=CREATE_NO_WINDOW)
        threading.Thread(
            target=bring_window_to_front,
            args=(candidate.name or str(candidate),),
            daemon=True,
        ).start()
        return True, ""
    except Exception as exc:
        return False, str(exc)


class Handler(BaseHTTPRequestHandler):
    server_version = "BarConverter/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def send_json(self, data, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, body: bytes, content_type: str, status: int = 200, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return b""
        return self.rfile.read(length) if length > 0 else b""

    def read_json(self) -> dict:
        try:
            data = json.loads(self.read_body().decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def serve_static(self, path: str) -> None:
        relative = path.lstrip("/") or "index.html"
        target = (APP_DIR / relative).resolve()
        try:
            target.relative_to(APP_DIR.resolve())
        except ValueError:
            self.send_json({"error": "forbidden"}, 403)
            return
        if not target.is_file():
            self.send_json({"error": "not found"}, 404)
            return
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or "javascript" in content_type:
            content_type += "; charset=utf-8"
        self.send_text(target.read_bytes(), content_type)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/config":
            self.send_json(
                {
                    "outputDir": CONFIG["outputDir"],
                    "theme": CONFIG.get("theme", "light"),
                    "ffmpeg": bool(FFMPEG),
                    "formats": FORMATS,
                    "operations": {
                        key: {**operation, "inputs": sorted(operation["inputs"])}
                        for key, operation in OPERATIONS.items()
                    },
                    "version": "1.1.0",
                }
            )
            return

        if path == "/api/status":
            with LOCK:
                jobs = [STATE["jobs"][key] for key in STATE["order"] if key in STATE["jobs"]]
                self.send_json({"jobs": jobs, "active": sum(1 for j in jobs if j["status"] == "working")})
            return

        if path == "/api/browse":
            ok, error = open_in_explorer(query.get("path", [""])[0])
            self.send_json({"ok": ok} if ok else {"error": error}, 200 if ok else 500)
            return

        if path == "/api/download":
            job_id = query.get("job", [""])[0]
            with LOCK:
                job = STATE["jobs"].get(job_id)
            if not job or not job.get("outputPath") or not Path(job["outputPath"]).is_file():
                self.send_json({"error": "file not found"}, 404)
                return
            file = Path(job["outputPath"])
            from urllib.parse import quote

            self.send_text(
                file.read_bytes(),
                mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                extra={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.name)}"},
            )
            return

        if path == "/api/shutdown":
            self.send_json({"ok": True})
            shutdown_all()
            return

        if path.startswith("/api/"):
            self.send_json({"error": "unknown endpoint"}, 404)
            return

        self.serve_static(path)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if path == "/api/upload/start":
            data = self.read_json()
            name = safe_name(str(data.get("name", "file")))
            category = str(data.get("category", ""))
            operation = str(data.get("operation", ""))
            size = int(data.get("size", 0) or 0)
            allowed = EXTENSIONS.get(category)
            if category == "tools":
                if operation not in OPERATIONS:
                    self.send_json({"error": "Неизвестная операция"}, 400)
                    return
                allowed = OPERATIONS[operation]["inputs"]
            if allowed is None or Path(name).suffix.lower() not in allowed:
                self.send_json({"error": "Неподдерживаемый тип файла"}, 400)
                return
            if size > MAX_FILE_SIZE:
                self.send_json({"error": "Файл слишком большой (максимум 4 ГБ)"}, 413)
                return
            upload_id = uuid.uuid4().hex
            temp = UPLOADS / f"{upload_id}.part"
            with LOCK:
                STATE["uploads"][upload_id] = {
                    "uploadId": upload_id,
                    "path": str(temp), "name": name, "size": size,
                    "category": category, "operation": operation,
                }
            self.send_json({"uploadId": upload_id, "chunkSize": CHUNK_SIZE})
            return

        if path == "/api/upload/chunk":
            upload_id = query.get("id", [""])[0]
            with LOCK:
                upload = STATE["uploads"].get(upload_id)
            if not upload:
                self.send_json({"error": "upload not found"}, 404)
                return
            data = self.read_body()
            try:
                with open(upload["path"], "ab") as handle:
                    handle.write(data)
            except Exception as exc:
                self.send_json({"error": str(exc)}, 500)
                return
            self.send_json({"ok": True, "received": len(data)})
            return

        if path == "/api/upload/finish":
            upload_id = query.get("id", [""])[0]
            with LOCK:
                upload = STATE["uploads"].get(upload_id)
            if not upload:
                self.send_json({"error": "upload not found"}, 404)
                return
            actual = Path(upload["path"]).stat().st_size
            if upload["size"] and actual < upload["size"]:
                self.send_json({"error": "Файл передан не полностью", "received": actual}, 400)
                return
            self.send_json({"ok": True, "name": upload["name"], "size": actual})
            return

        if path == "/api/upload/cancel":
            upload_id = query.get("id", [""])[0]
            with LOCK:
                upload = STATE["uploads"].pop(upload_id, None)
            if upload:
                Path(upload["path"]).unlink(missing_ok=True)
            self.send_json({"ok": True})
            return

        if path == "/api/convert":
            data = self.read_json()
            category = str(data.get("category", ""))
            target = str(data.get("target", "")).lower()
            operation = str(data.get("operation", "")) or None
            options = data.get("options") or {}
            items = data.get("items") or []

            if category not in FORMATS:
                self.send_json({"error": "Неподдерживаемые параметры конвертации"}, 400)
                return
            if category == "tools":
                if operation not in OPERATIONS or target not in OPERATIONS[operation]["targets"]:
                    self.send_json({"error": "Неподдерживаемая операция"}, 400)
                    return
                needs_ffmpeg = operation not in ("images_to_gif", "images_to_pdf", "rotate_image")
            else:
                operation = None
                if target not in FORMATS[category]:
                    self.send_json({"error": "Неподдерживаемый формат"}, 400)
                    return
                needs_ffmpeg = category != "photo"
            if needs_ffmpeg and not FFMPEG:
                self.send_json({"error": "FFmpeg не найден"}, 400)
                return

            output_dir = Path(CONFIG["outputDir"])
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                self.send_json({"error": f"Не удалось создать папку: {exc}"}, 500)
                return

            batches = {str(item.get("uploadId", "")): str(item.get("batchId", "")) for item in items}

            def make_job(uploads: list[dict]) -> str:
                first = uploads[0]
                name = Path(first["name"]).stem + "." + target
                job_id = uuid.uuid4().hex
                sources = [upload["path"] for upload in uploads]
                job = {
                    "id": job_id,
                    "uploadId": first["uploadId"],
                    "uploadIds": [upload["uploadId"] for upload in uploads],
                    "name": first["name"] if len(uploads) == 1 else f"{Path(first['name']).stem} +{len(uploads) - 1}",
                    "size": sum(upload["size"] for upload in uploads),
                    "category": category,
                    "operation": operation,
                    "target": target,
                    "options": options,
                    "source": sources[0],
                    "sources": sources,
                    "outputPath": str(unique_path(output_dir, name)),
                    "outputName": name,
                    "status": "queued",
                    "progress": 0,
                    "error": "",
                }
                STATE["jobs"][job_id] = job
                STATE["order"].append(job_id)
                return job_id

            created = []
            with LOCK:
                valid = []
                for item in items:
                    upload_id = str(item.get("uploadId", ""))
                    upload = STATE["uploads"].get(upload_id)
                    if not upload or upload["category"] != category:
                        continue
                    if operation and upload.get("operation") != operation:
                        continue
                    valid.append(upload)

                job_for: dict[str, str] = {}
                if operation and OPERATIONS[operation]["multi"]:
                    groups: dict[str, list[dict]] = {}
                    for upload in valid:
                        batch_key = batches.get(upload["uploadId"], "") or "single"
                        groups.setdefault(batch_key, []).append(upload)
                    for uploads in groups.values():
                        job_id = make_job(uploads)
                        for upload in uploads:
                            job_for[upload["uploadId"]] = job_id
                else:
                    for upload in valid:
                        job_for[upload["uploadId"]] = make_job([upload])

                created = [job_for[upload["uploadId"]] for upload in valid]

            self.send_json({"jobs": created})
            return

        if path == "/api/cancel":
            job_id = query.get("id", [""])[0]
            with LOCK:
                job = STATE["jobs"].get(job_id)
                if job and job["status"] in ("queued", "working"):
                    if job["status"] == "queued":
                        job["status"] = "cancelled"
                    else:
                        job["cancelled"] = True
                    Path(job["outputPath"]).unlink(missing_ok=True)
            self.send_json({"ok": True})
            return

        if path == "/api/clear":
            with LOCK:
                for job_id in list(STATE["order"]):
                    job = STATE["jobs"].get(job_id)
                    if job and job["status"] in ("done", "error", "cancelled"):
                        STATE["jobs"].pop(job_id, None)
                        STATE["order"].remove(job_id)
            self.send_json({"ok": True})
            return

        if path == "/api/settings":
            data = self.read_json()
            output_dir = str(data.get("outputDir", "")).strip()
            theme = str(data.get("theme", CONFIG.get("theme", "light")))
            if output_dir:
                try:
                    expanded = os.path.expanduser(os.path.expandvars(output_dir))
                    Path(expanded).mkdir(parents=True, exist_ok=True)
                    CONFIG["outputDir"] = str(Path(expanded).resolve())
                except Exception as exc:
                    self.send_json({"error": f"Не удалось создать папку: {exc}"}, 400)
                    return
            CONFIG["theme"] = "dark" if theme == "dark" else "light"
            save_config()
            self.send_json({"ok": True, **CONFIG})
            return

        if path == "/api/browse":
            data = self.read_json()
            ok, error = open_in_explorer(str(data.get("path", "")))
            self.send_json({"ok": ok} if ok else {"error": error}, 200 if ok else 500)
            return

        if path == "/api/pick-folder":
            folder = choose_output_folder()
            self.send_json({"folder": folder})
            return

        self.send_json({"error": "unknown endpoint"}, 404)


def launch_window(port: int) -> None:
    """Открыть приложение отдельным окном без панели браузера."""
    url = f"http://127.0.0.1:{port}"
    browsers = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    )
    for browser in browsers:
        if Path(browser).is_file():
            try:
                subprocess.Popen(
                    [
                        browser,
                        f"--app={url}",
                        "--window-size=1240,900",
                        "--window-name=BarConverter",
                        "--no-first-run",
                        "--disable-features=Translate",
                    ],
                    creationflags=CREATE_NO_WINDOW,
                )
                return
            except Exception:
                break
    webbrowser.open(url)


def bring_folder_dialog_to_front() -> None:
    """Вывести системный диалог выбора папки поверх окна приложения."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        deadline = time.time() + 8
        while time.time() < deadline:
            found = []

            def callback(hwnd, _param):
                if user32.IsWindowVisible(hwnd):
                    class_name = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, class_name, 256)
                    if class_name.value == "#32770":
                        length = user32.GetWindowTextLengthW(hwnd)
                        title = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, title, length + 1)
                        if "папку" in title.value.lower() or "folder" in title.value.lower():
                            found.append(hwnd)
                return True

            user32.EnumWindows(enum_proc(callback), 0)
            if found:
                hwnd = found[-1]
                user32.ShowWindow(hwnd, 9)
                user32.keybd_event(0x12, 0, 0, 0)
                user32.SetForegroundWindow(hwnd)
                user32.keybd_event(0x12, 0, 2, 0)
                return
            time.sleep(0.2)
    except Exception:
        pass


def pick_folder_dialog(initial: str) -> str:
    """Показать системный диалог выбора папки в отдельном процессе.

    Tkinter нельзя вызывать из потока HTTP-обработчика, поэтому используем
    штатный FolderBrowserDialog через PowerShell — он работает и в exe.
    """
    script = """
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$shell = New-Object -ComObject Shell.Application
$folder = $shell.BrowseForFolder(0, 'Выберите любую папку для результатов', 81, 0)
if ($folder -ne $null) { Write-Output $folder.Self.Path }
"""
    try:
        process = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=bring_folder_dialog_to_front, daemon=True).start()
        stdout, _stderr = process.communicate(timeout=180)
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        return lines[-1] if lines else ""
    except Exception:
        return ""


def choose_output_folder() -> str:
    """Выбрать и сохранить папку результатов."""
    folder = pick_folder_dialog(CONFIG["outputDir"])
    if folder:
        CONFIG["outputDir"] = str(Path(folder).resolve())
        save_config()
        return CONFIG["outputDir"]
    return ""


def shutdown_all() -> None:
    STOP.set()
    icon = TRAY_STATE.get("icon")
    if icon is not None:
        try:
            icon.stop()
        except Exception:
            pass
    server = TRAY_STATE.get("server")
    if server is not None:
        threading.Thread(target=server.shutdown, daemon=True).start()


def tray_open(_icon, _item) -> None:
    launch_window(TRAY_STATE["port"])


def tray_show_folder(_icon, _item) -> None:
    try:
        os.startfile(CONFIG["outputDir"])
    except Exception:
        pass


def tray_change_folder(icon, _item) -> None:
    folder = choose_output_folder()
    if folder:
        try:
            icon.notify(f"Результаты: {folder}", "BarConverter")
        except Exception:
            pass
        launch_window(TRAY_STATE["port"])


def tray_exit(_icon, _item) -> None:
    shutdown_all()


def start_tray(port: int, server) -> None:
    """Иконка в системном трее с быстрыми действиями."""
    try:
        import pystray
        from PIL import Image
    except Exception:
        return

    image_path = APP_DIR / "icon.png"
    if not image_path.is_file():
        return

    TRAY_STATE.update({"port": port, "server": server})
    menu = pystray.Menu(
        pystray.MenuItem("Открыть BarConverter", tray_open, default=True),
        pystray.MenuItem("Папка результатов", tray_show_folder),
        pystray.MenuItem("Изменить папку...", tray_change_folder),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выход", tray_exit),
    )
    try:
        icon = pystray.Icon("BarConverter", Image.open(image_path), "BarConverter", menu)
        TRAY_STATE["icon"] = icon
        threading.Thread(target=icon.run, daemon=True).start()
    except Exception:
        TRAY_STATE["icon"] = None


def main() -> None:
    if FROZEN:
        port_file = RUNTIME / "port.txt"
        if port_file.is_file():
            try:
                old_port = port_file.read_text(encoding="ascii").strip()
                urllib.request.urlopen(f"http://127.0.0.1:{old_port}/api/config", timeout=1).read()
                launch_window(int(old_port))
                return
            except Exception:
                port_file.unlink(missing_ok=True)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    (RUNTIME / "port.txt").write_text(str(port), encoding="ascii")
    (RUNTIME / "pid.txt").write_text(str(os.getpid()), encoding="ascii")
    threading.Thread(target=worker, daemon=True).start()
    TRAY_STATE["server"] = server
    TRAY_STATE["port"] = port
    if FROZEN:
        start_tray(port, server)
        launch_window(port)
    print(f"BarConverter: http://127.0.0.1:{port}")
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        (RUNTIME / "port.txt").unlink(missing_ok=True)
        (RUNTIME / "pid.txt").unlink(missing_ok=True)
        STOP.set()
        icon = TRAY_STATE.get("icon")
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        server.server_close()


if __name__ == "__main__":
    main()
