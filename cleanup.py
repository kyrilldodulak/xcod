"""Очищення тимчасових файлів і даних."""

import tempfile
from pathlib import Path


def _temp_files(root: Path) -> list[Path]:
    """Файли промпту (у них увесь контекст) і png, що лишились після перерваного знімка."""
    return [*root.glob(".system_prompt_*.txt"), *Path(tempfile.gettempdir()).glob("xcod_*.png")]


def _remove(victims) -> int:
    n = 0
    for f in victims:
        try:
            f.unlink()
            n += 1
        except OSError:
            pass
    return n


def remove_temp(root: Path) -> int:
    return _remove(_temp_files(root))


def purge(root: Path, log_dir: Path, daily_logs: bool = False) -> int:
    """Тимчасові файли й кадри logs/last_shot; за бажанням і денні журнали."""
    victims = _temp_files(root) + list((log_dir / "last_shot").glob("*"))
    if daily_logs:
        victims += log_dir.glob("????-??-??.md")
    return _remove(victims)
