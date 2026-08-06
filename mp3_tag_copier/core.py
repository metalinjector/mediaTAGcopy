"""Чтение, сравнение и копирование ID3-тегов между MP3-файлами.

Модуль не зависит от GUI: его можно использовать отдельно и покрывать тестами.
Работа идёт на уровне ID3-фреймов (mutagen), поэтому копируются не только
"популярные" поля (название/исполнитель/альбом), но и обложка, текст песни,
комментарии, пользовательские TXXX-фреймы и т.д.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError, ID3v1SaveOptions
from mutagen.mp3 import MP3

__all__ = [
    "CopyMode",
    "Action",
    "CoverInfo",
    "FrameInfo",
    "AudioInfo",
    "FileTags",
    "PlanItem",
    "CopyPlan",
    "CopyResult",
    "TagError",
    "load_file",
    "build_plan",
    "apply_plan",
    "copy_tags",
]


class TagError(Exception):
    """Ошибка чтения или записи тегов, понятная пользователю."""


class CopyMode(Enum):
    """Режим копирования."""

    REPLACE_ALL = "replace_all"      # копировать всё с заменой
    FILL_MISSING = "fill_missing"    # копировать только отсутствующие теги


class Action(Enum):
    """Что произойдёт с конкретным тегом файла-приёмника."""

    ADD = "add"          # тега нет в приёмнике — будет добавлен
    REPLACE = "replace"  # тег есть в обоих файлах — будет перезаписан
    SKIP = "skip"        # тег есть в приёмнике — останется без изменений
    REMOVE = "remove"    # тега нет в источнике — будет удалён (полная замена)
    KEEP = "keep"        # тега нет в источнике — останется без изменений


#: Человекочитаемые названия основных ID3-фреймов.
FRAME_LABELS: dict[str, str] = {
    "TIT2": "Название",
    "TPE1": "Исполнитель",
    "TPE2": "Исполнитель альбома",
    "TPE3": "Дирижёр",
    "TPE4": "Обработка",
    "TALB": "Альбом",
    "TCON": "Жанр",
    "TRCK": "Номер трека",
    "TPOS": "Номер диска",
    "TDRC": "Дата записи",
    "TYER": "Год",
    "TDAT": "Дата",
    "TDOR": "Дата оригинала",
    "TCOM": "Композитор",
    "TEXT": "Автор текста",
    "TPUB": "Издатель",
    "TCOP": "Копирайт",
    "TENC": "Кодировщик",
    "TSSE": "Настройки кодирования",
    "TBPM": "BPM",
    "TLAN": "Язык",
    "TLEN": "Длительность",
    "TSRC": "ISRC",
    "TCMP": "Сборник",
    "TSOT": "Сортировка: название",
    "TSOP": "Сортировка: исполнитель",
    "TSOA": "Сортировка: альбом",
    "TIT1": "Группа произведений",
    "TIT3": "Подзаголовок",
    "TOAL": "Оригинальный альбом",
    "TOPE": "Оригинальный исполнитель",
    "TMED": "Носитель",
    "TMOO": "Настроение",
    "APIC": "Обложка",
    "USLT": "Текст песни",
    "SYLT": "Синхронизированный текст",
    "COMM": "Комментарий",
    "TXXX": "Пользовательский тег",
    "WXXX": "Ссылка",
    "WOAR": "Сайт исполнителя",
    "POPM": "Рейтинг",
    "PCNT": "Счётчик проигрываний",
    "UFID": "Уникальный ID",
    "MCDI": "Music CD identifier",
    "PRIV": "Приватные данные",
    "GRP1": "Группировка",
    "RVA2": "Громкость (RVA2)",
    "CHAP": "Глава",
    "CTOC": "Оглавление",
}

_MAX_VALUE_LEN = 160


@dataclass(frozen=True)
class CoverInfo:
    """Изображение обложки, извлечённое из фрейма APIC."""

    data: bytes
    mime: str
    desc: str
    kind: str

    @property
    def size_kb(self) -> float:
        return len(self.data) / 1024


@dataclass(frozen=True)
class FrameInfo:
    """Один ID3-фрейм в удобном для отображения виде."""

    key: str        # HashKey: 'TIT2', 'APIC:cover', 'TXXX:replaygain' ...
    frame_id: str   # 'TIT2', 'APIC', 'TXXX' ...
    label: str      # человекочитаемое название
    value: str      # человекочитаемое значение


@dataclass(frozen=True)
class AudioInfo:
    """Технические параметры MP3."""

    duration: float
    bitrate: int
    sample_rate: int
    channels: int

    def describe(self) -> str:
        minutes, seconds = divmod(int(round(self.duration)), 60)
        parts = [f"{minutes}:{seconds:02d}"]
        if self.bitrate:
            parts.append(f"{self.bitrate // 1000} kbps")
        if self.sample_rate:
            parts.append(f"{self.sample_rate} Hz")
        parts.append("моно" if self.channels == 1 else "стерео")
        return " · ".join(parts)


@dataclass
class FileTags:
    """Прочитанный MP3-файл: теги, обложка и технические данные."""

    path: Path
    tags: ID3
    frames: list[FrameInfo]
    audio: Optional[AudioInfo]
    cover: Optional[CoverInfo]
    has_tags: bool

    @property
    def frame_count(self) -> int:
        return len(self.frames)


@dataclass(frozen=True)
class PlanItem:
    """Строка плана копирования — что произойдёт с одним тегом."""

    key: str
    label: str
    action: Action
    source_value: str
    target_value: str


@dataclass
class CopyPlan:
    """План копирования целиком."""

    mode: CopyMode
    items: list[PlanItem]

    def by_action(self, action: Action) -> list[PlanItem]:
        return [item for item in self.items if item.action is action]

    @property
    def to_add(self) -> list[PlanItem]:
        return self.by_action(Action.ADD)

    @property
    def to_replace(self) -> list[PlanItem]:
        return self.by_action(Action.REPLACE)

    @property
    def to_remove(self) -> list[PlanItem]:
        return self.by_action(Action.REMOVE)

    @property
    def changes(self) -> int:
        return len(self.to_add) + len(self.to_replace) + len(self.to_remove)


@dataclass(frozen=True)
class CopyResult:
    """Итог применения плана."""

    target_path: Path
    added: int
    replaced: int
    removed: int
    skipped: int
    backup_path: Optional[Path]

    @property
    def total_written(self) -> int:
        return self.added + self.replaced


# --------------------------------------------------------------------------
# Чтение
# --------------------------------------------------------------------------

def _read_id3(path: Path) -> tuple[ID3, bool]:
    """Возвращает теги файла и флаг «теги в файле были»."""
    try:
        return ID3(path), True
    except ID3NoHeaderError:
        return ID3(), False
    except MutagenError as exc:
        raise TagError(f"Не удалось прочитать теги файла:\n{path.name}\n\n{exc}") from exc


def _read_audio(path: Path) -> Optional[AudioInfo]:
    try:
        info = MP3(path).info
    except MutagenError:
        return None
    return AudioInfo(
        duration=getattr(info, "length", 0.0),
        bitrate=getattr(info, "bitrate", 0),
        sample_rate=getattr(info, "sample_rate", 0),
        channels=getattr(info, "channels", 2),
    )


def _shorten(text: str) -> str:
    text = " ".join(str(text).split())
    if len(text) > _MAX_VALUE_LEN:
        text = text[: _MAX_VALUE_LEN - 1] + "…"
    return text


def describe_frame(frame) -> str:
    """Человекочитаемое значение фрейма."""
    frame_id = frame.FrameID

    if frame_id in ("APIC", "PIC"):
        kind = getattr(getattr(frame, "type", None), "_pprint", lambda: "")() or "обложка"
        desc = getattr(frame, "desc", "")
        mime = getattr(frame, "mime", "image/?")
        size = len(getattr(frame, "data", b"")) / 1024
        label = f"{mime}, {size:.0f} КБ, {kind}"
        return _shorten(f"{label} «{desc}»" if desc else label)

    text = getattr(frame, "text", None)
    if isinstance(text, list):
        return _shorten("; ".join(str(part) for part in text))
    if text is not None:
        return _shorten(str(text))

    url = getattr(frame, "url", None)
    if url is not None:
        return _shorten(str(url))

    data = getattr(frame, "data", None)
    if isinstance(data, bytes):
        return f"{len(data)} байт двоичных данных"

    try:
        return _shorten(str(frame))
    except Exception:  # pragma: no cover — экзотические фреймы
        return f"<{frame_id}>"


def frame_label(key: str, frame=None) -> str:
    """Название тега для отображения, например 'Обложка' или 'Пользовательский тег (mood)'."""
    frame_id = key.split(":", 1)[0]
    base = FRAME_LABELS.get(frame_id, frame_id)
    detail = ""
    if frame is not None:
        desc = getattr(frame, "desc", None)
        if desc and frame_id in ("TXXX", "WXXX", "COMM", "USLT", "APIC"):
            detail = str(desc)
    if detail:
        return f"{base} ({detail})"
    if base != frame_id:
        return f"{base} [{frame_id}]"
    return frame_id


def _frames_of(tags: ID3) -> list[FrameInfo]:
    items = []
    for key in sorted(tags.keys()):
        frame = tags[key]
        items.append(
            FrameInfo(
                key=key,
                frame_id=frame.FrameID,
                label=frame_label(key, frame),
                value=describe_frame(frame),
            )
        )
    # Сначала самые важные поля, потом всё остальное по алфавиту.
    priority = ["TIT2", "TPE1", "TALB", "TPE2", "TRCK", "TPOS", "TDRC", "TYER", "TCON", "APIC"]
    order = {frame_id: index for index, frame_id in enumerate(priority)}
    items.sort(key=lambda item: (order.get(item.frame_id, len(order)), item.key))
    return items


def _extract_cover(tags: ID3) -> Optional[CoverInfo]:
    pictures = [tags[key] for key in tags.keys() if key.split(":", 1)[0] in ("APIC", "PIC")]
    if not pictures:
        return None
    # Приоритет — «передняя обложка» (type 3).
    pictures.sort(key=lambda frame: 0 if int(getattr(frame, "type", 0)) == 3 else 1)
    picture = pictures[0]
    data = getattr(picture, "data", b"")
    if not data:
        return None
    return CoverInfo(
        data=data,
        mime=getattr(picture, "mime", "image/?"),
        desc=str(getattr(picture, "desc", "")),
        kind=getattr(getattr(picture, "type", None), "_pprint", lambda: "")() or "обложка",
    )


def load_file(path: str | Path) -> FileTags:
    """Читает MP3-файл: теги, обложку, технические параметры."""
    path = Path(path)
    if not path.is_file():
        raise TagError(f"Файл не найден:\n{path}")

    tags, has_tags = _read_id3(path)
    return FileTags(
        path=path,
        tags=tags,
        frames=_frames_of(tags),
        audio=_read_audio(path),
        cover=_extract_cover(tags),
        has_tags=has_tags and len(tags) > 0,
    )


# --------------------------------------------------------------------------
# План копирования
# --------------------------------------------------------------------------

def _fingerprint(frame):
    """Содержимое фрейма без учёта кодировки — для проверки «значения совпадают».

    Кодировка игнорируется намеренно: ID3v2.3 не умеет UTF-8, и при сохранении
    в него mutagen переписывает текст в UTF-16. Побайтовое сравнение считало бы
    такие теги разными, хотя пользователь видит одно и то же значение.
    """
    spec = getattr(frame, "_framespec", None)
    if not spec:
        try:  # экзотические фреймы без описания полей
            return frame._writeData()
        except Exception:  # pragma: no cover — на случай изменений в mutagen
            return repr(frame)

    parts: list = [frame.FrameID]
    for field in spec:
        if field.name == "encoding":
            continue
        value = getattr(frame, field.name, None)
        if isinstance(value, list):
            value = tuple(item if isinstance(item, bytes) else str(item) for item in value)
        elif not isinstance(value, (bytes, int)):
            value = str(value)
        parts.append((field.name, value))
    return tuple(parts)


def build_plan(
    source: FileTags,
    target: FileTags,
    mode: CopyMode,
    *,
    purge_extra: bool = False,
) -> CopyPlan:
    """Строит план копирования тегов из ``source`` в ``target``.

    ``purge_extra`` имеет смысл только в режиме :data:`CopyMode.REPLACE_ALL`
    и означает «удалить из приёмника теги, которых нет в источнике».
    """
    items: list[PlanItem] = []
    source_frames = {info.key: info for info in source.frames}
    target_frames = {info.key: info for info in target.frames}

    for key, info in source_frames.items():
        target_info = target_frames.get(key)
        if target_info is None:
            action = Action.ADD
        elif mode is CopyMode.FILL_MISSING:
            action = Action.SKIP
        elif _fingerprint(source.tags[key]) == _fingerprint(target.tags[key]):
            action = Action.SKIP  # значения уже совпадают — писать нечего
        else:
            action = Action.REPLACE
        items.append(
            PlanItem(
                key=key,
                label=info.label,
                action=action,
                source_value=info.value,
                target_value=target_info.value if target_info else "",
            )
        )

    extra_action = (
        Action.REMOVE
        if (purge_extra and mode is CopyMode.REPLACE_ALL)
        else Action.KEEP
    )
    for key, info in target_frames.items():
        if key in source_frames:
            continue
        items.append(
            PlanItem(
                key=key,
                label=info.label,
                action=extra_action,
                source_value="",
                target_value=info.value,
            )
        )

    order = {
        Action.ADD: 0,
        Action.REPLACE: 1,
        Action.REMOVE: 2,
        Action.SKIP: 3,
        Action.KEEP: 4,
    }
    items.sort(key=lambda item: (order[item.action], item.label.lower()))
    return CopyPlan(mode=mode, items=items)


# --------------------------------------------------------------------------
# Запись
# --------------------------------------------------------------------------

def _make_backup(path: Path) -> Path:
    backup = path.with_suffix(path.suffix + ".bak")
    counter = 1
    while backup.exists():
        backup = path.with_suffix(f"{path.suffix}.{counter}.bak")
        counter += 1
    backup.write_bytes(path.read_bytes())
    return backup


def apply_plan(
    source: FileTags,
    target: FileTags,
    plan: CopyPlan,
    *,
    id3_version: int = 3,
    make_backup: bool = True,
) -> CopyResult:
    """Применяет план к файлу-приёмнику и сохраняет его на диск."""
    if id3_version not in (3, 4):
        raise ValueError("id3_version должен быть 3 или 4")

    target_path = Path(target.path)
    if not target_path.is_file():
        raise TagError(f"Файл-приёмник исчез:\n{target_path}")
    if target_path.resolve() == Path(source.path).resolve():
        raise TagError("Источник и приёмник — один и тот же файл.")

    backup_path = _make_backup(target_path) if make_backup else None

    tags, _ = _read_id3(target_path)
    added = replaced = removed = 0

    for item in plan.items:
        if item.action in (Action.ADD, Action.REPLACE):
            frame = source.tags.get(item.key)
            if frame is None:
                continue
            # deepcopy, чтобы приёмник не ссылался на фреймы файла-источника
            tags[item.key] = copy.deepcopy(frame)
            if item.action is Action.ADD:
                added += 1
            else:
                replaced += 1
        elif item.action is Action.REMOVE:
            if item.key in tags:
                del tags[item.key]
                removed += 1

    try:
        if id3_version == 3:
            tags.update_to_v23()
        tags.save(target_path, v2_version=id3_version, v1=ID3v1SaveOptions.UPDATE)
    except MutagenError as exc:
        raise TagError(f"Не удалось сохранить теги в файл:\n{target_path.name}\n\n{exc}") from exc

    return CopyResult(
        target_path=target_path,
        added=added,
        replaced=replaced,
        removed=removed,
        skipped=len(plan.by_action(Action.SKIP)),
        backup_path=backup_path,
    )


def copy_tags(
    source_path: str | Path,
    target_path: str | Path,
    mode: CopyMode,
    *,
    purge_extra: bool = False,
    id3_version: int = 3,
    make_backup: bool = True,
) -> CopyResult:
    """Удобная обёртка: прочитать оба файла, построить план и применить его."""
    source = load_file(source_path)
    target = load_file(target_path)
    plan = build_plan(source, target, mode, purge_extra=purge_extra)
    return apply_plan(
        source,
        target,
        plan,
        id3_version=id3_version,
        make_backup=make_backup,
    )
