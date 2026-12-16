"""Шляхи, налаштування, оточення."""

import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONTEXT_DIR = ROOT / "context"
LOG_DIR = ROOT / "logs"
MODELS_DIR = ROOT / "models"
SETTINGS_FILE = ROOT / "settings.json"

# При запуску з .app у PATH лише /usr/bin:/bin, тому claude, pdftotext, pandoc треба шукати самим
EXTRA_PATH = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]

DEFAULTS = {
    "contexts": [],          # вибрані папки: шляхи відносно context/ або абсолютні
    "excluded_files": [],    # вимкнені файли всередині вибраних папок (абсолютні шляхи)
    "hidden_folders": [],  # папки з context/, прибрані зі списку (на диску лишаються)
    "external_folders": [],  # папки поза context/, додані кнопкою
    "model": "mix",
    "quality": "low",        # effort: low = швидко, medium = ретельніше
    "language": "uk",
    "whisper": "turbo",
    "vocab": True,
    "auto": True,
    "early": True,
    "on_top": True,
    "hide_capture": True,   # вікна Xcod не потрапляють у демонстрацію екрана й запис
    "device": None,
    "geometry": None,       # місце й розмір вікна з минулого запуску
}


def fix_path():
    parts = os.environ.get("PATH", "").split(":")
    for p in EXTRA_PATH:
        if p not in parts:
            parts.append(p)
    os.environ["PATH"] = ":".join(x for x in parts if x)


def which(name: str) -> str | None:
    return shutil.which(name)


def load_dotenv():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))


def load_settings() -> dict:
    data = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            data.update(json.loads(SETTINGS_FILE.read_text()))
        except (json.JSONDecodeError, OSError):
            pass
    # шляхи до папок в одному вигляді (без "/" в кінці, без ~), інакше одна папка рахується як дві
    for k in ("external_folders", "hidden_folders", "contexts"):
        out = []
        for x in data.get(k, []):
            x = norm_path(x)
            if x not in out:
                out.append(x)
        data[k] = out
    return data


def norm_path(x: str) -> str:
    """Абсолютні шляхи нормалізуються; короткі імена папок з context/ лишаються як є."""
    if "/" not in x and not x.startswith("~"):
        return x
    return str(Path(x).expanduser().resolve())


def save_settings(data: dict):
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(SETTINGS_FILE)
