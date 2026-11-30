# BeastX Save Restricted Bot

A customized and reorganized Telegram bot for saving/retrieving Telegram content through post links.

---

## Quiz Group Cloner

The dedicated `quiz_cloner/app.py` worker copies a supergroup’s visible history into a new private group or an existing destination you administer. It forwards quizzes as native Telegram polls, keeps forum topics and albums together, and repairs internal links in index posts using the destination message IDs confirmed by Telegram. The final pass reads the edited indexes back and restores their pins.

Set `CLONE_API_ID`, `CLONE_API_HASH`, `CLONE_BOT_TOKEN`, `CLONE_OWNER_ID` and a persistent private `CLONE_STATE_DIR` in the hosting environment. Install `quiz_cloner/requirements.txt` and start `python3 quiz_cloner/app.py run`.

1. Open the dedicated bot and send `/login`. Choose **Scan QR with Telegram** or **Phone and code · private terminal**. For phone login, run `python3 quiz_cloner/app.py login-phone` in the host’s private interactive terminal with the same environment, enter your Telegram number and code there, then select **Check login** in the bot. An account with two-step verification can enter its password at the private terminal prompt.
2. Send `/clone`, provide a source group link, choose **Create a new group** or supply an existing destination, then select **Start clone**.
3. Use `/status` for counts, verification results and the destination link. Use `/report` for individual source IDs and exceptions. After a restart, `/resume` continues a saved job. If a delivery was interrupted before Telegram confirmed its IDs, the bot prompts for reconciliation first.

Telegram content protection and forwarding restrictions apply. A deleted quiz target cannot be mapped, and links inside native poll questions cannot be edited. The report identifies these cases. Index URL buttons that need new targets become clickable text with the same labels.

## BeastX

This distribution has been reorganized into a simpler structure and branded as **BeastX**.

### Official Links

- Update Channel: **@Beastx_Bots**
- Support: **@Beastx_Support**
- Developer / Maintainer of this customized build: **@Godmrunal**

## Credits & Attribution

This project is based on existing open-source work. Upstream attribution is retained here for the previous modification/source.

- **Previous modification/source attribution:** Tech VJ / VJBots
- **BeastX customization, reorganization and branding:** [@Godmrunal](https://github.com/Godmrunal)

The BeastX customization does not claim ownership of the upstream code.

---

## Project Structure

```text
BeastX/
├── main.py
├── app.py
├── requirements.txt
├── .env.example
├── .gitignore
├── Procfile
├── Dockerfile
├── runtime.txt
├── run cmd.txt
└── README.md
```

The previous `beastx/` and `database/` packages were consolidated into **`main.py`**.

**Telegram session files, virtual environments, `.env` files and other secrets are intentionally excluded from this repository.**

---

## Environment Variables

Copy `.env.example` as a reference and configure the variables in your hosting provider's environment-variable/settings panel.

| Variable | Required | Description |
|---|---|---|
| `BOT_TOKEN` | Yes | Bot token from BotFather |
| `API_ID` | Yes | Telegram API ID |
| `API_HASH` | Yes | Telegram API hash |
| `ADMINS` | Yes | Telegram user ID allowed to use `/broadcast` |
| `DB_URI` | Yes | MongoDB connection URI |
| `DB_NAME` | No | MongoDB database name; default: `beastxsavecontentbot` |
| `LOGIN_SYSTEM` | No | `True` enables `/login`; default: `True` |
| `STRING_SESSION` | Conditional | Required when `LOGIN_SYSTEM=False` |
| `CHANNEL_ID` | No | Optional channel ID used by the project configuration |
| `WAITING_TIME` | No | Delay between processed messages; default: `10` |
| `ERROR_MESSAGE` | No | Enable/disable error messages; default: `True` |

### Security

**Never commit real credentials to GitHub.** This includes:

- Bot tokens
- Telegram API ID/API hash when treated as private deployment configuration
- MongoDB usernames/passwords/URIs
- Telegram session files
- String sessions
- `.env` files

If a credential has previously been committed to a public repository, rotate/revoke it before publishing the repository.

---

## Installation

```bash
python -m venv venv
```

Windows CMD:

```bat
venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Linux/macOS:

```bash
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Configure the required environment variables, then run:

```bash
python main.py
```

---

## Commands

- `/start` — Start the bot
- `/help` — Show usage instructions
- `/login` — Create/store a Telegram session
- `/logout` — Remove the stored session
- `/cancel` — Cancel an ongoing task
- `/broadcast` — Broadcast a replied message (admin only)

---

## Usage

### Public chats

Send the Telegram post link.

### Private chats

Send the invite link first if the configured account is not already a member, then send the post link.

### Bot chats

Use the `/b/` format:

```text
https://t.me/b/botusername/4321
```

### Multiple posts

Use a range:

```text
https://t.me/xxxx/1001-1010
https://t.me/c/xxxx/101-120
```

---

## 🚀 Free Deployment on Koyeb

You can deploy BeastX for free on **Koyeb** using your GitHub repository and environment variables.

### YouTube Deployment Tutorial

📺 **Deploy BeastX on Koyeb for Free — Full Setup Tutorial**

> 🎥 YouTube tutorial link will be added here.

The tutorial will cover:

- Uploading the project to GitHub
- Connecting GitHub to Koyeb
- Creating the Koyeb service
- Adding environment variables
- Deploying the bot
- Checking the logs
- Testing the bot after deployment

---

## Deployment

### Procfile-based hosts

The included `Procfile` starts the bot with:

```bash
python3 main.py
```

### Web health endpoint

The included Flask app exposes `/` and returns a simple health message. To run it separately:

```bash
gunicorn app:app
```

### Docker

A Dockerfile is included for container-based deployment. Configure environment variables in the deployment platform rather than putting secrets in the image or repository.

---

## License / Upstream Notice

Check the upstream project's license and terms before redistributing or modifying this project. This repository keeps the previous source attribution listed above.

## Handler Notes

The command handlers are explicitly registered on the actual `Bot` instance because the project was consolidated into one file. The catch-all text handler excludes command messages so `/start`, `/help`, `/cancel`, `/login`, `/logout`, and `/broadcast` reach their dedicated handlers.
