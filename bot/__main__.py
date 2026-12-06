"""Start the Telegram bot with configuration from the environment."""

import argparse
import logging
import os
from pathlib import Path

from telegram.error import TelegramError
from telegram.ext import Application

from .handlers import ArchiveBot
from .limits import Limits
from .routing import OpenAIRouter, RouteQuestion


def build_application(token: str, path: Path, profile: str, chat_ids: set[int], limits: Limits,
                      route_question: RouteQuestion | None = None) -> Application:
    application = Application.builder().token(token).concurrent_updates(8).build()
    ArchiveBot(path, profile, chat_ids, limits, route_question).register(application)

    async def log_error(update, context) -> None:
        logging.getLogger(__name__).warning("Telegram handler failed (%s)", type(context.error).__name__)

    application.add_error_handler(log_error)
    return application


def run(*, fallback_token: str | None = None, skip_updates: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TG_TOKEN") or fallback_token
    if not token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN before starting the bot.")
    try:
        chat_ids = {int(value) for value in os.environ.get("PODLODKA_CHAT_IDS", "").split(",") if value.strip()}
        owner_ids = {int(value) for value in os.environ.get("PODLODKA_OWNER_IDS", "").split(",") if value.strip()}
        per_user = int(os.environ.get("PODLODKA_DAILY_PER_USER", "10"))
        shared = int(os.environ.get("PODLODKA_DAILY_SHARED", "100"))
        owner_daily = int(os.environ.get("PODLODKA_DAILY_OWNER", "0"))
        team_chat = os.environ.get("PODLODKA_TEAM_CHAT_ID", "").strip()
        team_chat_id = int(team_chat) if team_chat else None
        team_per_user = int(os.environ.get("PODLODKA_TEAM_DAILY_PER_USER", "40"))
        team_shared = int(os.environ.get("PODLODKA_TEAM_DAILY_SHARED", "200"))
        if min(per_user, shared, team_per_user, team_shared) < 1 or owner_daily < 0:
            raise ValueError
    except ValueError:
        raise SystemExit(
            "Use comma-separated integer Telegram IDs, positive participant limits, "
            "and a nonnegative owner limit (0 means unlimited)."
        ) from None
    profile = os.environ.get("NOTEBOOKLM_PROFILE", "personal")
    path = Path(os.environ.get("PODLODKA_CATALOG", "bot/data/catalog.json")).expanduser()
    database = Path(os.environ.get("PODLODKA_LIMITS_DB", "bot/data/limits.sqlite3")).expanduser()
    limits = Limits(database, owner_ids, per_user=per_user, shared=shared, owner_daily=owner_daily,
                    team_chat_id=team_chat_id, team_per_user=team_per_user, team_shared=team_shared)
    openai_key = os.environ.get("PODLODKA_OPENAI_API_KEY", "").strip()
    route_question = OpenAIRouter(openai_key).route if openai_key else None
    application = build_application(token, path, profile, chat_ids, limits, route_question)
    try:
        application.run_polling(allowed_updates=["message"], drop_pending_updates=skip_updates)
    except TelegramError as error:
        raise SystemExit(f"Telegram startup failed ({type(error).__name__}). Check the bot token and connection.") from None


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Podlodka NotebookLM Telegram bot.")
    parser.add_argument("--skip-updates", action="store_true", help="Discard pending Telegram updates on startup.")
    run(skip_updates=parser.parse_args().skip_updates)


if __name__ == "__main__":
    main()
