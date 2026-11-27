# 🚀 Study Digest Bot: Smart University Assistant for Telegram

An intelligent, autonomous ETL & LLM pipeline powered by **Telethon MTProto**, **Telegram Bot API**, and **Google Gemini AI**.
Built to monitor high-volume university chat streams, extract schedules and homework deadlines, synthesize daily morning briefings, and dispatch actionable calendar events.

> Документация на русском: [USER_GUIDE.md](USER_GUIDE.md) (для пользователей бота).

---

## 📌 Features

* 📡 **Dual-Engine Telegram Architecture:** an MTProto UserBot ingests messages from student groups (read-only), and a Bot API instance answers commands and posts briefings.
* 🔒 **Access control:** the bot answers only the owner and members of the course chats; personal notes are owner-only.
* 🧠 **LLM Synthesis (Google Gemini):** condenses hundreds of noisy chat messages, board photos and voice notes into concise, structured summaries with source links.
* 💸 **Quota-aware Gemini engine:** one model fallback chain (`gemini-3.8-flash` → `gemini-3.6-flash` → `gemini-3.5-flash-lite`), daily quota tracking, response cache, token budget, per-user daily limits.
* ⏰ **Deadline database:** deadlines are extracted incrementally (JSON schema) from new messages only; `/hw` and `/exams` answer instantly, reminders go out 24 h and 3 h before each deadline.
* 📅 **Schedule:** live Google Sheets timetable for group B, built-in timetable for group A (`/today a`), `/now` shows the current class and room.
* ❓ **Q&A and catch-up:** `/ask` answers questions from the chat history with links, `/missed N` summarizes the last N days.
* 🎙 **Voice notes:** transcribed once and cached.
* 🗓 **Google Calendar:** one-click "add to calendar" links for every deadline.

---

## 🛠 Tech Stack

* **Language:** Python 3.12+ (asyncio)
* **Libraries:** Telethon, `google-genai`, python-dotenv, qrcode
* **Infrastructure:** Ubuntu VPS (systemd service) / Windows for local development

---

## 🚀 Quick Start

### 1. Clone the repository
```bash
git clone https://github.com/<your-username>/study-digest-bot.git
cd study-digest-bot
```

### 2. Create a virtual environment and install dependencies
```bash
python -m venv venv
# Windows:
.\venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r requirements.txt
```

### 3. Configure environment variables
Copy `.env.example` to `.env` and fill in your credentials and chat IDs (no chat IDs are hard-coded; use `python list_chats.py` to find them):
```bash
cp .env.example .env
```

### 4. Log in the UserBot (QR code in the terminal)
```bash
python login_qr.py
```

### 5. Run
```bash
# Background listener (commands, morning briefing, deadline reminders):
python main.py --listen

# Or post one digest of new messages right now:
python main.py
```

### 6. Tests (no network needed)
```bash
python -m unittest discover -s tests -v
```

---

## 🔒 Security Note
* Credentials (`.env`), Telegram sessions (`*.session`), SSH keys and runtime data (`*.json`) are excluded via `.gitignore`.
* A Telegram session file gives full access to the account without a password — never share or commit it.

---

## 📄 License
MIT License
