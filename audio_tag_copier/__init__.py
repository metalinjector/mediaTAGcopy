"""Копирование тегов между аудиофайлами: MP3 (ID3v2), FLAC, M4A/MP4, APE."""

from .core import (
    Action,
    AudioInfo,
    CopyMode,
    CopyPlan,
    CopyResult,
    FileTags,
    Picture,
    TagError,
    TagInfo,
    SUPPORTED_SUFFIXES,
    apply_plan,
    build_plan,
    copy_tags,
    load_file,
)

__version__ = "1.1.0"

__all__ = [
    "Action",
    "AudioInfo",
    "CopyMode",
    "CopyPlan",
    "CopyResult",
    "FileTags",
    "Picture",
    "TagError",
    "TagInfo",
    "SUPPORTED_SUFFIXES",
    "apply_plan",
    "build_plan",
    "copy_tags",
    "load_file",
    "__version__",
]
