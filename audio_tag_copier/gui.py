"""Современный GUI для копирования ID3-тегов между MP3-файлами.

Слева — файл-источник (откуда берём теги), справа — файл-приёмник (куда пишем).
Два режима копирования: «всё с заменой» и «только отсутствующие теги».
"""

from __future__ import annotations

import sys
import tkinter
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

import customtkinter as ctk

from .core import (
    SUPPORTED_SUFFIXES,
    Action,
    CopyMode,
    CopyPlan,
    FileTags,
    TagError,
    apply_plan,
    build_plan,
    load_file,
)

try:  # обложка рисуется только при наличии Pillow
    from PIL import Image

    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover
    PIL_AVAILABLE = False

try:  # drag & drop — опционально (pip install tkinterdnd2)
    from tkinterdnd2 import DND_FILES, TkinterDnD

    class _Root(ctk.CTk, TkinterDnD.DnDWrapper):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.TkdndVersion = TkinterDnD._require(self)

    DND_AVAILABLE = True
except Exception:  # pragma: no cover — библиотека не установлена или не собралась
    _Root = ctk.CTk
    DND_AVAILABLE = False
    DND_FILES = None


APP_TITLE = "Audio Tag Copier"
SOURCE_ACCENT = ("#2563eb", "#3b82f6")
TARGET_ACCENT = ("#15803d", "#22c55e")
MUTED = ("gray45", "gray60")
CARD = ("gray92", "gray17")
SUBCARD = ("gray86", "gray21")

# Символ и цвет строки в предпросмотре. Цвета подобраны так, чтобы читаться
# и на светлой, и на тёмной теме (в текстовом поле Tk нет пары цветов).
ACTION_STYLE = {
    Action.ADD: ("+", "#16a34a"),
    Action.REPLACE: ("~", "#d97706"),
    Action.REMOVE: ("-", "#dc2626"),
    Action.UNSUPPORTED: ("!", "#9333ea"),
    Action.SKIP: ("=", "#8a8a8a"),
    Action.KEEP: ("=", "#8a8a8a"),
}

_ALL_AUDIO = " ".join(f"*{suffix}" for suffix in SUPPORTED_SUFFIXES)
FILE_TYPES = [
    ("Аудиофайлы", _ALL_AUDIO),
    ("MP3", "*.mp3"),
    ("FLAC", "*.flac"),
    ("M4A / MP4", "*.m4a *.mp4 *.m4b"),
    ("APE (Monkey's Audio)", "*.ape"),
    ("Все файлы", "*.*"),
]


def clear_image(label: ctk.CTkLabel) -> None:
    """Убирает картинку с CTkLabel.

    ``configure(image=None)`` в customtkinter только обнуляет ссылку, но не
    очищает саму подложку tk-виджета, поэтому чистим её напрямую.
    """
    label.configure(image=None)
    try:
        label._label.configure(image="")
    except Exception:  # pragma: no cover — на случай изменений в customtkinter
        pass


# --------------------------------------------------------------------------
# Вспомогательные виджеты
# --------------------------------------------------------------------------

