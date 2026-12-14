"""Папки контексту: пошук файлів, читання, склеювання, словник термінів для whisper."""

import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from config import CONTEXT_DIR, norm_path, which

TEXT_EXT = {".py", ".c", ".cpp", ".h", ".hpp", ".cs", ".java", ".js", ".ts", ".tsx", ".jsx", ".go",
            ".rs", ".kt", ".swift", ".sql", ".md", ".txt", ".json", ".yaml", ".yml", ".toml",
            ".html", ".css", ".sh", ".m", ".r", ".asm", ".s", ".tex", ".csv", ".ipynb"}
DOC_EXT = {".pdf", ".docx"}
SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", ".idea", ".vscode",
             "build", "dist", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".next", "target"}
MAX_FILE_BYTES = 1_500_000
CHARS_PER_TOKEN = 2.1  # заміряно на українському тексті з кодом: 144 тис. символів = 70 тис. токенів


def est_tokens(chars: int) -> int:
    return int(chars / CHARS_PER_TOKEN)


@dataclass
class Folder:
    key: str            # як зберігається в налаштуваннях
    name: str           # як показується
    path: Path
    external: bool
    files: list[Path] = field(default_factory=list)


def _scan(path: Path) -> list[Path]:
    out = []
    for p in sorted(path.rglob("*")):
        if any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(path).parts):
            continue
        if p.is_file() and p.suffix.lower() in TEXT_EXT | DOC_EXT and p.stat().st_size <= MAX_FILE_BYTES:
            out.append(p)
    return out


def list_folders(external: list[str]) -> list[Folder]:
    CONTEXT_DIR.mkdir(exist_ok=True)
    folders = []
    for d in sorted(CONTEXT_DIR.iterdir()):
        if d.is_dir() and not d.name.startswith("."):
            folders.append(Folder(d.name, d.name, d, False, _scan(d)))
    for ext in external:
        p = Path(ext).expanduser()
        if p.is_dir():
            folders.append(Folder(norm_path(ext), f"{p.name}  ({p.parent})", p, True, _scan(p)))
    return folders


_cache: dict[Path, tuple[float, str]] = {}


def read_file(p: Path) -> str:
    mtime = p.stat().st_mtime
    hit = _cache.get(p)
    if hit and hit[0] == mtime:
        return hit[1]
    ext = p.suffix.lower()
    text = ""
    try:
        if ext in TEXT_EXT:
            text = p.read_text(errors="replace")
        elif ext == ".pdf" and which("pdftotext"):
            text = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True,
                                  text=True, timeout=60).stdout
        elif ext == ".docx" and which("pandoc"):
            text = subprocess.run(["pandoc", str(p), "-t", "plain"], capture_output=True,
                                  text=True, timeout=60).stdout
    except Exception as e:  # noqa: BLE001
        text = f"[не вдалося прочитати: {e}]"
    _cache[p] = (mtime, text)
    return text


def build_context(folders: list[Folder], selected: set[str], excluded: set[str]) -> tuple[str, int, int]:
    """Склеює вибрані файли. Порядок стабільний, щоб кеш промпту не скидався."""
    parts, n_files = [], 0
    for f in folders:
        if f.key not in selected:
            continue
        chunks = []
        for p in f.files:
            if str(p) in excluded:
                continue
            text = read_file(p).strip()
            if text:
                chunks.append(f'<file name="{p.relative_to(f.path)}">\n{text}\n</file>')
                n_files += 1
        if chunks:
            parts.append(f'<context folder="{f.path.name}">\n' + "\n\n".join(chunks) + "\n</context>")
    text = "\n\n".join(parts)
    return text, n_files, est_tokens(len(text))


_STOP = {"The", "This", "That", "These", "If", "For", "In", "On", "At", "To", "And", "Or", "Not", "With",
         "From", "By", "As", "It", "Is", "Are", "Be", "We", "You", "I", "A", "An", "Of", "Do", "Use",
         "True", "False", "None", "Self", "Returns", "Args", "Note", "See", "TODO", "OK", "Yes", "No",
         "README", "Python3", "Path", "List", "Dict", "Optional", "Any", "Type", "Example", "Default"}
_TOKEN = re.compile(r"(?<![\w\\+-])[A-Za-z][A-Za-z0-9+#.-]{1,24}(?![\w+-])")  # не після \ (LaTeX)


_CYR = re.compile(r"[а-яіїєґА-ЯІЇЄҐ]")


_VOCAB_LINE = re.compile(r"^\s*(?:[-*>]\s*)?\**Словник\**\s*:\s*(.+)$", re.M | re.I)


def manual_terms(text: str) -> list[str]:
    """Терміни, вписані вручну рядком "Словник: PuLP, HiGHS, ..." у будь-якому файлі контексту."""
    out: list[str] = []
    for m in _VOCAB_LINE.finditer(text):
        for t in re.split(r"[,;]", m.group(1)):
            t = t.strip().strip("`*.").strip()
            if t and len(t) <= 40 and t not in out:
                out.append(t)
    return out


def _auto_terms(text: str, limit: int = 45) -> list[str]:
    """Терміни латиницею, які whisper без підказки пише кирилицею (PuLP, HiGHS, BatchNorm...).
    Рахуємо лише в рядках з кирилицею: це проза, якою про них говорять; код і логи відсіюються."""
    counts: Counter = Counter()
    for line in text.splitlines():
        if not _CYR.search(line):
            continue
        for m in _TOKEN.finditer(line):
            t = m.group(0).rstrip(".-")
            if t in _STOP or "_" in t or "." in t or len(t) < 2 or ("+" in t and t not in ("C++",)):
                continue
            letters = [c for c in t if c.isalpha()]
            digits = any(c.isdigit() for c in t)
            mixed = any(c.isupper() for c in t[1:]) and any(c.islower() for c in t)
            allcaps = len(letters) >= 2 and all(c.isupper() for c in letters)
            if digits and len(t) < 3:
                continue  # A1, x2, F1
            if len(letters) < 2 or (len(t) <= 3 and t[0].islower()):
                continue  # уламки формул: k-1, rN, dN
            if mixed or allcaps or (digits and letters):
                counts[t] += 2  # PuLP, HiGHS, MTZ, INT8: головна ціль словника
            elif t[0].isupper():
                counts[t] += 1  # Python, Docker: слабша вага
    return [t for t, c in counts.most_common() if c >= 3][:limit]


def extract_terms(text: str, limit: int = 45) -> list[str]:
    """Спершу ручний словник, далі автоматично знайдені терміни, разом не більше limit."""
    terms = manual_terms(text)
    for t in _auto_terms(text, limit):
        if len(terms) >= limit:
            break
        if t not in terms:
            terms.append(t)
    return terms[:limit]
