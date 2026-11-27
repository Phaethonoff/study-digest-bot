"""
Быстрая авторизация userbot в Telegram через QR-код (без ожидания СМС и кодов).

Работает и локально, и на сервере по ssh: QR-код рисуется прямо в терминале.

Использование:
    python login_qr.py                  # сессия из TELEGRAM_SESSION_NAME (.env)
    python login_qr.py new_session      # войти в отдельный файл new_session.session,
                                        # не трогая работающую сессию бота

На сервере запускайте с ssh -t (нужен интерактивный терминал для пароля 2FA):
    ssh -t root@<сервер> "cd /root/tg_digest && venv/bin/python login_qr.py new_session"
"""

import asyncio
import getpass
import os
import sys

from dotenv import load_dotenv
import qrcode
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

QR_ATTEMPTS = 5          # сколько раз обновлять QR-код, если не успели отсканировать
QR_WAIT_SECONDS = 60


def show_qr(url: str) -> None:
    """Рисует QR-код в терминале; на Windows дополнительно открывает картинку."""
    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    qr.make(fit=True)
    print()
    try:
        # Светлые квадраты на тёмном фоне — так QR читается в тёмных терминалах
        qr.print_ascii(invert=True)
    except UnicodeEncodeError:
        print("(Терминал не умеет рисовать QR-код. Откройте картинку telegram_login_qr.png)")
    if sys.platform == "win32":
        path = os.path.abspath("telegram_login_qr.png")
        qrcode.make(url).save(path)
        try:
            os.startfile(path)
        except Exception:
            pass
    print()


async def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv()
    api_id_raw = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    session_name = sys.argv[1] if len(sys.argv) > 1 else os.getenv("TELEGRAM_SESSION_NAME", "digest_user_session")
    session_name = session_name.removesuffix(".session")

    if not api_id_raw or not api_hash:
        print("Ошибка: Сначала укажите TELEGRAM_API_ID и TELEGRAM_API_HASH в .env")
        sys.exit(1)

    client = TelegramClient(session_name, int(api_id_raw.strip()), api_hash.strip())

    print("=" * 60)
    print(f"📲 Авторизация в Telegram через QR-код (файл сессии: {session_name}.session)")
    print("=" * 60)
    print("Подключение к серверам Telegram...")
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        user_name = f"{me.first_name or ''} {me.last_name or ''}".strip() or me.username or str(me.id)
        print(f"✅ Эта сессия уже авторизована: {user_name} (@{me.username or 'нет юзернейма'}), ID {me.id}")
        await client.disconnect()
        return

    print("\nИнструкция:")
    print("1. Откройте Telegram на телефоне с НУЖНЫМ аккаунтом")
    print("2. Настройки → Устройства → Подключить устройство")
    print("   (Settings → Devices → Link Desktop Device)")
    print("3. Наведите камеру на QR-код ниже.")

    qr_login = await client.qr_login()
    user = None
    for attempt in range(1, QR_ATTEMPTS + 1):
        show_qr(qr_login.url)
        print(f"Ожидание сканирования (попытка {attempt} из {QR_ATTEMPTS}, до {QR_WAIT_SECONDS} сек)...")
        try:
            user = await qr_login.wait(timeout=QR_WAIT_SECONDS)
            break
        except SessionPasswordNeededError:
            print("\n🔒 Включена двухфакторная аутентификация (2FA).")
            password = getpass.getpass("Введите ваш облачный пароль Telegram (символы не отображаются): ")
            user = await client.sign_in(password=password)
            break
        except asyncio.TimeoutError:
            if attempt < QR_ATTEMPTS:
                print("⏱ QR-код устарел, показываю новый...")
                await qr_login.recreate()

    if user is None:
        print("\n⏱ Время ожидания истекло. Запустите скрипт заново.")
        await client.disconnect()
        return

    user_name = f"{user.first_name or ''} {user.last_name or ''}".strip() or user.username or str(user.id)
    print("=" * 60)
    print(f"🎉 УСПЕШНО! Вы вошли как: {user_name} (@{user.username or 'нет'}), ID {user.id}")
    print(f"Файл сессии '{session_name}.session' сохранён.")
    print("=" * 60)

    try:
        os.remove(os.path.abspath("telegram_login_qr.png"))
    except OSError:
        pass

    await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nАвторизация прервана.")
    except Exception as exc:
        print(f"\nОшибка: {exc}")