class MessageDialog(ctk.CTkToplevel):
    """Модальное окно в стиле приложения: сообщение или вопрос да/нет."""

    def __init__(self, master, title: str, message: str, icon: str = "i", question: bool = False):
        super().__init__(master)
        self.title(title)
        self.resizable(False, False)
        self.result = False

        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self, text=icon, font=ctk.CTkFont(size=32)).grid(
            row=0, column=0, padx=(24, 12), pady=24, sticky="n"
        )
        ctk.CTkLabel(
            self,
            text=message,
            justify="left",
            anchor="w",
            wraplength=420,
            font=ctk.CTkFont(size=13),
        ).grid(row=0, column=1, padx=(0, 24), pady=24, sticky="w")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=1, column=0, columnspan=2, padx=24, pady=(0, 20), sticky="e")
        if question:
            ctk.CTkButton(
                buttons,
                text="Отмена",
                width=110,
                fg_color="transparent",
                border_width=1,
                text_color=("gray20", "gray85"),
                command=self._cancel,
            ).pack(side="left", padx=(0, 10))
            ctk.CTkButton(buttons, text="Продолжить", width=140, command=self._confirm).pack(side="left")
        else:
            ctk.CTkButton(buttons, text="Закрыть", width=120, command=self._cancel).pack(side="left")

        self.bind("<Escape>", lambda _event: self._cancel())
        self.bind("<Return>", lambda _event: self._confirm() if question else self._cancel())

        self.update_idletasks()
        self._center_on(master)
        self.transient(master)
        self.after(80, self._grab)
        self.focus_force()

    def _grab(self) -> None:
        try:
            self.grab_set()
        except Exception:  # pragma: no cover — окно ещё не отрисовано
            pass

    def _center_on(self, master) -> None:
        width, height = self.winfo_width(), self.winfo_height()
        x = master.winfo_rootx() + (master.winfo_width() - width) // 2
        y = master.winfo_rooty() + (master.winfo_height() - height) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _confirm(self) -> None:
        self.result = True
        self.destroy()

    def _cancel(self) -> None:
        self.result = False
        self.destroy()

    @classmethod
    def show(cls, master, title, message, icon="i", question=False) -> bool:
        dialog = cls(master, title, message, icon, question)
        master.wait_window(dialog)
        return dialog.result


class TagRow(tkinter.Frame):
    """Одна строка тега: жирное название | разделитель | значение.

    Использует tkinter.Frame (не CTkFrame) — высота определяется контентом,
    а не дефолтными 200px внутреннего canvas у CTkFrame.
    """

    LABEL_WIDTH = 150
    SEP_COLOR = "gray65"  # виден на светлом и тёмном фоне

    def __init__(self, master, label: str, value: str):
        bg = ctk.ThemeManager.theme["CTkFrame"]["fg_color"][
            0 if ctk.get_appearance_mode() == "Light" else 1
        ]
        super().__init__(master, bg=bg, highlightthickness=0)
        self.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(
            self,
            text=label,
            width=self.LABEL_WIDTH,
            anchor="w",
            justify="left",
            text_color=MUTED,
            font=ctk.CTkFont(size=11, weight="bold"),
            wraplength=self.LABEL_WIDTH - 6,
        ).grid(row=0, column=0, sticky="w", padx=(10, 0), pady=(6, 6))
        tkinter.Frame(
            self,
            width=2,
            bg=self.SEP_COLOR,
            highlightthickness=0,
        ).grid(row=0, column=1, sticky="ns", padx=(8, 10), pady=2)
        ctk.CTkLabel(
            self,
            text=value or "—",
            anchor="w",
            justify="left",
            wraplength=300,
            font=ctk.CTkFont(size=12),
        ).grid(row=0, column=2, sticky="w", padx=(0, 10), pady=(6, 6))


