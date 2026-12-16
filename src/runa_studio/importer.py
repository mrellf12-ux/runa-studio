"""Импорт книг из TXT и EPUB."""

from __future__ import annotations

import base64
import binascii
import html
import io
import posixpath
import re
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET

from . import db

MAX_IMPORT_BYTES = 80 * 1024 * 1024
TXT_SPLIT_CHARS = 7000


@dataclass
class ImportResult:
    title: str
    author: str
    chapters: list[tuple[str, str]]
    source_format: str
    warnings: list[str] = field(default_factory=list)


def decode_bytes(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8", "cp1251", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x00", "").replace("\u00ad", "")
    # Убираем пробелы в концах строк, но сохраняем абзацные разрывы.
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _safe_title(value: str, fallback: str) -> str:
    value = re.sub(r"\s+", " ", (value or "").strip())
    return (value[:220] or fallback).strip()


def _split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    if len(paragraph) <= max_chars:
        return [paragraph]
    sentences = re.split(r"(?<=[.!?…])\s+", paragraph)
    result: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                result.append(current)
                current = ""
            for start in range(0, len(sentence), max_chars):
                result.append(sentence[start : start + max_chars])
            continue
        candidate = f"{current} {sentence}".strip()
        if current and len(candidate) > max_chars:
            result.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        result.append(current)
    return result


def split_txt_into_parts(text: str, max_chars: int = TXT_SPLIT_CHARS) -> list[str]:
    text = _clean_text(text)
    if not text:
        return []
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in paragraphs:
        chunks = _split_long_paragraph(paragraph, max_chars)
        for chunk in chunks:
            if current and size + len(chunk) + 2 > max_chars:
                parts.append("\n\n".join(current))
                current = []
                size = 0
            current.append(chunk)
            size += len(chunk) + 2
    if current:
        parts.append("\n\n".join(current))
    return parts


_TXT_HEADING_RE = re.compile(
    r"^\s*(?:глава|часть|книга|том|пролог|эпилог|вступление|введение|"
    r"заключение|послесловие|приложение|chapter|part|book|prologue|epilogue|"
    r"introduction|conclusion|appendix)\b.*$",
    re.IGNORECASE,
)


def split_txt(
    text: str,
    *,
    fallback_title: str,
    split_mode: str = "auto",
) -> list[tuple[str, str]]:
    text = _clean_text(text)
    if not text:
        raise ValueError("В текстовом файле нет текста")
    if split_mode == "single":
        return [(fallback_title, text)]

    lines = text.split("\n")
    chapters: list[tuple[str, str]] = []
    heading: str | None = None
    body: list[str] = []

    def flush_body() -> None:
        cleaned = "\n".join(body).strip()
        body.clear()
        if cleaned:
            title = heading or (
                "Вступление" if chapters or heading is None else fallback_title
            )
            chapters.append((_safe_title(title, "Глава"), _clean_text(cleaned)))

    for line in lines:
        stripped = line.strip()
        if _TXT_HEADING_RE.match(stripped) and len(stripped) <= 180:
            if body and any(part.strip() for part in body):
                flush_body()
            heading = stripped
            body.clear()
            continue
        body.append(line)
    if body and any(part.strip() for part in body):
        flush_body()

    if heading is None:
        # Заголовков нет: режем на крупные части по абзацам.
        parts = split_txt_into_parts(text)
        if len(parts) <= 1:
            return [(fallback_title, text)]
        return [(f"Часть {index}", part) for index, part in enumerate(parts, start=1)]

    # Если перед первым заголовком был только пустой/служебный текст, убираем его.
    cleaned_chapters: list[tuple[str, str]] = []
    for title, body_text in chapters:
        if title == "Вступление" and len(body_text) < 20:
            continue
        cleaned_chapters.append((title, body_text))
    return cleaned_chapters or [(fallback_title, text)]


