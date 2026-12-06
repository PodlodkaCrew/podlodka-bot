"""Telegram commands and the small in-memory request queue."""

import asyncio
import logging
import time
from contextlib import suppress
from pathlib import Path
from random import choice

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, MessageEntity, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import CommandHandler, ContextTypes, MessageHandler, filters

from .formatting import FormattedAnswer, telegram_messages
from .knowledge import Audience, Catalog, CatalogUnavailable, LoginRequired, UsageLimit, ask_notebook, render_answer
from .limits import Limits
from .routing import ROUTING_UNAVAILABLE, RouteQuestion, RoutingUnavailable


LOG = logging.getLogger(__name__)
PRIVATE_HELP = (
    "Привет! Я бот «Подлодки» 🎧 Помогаю найти выпуск и вспомнить, что мы в нём обсуждали.\n\n"
    "Спроси меня в чате «Подлодки» — напиши <code>/podlodka@{username}</code> и свой вопрос. "
    '<a href="https://t.me/podlodka">Перейти в чат</a>\n\n'
    "Хочешь спросить один на один? Открой наш архив в NotebookLM и задай вопрос там."
)
OWNER_HELP = (
    "🎧 Привет! Спроси меня о любом выпуске или теме из архива. "
    "Можно начать с «Какой выпуск послушать про RAG?»\n\n/limits — сколько вопросов осталось."
)
GROUP_HELP = (
    "🎧 Помогу найти выпуск или вспомнить, что о теме говорили в «Подлодке». "
    "Напиши @{username} и свой вопрос или ответь на моё сообщение.\n\n"
    "/limits@{username} — сколько вопросов осталось на сегодня."
)
BUSY = "Я пока разбираюсь с другими вопросами. Загляни через минутку 🎧"
COOLDOWN = "Дай мне полминуты между вопросами, и продолжим 🎧"
TEAM_COOLDOWN = "Дай мне 10 секунд между вопросами, и продолжим 🎧"
ARCHIVE_PROGRESS = (
    "🎧 Побежал шуршать токенами. Сейчас вернусь!",
    "🤿 Ныряю в архив. Всплыву со ссылками.",
    "📼 Перематываю «Подлодку» до нужного места.",
    "🔦 Подсвечиваю тёмные уголки архива.",
    "📡 Пингую прошлые выпуски. Кто-то должен откликнуться.",
    "🧭 Сверяюсь с картой подводных холиваров.",
    "🛟 Выуживаю из архива то самое «мы уже про это говорили».",
    "🧰 Достаю из архива шестигранник. Сейчас разберёмся.",
    "🐙 Запускаю поиск в восемь щупалец.",
    "🎙️ Микрофон на паузу, архив на поиск.",
    "📚 Листаю наши разговоры. Закладка уже наготове.",
    "🐟 Закинул вопрос в архив. Жду, что клюнет.",
)
EPISODE_PROGRESS = (
    "🗂️ В архиве {episodes}. Ищу, где мы уже об этом спорили.",
    "🎧 У меня на борту {episodes}. Сейчас найду подходящее.",
    "🧭 Прокладываю маршрут по архиву. На карте {episodes}.",
    "📻 В эфире тишина, а за кулисами {episodes}. Ищу нужный разговор.",
)
HOUR_PROGRESS = (
    "⏳ В архиве примерно {hours} записей. Ищу нужный фрагмент.",
    "🎚️ Примерно {hours} аудио. Кручу ручку до нужного места.",
    "🐋 Примерно {hours} разговоров. Сейчас вынырну с ответом.",
)
YEAR_PROGRESS = "🕰️ В архиве есть выпуски с {year} года. Отматываю до нужного разговора."
PERSONAL_LIMIT = (
    "На сегодня твои вопросы в Telegram закончились. После полуночи по Кипру можно будет спрашивать снова. "
    "А пока тот же архив открыт в NotebookLM."
)
SHARED_LIMIT = (
    "Мы на сегодня израсходовали общий запас вопросов в чате. Он пополнится в полночь по Кипру. "
    "А прямо сейчас можно спросить в NotebookLM."
)
NOTEBOOK_LIMIT = (
    "У бота закончилась квота NotebookLM. Ты можешь открыть тот же архив под своим Google-аккаунтом "
    "и продолжить там."
)
NOTEBOOK_BUTTON = "🎧 Спросить в NotebookLM"
ARCHIVE_MAINTENANCE = "⚙️ Архив «Подлодки» сейчас на обслуживании. Загляни чуть позже."
OWNER_RELOGIN = (
    "🔑 Боту нужен повторный вход в Google, чтобы снова отвечать по архиву «Подлодки». "
    "Открой окно входа на сервере и войди под аккаунтом с доступом к Podlodka Episodes."
)