class FilePanel(ctk.CTkFrame):
    """Панель одного файла: выбор, обложка, список тегов."""

    def __init__(
        self,
        master,
        *,
        number: str,
        title: str,
        subtitle: str,
        accent: tuple[str, str],
        on_change: Callable[[], None],
    ):
        super().__init__(master, fg_color=CARD, corner_radius=14)
        self._on_change = on_change
        self.data: Optional[FileTags] = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1, minsize=90)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        header.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            header,
            text=number,
            width=26,
            height=26,
            corner_radius=13,
            fg_color=accent,
            text_color="#ffffff",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, rowspan=2, padx=(0, 10))
        ctk.CTkLabel(
            header, text=title, anchor="w", font=ctk.CTkFont(size=15, weight="bold")
        ).grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(
            header, text=subtitle, anchor="w", text_color=MUTED, font=ctk.CTkFont(size=11)
        ).grid(row=1, column=1, sticky="w")

        # Зона выбора файла: обложка + описание файла + кнопки.
        # Она же — цель для drag & drop.
        self.dropzone = ctk.CTkFrame(self, fg_color=SUBCARD, corner_radius=10)
        self.dropzone.grid(row=1, column=0, sticky="ew", padx=16, pady=(4, 6))
        self.dropzone.grid_columnconfigure(1, weight=1)

        self.cover_label = ctk.CTkLabel(
            self.dropzone,
            text="нет\nобложки",
            width=88,
            height=88,
            corner_radius=8,
            fg_color=CARD,
            text_color=MUTED,
            font=ctk.CTkFont(size=11),
        )
        self.cover_label.grid(row=0, column=0, rowspan=3, padx=(10, 12), pady=(10, 4), sticky="n")

        self.file_label = ctk.CTkLabel(
            self.dropzone,
            text=self._hint_text(),
            anchor="w",
            justify="left",
            wraplength=300,
            text_color=MUTED,
            font=ctk.CTkFont(size=12),
        )
        self.file_label.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(10, 0))
        self.path_label = ctk.CTkLabel(
            self.dropzone, text="", anchor="w", justify="left", wraplength=300,
            text_color=MUTED, font=ctk.CTkFont(size=10),
        )
        self.path_label.grid(row=1, column=1, sticky="ew", padx=(0, 12))
        self.info_label = ctk.CTkLabel(
            self.dropzone, text="Файл не выбран", anchor="w", justify="left", wraplength=300,
            text_color=MUTED, font=ctk.CTkFont(size=11),
        )
        self.info_label.grid(row=2, column=1, sticky="ew", padx=(0, 12), pady=(2, 0))

        buttons = ctk.CTkFrame(self.dropzone, fg_color="transparent")
        buttons.grid(row=3, column=0, columnspan=2, sticky="ew", padx=10, pady=(6, 10))
        ctk.CTkButton(
            buttons, text="Обзор…", width=100, height=30, fg_color=accent,
            hover_color=accent[0], command=self.browse,
        ).pack(side="left")
        ctk.CTkButton(
            buttons, text="Обновить", width=90, height=30, fg_color="transparent",
            border_width=1, text_color=("gray20", "gray85"), command=self.reload,
        ).pack(side="left", padx=8)
        ctk.CTkButton(
            buttons, text="Очистить", width=90, height=30, fg_color="transparent",
            border_width=1, text_color=("gray20", "gray85"), command=self.clear,
        ).pack(side="left")

        tags_header = ctk.CTkFrame(self, fg_color="transparent")
        tags_header.grid(row=2, column=0, sticky="ew", padx=18, pady=(6, 2))
        tags_header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            tags_header, text="Теги файла", anchor="w",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=0, column=0, sticky="w")
        self.tag_count_label = ctk.CTkLabel(
            tags_header, text="0", width=28, height=20, corner_radius=10,
            fg_color=("gray75", "gray28"), text_color=MUTED,
            font=ctk.CTkFont(size=10, weight="bold"),
        )
        self.tag_count_label.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.tag_list = ctk.CTkScrollableFrame(self, fg_color=SUBCARD, corner_radius=10, height=190)
        self.tag_list.grid(row=3, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.tag_list.grid_columnconfigure(0, weight=1)

        self._cover_image = None
        self._register_dnd()
        self._render_empty()

    @staticmethod
    def _hint_text() -> str:
        if DND_AVAILABLE:
            return "Перетащите аудиофайл сюда\nили нажмите «Обзор…»"
        return "Нажмите «Обзор…»,\nчтобы выбрать аудиофайл"

    # -- drag & drop ------------------------------------------------------
    def _register_dnd(self) -> None:
        if not DND_AVAILABLE:
            return
        for widget in (self.dropzone, self.file_label, self.path_label, self.cover_label):
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:  # pragma: no cover
                pass

    def _on_drop(self, event):
        try:
            paths = self.winfo_toplevel().tk.splitlist(event.data)
        except Exception:  # pragma: no cover
            paths = [event.data]
        if paths:
            self.load(paths[0])
        return event.action if hasattr(event, "action") else None

    # -- загрузка ---------------------------------------------------------
    def browse(self) -> None:
        path = ctk.filedialog.askopenfilename(title="Выберите аудиофайл", filetypes=FILE_TYPES)
        if path:
            self.load(path)

    def load(self, path: str | Path) -> None:
        path = Path(str(path).strip("{}").strip())
        try:
            self.data = load_file(path)
        except TagError as exc:
            self.data = None
            self._render_empty()
            MessageDialog.show(self.winfo_toplevel(), "Ошибка", str(exc), icon="!")
        else:
            self._render_file()
        self._on_change()

    def reload(self) -> None:
        if self.data is not None:
            self.load(self.data.path)

    def clear(self) -> None:
        self.data = None
        self._render_empty()
        self._on_change()

    # -- отрисовка --------------------------------------------------------
    def _clear_tag_list(self) -> None:
        for child in self.tag_list.winfo_children():
            child.destroy()

    def _render_empty(self) -> None:
        self._clear_tag_list()
        self.file_label.configure(
            text=self._hint_text(), text_color=MUTED, font=ctk.CTkFont(size=12)
        )
        self.path_label.configure(text="")
        self.info_label.configure(text="Файл не выбран")
        self._cover_image = None
        clear_image(self.cover_label)
        self.cover_label.configure(text="нет\nобложки")
        self.tag_count_label.configure(text="0")
        ctk.CTkLabel(
            self.tag_list, text="тегов нет", text_color=MUTED,
            font=ctk.CTkFont(size=12), anchor="w",
        ).grid(row=0, column=0, pady=14, padx=14, sticky="w")

    def _render_file(self) -> None:
        data = self.data
        assert data is not None

        self.file_label.configure(
            text=data.path.name,
            text_color=("gray10", "gray95"),
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.path_label.configure(text=str(data.path.parent))

        info = [data.format_name]
        if data.audio is not None:
            info.append(data.audio.describe())
        info.append(f"{data.path.stat().st_size / 1024 / 1024:.1f} МБ")
        info.append(f"тегов: {data.tag_count}" if data.tag_count else "тегов нет")
        self.info_label.configure(text=" · ".join(info))

        self._render_cover(data)
        self._render_tags(data)

    def _render_cover(self, data: FileTags) -> None:
        self._cover_image = None
        if data.cover is None:
            clear_image(self.cover_label)
            self.cover_label.configure(text="нет\nобложки")
            return
        if not PIL_AVAILABLE:
            clear_image(self.cover_label)
            self.cover_label.configure(text="обложка\nесть\n(нужен Pillow)")
            return
        try:
            image = Image.open(BytesIO(data.cover.data))
            image.load()
            width, height = image.size
            scale = 88 / max(width, height)
            size = (max(int(width * scale), 1), max(int(height * scale), 1))
            self._cover_image = ctk.CTkImage(light_image=image, dark_image=image, size=size)
            self.cover_label.configure(image=self._cover_image, text="")
        except Exception:
            clear_image(self.cover_label)
            self.cover_label.configure(text="обложка\nне читается")

    def _render_tags(self, data: FileTags) -> None:
        self._clear_tag_list()
        count = len(data.tags)
        self.tag_count_label.configure(text=str(count))
        if not count:
            ctk.CTkLabel(
                self.tag_list, text="В файле нет тегов", text_color=MUTED,
                font=ctk.CTkFont(size=12), anchor="w",
            ).grid(row=0, column=0, pady=14, padx=14, sticky="w")
            return
        for row, tag in enumerate(data.tags):
            TagRow(
                self.tag_list, tag.label, tag.value
            ).grid(row=row * 2, column=0, sticky="ew", padx=2)
            if row < count - 1:
                tkinter.Frame(
                    self.tag_list, height=1,
                    bg=TagRow.SEP_COLOR,
                    highlightthickness=0,
                ).grid(row=row * 2 + 1, column=0, sticky="ew", padx=12)


# --------------------------------------------------------------------------
# Главное окно
# --------------------------------------------------------------------------

MODE_REPLACE = "Копировать всё (с заменой)"
MODE_FILL = "Только отсутствующие"
ID3_V23 = "ID3v2.3 (совместимость)"
ID3_V24 = "ID3v2.4"


class TagCopierApp(_Root):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")

        self.title(f"{APP_TITLE} — копирование тегов между аудиофайлами")
        self.geometry("1220x940")
        self.minsize(1040, 700)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)  # панели файлов растягиваются
        self.grid_rowconfigure(3, weight=0)  # блок предпросмотра — фиксированной высоты

        self._build_header()
        self._build_panels()
        self._build_options()
        self._build_preview()
        self._build_footer()
        self._refresh_plan()

    # -- построение интерфейса -------------------------------------------
    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        header.grid_columnconfigure(1, weight=1)

        titles = ctk.CTkFrame(header, fg_color="transparent")
        titles.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(titles, text=APP_TITLE, anchor="w", font=ctk.CTkFont(size=22, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(
            titles,
            text="Копирование тегов и обложки между MP3, FLAC, M4A и APE",
            anchor="w",
            text_color=MUTED,
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w")

        appearance = ctk.CTkOptionMenu(
            header,
            values=["Системная тема", "Светлая тема", "Тёмная тема"],
            width=170,
            command=self._change_appearance,
        )
        appearance.grid(row=0, column=2, sticky="e")

    def _build_panels(self) -> None:
        panels = ctk.CTkFrame(self, fg_color="transparent")
        panels.grid(row=1, column=0, sticky="nsew", padx=18, pady=6)
        panels.grid_rowconfigure(0, weight=1)
        panels.grid_columnconfigure(0, weight=1)
        panels.grid_columnconfigure(2, weight=1)

        self.source_panel = FilePanel(
            panels,
            number="1",
            title="Источник тегов",
            subtitle="Файл, ИЗ которого копируем (MP3, FLAC, M4A, APE)",
            accent=SOURCE_ACCENT,
            on_change=self._refresh_plan,
        )
        self.source_panel.grid(row=0, column=0, sticky="nsew")

        ctk.CTkLabel(panels, text="→", font=ctk.CTkFont(size=30, weight="bold"), text_color=MUTED).grid(
            row=0, column=1, padx=12
        )

        self.target_panel = FilePanel(
            panels,
            number="2",
            title="Приёмник тегов",
            subtitle="Файл, В который записываем (MP3, FLAC, M4A, APE)",
            accent=TARGET_ACCENT,
            on_change=self._refresh_plan,
        )
        self.target_panel.grid(row=0, column=2, sticky="nsew")

    def _build_options(self) -> None:
        options = ctk.CTkFrame(self, fg_color=CARD, corner_radius=14)
        options.grid(row=2, column=0, sticky="ew", padx=18, pady=6)
        options.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            options, text="Режим копирования", anchor="w", font=ctk.CTkFont(size=13, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=(16, 14), pady=(12, 2))

        self.mode_selector = ctk.CTkSegmentedButton(
            options,
            values=[MODE_REPLACE, MODE_FILL],
            command=lambda _value: self._on_mode_change(),
            font=ctk.CTkFont(size=13),
            height=32,
        )
        self.mode_selector.set(MODE_REPLACE)
        self.mode_selector.grid(row=0, column=1, sticky="w", pady=(12, 2))

        self.mode_hint = ctk.CTkLabel(
            options, text="", anchor="w", text_color=MUTED, font=ctk.CTkFont(size=11)
        )
        self.mode_hint.grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 0))

        extras = ctk.CTkFrame(options, fg_color="transparent")
        extras.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(6, 10))

        self.backup_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            extras,
            text="Резервная копия приёмника (.bak)",
            variable=self.backup_var,
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(2, 18))

        self.purge_var = ctk.BooleanVar(value=False)
        self.purge_checkbox = ctk.CTkCheckBox(
            extras,
            text="Удалить теги приёмника, которых нет в источнике",
            variable=self.purge_var,
            command=self._refresh_plan,
            font=ctk.CTkFont(size=12),
        )
        self.purge_checkbox.pack(side="left", padx=(0, 18))

        self.version_label = ctk.CTkLabel(
            extras, text="Версия ID3:", text_color=MUTED, font=ctk.CTkFont(size=12)
        )
        self.version_label.pack(side="left", padx=(0, 6))
        self.version_menu = ctk.CTkOptionMenu(
            extras, values=[ID3_V23, ID3_V24], width=190, font=ctk.CTkFont(size=12)
        )
        self.version_menu.pack(side="left")

        self._on_mode_change(refresh=False)

    def _build_preview(self) -> None:
        preview = ctk.CTkFrame(self, fg_color=CARD, corner_radius=14)
        preview.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 6))
        preview.grid_columnconfigure(0, weight=1)
        preview.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            preview,
            text="Что произойдёт при копировании",
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))

        self.preview_box = ctk.CTkTextbox(
            preview,
            fg_color=SUBCARD,
            corner_radius=10,
            height=140,
            wrap="none",
            font=ctk.CTkFont(family="Courier", size=12),
        )
        self.preview_box.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        for action, (_symbol, color) in ACTION_STYLE.items():
            self.preview_box.tag_config(action.value, foreground=color)
        self.preview_box.configure(state="disabled")

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 16))
        footer.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            footer, text="Выберите оба файла", anchor="w", text_color=MUTED, font=ctk.CTkFont(size=12)
        )
        self.status_label.grid(row=0, column=0, sticky="w")

        self.copy_button = ctk.CTkButton(
            footer,
            text="Скопировать теги  →",
            width=230,
            height=44,
            corner_radius=10,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._copy,
        )
        self.copy_button.grid(row=0, column=1, sticky="e")

    # -- состояние --------------------------------------------------------
    @property
    def mode(self) -> CopyMode:
        return CopyMode.REPLACE_ALL if self.mode_selector.get() == MODE_REPLACE else CopyMode.FILL_MISSING

    @property
    def id3_version(self) -> int:
        return 3 if self.version_menu.get() == ID3_V23 else 4

    def _change_appearance(self, value: str) -> None:
        ctk.set_appearance_mode(
            {"Светлая тема": "light", "Тёмная тема": "dark"}.get(value, "system")
        )

    def _on_mode_change(self, refresh: bool = True) -> None:
        if self.mode is CopyMode.REPLACE_ALL:
            self.mode_hint.configure(
                text="Все теги источника записываются в приёмник; совпадающие теги приёмника перезаписываются."
            )
            self.purge_checkbox.configure(state="normal")
        else:
            self.mode_hint.configure(
                text="Записываются только те теги, которых в приёмнике нет; существующие теги не трогаются."
            )
            self.purge_var.set(False)
            self.purge_checkbox.configure(state="disabled")
        if refresh:
            self._refresh_plan()

    def _update_version_menu(self) -> None:
        """Версия ID3 имеет смысл, только когда приёмник — MP3."""
        target = self.target_panel.data
        is_mp3 = target is not None and target.backend.id == "id3"
        state = "normal" if is_mp3 else "disabled"
        self.version_menu.configure(state=state)
        self.version_label.configure(
            text="Версия ID3:" if is_mp3 else "Версия ID3 (только для MP3):"
        )

    def _current_plan(self) -> Optional[CopyPlan]:
        source, target = self.source_panel.data, self.target_panel.data
        if source is None or target is None:
            return None
        return build_plan(source, target, self.mode, purge_extra=self.purge_var.get())

    def _write_preview(self, lines: list[tuple[str, Optional[Action]]]) -> None:
        self.preview_box.configure(state="normal")
        self.preview_box.delete("1.0", "end")
        for text, action in lines:
            self.preview_box.insert("end", text + "\n", action.value if action else None)
        self.preview_box.configure(state="disabled")

    def _refresh_plan(self) -> None:
        source, target = self.source_panel.data, self.target_panel.data
        self._update_version_menu()

        if source is None or target is None:
            missing = []
            if source is None:
                missing.append("файл-источник (слева)")
            if target is None:
                missing.append("файл-приёмник (справа)")
            self._write_preview([(f"Выберите {' и '.join(missing)}.", None)])
            self.status_label.configure(text="Выберите оба файла")
            self.copy_button.configure(state="disabled")
            return

        if source.path.resolve() == target.path.resolve():
            self._write_preview([("Слева и справа выбран один и тот же файл.", None)])
            self.status_label.configure(text="Источник и приёмник совпадают")
            self.copy_button.configure(state="disabled")
            return

        plan = build_plan(source, target, self.mode, purge_extra=self.purge_var.get())
        lines: list[tuple[str, Optional[Action]]] = []
        for item in plan.items:
            symbol, _color = ACTION_STYLE[item.action]
            shows_source = item.action in (Action.ADD, Action.REPLACE, Action.UNSUPPORTED)
            value = item.source_value if shows_source else item.target_value
            line = f" {symbol}  {item.label:<28} {value}"
            if item.action is Action.REPLACE and item.target_value:
                line += f"    (было: {item.target_value})"
            lines.append((line, item.action))

        if not lines:
            lines = [("В файле-источнике нет тегов — копировать нечего.", None)]

        summary = (
            f"Добавить: {len(plan.to_add)}   "
            f"Перезаписать: {len(plan.to_replace)}   "
            f"Удалить: {len(plan.to_remove)}   "
            f"Без изменений: {len(plan.by_action(Action.SKIP)) + len(plan.by_action(Action.KEEP))}"
        )
        if plan.unsupported:
            summary += f"   Не переносится: {len(plan.unsupported)}"

        header: list[tuple[str, Optional[Action]]] = [(summary, None)]
        if plan.cross_format:
            header.append((
                f"Разные форматы: {source.format_name} -> {target.format_name}. "
                "Переносятся стандартные поля, обложка и пользовательские теги.",
                None,
            ))
        lines = header + [("-" * 110, None)] + lines
        self._write_preview(lines)

        self.copy_button.configure(state="normal" if plan.changes else "disabled")
        self.status_label.configure(
            text=f"Готово к копированию: {plan.changes} изм." if plan.changes
            else "Изменений нет — приёмник уже содержит эти теги"
        )

    # -- действие ---------------------------------------------------------
    def _copy(self) -> None:
        source, target = self.source_panel.data, self.target_panel.data
        plan = self._current_plan()
        if source is None or target is None or plan is None or not plan.changes:
            return

        mode_text = "всё с заменой" if self.mode is CopyMode.REPLACE_ALL else "только отсутствующие"
        message = (
            f"Файл-приёмник:\n{target.path.name}  ({target.format_name})\n\n"
            f"Режим: {mode_text}\n"
            f"Добавить тегов: {len(plan.to_add)}\n"
            f"Перезаписать тегов: {len(plan.to_replace)}\n"
            f"Удалить тегов: {len(plan.to_remove)}\n"
        )
        if plan.unsupported:
            message += (
                f"Не переносится (теги формата {source.format_name}): "
                f"{len(plan.unsupported)}\n"
            )
        message += (
            "\n"
            f"{'Будет создана резервная копия .bak' if self.backup_var.get() else 'Резервная копия НЕ создаётся'}"
        )
        if not MessageDialog.show(self, "Подтверждение", message, icon="?", question=True):
            return

        try:
            result = apply_plan(
                source,
                target,
                plan,
                id3_version=self.id3_version,
                make_backup=self.backup_var.get(),
            )
        except TagError as exc:
            MessageDialog.show(self, "Ошибка", str(exc), icon="!")
            self.status_label.configure(text="Ошибка при копировании")
            return
        except OSError as exc:
            MessageDialog.show(self, "Ошибка", f"Не удалось записать файл:\n{exc}", icon="!")
            self.status_label.configure(text="Ошибка при копировании")
            return

        self.target_panel.reload()
        details = f"Добавлено: {result.added}, перезаписано: {result.replaced}, удалено: {result.removed}"
        if result.backup_path is not None:
            details += f"\nРезервная копия: {result.backup_path.name}"
        MessageDialog.show(self, "Готово", f"Теги скопированы в {result.target_path.name}.\n\n{details}", icon="v")
        self.status_label.configure(text=f"Готово · {details.splitlines()[0]}")


def main() -> int:
    try:
        app = TagCopierApp()
    except Exception as exc:  # pragma: no cover — нет дисплея/tkinter
        print(f"Не удалось запустить графический интерфейс: {exc}", file=sys.stderr)
        return 1
    app.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
