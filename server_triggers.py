"""
Локальные команды для бота прямо на сервере, без Telegram.

Кто имеет доступ к серверу, кладёт в папку triggers/ (рядом с main.py) файл с именем команды:

    touch triggers/hw            # то же, что /hw обновить
    echo 5 > triggers/hw_rescan  # то же, что /hw перепроверить 5 (по умолчанию 3 дня, максимум 14)

Фоновый цикл бота раз в ~25 секунд забирает такие файлы (удаляет их) и выполняет команды.
Итог пишется в triggers/result.json. В чаты бот при этом ничего не отправляет.
"""

import os
import re
from typing import Any, Dict, List, Optional, Tuple

from timeutil import atomic_write_json, bishkek_now

TRIGGER_DIR = "triggers"
RESULT_FILE = "result.json"
COMMANDS = ("hw", "hw_rescan")
DEFAULT_RESCAN_DAYS = 3
MAX_RESCAN_DAYS = 14


def _rescan_days(raw: str) -> int:
    m = re.search(r"\d+", raw or "")
    days = int(m.group()) if m else DEFAULT_RESCAN_DAYS
    return min(max(days, 1), MAX_RESCAN_DAYS)


def take_triggers(trigger_dir: str = TRIGGER_DIR) -> List[Tuple[str, Optional[int]]]:
    """
    Забирает файлы-команды из папки (и удаляет их), возвращает список (команда, дней для перепроверки).
    Неизвестные файлы не трогает. Если папки нет, создаёт её.
    """
    os.makedirs(trigger_dir, exist_ok=True)
    taken: List[Tuple[str, Optional[int]]] = []
    for name in COMMANDS:
        path = os.path.join(trigger_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read(100)
            os.remove(path)
        except OSError:
            continue
        taken.append((name, _rescan_days(content) if name == "hw_rescan" else None))
    return taken


def write_result(
    command: str,
    started: str,
    counts: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
    trigger_dir: str = TRIGGER_DIR,
) -> Dict[str, Any]:
    result = {
        "command": command,
        "started": started,
        "finished": bishkek_now().isoformat(timespec="seconds"),
        "ok": error is None,
    }
    if counts is not None:
        result["counts"] = counts
    if error is not None:
        result["error"] = error
    atomic_write_json(os.path.join(trigger_dir, RESULT_FILE), result)
    return result