def russian_count(number: int, forms: tuple[str, str, str]) -> str:
    if 11 <= number % 100 <= 14:
        form = forms[2]
    else:
        last_digit = number % 10
        form = forms[0] if last_digit == 1 else forms[1] if 2 <= last_digit <= 4 else forms[2]
    return f"{number:,}".replace(",", " ") + f" {form}"


def archive_progress(catalog: Catalog | None) -> str:
    lines = list(ARCHIVE_PROGRESS)
    if catalog is None:
        return choice(lines)

    episodes = {episode.number: episode for group in catalog.sources.values() for episode in group}
    values = {"episodes": russian_count(len(episodes), ("выпуск", "выпуска", "выпусков"))}
    if episodes:
        lines.extend(EPISODE_PROGRESS)
    durations = [episode.duration_seconds or 0 for episode in episodes.values()]
    hours = round(sum(durations) / 3600)
    if hours and all(durations):
        values["hours"] = russian_count(hours, ("час", "часа", "часов"))
        lines.extend(HOUR_PROGRESS)
    years = [episode.published_year for episode in episodes.values() if episode.published_year]
    if years:
        values["year"] = str(min(years))
        lines.append(YEAR_PROGRESS)
    return choice(lines).format(**values)


class ArchiveBot:
    def __init__(self, path: Path, profile: str, chat_ids: set[int], limits: Limits,
                 route_question: RouteQuestion | None = None):
        self.path = path
        self.profile = profile
        self.chat_ids = set(chat_ids)
        if limits.team_chat_id is not None:
            self.chat_ids.add(limits.team_chat_id)
        self.limits = limits
        self.route_question = route_question
        self.slot = asyncio.Lock()
        self.inflight = 0
        self.recent: dict[tuple[bool, int], float] = {}
        self.login_notified = limits.notified_of_login_failure()
        self.login_notice_retries: dict[int, float] = {}

    def register(self, application) -> None:
        private = filters.ChatType.PRIVATE
        owner = filters.User(user_id=self.limits.owner_ids)
        application.add_handler(MessageHandler(private & ~owner, self.private_notebook_link))
        application.add_handler(CommandHandler(["start", "help"], self.help))
        application.add_handler(CommandHandler("id", self.chat_id))
        application.add_handler(CommandHandler("limits", self.show_limits))
        application.add_handler(CommandHandler(["podlodka", "recommend"], self.command))
        application.add_handler(MessageHandler(private & owner & filters.TEXT & ~filters.COMMAND, self.private_question))
        addressed = filters.REPLY | filters.Entity(MessageEntity.MENTION) | filters.Entity(MessageEntity.TEXT_MENTION)
        group_text = filters.ChatType.GROUPS & filters.Chat(chat_id=self.chat_ids) & filters.TEXT & ~filters.COMMAND
        application.add_handler(MessageHandler(group_text & addressed, self.group_message))

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if message and self.allowed(message):
            await message.reply_text(self.help_text(message, context), do_quote=True)

    async def chat_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message and update.effective_user and update.effective_user.id in self.limits.owner_ids:
            await update.message.reply_text(str(update.message.chat_id), do_quote=True)

    def allowed(self, message: Message) -> bool:
        if not message.from_user or message.from_user.is_bot or message.sender_chat is not None:
            return False
        if message.chat.type == "private":
            return message.from_user.id in self.limits.owner_ids
        return message.chat.type in {"group", "supergroup"} and message.chat_id in self.chat_ids

    @staticmethod
    def help_text(message: Message, context: ContextTypes.DEFAULT_TYPE) -> str:
        if message.chat.type == "private":
            return OWNER_HELP
        return GROUP_HELP.format(username=context.bot.username)

    @staticmethod
    async def deliver(message: Message, text: str, *, progress: Message | None = None,
                      quote: bool = True, **kwargs) -> None:
        if progress is not None:
            try:
                await progress.edit_text(text, **kwargs)
                return
            except TelegramError as error:
                LOG.warning("Could not edit archive progress (%s)", type(error).__name__)
        await message.reply_text(text, do_quote=quote, **kwargs)
        if progress is not None:
            with suppress(TelegramError):
                await progress.delete()

    async def reply_with_notebook(self, message: Message, text: str, *, quote: bool = True,
                                  progress: Message | None = None, **kwargs) -> None:
        try:
            notebook_url = Catalog.read_notebook_url(self.path)
        except CatalogUnavailable:
            LOG.warning("NotebookLM link unavailable in episode catalog")
            await self.deliver(message, f"{text}\n\nСсылка на архив сейчас недоступна. Загляни чуть позже.",
                               progress=progress, quote=quote, **kwargs)
            return
        button = InlineKeyboardButton(NOTEBOOK_BUTTON, url=notebook_url)
        await self.deliver(message, text, quote=quote, progress=progress,
                           reply_markup=InlineKeyboardMarkup([[button]]), **kwargs)

    async def show_limits(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if not message or not self.allowed(message):
            return
        personal, shared = self.limits.remaining(message.from_user.id, message.chat_id)
        if personal is None:
            await message.reply_text(
                "У тебя нет дневного лимита в боте. Ответы идут за счёт квоты твоего аккаунта в NotebookLM.",
                do_quote=True,
            )
            return
        reply = f"Твой остаток на сегодня — {personal}. Счётчик обновится в полночь по Кипру."
        if shared is not None:
            reply += f" Общий остаток для участников — {shared}."
        if personal == 0 or shared == 0:
            await self.reply_with_notebook(message, reply + " А пока можно спросить в NotebookLM.")
        else:
            await message.reply_text(reply, do_quote=True)

    async def private_notebook_link(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message:
            await self.reply_with_notebook(
                update.message, PRIVATE_HELP.format(username=context.bot.username), quote=False,
                parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            )

    async def private_question(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message:
            await self.respond(update.message, context, update.message.text or "")

    async def command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message:
            # Keep the original question as typed, apart from the Telegram command.
            parts = (update.message.text or "").split(maxsplit=1)
            await self.respond(update.message, context, parts[1] if len(parts) == 2 else "")

    async def group_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if not message or not message.text:
            return
        username = f"@{context.bot.username}".casefold()
        entities = message.parse_entities([MessageEntity.MENTION, MessageEntity.TEXT_MENTION])
        mentions = [
            entity for entity, label in entities.items()
            if (entity.type == MessageEntity.MENTION and label.casefold() == username)
            or (entity.user and entity.user.id == context.bot.id)
        ]
        if mentions:
            # Telegram entity offsets count UTF-16 code units.
            question = bytearray(message.text.encode("utf-16-le"))
            for entity in sorted(mentions, key=lambda mention: mention.offset, reverse=True):
                del question[2 * entity.offset:2 * (entity.offset + entity.length)]
            await self.respond(message, context, question.decode("utf-16-le").strip(" ,:\t\n"))
            return
        parent = message.reply_to_message
        if parent and parent.from_user and parent.from_user.id == context.bot.id:
            await self.respond(message, context, message.text)

    async def respond(self, message: Message, context: ContextTypes.DEFAULT_TYPE, question: str) -> None:
        if not self.allowed(message):
            return
        question = question.strip()
        if not question:
            await message.reply_text(self.help_text(message, context), do_quote=True)
            return
        if len(question) > 2000:
            await message.reply_text("Сократи вопрос до 2 000 символов. Можно начать с самого главного.", do_quote=True)
            return
        if self.inflight >= 3:
            await message.reply_text(BUSY, do_quote=True)
            return

        sender = message.from_user.id
        team = message.chat_id == self.limits.team_chat_id
        cooldown_key = (team, sender)
        now = time.monotonic()
        self.recent = {user: until for user, until in self.recent.items() if until > now}
        if cooldown_key in self.recent:
            personal, shared = self.limits.remaining(sender, message.chat_id)
            if personal == 0 or shared == 0:
                await self.reply_with_notebook(message, PERSONAL_LIMIT if personal == 0 else SHARED_LIMIT)
            else:
                await message.reply_text(TEAM_COOLDOWN if team else COOLDOWN, do_quote=True)
            return
        self.recent[cooldown_key] = now + (10 if team else 30)
        self.inflight += 1
        link = False
        progress = None
        try:
            try:
                await asyncio.wait_for(self.slot.acquire(), timeout=60)
            except TimeoutError:
                answer = BUSY
            else:
                try:
                    decision = await self.route_question(question) if self.route_question else None
                    if decision is not None and not decision.archive:
                        answer = decision.text
                    else:
                        budget = self.limits.reserve(message.chat_id, message.message_id, sender)
                        if budget == "duplicate":
                            return
                        if budget == "accepted":
                            catalog = None
                            with suppress(CatalogUnavailable):
                                catalog = Catalog.read(self.path)
                            try:
                                progress = await message.reply_text(archive_progress(catalog), do_quote=True)
                            except TelegramError as error:
                                LOG.debug("Could not show archive progress (%s)", type(error).__name__)
                            answer = await self.answer(message, context, question, catalog=catalog)
                        else:
                            answer = PERSONAL_LIMIT if budget == "personal" else SHARED_LIMIT
                            link = True
                finally:
                    self.slot.release()
        except RoutingUnavailable as error:
            LOG.warning("OpenAI routing unavailable (%s)", error)
            answer = ROUTING_UNAVAILABLE
        except UsageLimit:
            answer = NOTEBOOK_LIMIT
            link = True
        finally:
            self.inflight -= 1
        if link:
            await self.reply_with_notebook(message, answer, progress=progress)
        else:
            for part in telegram_messages(answer):
                await self.deliver(message, part.text, progress=progress, entities=part.entities or None,
                                   disable_web_page_preview=True)
                progress = None

    async def answer(self, message: Message, context: ContextTypes.DEFAULT_TYPE, question: str, *,
                     catalog: Catalog | None = None) -> str | FormattedAnswer:
        started = time.monotonic()
        indicator = asyncio.create_task(self.typing(message, context))
        try:
            if catalog is None:
                catalog = Catalog.read(self.path)
            audience: Audience = "public"
            if message.chat.type == "private":
                audience = "private"
            elif self.limits.team_chat_id is not None and message.chat_id == self.limits.team_chat_id:
                audience = "team"
            result = await asyncio.to_thread(ask_notebook, self.profile, catalog, question, audience=audience)
            if self.login_notified or self.login_notice_retries:
                self.limits.clear_login_alerts()
                self.login_notified.clear()
                self.login_notice_retries.clear()
            LOG.info("NotebookLM completed in %.1fs", time.monotonic() - started)
            return render_answer(result, catalog)
        except LoginRequired:
            LOG.warning("NotebookLM login required for the configured profile")
            if message.chat.type == "private":
                return OWNER_RELOGIN
            await self.notify_login_required(context)
            return ARCHIVE_MAINTENANCE
        except UsageLimit:
            LOG.warning("NotebookLM usage limit")
            raise
        except CatalogUnavailable:
            LOG.warning("Episode catalog unavailable")
            return "Каталог выпусков сейчас не открывается. Попробуй чуть позже."
        except Exception as error:
            LOG.warning("NotebookLM query failed (%s)", type(error).__name__)
            return "На этот раз ответ из архива не пришёл. Попробуй задать вопрос чуть позже."
        finally:
            indicator.cancel()
            with suppress(asyncio.CancelledError):
                await indicator

    async def notify_login_required(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = time.monotonic()
        for owner_id in self.limits.owner_ids - self.login_notified:
            if self.login_notice_retries.get(owner_id, 0) > now:
                continue
            try:
                await context.bot.send_message(chat_id=owner_id, text=OWNER_RELOGIN)
            except TelegramError as error:
                self.login_notice_retries[owner_id] = now + 600
                LOG.warning("NotebookLM login notice could not be sent (%s)", type(error).__name__)
            else:
                self.limits.remember_login_alert(owner_id)
                self.login_notified.add(owner_id)

    @staticmethod
    async def typing(message: Message, context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            while True:
                await context.bot.send_chat_action(
                    message.chat_id, "typing", message_thread_id=message.message_thread_id
                )
                await asyncio.sleep(4)
        except TelegramError:
            LOG.debug("Telegram typing indicator unavailable")
