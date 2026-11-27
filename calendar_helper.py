from datetime import datetime, timedelta
import re
from typing import Optional
from urllib.parse import urlencode

def create_gcal_link(title: str, start_iso: str, end_iso: Optional[str] = None, details: str = "", location: str = "") -> str:
    """
    Генерирует ссылку предпросмотра Google Календаря.
    start_iso: формат YYYYMMDDTHHMMSS или YYYYMMDD
    """
    clean_start = re.sub(r"[^0-9T]", "", start_iso)
    if len(clean_start) == 8:
        clean_start = f"{clean_start}T235900"
    
    if not end_iso:
        try:
            dt = datetime.strptime(clean_start[:15], "%Y%m%dT%H%M%S")
            end_iso = (dt + timedelta(hours=1)).strftime("%Y%m%dT%H%M%S")
        except Exception:
            end_iso = clean_start
    else:
        end_iso = re.sub(r"[^0-9T]", "", end_iso)
        if len(end_iso) == 8:
            end_iso = f"{end_iso}T235900"

    base = "https://calendar.google.com/calendar/render?action=TEMPLATE"
    params = {
        "text": title.strip(),
        "dates": f"{clean_start}/{end_iso}",
        "details": details.strip(),
        "location": location.strip(),
    }
    filtered_params = {k: v for k, v in params.items() if v}
    return base + "&" + urlencode(filtered_params)

def enrich_with_calendar_links(text: str) -> str:
    """
    Находит теги [CALENDAR_EVENT: title | YYYYMMDDTHHMMSS | details | location]
    и преобразует их в кликабельные кнопки подтверждения Google Calendar.
    """
    pattern = re.compile(
        r"\[CALENDAR_EVENT:\s*(.*?)\s*\|\s*([^|]+?)\s*\|\s*(.*?)(?:\|\s*([^\]]*))?\]",
        re.IGNORECASE
    )

    def replacer(match):
        title = match.group(1).strip()
        raw_date = match.group(2).strip()
        details = match.group(3).strip()
        loc = (match.group(4) or "").strip()

        # Нормализация даты
        digits_only = re.sub(r"[^0-9]", "", raw_date)
        if len(digits_only) >= 8:
            if len(digits_only) >= 12:
                start_iso = f"{digits_only[:8]}T{digits_only[8:14]}"
            else:
                start_iso = f"{digits_only[:8]}T235900"
        else:
            # Если дата не распознана, берем текущий год
            return ""

        link = create_gcal_link(title, start_iso, details=details, location=loc)
        return f"\n\n  👉 [🗓 Подтвердить и добавить в Календарь]({link})\n"

    result = pattern.sub(replacer, text)
    # Нормализуем переносы строк (максимум 2 подряд, т.е. одна пустая строка между блоками)
    return re.sub(r"\n{3,}", "\n\n", result)

