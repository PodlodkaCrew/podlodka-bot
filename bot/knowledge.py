"""NotebookLM client and source-backed replies."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from notebooklm_tools.cli.utils import get_client
from notebooklm_tools.core.errors import ClientAuthenticationError
from notebooklm_tools.services.chat import query
from notebooklm_tools.services.errors import ServiceError
from typer import Exit

from .formatting import FormattedAnswer, format_answer


NO_EVIDENCE = "Мне не хватило материала в архиве «Подлодки», чтобы уверенно ответить. Попробуй уточнить тему или назвать выпуск."
Audience = Literal["public", "team", "private"]
AUDIENCE_CONTEXT = {
    "public": "Ты отвечаешь слушателям в публичном чате подкаста «Подлодка».",
    "team": "Ты отвечаешь ведущим во внутреннем чате подкаста «Подлодка».",
    "private": "Ты отвечаешь в личном диалоге о подкасте «Подлодка».",
}
INSTRUCTIONS = (
    "Отвечай на языке вопроса по архиву опубликованных выпусков. "
    "Выбирай структуру и степень подробности под вопрос: где уместно, ответь коротко. "
    "Опирайся на источники и цитируй их. Если данных не хватает для уверенного ответа, скажи об этом. "
    "Если в подобранных фрагментах мало данных, опиши, чего не хватает для ответа. "
    "О правах доступа к файлам сообщает приложение. "
    "Для статистики укажи период и метод подсчёта. Называй итог точным для заявленного периода, "
    "только если можешь проверить каждый входящий в него выпуск. При частичном охвате опиши "
    "проверенную выборку или приведи подтверждённые примеры. При подсчёте участия ведущих "
    "учитывай только явное подтверждение их роли в конкретном выпуске. "
    "Когда в источниках есть указатель архива, используй его для подсчёта и проверки полноты состава. "
    "Используй Markdown, если он помогает читать. "
    "Если делишь ответ на разделы, начни каждый заголовок с одного эмодзи по теме раздела. "
    "Если упоминаешь конкретный выпуск, обозначь его как [[episode:496]], подставив реальный номер. "
    "Бот подставит название со ссылкой, поэтому рядом с меткой не нужно повторять название или номер."
)


class LoginRequired(Exception):
    """The owner needs to sign in again."""


class UsageLimit(Exception):
    """NotebookLM has reached a request or account limit."""


class CatalogUnavailable(Exception):
    """The catalog has not been installed or has no usable sources."""


@dataclass(frozen=True)
class Episode:
    number: int
    title: str
    url: str
    duration_seconds: int | None = None
    published_year: int | None = None


@dataclass(frozen=True)
class Catalog:
    notebook_id: str
    sources: dict[str, tuple[Episode, ...]]

    @property
    def episodes(self) -> dict[int, Episode]:
        return {episode.number: episode for group in self.sources.values() for episode in group}

    @staticmethod
    def _notebook_id(value: str) -> str:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc not in {
            "notebook.google.com", "notebooklm.google.com"
        } or not url.path.startswith("/notebook/"):
            raise ValueError("Invalid notebook URL")
        return str(UUID(url.path.removeprefix("/notebook/").rstrip("/")))

    @classmethod
    def read_notebook_url(cls, path: Path) -> str:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            notebook = data["notebook"]
            notebook_id = cls._notebook_id(notebook.get("reader_url", notebook["url"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise CatalogUnavailable from error
        return f"https://notebook.google.com/notebook/{notebook_id}"

    @classmethod
    def read(cls, path: Path) -> "Catalog":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            notebook_id = cls._notebook_id(data["notebook"]["url"])
            sources: dict[str, list[Episode]] = {}
            for entry in data["episodes"].values():
                url = urlsplit(entry.get("url") or "")
                if url.scheme != "https" or url.netloc not in {"podlodka.io", "www.podlodka.io"}:
                    continue
                title = " ".join(entry["title"].split())
                title = re.sub(r"^Podlodka\s*[#№]\d+\s*[-–—]\s*", "", title, flags=re.I)
                if not title:
                    continue
                duration = entry.get("duration_seconds")
                year = entry.get("published_year")
                episode = Episode(
                    int(entry["number"]), title[:220], url.geturl(),
                    duration_seconds=duration if type(duration) is int and duration > 0 else None,
                    published_year=year if type(year) is int and 1900 <= year <= 9999 else None,
                )
                for source in entry["notebook_sources"]:
                    source_id = str(UUID(source["id"]))
                    episodes = sources.setdefault(source_id, [])
                    if episode not in episodes:
                        episodes.append(episode)
            if not sources:
                raise ValueError("No indexed episodes")
            for index_id in data["notebook"].get("index_source_ids", []):
                sources.setdefault(str(UUID(index_id)), [])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise CatalogUnavailable from error
        return cls(notebook_id, {source: tuple(episodes) for source, episodes in sources.items()})


def ask_notebook(profile: str, catalog: Catalog, question: str, *, audience: Audience = "public") -> dict:
    try:
        # Loading the profile here lets the next question see a new sign-in.
        client = get_client(profile)
    except (Exit, ClientAuthenticationError) as error:
        raise LoginRequired from error
    try:
        today = datetime.now(ZoneInfo("Asia/Nicosia")).date()
        prompt = (
            f"{AUDIENCE_CONTEXT[audience]} {INSTRUCTIONS}\n"
            f"Число выпусков в переданном каталоге — {len(catalog.episodes)}.\n"
            f"Текущая дата: {today.isoformat()}.\n\nВопрос участника:\n{question}"
        )
        return query(
            client,
            catalog.notebook_id,
            prompt,
            source_ids=sorted(catalog.sources),
            timeout=90,
            new_conversation=True,
        )
    except ServiceError as error:
        if error.category in {"unauthenticated", "permission_denied"}:
            raise LoginRequired from error
        if error.category == "resource_exhausted":
            raise UsageLimit from error
        cause = error.__cause__ or error.__context__
        if isinstance(cause, ClientAuthenticationError):
            raise LoginRequired from error
        raise
    except ClientAuthenticationError as error:
        raise LoginRequired from error
    finally:
        client.close()


def render_answer(result: dict, catalog: Catalog) -> FormattedAnswer:
    episodes = {number: (episode.title, episode.url) for number, episode in catalog.episodes.items()}
    answer = format_answer(result.get("answer") or "", episodes)
    return answer if answer.text.strip() else FormattedAnswer(NO_EVIDENCE)