class _BlockParser(HTMLParser):
    BLOCK_TAGS = {
        "p", "div", "section", "article", "blockquote", "li", "ul", "ol",
        "h1", "h2", "h3", "h4", "h5", "h6", "pre", "tr", "td", "th",
        "dt", "dd", "figcaption", "header", "footer", "main", "aside",
        "table", "body", "dl", "figure",
    }
    SKIP_TAGS = {"script", "style", "nav", "svg", "math", "noscript", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []
        self._buffer: list[str] = []
        self._current: str | None = None
        self._skip_depth = 0

    def _finish(self) -> None:
        text = "".join(self._buffer)
        self._buffer = []
        text = re.sub(r"\s+", " ", text).strip()
        if text and self._current:
            self.blocks.append((self._current, text))
        self._current = None

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self.BLOCK_TAGS:
            if self._current is not None:
                self._finish()
            self._current = tag
        elif tag == "br":
            if self._current is None:
                self._current = "p"
            self._finish()

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag.lower() == "br" and not self._skip_depth:
            if self._current is None:
                self._current = "p"
            self._finish()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag in self.BLOCK_TAGS and self._current is not None:
            self._finish()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._current is None and data.strip():
            self._current = "p"
        self._buffer.append(data)

    def close(self) -> None:
        super().close()
        self._finish()


def _decode_xhtml(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    match = re.search(br"<\?xml[^>]*encoding=[\"']([A-Za-z0-9._-]+)", data[:512], re.I)
    encodings: list[str] = []
    if match:
        encodings.append(match.group(1).decode("ascii", "ignore"))
    encodings.extend(["utf-8", "cp1251", "cp1252"])
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def extract_xhtml(data: bytes) -> tuple[list[tuple[str, str]], str]:
    text = _decode_xhtml(data)
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    html_title = ""
    if title_match:
        html_title = html.unescape(re.sub(r"<[^>]+>", " ", title_match.group(1)))
        html_title = re.sub(r"\s+", " ", html_title).strip()
    parser = _BlockParser()
    parser.feed(text)
    parser.close()
    return parser.blocks, html_title


def _chapter_from_blocks(
    blocks: list[tuple[str, str]],
    *,
    html_title: str,
    fallback_number: int,
    skip_titles: Iterable[str],
) -> tuple[str, str]:
    heading_index = None
    for index, (tag, text) in enumerate(blocks[:5]):
        if tag in ("h1", "h2", "h3", "h4") and len(text) <= 220:
            heading_index = index
            break
    title = ""
    if heading_index is not None:
        title = blocks[heading_index][1]
        blocks = blocks[:heading_index] + blocks[heading_index + 1 :]
    elif html_title:
        title = html_title

    if not title or any(
        title.casefold() == skip.casefold() for skip in skip_titles if skip
    ):
        title = f"Глава {fallback_number}"
    text = "\n\n".join(text for _, text in blocks if text.strip())
    return _safe_title(title, f"Глава {fallback_number}"), _clean_text(text)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _first_by_local(root: ET.Element, name: str) -> ET.Element | None:
    for item in root.iter():
        if _local_name(item.tag) == name:
            return item
    return None


def _zip_path(base: str, href: str) -> str:
    href = urllib.parse.unquote(href.split("#", 1)[0])
    path = posixpath.normpath(posixpath.join(base, href))
    return path.lstrip("/")


def parse_epub(data: bytes, *, filename: str, split_mode: str = "auto") -> ImportResult:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("Файл не похож на EPUB (повреждённый ZIP-контейнер)") from exc

    with archive:
        names = set(archive.namelist())
        try:
            container_xml = archive.read("META-INF/container.xml")
        except KeyError as exc:
            raise ValueError("В EPUB не найден META-INF/container.xml") from exc
        try:
            container = _first_by_local(ET.fromstring(container_xml), "rootfile")
        except ET.ParseError as exc:
            raise ValueError("Не удалось разобрать container.xml EPUB") from exc
        if container is None or not container.get("full-path"):
            raise ValueError("В EPUB не найден OPF-манифест (container.xml)")
        opf_path = container.get("full-path", "")
        if opf_path not in names:
            raise ValueError("В EPUB не найден файл OPF")
        try:
            opf = ET.fromstring(archive.read(opf_path))
        except ET.ParseError as exc:
            raise ValueError("Не удалось разобрать OPF-манифест EPUB") from exc

        title = ""
        authors: list[str] = []
        for element in opf.iter():
            local = _local_name(element.tag)
            value = re.sub(r"\s+", " ", element.text or "").strip()
            if local == "title" and not title and value:
                title = value
            elif local == "creator" and value and value not in authors:
                authors.append(value)
        title = _safe_title(title, Path(filename).stem or "Книга")
        author = ", ".join(authors)[:180]

        base_dir = posixpath.dirname(opf_path)
        manifest: dict[str, tuple[str, str]] = {}
        for item in opf.iter():
            if _local_name(item.tag) != "item":
                continue
            item_id = item.get("id", "")
            href = item.get("href", "")
            media_type = item.get("media-type", "")
            if item_id and href:
                manifest[item_id] = (href, media_type)

        spine_ids: list[str] = []
        spine_linear: dict[str, str] = {}
        for itemref in opf.iter():
            if _local_name(itemref.tag) != "itemref":
                continue
            idref = itemref.get("idref", "")
            if idref:
                spine_ids.append(idref)
                spine_linear[idref] = (itemref.get("linear", "yes") or "yes").lower()

        if not spine_ids:
            spine_ids = list(manifest)
            spine_linear = {item_id: "yes" for item_id in spine_ids}

        chapters: list[tuple[str, str]] = []
        warnings: list[str] = []
        html_media_types = {
            "application/xhtml+xml",
            "text/html",
            "application/xml",
            "text/xml",
        }
        for item_id in spine_ids:
            if spine_linear.get(item_id, "yes") == "no":
                continue
            href, media_type = manifest.get(item_id, ("", ""))
            if not href:
                continue
            lower_href = href.lower()
            if media_type and media_type.lower() not in html_media_types:
                if not lower_href.endswith((".xhtml", ".html", ".htm", ".xml")):
                    continue
            path = _zip_path(base_dir, href)
            if path not in names:
                # Иногда регистр в zip отличается.
                candidates = [name for name in names if name.lower() == path.lower()]
                if not candidates:
                    warnings.append(f"Не найден файл {path}")
                    continue
                path = candidates[0]
            try:
                blocks, html_title = extract_xhtml(archive.read(path))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Не удалось прочитать {path}: {exc}")
                continue
            if not blocks:
                continue
            chapter_title, chapter_text = _chapter_from_blocks(
                blocks,
                html_title=html_title,
                fallback_number=len(chapters) + 1,
                skip_titles=(title,),
            )
            if len(chapter_text) < 10:
                continue
            chapters.append((chapter_title, chapter_text))

    if not chapters:
        if "META-INF/encryption.xml" in names:
            raise ValueError("В EPUB есть шифрование/DRM — извлечь текст не удалось")
        raise ValueError("В EPUB не найдено текста")

    if split_mode == "single":
        combined = "\n\n".join(text for _, text in chapters)
        chapters = [(title, combined)]
    return ImportResult(
        title=title,
        author=author,
        chapters=chapters,
        source_format="epub",
        warnings=warnings[:8],
    )


def parse_txt(data: bytes, *, filename: str, split_mode: str = "auto") -> ImportResult:
    text = decode_bytes(data)
    title = _safe_title(Path(filename).stem, "Книга")
    chapters = split_txt(text, fallback_title=title, split_mode=split_mode)
    return ImportResult(
        title=title,
        author="",
        chapters=chapters,
        source_format="txt",
    )


def parse_file(
    content: bytes,
    filename: str,
    *,
    split_mode: str = "auto",
) -> ImportResult:
    if not content:
        raise ValueError("Файл пуст")
    if len(content) > MAX_IMPORT_BYTES:
        raise ValueError("Файл слишком большой (максимум 80 МБ)")
    extension = Path(filename).suffix.lower()
    if extension == ".epub":
        return parse_epub(content, filename=filename, split_mode=split_mode)
    if extension in (".txt", ".text", ".md", ".markdown", ""):
        return parse_txt(content, filename=filename, split_mode=split_mode)
    # Последняя попытка: если это ZIP, возможно EPUB с нестандартным расширением.
    if content[:2] == b"PK":
        return parse_epub(content, filename=filename, split_mode=split_mode)
    raise ValueError("Поддерживаются файлы TXT и EPUB")


def import_book(
    content: bytes,
    filename: str,
    *,
    split_mode: str = "auto",
    title: str = "",
    author: str = "",
    description: str = "",
) -> dict:
    if split_mode not in ("auto", "single"):
        raise ValueError("Режим разбиения должен быть auto или single")
    result = parse_file(content, filename, split_mode=split_mode)
    project_title = _safe_title(title, result.title or Path(filename).stem or "Книга")
    project_author = (author or result.author or "").strip()[:180]
    project_description = (
        description.strip()
        or f"Импортировано из {result.source_format.upper()}: {Path(filename).name}"
    )
    chapters = [(t, txt) for t, txt in result.chapters if txt.strip()]
    if not chapters:
        raise ValueError("После разбора не осталось текста")
    project = db.create_project(project_title, project_author, project_description)
    try:
        first = project["chapters"][0]
        db.update_chapter(
            int(first["id"]),
            title=_safe_title(chapters[0][0], "Глава 1"),
            text=chapters[0][1],
        )
        for index, (chapter_title, chapter_text) in enumerate(chapters[1:], start=2):
            created = db.create_chapter(int(project["id"]))
            db.update_chapter(
                int(created["id"]),
                title=_safe_title(chapter_title, f"Глава {index}"),
                text=chapter_text,
            )
    except Exception:
        try:
            db.delete_project(int(project["id"]))
        except Exception:
            pass
        raise
    return db.get_project(int(project["id"]))
