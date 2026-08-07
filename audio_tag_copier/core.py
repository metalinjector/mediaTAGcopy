"""Сравнение и копирование тегов между аудиофайлами.

Поддерживаются MP3 (ID3v2), FLAC, M4A/MP4 и APE — чтение и запись тегов для
каждого формата вынесены в :mod:`audio_tag_copier.formats`. Здесь остаётся общая
логика: что именно копировать, что перезаписывать и что оставить как есть.
Модуль не зависит от GUI, его можно использовать отдельно.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

import mutagen
from mutagen import MutagenError

from .formats import (
    SUPPORTED_SUFFIXES,
    Backend,
    Picture,
    TagError,
    TagItem,
    WriteOptions,
    describe_item,
    detect_backend,
    field_label,
    item_sort_key,
)

__all__ = [
    "CopyMode",
    "Action",
    "Picture",
    "TagInfo",
    "AudioInfo",
    "FileTags",
    "PlanItem",
    "CopyPlan",
    "CopyResult",
    "TagError",
    "SUPPORTED_SUFFIXES",
    "load_file",
    "build_plan",
    "apply_plan",
    "copy_tags",
]


class CopyMode(Enum):
    """Режим копирования."""

    REPLACE_ALL = "replace_all"      # копировать всё с заменой
    FILL_MISSING = "fill_missing"    # копировать только отсутствующие теги


class Action(Enum):
    """Что произойдёт с конкретным тегом файла-приёмника."""

    ADD = "add"                  # тега нет в приёмнике — будет добавлен
    REPLACE = "replace"          # тег есть в обоих файлах — будет перезаписан
    SKIP = "skip"                # тег есть в приёмнике — останется без изменений
    REMOVE = "remove"            # тега нет в источнике — будет удалён (полная замена)
    KEEP = "keep"                # тега нет в источнике — останется без изменений
    UNSUPPORTED = "unsupported"  # тег специфичен для формата источника и не переносится


@dataclass(frozen=True)
class TagInfo:
    """Тег в виде, готовом для показа в интерфейсе."""

    key: str
    label: str
    value: str


@dataclass(frozen=True)
class AudioInfo:
    """Технические параметры аудиофайла."""

    duration: float
    bitrate: int
    sample_rate: int
    channels: int
    bits_per_sample: int = 0

    def describe(self) -> str:
        minutes, seconds = divmod(int(round(self.duration)), 60)
        parts = [f"{minutes}:{seconds:02d}"]
        if self.bitrate:
            parts.append(f"{self.bitrate // 1000} kbps")
        if self.bits_per_sample:
            parts.append(f"{self.bits_per_sample} бит")
        if self.sample_rate:
            parts.append(f"{self.sample_rate} Hz")
        if self.channels:
            parts.append("моно" if self.channels == 1 else "стерео")
        return " · ".join(parts)


@dataclass
class FileTags:
    """Прочитанный аудиофайл: теги, обложка и технические данные."""

    path: Path
    backend: Backend
    items: dict[str, TagItem]
    tags: list[TagInfo]
    audio: Optional[AudioInfo]
    cover: Optional[Picture]
    has_tags: bool

    @property
    def tag_count(self) -> int:
        return len(self.tags)

    @property
    def format_name(self) -> str:
        return self.backend.name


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
    cross_format: bool = False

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
    def unsupported(self) -> list[PlanItem]:
        return self.by_action(Action.UNSUPPORTED)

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
    unsupported: int
    backup_path: Optional[Path]

    @property
    def total_written(self) -> int:
        return self.added + self.replaced


# --------------------------------------------------------------------------
# Чтение
# --------------------------------------------------------------------------

def _read_audio(path: Path) -> Optional[AudioInfo]:
    try:
        audio = mutagen.File(path)
    except MutagenError:
        return None
    if audio is None or getattr(audio, "info", None) is None:
        return None
    info = audio.info
    return AudioInfo(
        duration=float(getattr(info, "length", 0.0) or 0.0),
        bitrate=int(getattr(info, "bitrate", 0) or 0),
        sample_rate=int(getattr(info, "sample_rate", 0) or 0),
        channels=int(getattr(info, "channels", 0) or 0),
        bits_per_sample=int(getattr(info, "bits_per_sample", 0) or 0),
    )


def load_file(path: str | Path) -> FileTags:
    """Читает аудиофайл: теги, обложку, технические параметры."""
    path = Path(path)
    if not path.is_file():
        raise TagError(f"Файл не найден:\n{path}")

    backend = detect_backend(path)
    items = backend.read(path)
    ordered = sorted(items.values(), key=item_sort_key)

    cover = next((item.picture for item in ordered if item.is_picture), None)
    tags = [
        TagInfo(key=item.key, label=field_label(item), value=describe_item(item))
        for item in ordered
    ]
    return FileTags(
        path=path,
        backend=backend,
        items=items,
        tags=tags,
        audio=_read_audio(path),
        cover=cover,
        has_tags=bool(items),
    )


# --------------------------------------------------------------------------
# План копирования
# --------------------------------------------------------------------------

def _same_value(source: TagItem, target: TagItem) -> bool:
    """Одинаковы ли значения тегов (без учёта особенностей формата)."""
    if source.picture is not None or target.picture is not None:
        if source.picture is None or target.picture is None:
            return False
        return (
            source.picture.data == target.picture.data
            and source.picture.kind == target.picture.kind
        )
    return source.values == target.values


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
    cross_format = source.backend.id != target.backend.id
    options = WriteOptions(same_format=not cross_format)
    items: list[PlanItem] = []

    for key, item in source.items.items():
        source_value = describe_item(item)
        target_item = target.items.get(key)
        target_value = describe_item(target_item) if target_item is not None else ""

        if not target.backend.supports(item, options):
            action = Action.UNSUPPORTED
        elif target_item is None:
            action = Action.ADD
        elif mode is CopyMode.FILL_MISSING or _same_value(item, target_item):
            action = Action.SKIP
        else:
            action = Action.REPLACE

        items.append(
            PlanItem(
                key=key,
                label=field_label(item),
                action=action,
                source_value=source_value,
                target_value=target_value,
            )
        )

    extra_action = (
        Action.REMOVE if (purge_extra and mode is CopyMode.REPLACE_ALL) else Action.KEEP
    )
    for key, item in target.items.items():
        if key in source.items:
            continue
        items.append(
            PlanItem(
                key=key,
                label=field_label(item),
                action=extra_action,
                source_value="",
                target_value=describe_item(item),
            )
        )

    order = {
        Action.ADD: 0,
        Action.REPLACE: 1,
        Action.REMOVE: 2,
        Action.UNSUPPORTED: 3,
        Action.SKIP: 4,
        Action.KEEP: 5,
    }
    items.sort(key=lambda item: (order[item.action], item.label.lower()))
    return CopyPlan(mode=mode, items=items, cross_format=cross_format)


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

    if plan.mode is CopyMode.FILL_MISSING:
        current_items = target.backend.read(target_path)
        if any(item.key in current_items for item in plan.to_add):
            raise TagError(
                "Файл-приёмник изменился после построения плана. "
                "Обновите его и повторите копирование."
            )

    options = WriteOptions(
        id3_version=id3_version,
        same_format=source.backend.id == target.backend.id,
    )
    write_items = [
        source.items[item.key]
        for item in plan.items
        if item.action in (Action.ADD, Action.REPLACE) and item.key in source.items
    ]
    remove_keys = [item.key for item in plan.to_remove]

    backup_path = _make_backup(target_path) if make_backup else None
    target.backend.write(target_path, write_items, remove_keys, options)

    added = len(plan.to_add)
    replaced = len(plan.to_replace)
    return CopyResult(
        target_path=target_path,
        added=added,
        replaced=replaced,
        removed=len(remove_keys),
        skipped=len(plan.by_action(Action.SKIP)),
        unsupported=len(plan.unsupported),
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
