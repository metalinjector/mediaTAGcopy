"""Чтение и запись тегов для MP3 (ID3v2), FLAC, M4A/MP4 и APE.

У каждого формата свой способ хранения тегов, поэтому теги приводятся к общему
виду: словарю ``{канонический ключ: TagItem}``. Благодаря этому логика сравнения
и копирования (:mod:`audio_tag_copier.core`) не зависит от формата файла, а теги
можно переносить в том числе между разными форматами.

Ключи бывают трёх видов:

* ``TITLE``, ``ARTIST``, ``PICTURE`` … — стандартные поля, которые есть во всех
  четырёх форматах и переносятся между ними;
* ``X:NAME`` — произвольный текстовый тег пользователя (TXXX в ID3, обычное поле
  в Vorbis/APE, freeform-атом в MP4), тоже переносится между форматами;
* ``~id3:…``, ``~mp4:…``, ``~ape:…`` — теги, специфичные для одного формата
  (например POPM или PRIV в MP3). Они копируются только между файлами того же
  формата.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import mutagen
from mutagen import MutagenError
from mutagen.apev2 import APENoHeaderError, APEValue, BINARY, TEXT
from mutagen.flac import FLAC, Picture as FlacPicture
from mutagen.id3 import ID3, APIC, COMM, Frame, Frames, ID3NoHeaderError, ID3v1SaveOptions, USLT
from mutagen._vorbis import is_valid_key as is_valid_vorbis_key
from mutagen.monkeysaudio import MonkeysAudio
from mutagen.mp4 import MP4, AtomDataType, MP4Cover, MP4FreeForm

__all__ = [
    "TagError",
    "Picture",
    "TagItem",
    "WriteOptions",
    "Backend",
    "BACKENDS",
    "SUPPORTED_SUFFIXES",
    "detect_backend",
    "field_label",
    "describe_item",
    "guess_mime",
]


class TagError(Exception):
    """Ошибка чтения или записи тегов, понятная пользователю."""


# --------------------------------------------------------------------------
# Общее представление тега
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Picture:
    """Изображение (обложка), не зависящее от формата файла."""

    data: bytes
    mime: str = "image/jpeg"
    desc: str = ""
    kind: int = 3  # 3 — передняя обложка

    @property
    def size_kb(self) -> float:
        return len(self.data) / 1024


@dataclass(frozen=True)
class TagItem:
    """Один тег в формате-независимом виде."""

    key: str                       # канонический ключ: TITLE, X:MOOD, ~id3:POPM:…
    values: tuple[str, ...] = ()   # текстовые значения
    picture: Optional[Picture] = None
    name: str = ""                 # имя пользовательского тега (для ключей X:)
    slot: str = ""                 # как тег хранится в файле: TIT2, ©nam, TITLE …
    native: object = None          # исходный объект mutagen (для копий внутри формата)

    @property
    def is_native_only(self) -> bool:
        """Тег специфичен для одного формата и между форматами не переносится."""
        return self.key.startswith("~")

    @property
    def is_picture(self) -> bool:
        return self.picture is not None


@dataclass
class WriteOptions:
    """Настройки записи тегов."""

    id3_version: int = 3  # 3 или 4 — версия ID3v2 для MP3
    same_format: bool = False  # источник и приёмник одного формата


# --------------------------------------------------------------------------
# Таблица стандартных полей
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    id3: str = ""
    vorbis: str = ""
    mp4: str = ""
    ape: str = ""


ITUNES = "----:com.apple.iTunes:"

FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("TITLE", "Название", "TIT2", "TITLE", "\xa9nam", "Title"),
    FieldSpec("ARTIST", "Исполнитель", "TPE1", "ARTIST", "\xa9ART", "Artist"),
    FieldSpec("ALBUM", "Альбом", "TALB", "ALBUM", "\xa9alb", "Album"),
    FieldSpec("ALBUMARTIST", "Исполнитель альбома", "TPE2", "ALBUMARTIST", "aART", "Album Artist"),
    FieldSpec("TRACKNUMBER", "Номер трека", "TRCK", "TRACKNUMBER", "trkn", "Track"),
    FieldSpec("DISCNUMBER", "Номер диска", "TPOS", "DISCNUMBER", "disk", "Disc"),
    FieldSpec("DATE", "Год / дата", "TDRC", "DATE", "\xa9day", "Year"),
    FieldSpec("ORIGINALDATE", "Дата оригинала", "TDOR", "ORIGINALDATE", ITUNES + "ORIGINALDATE", "Original Date"),
    FieldSpec("GENRE", "Жанр", "TCON", "GENRE", "\xa9gen", "Genre"),
    FieldSpec("COMPOSER", "Композитор", "TCOM", "COMPOSER", "\xa9wrt", "Composer"),
    FieldSpec("LYRICIST", "Автор текста", "TEXT", "LYRICIST", ITUNES + "LYRICIST", "Lyricist"),
    FieldSpec("CONDUCTOR", "Дирижёр", "TPE3", "CONDUCTOR", ITUNES + "CONDUCTOR", "Conductor"),
    FieldSpec("REMIXER", "Ремикс", "TPE4", "REMIXER", ITUNES + "REMIXER", "MixArtist"),
    FieldSpec("PUBLISHER", "Издатель", "TPUB", "ORGANIZATION", ITUNES + "LABEL", "Publisher"),
    FieldSpec("COPYRIGHT", "Копирайт", "TCOP", "COPYRIGHT", "cprt", "Copyright"),
    FieldSpec("COMMENT", "Комментарий", "COMM", "COMMENT", "\xa9cmt", "Comment"),
    FieldSpec("LYRICS", "Текст песни", "USLT", "LYRICS", "\xa9lyr", "Lyrics"),
    FieldSpec("GROUPING", "Группировка", "TIT1", "GROUPING", "\xa9grp", "Grouping"),
    FieldSpec("SUBTITLE", "Подзаголовок", "TIT3", "SUBTITLE", ITUNES + "SUBTITLE", "Subtitle"),
    FieldSpec("BPM", "BPM", "TBPM", "BPM", "tmpo", "BPM"),
    FieldSpec("COMPILATION", "Сборник", "TCMP", "COMPILATION", "cpil", "Compilation"),
    FieldSpec("ISRC", "ISRC", "TSRC", "ISRC", ITUNES + "ISRC", "ISRC"),
    FieldSpec("LANGUAGE", "Язык", "TLAN", "LANGUAGE", ITUNES + "LANGUAGE", "Language"),
    FieldSpec("MEDIA", "Носитель", "TMED", "MEDIA", ITUNES + "MEDIA", "Media"),
    FieldSpec("MOOD", "Настроение", "TMOO", "MOOD", ITUNES + "MOOD", "Mood"),
    FieldSpec("ENCODEDBY", "Кодировщик", "TENC", "ENCODEDBY", "\xa9too", "Encoded By"),
    FieldSpec("TITLESORT", "Сортировка: название", "TSOT", "TITLESORT", "sonm", "TitleSort"),
    FieldSpec("ARTISTSORT", "Сортировка: исполнитель", "TSOP", "ARTISTSORT", "soar", "ArtistSort"),
    FieldSpec("ALBUMSORT", "Сортировка: альбом", "TSOA", "ALBUMSORT", "soal", "AlbumSort"),
    FieldSpec("ALBUMARTISTSORT", "Сортировка: исп. альбома", "TSO2", "ALBUMARTISTSORT", "soaa", "AlbumArtistSort"),
)

FIELD_BY_KEY = {spec.key: spec for spec in FIELDS}
FIELD_ORDER = {spec.key: index for index, spec in enumerate(FIELDS)}
PICTURE_ORDER = len(FIELDS)  # обложка показывается после текстовых полей

ID3_TO_KEY = {spec.id3: spec.key for spec in FIELDS if spec.id3}
VORBIS_TO_KEY = {spec.vorbis: spec.key for spec in FIELDS if spec.vorbis}
MP4_TO_KEY = {spec.mp4: spec.key for spec in FIELDS if spec.mp4}
APE_TO_KEY = {spec.ape.upper(): spec.key for spec in FIELDS if spec.ape}

#: Названия ID3-фреймов, у которых нет аналога в других форматах.
ID3_NATIVE_LABELS = {
    "POPM": "Рейтинг",
    "PCNT": "Счётчик проигрываний",
    "PRIV": "Приватные данные",
    "UFID": "Уникальный ID",
    "MCDI": "Music CD identifier",
    "GEOB": "Вложенный объект",
    "SYLT": "Синхронизированный текст",
    "RVA2": "Громкость (RVA2)",
    "WXXX": "Ссылка",
    "WOAR": "Сайт исполнителя",
    "CHAP": "Глава",
    "CTOC": "Оглавление",
    "TSSE": "Настройки кодирования",
    "TLEN": "Длительность",
    "TDTG": "Дата тегирования",
    "USER": "Условия использования",
}

MIME_BY_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)


def guess_mime(data: bytes) -> str:
    """Определяет MIME-тип картинки по её первым байтам."""
    for magic, mime in MIME_BY_MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def picture_key(index: int) -> str:
    """Ключ обложки: первая — PICTURE, последующие — PICTURE:2, PICTURE:3 …"""
    return "PICTURE" if index == 0 else f"PICTURE:{index + 1}"


def field_label(item: TagItem) -> str:
    """Человекочитаемое название тега вместе с его «родным» именем в файле."""
    key = item.key
    if key.startswith("PICTURE"):
        suffix = key.split(":", 1)[1] if ":" in key else ""
        return f"Обложка {suffix}".strip()
    if key.startswith("X:"):
        return f"Пользовательский тег ({item.name or key[2:]})"
    if key.startswith("~"):
        native = key.split(":", 1)[1]
        base = ID3_NATIVE_LABELS.get(native.split(":", 1)[0], native.split(":", 1)[0])
        return f"{base} [{native.split(':', 1)[0]}]"
    spec = FIELD_BY_KEY.get(key)
    label = spec.label if spec else key
    slot = item.slot.rsplit(":", 1)[-1] if item.slot else ""
    return f"{label} [{slot}]" if slot else label


def describe_item(item: TagItem, limit: int = 160) -> str:
    """Значение тега для показа пользователю."""
    if item.picture is not None:
        picture = item.picture
        kinds = {3: "передняя обложка", 4: "задняя обложка", 0: "прочее"}
        text = f"{picture.mime}, {picture.size_kb:.0f} КБ, {kinds.get(picture.kind, 'изображение')}"
        if picture.desc:
            text += f" «{picture.desc}»"
    elif item.values:
        text = "; ".join(item.values)
    elif item.native is not None:
        text = f"данные формата ({type(item.native).__name__})"
    else:
        text = ""
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def item_sort_key(item: TagItem) -> tuple:
    """Порядок показа: стандартные поля, обложка, пользовательские, служебные."""
    key = item.key
    if key.startswith("PICTURE"):
        return (PICTURE_ORDER, key)
    if key.startswith("X:"):
        return (PICTURE_ORDER + 1, key)
    if key.startswith("~"):
        return (PICTURE_ORDER + 2, key)
    return (FIELD_ORDER.get(key, PICTURE_ORDER - 1), key)


def _clean(values) -> tuple[str, ...]:
    result = []
    for value in values:
        text = str(value)
        if text:
            result.append(text)
    return tuple(result)


def _join_number(number: str, total: str) -> str:
    """«4» + «11» → «4/11». Ноль в общем количестве означает «не указано»."""
    number, total = number.strip(), total.strip()
    if number and total not in ("", "0") and "/" not in number:
        return f"{number}/{total}"
    return number


def _split_number(value: str) -> tuple[int, int]:
    """«4/11» → (4, 11); «4» → (4, 0)."""
    number, _, total = value.partition("/")
    try:
        first = int(number.strip() or 0)
    except ValueError:
        first = 0
    try:
        second = int(total.strip() or 0)
    except ValueError:
        second = 0
    return first, second


# --------------------------------------------------------------------------
# Базовый класс
# --------------------------------------------------------------------------

class Backend:
    """Работа с тегами одного семейства форматов."""

    id: str = ""
    name: str = ""
    suffixes: tuple[str, ...] = ()
    mutagen_class = None

    def read(self, path: Path) -> dict[str, TagItem]:
        raise NotImplementedError

    def write(
        self,
        path: Path,
        items: Sequence[TagItem],
        remove_keys: Sequence[str],
        options: WriteOptions,
    ) -> None:
        raise NotImplementedError

    def supports(self, item: TagItem, options: WriteOptions) -> bool:
        """Можно ли записать этот тег в файл данного формата."""
        if item.is_native_only:
            return options.same_format and item.key.startswith(f"~{self.id}:")
        return True

    # общее для наследников
    def _fail(self, path: Path, exc: Exception, action: str) -> TagError:
        return TagError(f"Не удалось {action} теги файла:\n{path.name}\n\n{exc}")


# --------------------------------------------------------------------------
# MP3 / ID3v2
# --------------------------------------------------------------------------

class Id3Backend(Backend):
    id = "id3"
    name = "MP3 (ID3v2)"
    suffixes = (".mp3",)

    def _open(self, path: Path) -> ID3:
        try:
            return ID3(path)
        except ID3NoHeaderError:
            return ID3()
        except MutagenError as exc:
            raise self._fail(path, exc, "прочитать") from exc

    def _items(self, tags: ID3) -> dict[str, TagItem]:
        items: dict[str, TagItem] = {}
        pictures = []

        for hash_key in tags.keys():
            frame = tags[hash_key]
            frame_id = frame.FrameID

            if frame_id == "APIC":
                pictures.append(frame)
                continue

            key = None
            if frame_id in ("COMM", "USLT"):
                # штатным считаем фрейм без описания, остальные — теги формата
                if not getattr(frame, "desc", ""):
                    key = ID3_TO_KEY.get(frame_id)
                    if key in items:
                        key = None
            elif frame_id == "TXXX":
                key = f"X:{str(frame.desc).upper()}"
            else:
                key = ID3_TO_KEY.get(frame_id)

            if key is None:
                items[f"~id3:{hash_key}"] = TagItem(
                    key=f"~id3:{hash_key}", slot=hash_key, native=frame
                )
                continue

            values = _clean(getattr(frame, "text", ()) or ())
            items[key] = TagItem(
                key=key,
                values=values,
                name=str(getattr(frame, "desc", "")) if key.startswith("X:") else "",
                slot=hash_key,
                native=frame,
            )

        pictures.sort(key=lambda frame: 0 if int(getattr(frame, "type", 0)) == 3 else 1)
        for index, frame in enumerate(pictures):
            key = picture_key(index)
            items[key] = TagItem(
                key=key,
                picture=Picture(
                    data=bytes(frame.data),
                    mime=str(frame.mime) or guess_mime(bytes(frame.data)),
                    desc=str(frame.desc),
                    kind=int(frame.type),
                ),
                slot=frame.HashKey,
                native=frame,
            )
        return items

    def read(self, path: Path) -> dict[str, TagItem]:
        return self._items(self._open(path))

    def _frame(self, item: TagItem, options: WriteOptions):
        if item.is_native_only or (options.same_format and isinstance(item.native, Frame)):
            return copy.deepcopy(item.native) if isinstance(item.native, Frame) else None

        if item.picture is not None:
            picture = item.picture
            return APIC(
                encoding=3,
                mime=picture.mime,
                type=picture.kind,
                desc=picture.desc,
                data=picture.data,
            )

        values = list(item.values)
        if not values:
            return None

        if item.key == "COMMENT":
            return COMM(encoding=3, lang="eng", desc="", text=values)
        if item.key == "LYRICS":
            return USLT(encoding=3, lang="eng", desc="", text="\n".join(values))
        if item.key.startswith("X:"):
            return Frames["TXXX"](encoding=3, desc=item.name or item.key[2:], text=values)

        spec = FIELD_BY_KEY.get(item.key)
        if spec is None or not spec.id3:
            return None
        return Frames[spec.id3](encoding=3, text=values)

    def write(self, path, items, remove_keys, options) -> None:
        tags = self._open(path)
        current = self._items(tags)

        for key in remove_keys:
            existing = current.get(key)
            if existing is not None and existing.slot in tags:
                del tags[existing.slot]

        for item in items:
            frame = self._frame(item, options)
            if frame is None:
                continue
            existing = current.get(item.key)
            if existing is not None and existing.slot in tags and existing.slot != frame.HashKey:
                del tags[existing.slot]
            tags[frame.HashKey] = frame

        try:
            if options.id3_version == 3:
                tags.update_to_v23()
            tags.save(path, v2_version=options.id3_version, v1=ID3v1SaveOptions.UPDATE)
        except MutagenError as exc:
            raise self._fail(path, exc, "записать") from exc


# --------------------------------------------------------------------------
# FLAC (Vorbis comments)
# --------------------------------------------------------------------------

class FlacBackend(Backend):
    id = "flac"
    name = "FLAC"
    suffixes = (".flac",)

    # поля, которые в Vorbis хранятся отдельно от номера трека/диска
    TOTAL_FIELDS = {
        "TRACKNUMBER": ("TRACKTOTAL", "TOTALTRACKS"),
        "DISCNUMBER": ("DISCTOTAL", "TOTALDISCS"),
    }

    @staticmethod
    def _remove(tags, name: str) -> None:
        """Удаляет поле Vorbis (у VComment нет pop со значением по умолчанию)."""
        try:
            del tags[name]
        except KeyError:
            pass

    def supports(self, item: TagItem, options: WriteOptions) -> bool:
        if not super().supports(item, options):
            return False
        if item.key.startswith("X:"):
            # Vorbis допускает только ASCII-имена без «=»
            return is_valid_vorbis_key(item.name or item.key[2:])
        return True

    def _open(self, path: Path) -> FLAC:
        try:
            audio = FLAC(path)
        except MutagenError as exc:
            raise self._fail(path, exc, "прочитать") from exc
        if audio.tags is None:
            audio.add_tags()
        return audio

    def _items(self, audio: FLAC) -> dict[str, TagItem]:
        raw: dict[str, list[str]] = {}
        names: dict[str, str] = {}
        for name, value in audio.tags or []:
            upper = name.upper()
            raw.setdefault(upper, []).append(str(value))
            names.setdefault(upper, name)

        items: dict[str, TagItem] = {}
        totals = {name for pair in self.TOTAL_FIELDS.values() for name in pair}

        for upper, values in raw.items():
            if upper in totals:
                continue  # учитывается вместе с номером трека/диска
            key = VORBIS_TO_KEY.get(upper, f"X:{upper}")
            values = _clean(values)
            if key in self.TOTAL_FIELDS:
                for total_name in self.TOTAL_FIELDS[key]:
                    if raw.get(total_name):
                        values = (_join_number(values[0], raw[total_name][0]),) + values[1:]
                        break
            items[key] = TagItem(
                key=key,
                values=values,
                name=names[upper] if key.startswith("X:") else "",
                slot=names[upper],
            )

        pictures = sorted(audio.pictures, key=lambda pic: 0 if int(pic.type) == 3 else 1)
        for index, picture in enumerate(pictures):
            key = picture_key(index)
            items[key] = TagItem(
                key=key,
                picture=Picture(
                    data=bytes(picture.data),
                    mime=str(picture.mime) or guess_mime(bytes(picture.data)),
                    desc=str(picture.desc or ""),
                    kind=int(picture.type),
                ),
                slot="PICTURE",
            )
        return items

    def read(self, path: Path) -> dict[str, TagItem]:
        return self._items(self._open(path))

    def write(self, path, items, remove_keys, options) -> None:
        audio = self._open(path)
        current = self._items(audio)
        pictures = {key: item.picture for key, item in current.items() if item.is_picture}

        def drop(key: str) -> None:
            existing = current.get(key)
            if existing is None:
                return
            if existing.is_picture:
                pictures.pop(key, None)
                return
            self._remove(audio.tags, existing.slot)
            for total_name in self.TOTAL_FIELDS.get(key, ()):  # TRACKTOTAL и т. п.
                self._remove(audio.tags, total_name)

        for key in remove_keys:
            drop(key)

        for item in items:
            if item.picture is not None:
                pictures[item.key] = item.picture
                continue
            if not item.values:
                continue
            drop(item.key)
            spec = FIELD_BY_KEY.get(item.key)
            if item.key.startswith("X:"):
                name = item.name or item.key[2:]
            elif spec is not None and spec.vorbis:
                name = spec.vorbis
            else:
                continue
            if not is_valid_vorbis_key(name):
                continue  # Vorbis допускает только ASCII-имена без «=»
            values = list(item.values)
            if item.key in self.TOTAL_FIELDS and "/" in values[0]:
                number, _, total = values[0].partition("/")
                if number.strip().isdigit() and total.strip().isdigit():
                    values[0] = number.strip()
                    if int(total):
                        audio.tags[self.TOTAL_FIELDS[item.key][0]] = [total.strip()]
            audio.tags[name] = values

        audio.clear_pictures()
        for key in sorted(pictures, key=lambda item_key: (len(item_key), item_key)):
            picture = pictures[key]
            block = FlacPicture()
            block.data = picture.data
            block.mime = picture.mime
            block.desc = picture.desc
            block.type = picture.kind
            audio.add_picture(block)

        try:
            audio.save()
        except MutagenError as exc:
            raise self._fail(path, exc, "записать") from exc


# --------------------------------------------------------------------------
# M4A / MP4
# --------------------------------------------------------------------------

class Mp4Backend(Backend):
    id = "mp4"
    name = "M4A / MP4"
    suffixes = (".m4a", ".mp4", ".m4b")

    COVER_FORMATS = {"image/png": MP4Cover.FORMAT_PNG, "image/jpeg": MP4Cover.FORMAT_JPEG}

    def supports(self, item: TagItem, options: WriteOptions) -> bool:
        if not super().supports(item, options):
            return False
        if item.picture is not None:
            data = item.picture.data
            return data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")
        if item.key == "BPM":
            try:
                value = int(float(item.values[0]))
            except (IndexError, ValueError, OverflowError):
                return False
            return -(1 << 15) <= value < (1 << 15)
        if item.key.startswith("X:"):
            # имя freeform-атома mutagen кодирует в latin-1
            try:
                (ITUNES + (item.name or item.key[2:])).encode("latin-1")
            except UnicodeEncodeError:
                return False
        return True

    def _open(self, path: Path) -> MP4:
        try:
            audio = MP4(path)
        except MutagenError as exc:
            raise self._fail(path, exc, "прочитать") from exc
        if audio.tags is None:
            audio.add_tags()
        return audio

    def _items(self, audio: MP4) -> dict[str, TagItem]:
        items: dict[str, TagItem] = {}
        for atom, value in (audio.tags or {}).items():
            if atom == "covr":
                for index, cover in enumerate(value):
                    data = bytes(cover)
                    key = picture_key(index)
                    items[key] = TagItem(
                        key=key,
                        picture=Picture(data=data, mime=guess_mime(data), kind=3),
                        slot="covr",
                        native=cover,
                    )
                continue

            key = MP4_TO_KEY.get(atom)
            name = ""
            if key is None:
                if atom.startswith("----"):
                    name = atom.rsplit(":", 1)[-1]
                    key = f"X:{name.upper()}"
                else:
                    items[f"~mp4:{atom}"] = TagItem(
                        key=f"~mp4:{atom}", slot=atom, native=value
                    )
                    continue

            items[key] = TagItem(
                key=key,
                values=self._to_text(atom, key, value),
                name=name,
                slot=atom,
                native=value,
            )
        return items

    @staticmethod
    def _to_text(atom: str, key: str, value) -> tuple[str, ...]:
        if atom in ("trkn", "disk"):
            return tuple(_join_number(str(pair[0]), str(pair[1] if len(pair) > 1 else 0)) for pair in value)
        if atom == "cpil" or isinstance(value, bool):
            return ("1" if value else "0",)
        result = []
        for entry in value if isinstance(value, list) else [value]:
            if isinstance(entry, bool):
                result.append("1" if entry else "0")
            elif isinstance(entry, (bytes, bytearray)):
                result.append(bytes(entry).decode("utf-8", "replace"))
            else:
                result.append(str(entry))
        return tuple(part for part in result if part)

    def _cover(self, cover) -> MP4Cover:
        """Обложка приёмника остаётся как была, новая — по её реальным байтам."""
        if isinstance(cover, MP4Cover):
            return cover
        return MP4Cover(
            cover.data,
            imageformat=self.COVER_FORMATS.get(guess_mime(cover.data), MP4Cover.FORMAT_JPEG),
        )

    def _value(self, atom: str, item: TagItem, options: WriteOptions):
        if options.same_format and item.native is not None and not item.is_picture:
            return copy.deepcopy(item.native)

        values = list(item.values)
        if atom in ("trkn", "disk"):
            return [_split_number(value) for value in values]
        if atom == "cpil":
            return values[0] not in ("0", "", "false", "False")
        if atom == "tmpo":
            try:
                return [int(float(values[0]))]
            except ValueError:
                return None
        if atom.startswith("----"):
            return [MP4FreeForm(value.encode("utf-8"), AtomDataType.UTF8) for value in values]
        return values

    def write(self, path, items, remove_keys, options) -> None:
        audio = self._open(path)
        current = self._items(audio)
        # У обложек приёмника, которые мы не трогаем, сохраняем исходный объект
        # mutagen — так не теряется их пометка формата (в covr бывает не только
        # JPEG и PNG, а пересобрать такую обложку мы не смогли бы).
        covers: dict[str, object] = {
            key: item.native if isinstance(item.native, MP4Cover) else item.picture
            for key, item in current.items()
            if item.is_picture
        }

        cover_changed = False
        for key in remove_keys:
            existing = current.get(key)
            if existing is None:
                continue
            if existing.is_picture:
                covers.pop(key, None)
                cover_changed = True
            else:
                audio.tags.pop(existing.slot, None)

        for item in items:
            if item.picture is not None:
                covers[item.key] = item.picture
                cover_changed = True
                continue
            if item.is_native_only:
                if options.same_format and item.native is not None:
                    audio.tags[item.key.split(":", 1)[1]] = copy.deepcopy(item.native)
                continue
            if not item.values:
                continue
            spec = FIELD_BY_KEY.get(item.key)
            if item.key.startswith("X:"):
                atom = item.slot if item.slot.startswith("----") else ITUNES + (item.name or item.key[2:])
            elif spec is not None and spec.mp4:
                atom = spec.mp4
            else:
                continue
            value = self._value(atom, item, options)
            if value is None:
                continue
            existing = current.get(item.key)
            if existing is not None and existing.slot != atom:
                audio.tags.pop(existing.slot, None)
            audio.tags[atom] = value

        if cover_changed:
            if covers:
                order = sorted(covers.items(), key=lambda pair: (len(pair[0]), pair[0]))
                audio.tags["covr"] = [self._cover(cover) for _key, cover in order]
            else:
                audio.tags.pop("covr", None)

        try:
            audio.save()
        except MutagenError as exc:
            raise self._fail(path, exc, "записать") from exc

    def read(self, path: Path) -> dict[str, TagItem]:
        return self._items(self._open(path))


# --------------------------------------------------------------------------
# APE (Monkey's Audio, APEv2)
# --------------------------------------------------------------------------

class ApeBackend(Backend):
    id = "ape"
    name = "APE (APEv2)"
    suffixes = (".ape",)

    COVER_KEYS = {"COVER ART (FRONT)": 3, "COVER ART (BACK)": 4}

    @staticmethod
    def _valid_key(name: str) -> bool:
        return 2 <= len(name) <= 255 and all(0x20 <= ord(char) <= 0x7E for char in name)

    def supports(self, item: TagItem, options: WriteOptions) -> bool:
        if not super().supports(item, options):
            return False
        if item.key.startswith("X:"):
            return self._valid_key(item.name or item.key[2:])
        return True

    def _open(self, path: Path) -> MonkeysAudio:
        try:
            audio = MonkeysAudio(path)
        except MutagenError as exc:
            raise self._fail(path, exc, "прочитать") from exc
        if audio.tags is None:
            try:
                audio.add_tags()
            except (APENoHeaderError, MutagenError):
                pass
        return audio

    def _items(self, audio: MonkeysAudio) -> dict[str, TagItem]:
        items: dict[str, TagItem] = {}
        pictures = []

        for name in list(audio.tags or {}):
            value = audio.tags[name]
            upper = name.upper()

            if upper in self.COVER_KEYS:
                data = bytes(value.value)
                # формат APE: «имя_файла\x00<двоичные данные картинки>»
                _, _, image = data.partition(b"\x00")
                image = image or data
                pictures.append((self.COVER_KEYS[upper], name, image))
                continue

            if getattr(value, "kind", TEXT) != TEXT:
                items[f"~ape:{name}"] = TagItem(key=f"~ape:{name}", slot=name, native=value)
                continue

            key = APE_TO_KEY.get(upper, f"X:{upper}")
            items[key] = TagItem(
                key=key,
                values=_clean(str(value).split("\x00")),
                name=name if key.startswith("X:") else "",
                slot=name,
            )

        pictures.sort(key=lambda entry: 0 if entry[0] == 3 else 1)
        for index, (kind, name, image) in enumerate(pictures):
            key = picture_key(index)
            items[key] = TagItem(
                key=key,
                picture=Picture(data=image, mime=guess_mime(image), kind=kind),
                slot=name,
            )
        return items

    def read(self, path: Path) -> dict[str, TagItem]:
        return self._items(self._open(path))

    def write(self, path, items, remove_keys, options) -> None:
        audio = self._open(path)
        if audio.tags is None:
            raise TagError(f"Не удалось создать APE-теги в файле:\n{path.name}")
        current = self._items(audio)

        def drop(key: str) -> None:
            existing = current.get(key)
            if existing is not None and existing.slot in audio.tags:
                del audio.tags[existing.slot]

        for key in remove_keys:
            drop(key)

        for item in items:
            if item.picture is not None:
                drop(item.key)
                name = "Cover Art (Back)" if item.picture.kind == 4 else "Cover Art (Front)"
                suffix = item.picture.mime.rsplit("/", 1)[-1].replace("jpeg", "jpg")
                audio.tags[name] = APEValue(
                    f"cover.{suffix}".encode("utf-8") + b"\x00" + item.picture.data, BINARY
                )
                continue
            if item.is_native_only:
                if options.same_format and item.native is not None:
                    audio.tags[item.key.split(":", 1)[1]] = item.native
                continue
            if not item.values:
                continue
            drop(item.key)
            spec = FIELD_BY_KEY.get(item.key)
            if item.key.startswith("X:"):
                name = item.name or item.key[2:]
            elif spec is not None and spec.ape:
                name = spec.ape
            else:
                continue
            if not self._valid_key(name):
                continue  # APEv2 допускает только печатный ASCII длиной 2..255
            audio.tags[name] = APEValue("\x00".join(item.values), TEXT)

        try:
            audio.save()
        except MutagenError as exc:
            raise self._fail(path, exc, "записать") from exc


# --------------------------------------------------------------------------
# Выбор формата
# --------------------------------------------------------------------------

BACKENDS: tuple[Backend, ...] = (Id3Backend(), FlacBackend(), Mp4Backend(), ApeBackend())

BACKEND_BY_SUFFIX = {suffix: backend for backend in BACKENDS for suffix in backend.suffixes}
BACKEND_BY_ID = {backend.id: backend for backend in BACKENDS}
SUPPORTED_SUFFIXES = tuple(sorted(BACKEND_BY_SUFFIX))

_MUTAGEN_CLASS_TO_BACKEND = {
    "MP3": "id3",
    "FLAC": "flac",
    "MP4": "mp4",
    "MonkeysAudio": "ape",
}


def detect_backend(path: Path) -> Backend:
    """Определяет формат файла по расширению, а если оно незнакомо — по содержимому."""
    backend = BACKEND_BY_SUFFIX.get(path.suffix.lower())
    if backend is not None:
        return backend

    try:
        audio = mutagen.File(path)
    except MutagenError:
        audio = None
    if audio is not None:
        backend_id = _MUTAGEN_CLASS_TO_BACKEND.get(type(audio).__name__)
        if backend_id:
            return BACKEND_BY_ID[backend_id]

    raise TagError(
        f"Формат файла не поддерживается:\n{path.name}\n\n"
        f"Поддерживаются: {', '.join(SUPPORTED_SUFFIXES)}"
    )
