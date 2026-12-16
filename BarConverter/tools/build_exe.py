"""Пересборка BarConverter.exe: python tools/build_exe.py

Требуется: pip install -r requirements.txt pyinstaller
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
BIN.mkdir(exist_ok=True)

# FFmpeg: сначала локальная копия из vendor (если есть), иначе — из imageio-ffmpeg.
ffmpeg_source = None
vendor_ffmpeg = ROOT / "vendor" / "imageio_ffmpeg" / "binaries" / "ffmpeg-win-x86_64-v9.0.2.exe"
if vendor_ffmpeg.is_file():
    ffmpeg_source = vendor_ffmpeg
else:
    try:
        import imageio_ffmpeg

        candidate = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if candidate.is_file():
            ffmpeg_source = candidate
    except Exception:
        pass

if ffmpeg_source is not None:
    target = BIN / "ffmpeg.exe"
    if not target.exists() or target.stat().st_size != ffmpeg_source.stat().st_size:
        shutil.copy2(ffmpeg_source, target)
        print("FFmpeg скопирован в bin/")
else:
    print("ВНИМАНИЕ: FFmpeg не найден — exe соберётся без него (аудио/видео не будут работать).")

command = [
    sys.executable, "-m", "PyInstaller",
    "--noconfirm", "--clean", "--onefile", "--windowed",
    "--name", "BarConverter",
    "--icon", str(ROOT / "icon.ico"),
    "--add-data", f"{ROOT / 'app'};app",
    "--add-data", f"{BIN};bin",
    "--hidden-import", "pillow_heif",
    "--hidden-import", "pystray",
    "--hidden-import", "pystray._win32",
]
vendor = ROOT / "vendor"
if vendor.is_dir():
    command += ["--paths", str(vendor)]
command += [
    "--distpath", str(ROOT / "dist"),
    "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT / "build"),
    str(ROOT / "server.py"),
]

# PyInstaller не может удалить уже существующий exe в изолированной среде —
# переименовываем его перед сборкой.
existing = ROOT / "dist" / "BarConverter.exe"
if existing.exists():
    previous = existing.with_name("BarConverter_previous.exe")
    if previous.exists():
        previous.unlink()
    existing.rename(previous)

subprocess.run(command, cwd=ROOT, check=True)
print("Готово:", ROOT / "dist" / "BarConverter.exe")
