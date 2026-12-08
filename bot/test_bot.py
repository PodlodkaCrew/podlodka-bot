import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import Application, ExtBot
from telegram.request import BaseRequest
from typer import Exit

from bot.export_catalog import duration_seconds, export
from bot.formatting import telegram_messages
from bot.handlers import (
    ARCHIVE_MAINTENANCE, ARCHIVE_PROGRESS, ArchiveBot, NOTEBOOK_BUTTON, NOTEBOOK_LIMIT, OWNER_HELP, OWNER_RELOGIN,
    HOUR_PROGRESS, PERSONAL_LIMIT, PRIVATE_HELP, SHARED_LIMIT, TEAM_COOLDOWN, archive_progress,
)
from bot.knowledge import Catalog, Episode, LoginRequired, NO_EVIDENCE, UsageLimit, ask_notebook, render_answer
from bot.limits import Limits
from bot.routing import DEFAULT_MODEL, ROUTING_UNAVAILABLE, OpenAIRouter, RoutingDecision, RoutingUnavailable


NOTEBOOK = "3e9b9b08-d472-43d1-b22e-9eda67327e16"
NOTEBOOK_URL = f"https://notebook.google.com/notebook/{NOTEBOOK}"
SINGLE = "034d26aa-a9b2-4c80-a597-d1469b372b95"
PAIR = "e9ad320a-faa5-4c75-9e54-055a81075c64"
INDEX = "9672b29a-1e1f-461d-803b-966c32b35734"
READER_URL = "https://notebook.google.com/notebook/41ac3684-c157-429f-97ef-c5b9e2d43120"
ONE = Episode(1, "Первый выпуск", "https://podlodka.io/1")
TWO = Episode(2, "Второй выпуск", "https://podlodka.io/2")
CATALOG = Catalog(NOTEBOOK, {SINGLE: (ONE,), PAIR: (ONE, TWO)})
FORUM = {"id": -100, "type": "supergroup", "is_forum": True}
BOT_USER = {"id": 123, "is_bot": True, "first_name": "Podlodka", "username": "podlodka_test_bot"}
MEMBER = {"id": 41, "is_bot": False, "first_name": "Tester"}
PROGRESS_MESSAGE = ARCHIVE_PROGRESS[0]


class FakeTelegram(BaseRequest):
    def __init__(self):
        self.messages = []
        self.pending = {}
        self.progress = []
        self.next_message_id = 25

    @property
    def read_timeout(self):
        return None

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **options):
        endpoint = url.rsplit("/", 1)[-1]
        if endpoint == "getMe":
            result = BOT_USER
        elif endpoint in {"sendMessage", "editMessageText"}:
            params = request_data.parameters
            if endpoint == "editMessageText":
                message_id = params["message_id"]
                params = {**self.pending.pop(message_id), **params}
                self.messages.append(params)
            else:
                message_id = self.next_message_id
                self.next_message_id += 1
                if params["text"] == PROGRESS_MESSAGE:
                    self.pending[message_id] = params
                    self.progress.append(params)
                else:
                    self.messages.append(params)
            chat_id = params["chat_id"]
            recipient = FORUM if chat_id == FORUM["id"] else {"id": chat_id, "type": "private"}
            result = {"message_id": message_id, "date": 0, "chat": recipient, "text": params["text"]}
        else:
            raise AssertionError(endpoint)
        return 200, json.dumps({"ok": True, "result": result}).encode()


