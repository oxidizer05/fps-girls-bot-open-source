# FPS Girls Telegram Bot

FPS Girls is a community for women's esports. The bot helps editors find news, prepare Telegram drafts, plan cross-posts, and look up tournament information.

## Run locally

Create and activate a Python 3.12 virtual environment.

    python -m venv .venv
    python -m pip install -r requirements.txt

Copy .env.example to .env. Set BOT_TOKEN, OWNER_CHAT_ID (the operator's numeric Telegram user ID), and OPENAI_API_KEY. Keep .env private.

    python fps_girls_bot.py

The bot stores local state under DATA_DIR. Use a persistent volume for a hosted instance. Set publishing destinations and external integrations through environment variables.

## Liquipedia

/liqui, /liquistats, and /liquiwatch provide page references, statistics, and private change monitoring. The bot reads tournament data through LiquipediaDB when LIQUIPEDIA_DB_API_KEY is configured. The MediaWiki API-based Apify integration still supports profile and team lookups. Set APIFY_TOKEN for those lookups. Replies credit Liquipedia and link to the source.

Use /liquistats with a Liquipedia tournament URL or an alias (cs2, valorant, r6, apex). Use /liquistats draft plus the URL or alias to save an editable Telegram draft. /liquistats saved lists tournament snapshots on the persistent data volume.

## Tests

Run each tests/test_*.py file in a separate Python process. Several test modules patch global state.

## License

The source code is licensed under GPL-3.0-only. See [LICENSE](LICENSE). The bundled fonts have their own licenses in assets/fonts.
