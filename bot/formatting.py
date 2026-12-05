"""Convert NotebookLM Markdown to Telegram text and entities."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from telegram import MessageEntity


MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
CITATION = re.compile(r"\[\s*\d{1,4}(?:\s*[,;–—-]\s*\d{1,4})*\s*\](?!\()")
EPISODE = re.compile(
    r"\[\[episode:\s*(?P<marker>\d{1,4})\s*\]\]"
    r"|(?<![\w#])(?:(?:Podlodka|Подлодка)[ \t]+)?(?P<reference>[№#][ \t]*(?P<number>\d{1,4}))\b",
    re.I,
)
URL = re.compile(r"https?://[^\s<>]*[^\s<>.,!?:;)\]]", re.I)
STYLES = {"heading": MessageEntity.BOLD, "strong": MessageEntity.BOLD, "em": MessageEntity.ITALIC}


@dataclass(frozen=True)
class FormattedAnswer:
    text: str
    # Offsets use Python characters until the individual Telegram messages are constructed.
    entities: tuple[MessageEntity, ...] = ()


class TelegramRenderer:
    def __init__(self, episodes: Mapping[int, tuple[str, str]]):
        self.episodes = episodes
        self.parts: list[str] = []
        self.entities: list[MessageEntity] = []
        self.length = 0

    def write(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text)

    def write_mentions(self, text: str) -> None:
        text = URL.sub("", text)
        position = 0
        for match in EPISODE.finditer(text):
            if match.start() < position:
                continue
            self.write(text[position:match.start()])
            number = int(match["marker"] or match["number"])
            episode = self.episodes.get(number)
            end = match.end()
            label = match[0]
            if match["marker"]:
                label = f"#{number} — {episode[0]}" if episode else f"выпуск №{number}"
            elif episode:
                label = match["reference"]
                title = re.match(rf"[ \t]*[-–—][ \t]*{re.escape(episode[0])}(?!\w)", text[end:], re.I)
                if title:
                    end += title.end()
                    label = f"#{number} — {episode[0]}"
            if episode:
                self.entities.append(MessageEntity(MessageEntity.TEXT_LINK, self.length, len(label), url=episode[1]))
            self.write(label)
            position = end
        self.write(text[position:])

    def render(self, node: SyntaxTreeNode, indent: int = 0, styles: frozenset[str] = frozenset()) -> None:
        kind = node.type
        if kind == "text":
            self.write_mentions(node.content)
        elif kind in {"softbreak", "hardbreak"}:
            self.write("\n")
        elif kind in {"code_inline", "code_block", "fence"}:
            self.write(node.content.rstrip("\n"))
        elif kind in {"bullet_list", "ordered_list"}:
            number = int(node.attrs.get("start", 1))
            for index, item in enumerate(node.children):
                if index:
                    self.write("\n")
                prefix = f"{number + index}. " if kind == "ordered_list" else "• "
                self.write("  " * indent + prefix)
                self.render(item, indent + 1, styles)
        else:
            style = STYLES.get(kind)
            start = self.length
            children = [child for child in node.children if child.type != "hr"]
            for index, child in enumerate(children):
                if index and kind in {"root", "blockquote", "list_item"}:
                    self.write("\n" if kind == "list_item" else "\n\n")
                self.render(child, indent, styles | {style} if style else styles)
            if style and style not in styles and self.length > start:
                self.entities.append(MessageEntity(style, start, self.length - start))


def format_answer(markdown: str, episodes: Mapping[int, tuple[str, str]]) -> FormattedAnswer:
    text = re.sub(r"[ \t]+([.,!?:;])", r"\1", CITATION.sub("", markdown)).strip()
    renderer = TelegramRenderer(episodes)
    renderer.render(SyntaxTreeNode(MARKDOWN.parse(text)))
    return FormattedAnswer("".join(renderer.parts), tuple(renderer.entities))


def telegram_messages(answer: str | FormattedAnswer) -> Iterator[FormattedAnswer]:
    """Split long answers and translate entity offsets to Telegram's UTF-16 units."""
    if isinstance(answer, str):
        answer = FormattedAnswer(answer)
    text = answer.text
    offset = 0
    while text:
        encoded = text.encode("utf-16-le")
        if len(encoded) <= 8192:
            boundary = len(text)
        else:
            prefix = encoded[:8192].decode("utf-16-le", errors="ignore")
            paragraph_end = prefix.rfind("\n\n")
            boundary = paragraph_end if paragraph_end >= len(prefix) // 2 else len(prefix)
        part = text[:boundary].rstrip()
        end = offset + len(part)
        entities = []
        for entity in answer.entities:
            start = max(offset, entity.offset)
            stop = min(end, entity.offset + entity.length)
            if start < stop:
                entities.append(MessageEntity(entity.type, start - offset, stop - start, url=entity.url))
        if part:
            yield FormattedAnswer(part, tuple(MessageEntity.adjust_message_entities_to_utf_16(part, entities)))
        remainder = text[boundary:].lstrip()
        offset += len(text) - len(remainder)
        text = remainder