class ArchiveTests(unittest.TestCase):
    def test_link_destinations_come_only_from_the_catalog(self):
        response = render_answer({
            "answer": "Подойдёт №1 [1, 2]. https://other.example/test\n\nЕсть и №99 [1].",
            "citations": {1: SINGLE, 2: SINGLE},
        }, CATALOG)
        self.assertIn("Подойдёт №1", response.text)
        self.assertEqual([entity.url for entity in response.entities], [ONE.url])
        self.assertNotIn("other.example", response.text)
        self.assertIn("Есть и №99", response.text)
        self.assertEqual(render_answer({}, CATALOG).text, NO_EVIDENCE)

    def test_paired_source_links_only_to_episode_named_by_notebooklm(self):
        result = {"answer": "Послушайте [[episode:2]] [1]. Затем вернитесь к №2.", "citations": {"1": PAIR}}
        response = render_answer(result, CATALOG)
        ranges = [response.text[link.offset:link.offset + link.length] for link in response.entities]
        self.assertEqual(ranges, ["#2 — Второй выпуск", "№2"])
        self.assertEqual([link.url for link in response.entities], [TWO.url, TWO.url])
        self.assertNotIn(TWO.url, response.text)

    def test_model_links_and_unknown_episode_markers_cannot_override_catalog_urls(self):
        response = render_answer({"answer": "[№1](https://other.example) и [[episode:99]]; <b>текст</b>."}, CATALOG)
        self.assertEqual(response.text, "№1 и выпуск №99; <b>текст</b>.")
        self.assertEqual([entity.url for entity in response.entities], [ONE.url])

    def test_rag_answer_retains_main_recommendation_and_its_explanation(self):
        rag = Episode(496, "RAG", "https://podlodka.io/496")
        neighbor = Episode(497, "Что происходит с аутсорсом в 2026", "https://podlodka.io/497")
        vectors = Episode(445, "Векторные базы", "https://podlodka.io/445")
        apps = Episode(452, "Архитектура LLM-приложений", "https://podlodka.io/452")
        development = Episode(373, "Разработка LLM-приложений", "https://podlodka.io/373")
        catalog = Catalog(NOTEBOOK, {PAIR: (neighbor, rag), SINGLE: (vectors,),
                                     "apps": (apps,), "development": (development,)})
        response = render_answer({
            "answer": "Начни с профильного выпуска.\n\n1. **Podlodka #496 – RAG** [1]\n\n"
                      "- Когда нужен RAG и как устроен поиск [2–4].\n"
                      "- Почему полезно начать с *простого полнотекстового поиска*.\n\n"
                      "2. **Podlodka #445 – Векторные базы** [5, 6-7]\n\n"
                      "А потом можно углубиться в работу индексов. Ещё по теме №452 [8] и №373 [9].",
            "citations": {1: PAIR, 2: PAIR, 5: SINGLE, 8: "apps", 9: "development"},
            "references": [{"citation_number": 1, "cited_text": "СОДЕРЖАНИЕ #496 и #497. ЭПИЗОД #496"}],
        }, catalog)
        self.assertTrue(response.text.startswith("Начни с профильного выпуска."))
        self.assertIn("Почему полезно начать с простого полнотекстового поиска.", response.text)
        self.assertIn("А потом можно углубиться в работу индексов.", response.text)
        self.assertIn("1. #496 — RAG", response.text)
        self.assertNotIn("Podlodka #", response.text)
        self.assertEqual([entity.url for entity in response.entities if entity.url],
                         [rag.url, vectors.url, apps.url, development.url])
        self.assertNotIn("[2–4]", response.text)
        self.assertNotIn("[5, 6-7]", response.text)
        self.assertNotIn("*", response.text)
        self.assertIn("• Когда нужен RAG", response.text)

    def test_projection_reads_same_source_allowlist_without_local_details(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "archive.json"
            target = Path(directory) / "public.json"
            source.write_text(json.dumps({
                "notebook": {"url": NOTEBOOK_URL, "index_source_ids": [INDEX], "reader_url": READER_URL},
                "episodes": {
                    "1": {"number": 1, "title": ONE.title, "url": ONE.url, "duration": "01:39:58",
                          "published_date": "2017-02-26",
                          "transcript": "/local/transcript.txt", "notebook_sources": [{"id": SINGLE}]},
                    "2": {"number": 2, "title": TWO.title, "url": TWO.url, "notebook_sources": []},
                },
            }))
            self.assertEqual(export(source, target), 1)
            expected = Episode(ONE.number, ONE.title, ONE.url, duration_seconds=5998, published_year=2017)
            catalog = Catalog.read(target)
            self.assertEqual(catalog, Catalog(NOTEBOOK, {SINGLE: (expected,), INDEX: ()}))
            self.assertEqual(Catalog.read_notebook_url(target), READER_URL)
            with patch("bot.knowledge.get_client"), patch("bot.knowledge.query") as query:
                ask_notebook("personal", catalog, "Сколько выпусков в архиве?")
                self.assertEqual(query.call_args.kwargs["source_ids"], sorted([SINGLE, INDEX]))
            self.assertNotIn("/local", target.read_text())

    def test_archive_progress_uses_verified_stats_without_counting_duplicate_sources(self):
        first = Episode(ONE.number, ONE.title, ONE.url, duration_seconds=3600, published_year=2017)
        second = Episode(TWO.number, TWO.title, TWO.url, duration_seconds=7200, published_year=2018)
        full = Catalog(NOTEBOOK, {SINGLE: (first,), PAIR: (first, second)})
        with patch("bot.handlers.choice", side_effect=lambda lines: lines[-1]) as select:
            self.assertIn("с 2017 года", archive_progress(full))
            candidates = select.call_args.args[0]
            self.assertEqual(len(set(candidates)), 20)
        with patch("bot.handlers.choice", return_value=HOUR_PROGRESS[0]):
            self.assertIn("3 часа", archive_progress(full))
        with patch("bot.handlers.choice", side_effect=lambda lines: lines[-1]) as select:
            self.assertIn("2 выпуска", archive_progress(CATALOG))
            self.assertFalse(any("{hours}" in line for line in select.call_args.args[0]))
        for value, expected in ((71, 71), ("61:25", 3685), ("1:02:03", 3723), ("01:65", None), (None, None)):
            with self.subTest(value=value):
                self.assertEqual(duration_seconds(value), expected)

    def test_notebook_client_is_reloaded_and_uses_a_fresh_conversation(self):
        with patch("bot.knowledge.get_client") as load, patch("bot.knowledge.query") as query:
            ask_notebook("personal", CATALOG, "Про что этот выпуск?")
            ask_notebook("personal", CATALOG, "Кто был в подкасте?")
            self.assertEqual(load.call_count, 2)
            self.assertEqual(load.return_value.close.call_count, 2)
            self.assertTrue(query.call_args.kwargs["new_conversation"])
            self.assertEqual(query.call_args.kwargs["source_ids"], sorted(CATALOG.sources))
        with patch("bot.knowledge.get_client", side_effect=Exit(1)):
            with self.assertRaises(LoginRequired):
                ask_notebook("personal", CATALOG, "Про что этот выпуск?")

    def test_notebook_prompt_keeps_an_archive_question_as_written_and_resolves_current_year(self):
        question = "Сколько было выпусков про AI в этом году?"
        with patch("bot.knowledge.get_client"), patch("bot.knowledge.query") as query, \
                patch("bot.knowledge.datetime") as clock:
            clock.now.side_effect = lambda zone: datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc).astimezone(zone)
            ask_notebook("personal", CATALOG, question)
        prompt = query.call_args.args[2]
        self.assertIn("отвечаешь слушателям в публичном чате", prompt)
        self.assertIn("Число выпусков в переданном каталоге — 2.", prompt)
        self.assertIn("Текущая дата: 2027-01-01.", prompt)
        self.assertIn("О правах доступа к файлам сообщает приложение", prompt)
        self.assertIn("только если можешь проверить каждый входящий в него выпуск", prompt)
        self.assertIn("[[episode:496]]", prompt)
        self.assertIn("начни каждый заголовок с одного эмодзи", prompt)
        self.assertNotIn("порекомендовать выпуск", prompt)
        self.assertTrue(prompt.endswith(f"Вопрос участника:\n{question}"))


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_request_uses_luna_and_ignores_model_rewrite_for_archive(self):
        response = httpx.Response(200, request=httpx.Request("POST", "https://api.openai.com/v1/responses"), json={
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({
                "route": "archive", "text": "Лишняя переформулировка от модели",
            })}]}],
        })
        question = "Есть выпуск про RAG, но только про оценку и на русском?"
        with patch("bot.routing.httpx.AsyncClient") as factory:
            client = factory.return_value.__aenter__.return_value
            client.post = AsyncMock(return_value=response)
            decision = await OpenAIRouter("test-key").route(question)
        self.assertEqual(decision, RoutingDecision(True, ""))
        args = client.post.await_args.kwargs
        self.assertEqual(args["json"]["model"], DEFAULT_MODEL)
        self.assertEqual(args["json"]["input"], question)
        self.assertFalse(args["json"]["store"])
        self.assertTrue(args["json"]["text"]["format"]["strict"])
        self.assertIn("короткую шутку или самоиронию", args["json"]["instructions"])
        self.assertIn("Женя (Евгений) Кателла", args["json"]["instructions"])
        self.assertIn("о личной жизни людей, включая отношения и семью ведущих, всегда выбирай direct",
                      args["json"]["instructions"])
        self.assertNotIn("test-key", repr(OpenAIRouter("test-key")))

    async def test_malformed_or_refused_model_output_fails_closed(self):
        payloads = [
            {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
            {"status": "completed", "output": [{"type": "message", "content": [{
                "type": "output_text", "text": '{"route":"direct","text":" "}',
            }]}]},
        ]
        for payload in payloads:
            with self.subTest(payload=payload), patch("bot.routing.httpx.AsyncClient") as factory:
                request = httpx.Request("POST", "https://api.openai.com/v1/responses")
                factory.return_value.__aenter__.return_value.post = AsyncMock(
                    return_value=httpx.Response(200, request=request, json=payload)
                )
                with self.assertRaises(RoutingUnavailable):
                    await OpenAIRouter("test-key").route("Проверка")


class LimitTests(unittest.TestCase):
    def test_limit_is_shared_across_groups_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.sqlite3"
            limits = Limits(path, {1}, per_user=2, shared=2)
            self.assertEqual(limits.reserve(-100, 1, 2), "accepted")
            limits = Limits(path, {1}, per_user=2, shared=2)
            self.assertEqual(limits.reserve(-100, 1, 2), "duplicate")
            self.assertEqual(limits.reserve(-200, 1, 2), "accepted")
            self.assertEqual(limits.reserve(-200, 2, 2), "personal")
            self.assertEqual(limits.reserve(-100, 2, 3), "shared")
            for message_id in range(1, 12):
                self.assertEqual(limits.reserve(-300, message_id, 1), "accepted")
            self.assertEqual(limits.remaining(1), (None, None))
            self.assertEqual(limits.remaining(3), (2, 0))
            self.assertEqual(limits.reserve(-300, 1, 1), "duplicate")
            with patch.object(limits, "day", return_value=limits.day() + timedelta(days=1)):
                self.assertEqual(limits.remaining(2), (2, 2))
                self.assertEqual(limits.reserve(-200, 3, 2), "accepted")

    def test_owner_limit_can_be_enabled_separately(self):
        with tempfile.TemporaryDirectory() as directory:
            limits = Limits(Path(directory) / "usage.sqlite3", {1}, owner_daily=1)
            self.assertEqual(limits.reserve(-100, 1, 1), "accepted")
            self.assertEqual(limits.reserve(-100, 2, 1), "personal")
            self.assertEqual(limits.remaining(2), (10, 100))

    def test_team_budget_is_separate_from_existing_public_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.sqlite3"
            Limits(path, {1}, per_user=1, shared=1).reserve(-100, 1, 2)
            limits = Limits(path, {1}, per_user=1, shared=1, team_chat_id=-200, team_per_user=2, team_shared=3)
            self.assertEqual(limits.remaining(2, -100), (0, 0))
            self.assertEqual(limits.remaining(2, -200), (2, 3))
            self.assertEqual(limits.reserve(-200, 1, 2), "accepted")
            self.assertEqual(limits.reserve(-200, 2, 2), "accepted")
            self.assertEqual(limits.reserve(-200, 3, 2), "personal")
            self.assertEqual(limits.reserve(-200, 4, 3), "accepted")
            self.assertEqual(limits.reserve(-200, 5, 4), "shared")
            self.assertEqual(limits.reserve(-200, 6, 1), "accepted")
            self.assertEqual(limits.remaining(3, -100), (1, 0))


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.limits = Limits(Path(folder.name) / "limits.sqlite3", {1})
        self.path = Path(folder.name) / "catalog.json"
        self.path.write_text(json.dumps({"notebook": {"url": NOTEBOOK_URL}}))
        self.enterContext(patch("bot.handlers.archive_progress", return_value=PROGRESS_MESSAGE))

    def test_long_answer_fits_telegram_without_cutting_the_final_paragraph(self):
        opening = "Первая часть " + "🎧" * 1700
        closing = "🎧 **Объяснение** " + "а" * 900 + "\n[[episode:1]]"
        response = render_answer({"answer": opening + "\n\n" + closing}, CATALOG)
        messages = list(telegram_messages(response))
        self.assertEqual(messages[0].text, opening)
        self.assertTrue(messages[1].text.endswith("#1 — Первый выпуск"))
        self.assertTrue(all(len(message.text.encode("utf-16-le")) <= 8192 for message in messages))
        link = next(entity for entity in messages[1].entities if entity.url)
        self.assertEqual(link.url, ONE.url)
        self.assertEqual(link.offset, messages[1].text.index("#1") + 1)

    def application(self, limits=None, route_question=None, transport=None):
        transport = transport or FakeTelegram()
        telegram = ExtBot("123:test", request=transport)
        app = Application.builder().bot(telegram).build()
        handler = ArchiveBot(self.path, "personal", {FORUM["id"]}, limits or self.limits, route_question)
        handler.register(app)
        return app, handler, transport.messages

    @staticmethod
    def update(app, text, *, message_id=24, chat=FORUM, sender=MEMBER, reply_to=None, entities=None):
        message = {"message_id": message_id, "date": 0, "chat": chat, "from": sender, "text": text}
        if entities:
            message["entities"] = entities
        if chat.get("is_forum"):
            message.update(message_thread_id=12, is_topic_message=True)
        if text.startswith("/"):
            command = text.split(maxsplit=1)[0]
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(command)}]
        if reply_to:
            message["reply_to_message"] = {"message_id": 23, "date": 0, "chat": chat, "from": reply_to,
                                           "text": "Предыдущее сообщение"}
        return Update.de_json({"update_id": message_id, "message": message}, app.bot)

    async def test_team_chat_is_allowed_and_has_its_own_cooldown_and_limits(self):
        team_chat = {"id": -200, "type": "supergroup"}
        limits = Limits(self.limits.path, {1}, team_chat_id=team_chat["id"])
        app, handler, requests = self.application(limits=limits)
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(return_value=ONE.url)) as answer:
                await app.process_update(self.update(app, "/podlodka Вопрос", message_id=1))
                await app.process_update(self.update(app, "/podlodka Вопрос", message_id=2, chat=team_chat))
                await app.process_update(self.update(app, "/podlodka Ещё вопрос", message_id=3, chat=team_chat))
                await app.process_update(self.update(app, "/limits", message_id=4, chat=team_chat))
                self.assertEqual(answer.await_count, 2)
        self.assertEqual(requests[2]["text"], TEAM_COOLDOWN)
        self.assertIn("сегодня — 39", requests[3]["text"])
        self.assertIn("участников — 199", requests[3]["text"])
        self.assertEqual(limits.remaining(MEMBER["id"], FORUM["id"]), (9, 99))

    async def test_plain_mention_works_in_both_allowed_groups(self):
        team_chat = {"id": -200, "type": "supergroup", "is_forum": True}
        limits = Limits(self.limits.path, {1}, team_chat_id=team_chat["id"])
        app, handler, requests = self.application(limits=limits)
        question = "🎧 Был выпуск про RAG?"
        tag = "@Podlodka_Test_Bot"
        entity = {"type": "mention", "offset": len((question + " ").encode("utf-16-le")) // 2, "length": len(tag)}
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(return_value=ONE.url)) as answer:
                await app.process_update(self.update(app, f"{question} {tag}", entities=[entity]))
                await app.process_update(self.update(app, f"{question} {tag}", message_id=28,
                                                     chat={"id": -300, "type": "supergroup"}, entities=[entity]))
                await app.process_update(self.update(app, "@someone_else", message_id=25, chat=team_chat,
                                                     entities=[{"type": "mention", "offset": 0, "length": 13}]))
                await app.process_update(self.update(app, f"{question} {tag}", message_id=26,
                                                     chat=team_chat, reply_to=BOT_USER, entities=[entity]))
                self.assertEqual([call.args[-1] for call in answer.await_args_list], [question, question])
                await app.process_update(self.update(app, tag, message_id=27,
                                                     entities=[{"type": "mention", "offset": 0, "length": len(tag)}]))
                self.assertEqual(answer.await_count, 2)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0]["chat_id"], FORUM["id"])
        self.assertEqual(requests[1]["message_thread_id"], 12)
        self.assertEqual(requests[1]["reply_parameters"]["message_id"], 26)
        self.assertIn(f"Напиши @{BOT_USER['username']} и свой вопрос", requests[2]["text"])
        self.assertEqual(limits.remaining(MEMBER["id"], FORUM["id"]), (9, 99))
        self.assertEqual(limits.remaining(MEMBER["id"], team_chat["id"]), (39, 199))

    async def test_notebooklm_gets_the_audience_and_original_question(self):
        team_chat = {"id": -200, "type": "supergroup", "title": "Private Team Name"}
        owner_chat = {"id": 1, "type": "private"}
        limits = Limits(self.limits.path, {1}, team_chat_id=team_chat["id"])
        app, handler, requests = self.application(limits=limits)
        question = "Сколько было выпусков про AI в этом году?"
        async with app:
            with patch.object(handler, "typing", new=AsyncMock()), patch.object(Catalog, "read", return_value=CATALOG), \
                    patch("bot.knowledge.get_client"), patch("bot.knowledge.query", return_value={"answer": ONE.title}) as query:
                await app.process_update(self.update(app, f"/podlodka {question}", message_id=1))
                await app.process_update(self.update(app, f"/podlodka {question}", message_id=2, chat=team_chat))
                await app.process_update(self.update(app, question, message_id=3, chat=owner_chat, sender={**MEMBER, "id": 1}))
        audiences = (
            "Ты отвечаешь слушателям в публичном чате",
            "Ты отвечаешь ведущим во внутреннем чате",
            "Ты отвечаешь в личном диалоге",
        )
        self.assertEqual(len(requests), 3)
        for call, audience in zip(query.call_args_list, audiences, strict=True):
            prompt = call.args[2]
            self.assertTrue(prompt.startswith(audience))
            self.assertTrue(prompt.endswith(f"Вопрос участника:\n{question}"))
            self.assertNotIn(team_chat["title"], prompt)
            self.assertNotIn(str(team_chat["id"]), prompt)
            self.assertEqual(call.kwargs["source_ids"], sorted(CATALOG.sources))

    async def test_unlisted_chat_never_queries_notebook(self):
        bot = ArchiveBot(Path("unused.json"), "personal", {-10}, self.limits)
        message = SimpleNamespace(chat_id=-20, reply_text=AsyncMock(), chat=SimpleNamespace(type="supergroup"),
                                  from_user=SimpleNamespace(id=2, is_bot=False), sender_chat=None)
        with patch.object(bot, "answer", new=AsyncMock()) as answer:
            await bot.respond(message, Mock(), "Был выпуск про RAG?")
            answer.assert_not_awaited()
        message.reply_text.assert_not_awaited()

    async def test_allowed_question_replies_to_original_message(self):
        bot = ArchiveBot(Path("unused.json"), "personal", {-10}, self.limits)
        progress = SimpleNamespace(edit_text=AsyncMock())
        message = SimpleNamespace(chat_id=-10, message_id=1, reply_text=AsyncMock(return_value=progress),
                                  from_user=SimpleNamespace(id=1, is_bot=False),
                                  chat=SimpleNamespace(type="supergroup"), sender_chat=None)
        with patch.object(bot, "answer", new=AsyncMock(return_value=ONE.url)):
            await bot.respond(message, Mock(), "Посоветуй выпуск")
        message.reply_text.assert_awaited_once_with(PROGRESS_MESSAGE, do_quote=True)
        progress.edit_text.assert_awaited_once_with(ONE.url, entities=None, disable_web_page_preview=True)

    async def test_failed_progress_edit_replies_to_question_and_cleans_up_status(self):
        progress = SimpleNamespace(edit_text=AsyncMock(side_effect=BadRequest("message can't be edited")),
                                   delete=AsyncMock())
        message = SimpleNamespace(reply_text=AsyncMock())
        await ArchiveBot.deliver(message, ONE.url, progress=progress)
        message.reply_text.assert_awaited_once_with(ONE.url, do_quote=True)
        progress.delete.assert_awaited_once()

    async def test_personal_and_shared_limits_link_to_notebook_without_query(self):
        limits = Limits(self.limits.path, {1}, per_user=1, shared=1)
        limits.reserve(-10, 1, 2)
        bot = ArchiveBot(self.path, "personal", {-10}, limits)
        for user, expected in ((2, PERSONAL_LIMIT), (3, SHARED_LIMIT)):
            message = SimpleNamespace(chat_id=-10, message_id=2, reply_text=AsyncMock(),
                                      chat=SimpleNamespace(type="supergroup"), sender_chat=None,
                                      from_user=SimpleNamespace(id=user, is_bot=False))
            with patch.object(bot, "answer", new=AsyncMock()) as answer:
                await bot.respond(message, Mock(), "Посоветуй выпуск")
                answer.assert_not_awaited()
            reply = message.reply_text.await_args
            self.assertEqual(reply.args[0], expected)
            self.assertEqual(reply.kwargs["reply_markup"].inline_keyboard[0][0].url, NOTEBOOK_URL)

    async def test_notebooklm_quota_links_to_notebook(self):
        bot = ArchiveBot(self.path, "personal", {-10}, self.limits)
        progress = SimpleNamespace(edit_text=AsyncMock())
        message = SimpleNamespace(chat_id=-10, message_id=1, reply_text=AsyncMock(return_value=progress),
                                  chat=SimpleNamespace(type="supergroup"), sender_chat=None,
                                  from_user=SimpleNamespace(id=1, is_bot=False))
        with patch.object(bot, "typing", new=AsyncMock()), patch("bot.handlers.Catalog.read", return_value=CATALOG), \
                patch("bot.handlers.ask_notebook", side_effect=UsageLimit):
            await bot.respond(message, Mock(), "Посоветуй выпуск")
        reply = progress.edit_text.await_args
        self.assertEqual(reply.args[0], NOTEBOOK_LIMIT)
        self.assertIn("под своим Google-аккаунтом", reply.args[0])
        self.assertEqual(reply.kwargs["reply_markup"].inline_keyboard[0][0].url, NOTEBOOK_URL)
        self.assertEqual(reply.kwargs["reply_markup"].inline_keyboard[0][0].text, NOTEBOOK_BUTTON)
        self.assertFalse(bot.slot.locked())

    async def test_login_failure_alerts_owner_once_until_the_archive_recovers(self):
        chat = SimpleNamespace(type="supergroup")
        message = SimpleNamespace(chat=chat)
        context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        bot = ArchiveBot(self.path, "personal", {-10}, self.limits)
        with patch.object(ArchiveBot, "typing", new=AsyncMock()), patch("bot.handlers.Catalog.read", return_value=CATALOG), \
                patch("bot.handlers.ask_notebook", side_effect=[LoginRequired, LoginRequired, {}, LoginRequired]):
            self.assertEqual(await bot.answer(message, context, "Вопрос"), ARCHIVE_MAINTENANCE)
            restarted = ArchiveBot(self.path, "personal", {-10}, self.limits)
            self.assertEqual(await restarted.answer(message, context, "Вопрос"), ARCHIVE_MAINTENANCE)
            context.bot.send_message.assert_awaited_once_with(chat_id=1, text=OWNER_RELOGIN)
            await restarted.answer(message, context, "Вопрос")
            self.assertEqual(await restarted.answer(message, context, "Вопрос"), ARCHIVE_MAINTENANCE)
        self.assertEqual(context.bot.send_message.await_count, 2)

    async def test_login_failure_in_owner_dm_uses_the_actionable_reply(self):
        message = SimpleNamespace(chat=SimpleNamespace(type="private"))
        context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        bot = ArchiveBot(self.path, "personal", {-10}, self.limits)
        with patch.object(ArchiveBot, "typing", new=AsyncMock()), patch("bot.handlers.Catalog.read", return_value=CATALOG), \
                patch("bot.handlers.ask_notebook", side_effect=LoginRequired):
            self.assertEqual(await bot.answer(message, context, "Вопрос"), OWNER_RELOGIN)
        context.bot.send_message.assert_not_awaited()

    async def test_addressed_command_keeps_telegram_forum_topic(self):
        transport = FakeTelegram()
        app, handler, requests = self.application(transport=transport)
        update = self.update(app, "/podlodka@podlodka_test_bot Посоветуй выпуск")

        async def answer_after_progress(message, context, question, *, catalog):
            self.assertEqual(len(transport.progress), 1)
            self.assertEqual(transport.progress[0]["text"], PROGRESS_MESSAGE)
            self.assertEqual(transport.progress[0]["message_thread_id"], 12)
            self.assertEqual(requests, [])
            return ONE.url

        async with app:
            with patch.object(handler, "answer", new=AsyncMock(side_effect=answer_after_progress)) as answer:
                await app.process_update(update)
                answer.assert_awaited_once()
                self.assertEqual(answer.await_args.args[-1], "Посоветуй выпуск")
        self.assertEqual(len(requests), 1)
        self.assertEqual(transport.pending, {})
        self.assertEqual(requests[0]["text"], ONE.url)
        self.assertEqual(requests[0]["message_thread_id"], 12)
        self.assertEqual(requests[0]["reply_parameters"]["message_id"], 24)

    async def test_telegram_receives_bold_italics_and_inline_links_at_correct_offsets(self):
        app, handler, requests = self.application()
        result = {"answer": "### 🎧 С чего начать\n\n- **[[episode:1]]** — *короткий разбор* [1]."}
        async with app:
            with patch.object(handler, "typing", new=AsyncMock()), patch("bot.handlers.Catalog.read", return_value=CATALOG), \
                    patch("bot.handlers.ask_notebook", return_value=result):
                await app.process_update(self.update(app, "/podlodka@podlodka_test_bot Посоветуй выпуск"))
        self.assertEqual(len(requests), 1)
        message = requests[0]
        self.assertEqual(message["text"], "🎧 С чего начать\n\n• #1 — Первый выпуск — короткий разбор.")
        encoded = message["text"].encode("utf-16-le")
        entities = [(entity["type"], encoded[2 * entity["offset"]:2 * (entity["offset"] + entity["length"])]
                     .decode("utf-16-le")) for entity in message["entities"]]
        self.assertCountEqual(entities, [("bold", "🎧 С чего начать"), ("bold", "#1 — Первый выпуск"),
                                        ("italic", "короткий разбор"), ("text_link", "#1 — Первый выпуск")])
        self.assertEqual(next(entity["url"] for entity in message["entities"] if entity["type"] == "text_link"), ONE.url)

    async def test_router_forwards_original_archive_question_without_losing_details(self):
        route = AsyncMock(return_value=RoutingDecision(True, "Игнорируемый текст модели"))
        app, handler, requests = self.application(route_question=route)
        question = "Есть выпуск про RAG, но только про оценку и на русском?"
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(return_value="Ответ из архива")) as answer:
                await app.process_update(self.update(app, "/podlodka@podlodka_test_bot " + question))
        route.assert_awaited_once_with(question)
        self.assertEqual(answer.await_args.args[-1], question)
        self.assertEqual(requests[0]["text"], "Ответ из архива")
        self.assertEqual(self.limits.remaining(MEMBER["id"]), (9, 99))

    async def test_direct_answers_work_at_exhausted_archive_limit(self):
        route = AsyncMock(return_value=RoutingDecision(False, "Я помогаю искать по архиву «Подлодки»."))
        limits = Limits(self.limits.path, {1}, per_user=1)
        limits.reserve(FORUM["id"], 10, MEMBER["id"])
        app, handler, requests = self.application(limits, route)
        async with app:
            with patch.object(handler, "answer", new=AsyncMock()) as answer:
                await app.process_update(self.update(app, "/podlodka@podlodka_test_bot Как ты работаешь?"))
        route.assert_awaited_once_with("Как ты работаешь?")
        answer.assert_not_awaited()
        self.assertEqual(requests[0]["text"], "Я помогаю искать по архиву «Подлодки».")
        self.assertEqual(limits.remaining(MEMBER["id"]), (0, 99))

    async def test_router_failure_never_falls_through_to_notebooklm(self):
        route = AsyncMock(side_effect=RoutingUnavailable("test"))
        app, handler, requests = self.application(route_question=route)
        async with app:
            with patch.object(handler, "answer", new=AsyncMock()) as answer:
                await app.process_update(self.update(app, "/podlodka@podlodka_test_bot Посоветуй выпуск"))
        answer.assert_not_awaited()
        self.assertEqual(requests[0]["text"], ROUTING_UNAVAILABLE)
        self.assertEqual(self.limits.remaining(MEMBER["id"]), (10, 100))

    async def test_group_ignores_chatter_and_replies_to_other_members(self):
        app, handler, requests = self.application()
        async with app:
            with patch.object(handler, "answer", new=AsyncMock()) as answer:
                await app.process_update(self.update(app, "Был выпуск про RAG?"))
                await app.process_update(self.update(app, "Вспомнил!", message_id=25, reply_to=MEMBER))
                answer.assert_not_awaited()
        self.assertEqual(requests, [])
        self.assertEqual(self.limits.remaining(MEMBER["id"]), (10, 100))

    async def test_plain_replies_to_bot_are_ignored_in_both_groups(self):
        team_chat = {"id": -200, "type": "supergroup"}
        limits = Limits(self.limits.path, {1}, team_chat_id=team_chat["id"])
        route = AsyncMock()
        app, handler, requests = self.application(limits=limits, route_question=route)
        question = "А есть ещё выпуск про поиск?"
        async with app:
            with patch.object(handler, "answer", new=AsyncMock()) as answer:
                await app.process_update(self.update(app, question, reply_to=BOT_USER))
                await app.process_update(self.update(app, question, chat=team_chat, reply_to=BOT_USER))
                answer.assert_not_awaited()
        route.assert_not_awaited()
        self.assertEqual(requests, [])
        self.assertEqual(limits.remaining(MEMBER["id"], FORUM["id"]), (10, 100))
        self.assertEqual(limits.remaining(MEMBER["id"], team_chat["id"]), (40, 200))

    async def test_visitor_private_commands_and_text_link_to_notebook_without_spending_limit(self):
        app, handler, requests = self.application()
        async with app:
            with patch.object(handler, "answer", new=AsyncMock()) as answer:
                cases = ("/start", "Был выпуск про RAG?", "/limits", "/podlodka Вопрос")
                for message_id, text in enumerate(cases, start=1):
                    chat = {"id": 2, "type": "private"}
                    await app.process_update(self.update(app, text, message_id=message_id, chat=chat,
                                                         sender={**MEMBER, "id": 2}))
                answer.assert_not_awaited()
        self.assertEqual(len(requests), 4)
        for request in requests:
            self.assertEqual(request["text"], PRIVATE_HELP.format(username=BOT_USER["username"]))
            self.assertIn("<code>/podlodka@podlodka_test_bot</code>", request["text"])
            self.assertIn('<a href="https://t.me/podlodka">Перейти в чат</a>', request["text"])
            self.assertIn("Хочешь спросить один на один?", request["text"])
            self.assertEqual(request["parse_mode"], "HTML")
            self.assertTrue(request["link_preview_options"]["is_disabled"])
            button = request["reply_markup"]["inline_keyboard"][0][0]
            self.assertEqual(button["text"], NOTEBOOK_BUTTON)
            self.assertEqual(button["url"], NOTEBOOK_URL)
        self.assertEqual(self.limits.remaining(2), (10, 100))

    async def test_owner_can_ask_in_private_without_spending_participants_budget(self):
        app, handler, requests = self.application()
        chat = {"id": 1, "type": "private"}
        owner = {**MEMBER, "id": 1}
        question = "Был выпуск про RAG?"
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(return_value=ONE.url)) as answer:
                await app.process_update(self.update(app, "/start", message_id=1, chat=chat, sender=owner))
                await app.process_update(self.update(app, question, message_id=2, chat=chat, sender=owner))
                await app.process_update(self.update(app, "/limits", message_id=3, chat=chat, sender=owner))
                answer.assert_awaited_once()
                self.assertEqual(answer.await_args.args[-1], question)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0]["text"], OWNER_HELP)
        self.assertEqual(requests[1]["text"], ONE.url)
        self.assertEqual(requests[1]["chat_id"], 1)
        self.assertIn("У тебя нет дневного лимита", requests[2]["text"])
        self.assertEqual(self.limits.remaining(2), (10, 100))

    async def test_owner_private_query_gets_notebook_button_when_google_quota_runs_out(self):
        app, handler, requests = self.application()
        chat = {"id": 1, "type": "private"}
        owner = {**MEMBER, "id": 1}
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(side_effect=UsageLimit)) as answer:
                await app.process_update(self.update(app, "/recommend Посоветуй выпуск", chat=chat, sender=owner))
                answer.assert_awaited_once()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["text"], NOTEBOOK_LIMIT)
        self.assertEqual(requests[0]["reply_markup"]["inline_keyboard"][0][0]["url"], NOTEBOOK_URL)

    async def test_exhausted_limit_links_to_notebook_even_during_cooldown(self):
        limits = Limits(self.limits.path, {1}, per_user=1)
        app, handler, requests = self.application(limits)
        command = "/podlodka@podlodka_test_bot"
        async with app:
            with patch.object(handler, "answer", new=AsyncMock(return_value=ONE.url)) as answer:
                await app.process_update(self.update(app, command + " Первый вопрос"))
                await app.process_update(self.update(app, command + " Второй вопрос", message_id=25))
                await app.process_update(self.update(app, "/limits@podlodka_test_bot", message_id=26))
                answer.assert_awaited_once()
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[1]["text"], PERSONAL_LIMIT)
        self.assertIn("остаток на сегодня — 0", requests[2]["text"])
        for request in requests[1:]:
            self.assertEqual(request["reply_markup"]["inline_keyboard"][0][0]["url"], NOTEBOOK_URL)
        self.assertEqual(limits.remaining(MEMBER["id"]), (0, 99))
