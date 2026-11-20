# Telegram Business Personal Assistant Bot (with Google Gemini)

An automated personal assistant bot for Telegram Business that drafts and sends intelligent replies in your personal style, using your personal profile and Google Gemini.

---

## 1. What It Does

- **Telegram Business Integration**: Connects via Telegram's native **Chatbots** feature (*Settings → Telegram Business → Chatbots*). When someone messages your personal Telegram account, the bot drafts a response on your behalf.
- **Personalized Voice**: Draws biographical context, knowledge, tone, and communication style from `profile.md`.
- **Powered by Google Gemini**: Uses the official `google-genai` Python SDK with models like `gemini-2.5-flash` or `gemini-2.5-pro` using your Gemini API key from [Google AI Studio](https://aistudio.google.com/).
- **Safe by Default (Preview Mode)**: Starts with `AUTO_SEND=false`. Incoming messages and generated drafts are printed to logs and saved to `data/previews.jsonl` without sending anything to Telegram. When satisfied, set `AUTO_SEND=true`.
- **Chat Selection**: The bot does not use any code allowlist. Telegram itself determines which chats the bot can see in *Settings → Telegram Business → Chatbots*.

---

## 2. Behavior Table

| Event / Scenario | Bot Action |
|---|---|
| **Foreign account connection** | Connection is ignored; warning logged. |
| **Which chats to answer** | Controlled strictly by Telegram Business settings. |
| **Owner writes in chat** | Logged as `owner`. Triggers `OWNER_TAKEOVER_MINUTES` silence window so the bot doesn't interfere. |
| **Message from another bot** | Ignored (`ignored_bot`). |
| **Duplicate message** | Deduplicated via `SeenMessages` and ignored (`duplicate`). Persists across restarts. |
| **Service messages** | Ignored as `unsupported`. Stickers and media are converted to descriptive text tags (e.g. `[photo] caption`, `[sticker] 👍`). |
| **Conversation ended / uninformative** | Model returns `[SKIP]`; bot suppresses reply (`skipped`). |
| **Rate limit (429 / Quota)** | Enters cooldown until reset time. In auto-send mode, alerts the owner once. |
| **API error or timeout** | Logged cleanly; nothing sent to chat. |
| **Pre-send verification** | In auto-send mode, re-checks if owner typed during generation and re-verifies Telegram Business permissions before sending. |
| **Long messages** | Automatically split into chunks of ≤ 4000 characters. |

---

## 3. Owner Commands (Private Chat with Bot)

When you message your bot directly:
- `/start` — Uzbek instructions, status overview, setup guide.
- `/status` — Displays current mode (PREVIEW / AUTO-SEND), running state, and active chat metrics.
- `/pause` — Pauses the bot. Persists across restarts.
- `/resume` — Resumes the bot and clears all limits and takeover timers.

When anyone else messages the bot directly:
- `/start` returns a polite notice explaining this is a personal assistant bot and asks them to message your personal profile directly. All other messages from strangers are ignored.

---

## 4. Local Setup and Development

### Prerequisites
- Python 3.9+ (Python 3.12 recommended)
- Git

### 1. Create Virtual Environment and Install Dependencies
```bash
python -m venv .venv

# On Linux / macOS:
source .venv/bin/activate

# On Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -r requirements-dev.txt
```

### 2. Configure Environment
```bash
cp .env.example .env
chmod 600 .env  # on Unix
```

Edit `.env`:
```env
TELEGRAM_BOT_TOKEN=123456789:ABCdefGHIjklMNOpqrsTUVwxyz
OWNER_ID=12345678
AUTO_SEND=false
GEMINI_API_KEY=your_gemini_api_key_from_ai_studio
GEMINI_MODEL=gemini-2.5-flash
```

### 3. Test Gemini Connectivity (No Telegram Needed)
```bash
python bot.py --check-gemini
```

### 4. Test Sample Reply (No Telegram Needed)
```bash
python bot.py --try "Salom, bugun bo'shmisan?"
python bot.py --try "Привет, как дела?"
python bot.py --try "Hey, are you free for a call?"
```

### 5. Run Offline Test Suite
```bash
pytest
```

---

## 5. Deploy to Railway

1. **Get your Gemini API Key**:
   - Go to [Google AI Studio](https://aistudio.google.com/).
   - Click **Get API key** and copy your key.
2. **Create Telegram Bot**:
   - Open Telegram and message [@BotFather](https://t.me/BotFather).
   - Send `/newbot`, choose a name and username.
   - In @BotFather, open **Bot Settings → Business Mode → Turn on**.
   - Get your numerical Telegram ID using [@userinfobot](https://t.me/userinfobot).
3. **Push to Private GitHub Repository**:
   - Make sure your repo is **private** (since `profile.md` is copied into the Docker image).
   - Push code to `main`.
4. **Create Railway Project**:
   - In [Railway](https://railway.com/), click **New Project → Deploy from GitHub repo**.
   - Select your repository.
5. **Set Environment Variables**:
   In Railway Service → **Variables** (Raw Editor):
   ```env
   TELEGRAM_BOT_TOKEN=your_bot_token
   OWNER_ID=your_numerical_telegram_id
   GEMINI_API_KEY=your_gemini_api_key
   GEMINI_MODEL=gemini-2.5-flash
   AUTO_SEND=false
   ```
6. **Attach Volume**:
   - In Railway canvas, right click (or Cmd+K / Ctrl+K) → **Volume**.
   - Attach to your service and set Mount Path to:
     ```
     /app/data
     ```
   *(Crucial: without this Volume, chat history, pause states, and rate limits will reset on redeployment).*
7. **Verify Logs**:
   - Check Railway deploy logs:
     `Bot @yourbot is running!`
     `Mode: PREVIEW`
     `Gemini Auth: API key from environment variables`
8. **Connect Telegram Business**:
   - In Telegram: **Settings → Telegram Business → Chatbots** (requires Telegram Premium).
   - Enter your bot's username.
   - Select which chats the bot can see and enable **Reply to messages**.
9. **Go Live**:
   - When preview logs look great, change `AUTO_SEND` to `true` in Railway Variables.
