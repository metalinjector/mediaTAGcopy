"""Копирование ID3-тегов между MP3-файлами."""

from .core import (
    Action,
    CopyMode,
    CopyPlan,
    CopyResult,
    FileTags,
    TagError,
    apply_plan,
    build_plan,
    copy_tags,
    load_file,
)

__version__ = "1.0.0"

__all__ = [
    "Action",
    "CopyMode",
    "CopyPlan",
    "CopyResult",
    "FileTags",
    "TagError",
    "apply_plan",
    "build_plan",
    "copy_tags",
    "load_file",
    "__version__",
]
