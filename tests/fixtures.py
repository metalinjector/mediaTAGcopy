"""Создание маленьких, но настоящих аудиофайлов для тестов.

Файлы содержат корректные заголовки формата (mutagen их распознаёт и умеет
писать в них теги), но почти не содержат аудиоданных — этого достаточно, чтобы
проверять работу с тегами без внешних кодировщиков и без бинарников в репозитории.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

FORMATS = ("mp3", "flac", "m4a", "ape")

SUFFIX = {"mp3": ".mp3", "flac": ".flac", "m4a": ".m4a", "ape": ".ape"}

# MPEG-1 Layer III, 128 kbps, 44100 Hz, стерео — «тихий» кадр.
MP3_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


def make_mp3(path: Path) -> Path:
    path.write_bytes(MP3_FRAME * 20)
    return path


def make_flac(path: Path) -> Path:
    sample_rate, channels, bits, total_samples = 44100, 2, 16, 44100 * 3
    stream_info = struct.pack(">HH", 4096, 4096)          # min/max размер блока
    stream_info += b"\x00\x00\x10" + b"\x00\x10\x00"      # min/max размер кадра
    packed = (
        (sample_rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | total_samples
    )
    stream_info += packed.to_bytes(8, "big") + b"\x00" * 16
    header = bytes([0x80]) + len(stream_info).to_bytes(3, "big")  # последний блок
    path.write_bytes(b"fLaC" + header + stream_info)
    return path


def make_ape(path: Path) -> Path:
    header = bytearray(b"\x00" * 76)
    header[0:4] = b"MAC "
    header[4:6] = struct.pack("<H", 3990)
    header[56:76] = struct.pack("<IIIHHI", 73728 * 4, 1000, 30, 16, 2, 44100)
    path.write_bytes(bytes(header))
    return path


def _atom(name: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + name + payload


def make_m4a(path: Path) -> Path:
    ftyp = _atom(b"ftyp", b"M4A " + struct.pack(">I", 0) + b"M4A mp42isom")
    mvhd = _atom(
        b"mvhd",
        b"\x00\x00\x00\x00"                           # версия и флаги
        + struct.pack(">IIII", 0, 0, 1000, 3000)      # создан, изменён, шкала, длительность
        + struct.pack(">i", 0x00010000)               # скорость
        + struct.pack(">h", 0x0100)                   # громкость
        + b"\x00" * 10
        + struct.pack(">9i", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
        + b"\x00" * 24
        + struct.pack(">I", 2),
    )
    path.write_bytes(ftyp + _atom(b"moov", mvhd))
    return path


BUILDERS = {"mp3": make_mp3, "flac": make_flac, "m4a": make_m4a, "ape": make_ape}


def make_file(directory: Path, name: str, fmt: str) -> Path:
    """Создаёт пустой (без тегов) файл нужного формата."""
    return BUILDERS[fmt](directory / f"{name}{SUFFIX[fmt]}")


def make_png(color: tuple[int, int, int]) -> bytes:
    """Минимальный валидный PNG 1x1 нужного цвета (без Pillow)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00" + bytes(color))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", pixels)
        + chunk(b"IEND", b"")
    )


# --------------------------------------------------------------------------
# Запись и чтение тегов «родными» средствами каждого формата.
# Тесты специально не используют для этого код приложения.
# --------------------------------------------------------------------------

def write_tags(path: Path, fmt: str, tags: dict, cover: bytes | None = None) -> None:
    """Записывает набор тегов (title/artist/album/track/date/comment) в файл."""
    if fmt == "mp3":
        from mutagen.id3 import APIC, COMM, ID3, TALB, TDRC, TIT2, TPE1, TRCK

        id3 = ID3()
        mapping = {"title": TIT2, "artist": TPE1, "album": TALB, "track": TRCK, "date": TDRC}
        for name, frame in mapping.items():
            if tags.get(name):
                id3.add(frame(encoding=3, text=tags[name]))
        if tags.get("comment"):
            id3.add(COMM(encoding=3, lang="rus", desc="", text=tags["comment"]))
        if cover:
            id3.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=cover))
        id3.save(path)

    elif fmt == "flac":
        from mutagen.flac import FLAC, Picture

        audio = FLAC(path)
        if audio.tags is None:
            audio.add_tags()
        for name, field in (
            ("title", "TITLE"), ("artist", "ARTIST"), ("album", "ALBUM"),
            ("date", "DATE"), ("comment", "COMMENT"),
        ):
            if tags.get(name):
                audio[field] = [tags[name]]
        if tags.get("track"):
            number, _, total = tags["track"].partition("/")
            audio["TRACKNUMBER"] = [number]
            if total:
                audio["TRACKTOTAL"] = [total]
        if cover:
            picture = Picture()
            picture.data, picture.mime, picture.type, picture.desc = cover, "image/png", 3, "Cover"
            audio.add_picture(picture)
        audio.save()

    elif fmt == "m4a":
        from mutagen.mp4 import MP4, MP4Cover

        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        for name, atom in (
            ("title", "\xa9nam"), ("artist", "\xa9ART"), ("album", "\xa9alb"),
            ("date", "\xa9day"), ("comment", "\xa9cmt"),
        ):
            if tags.get(name):
                audio[atom] = [tags[name]]
        if tags.get("track"):
            number, _, total = tags["track"].partition("/")
            audio["trkn"] = [(int(number), int(total or 0))]
        if cover:
            audio["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_PNG)]
        audio.save()

    elif fmt == "ape":
        from mutagen.apev2 import APEValue, BINARY
        from mutagen.monkeysaudio import MonkeysAudio

        audio = MonkeysAudio(path)
        if audio.tags is None:
            audio.add_tags()
        for name, key in (
            ("title", "Title"), ("artist", "Artist"), ("album", "Album"),
            ("track", "Track"), ("date", "Year"), ("comment", "Comment"),
        ):
            if tags.get(name):
                audio[key] = tags[name]
        if cover:
            audio["Cover Art (Front)"] = APEValue(b"cover.png\x00" + cover, BINARY)
        audio.save()

    else:  # pragma: no cover
        raise ValueError(fmt)


def read_tags(path: Path, fmt: str) -> dict:
    """Читает теги «родными» средствами формата и приводит к общему виду."""
    result: dict = {"title": None, "artist": None, "album": None, "track": None,
                    "date": None, "comment": None, "cover": None, "keys": set()}

    if fmt == "mp3":
        from mutagen.id3 import ID3, ID3NoHeaderError

        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            return result
        result["keys"] = set(tags.keys())
        get = lambda key: str(tags[key]) if key in tags else None  # noqa: E731
        result.update(
            title=get("TIT2"), artist=get("TPE1"), album=get("TALB"),
            track=get("TRCK"), date=get("TDRC"),
        )
        comments = [tags[key] for key in tags if key.startswith("COMM")]
        result["comment"] = str(comments[0]) if comments else None
        pictures = [tags[key] for key in tags if key.startswith("APIC")]
        result["cover"] = bytes(pictures[0].data) if pictures else None

    elif fmt == "flac":
        from mutagen.flac import FLAC

        audio = FLAC(path)
        tags = audio.tags or []
        result["keys"] = {name.upper() for name, _value in tags}
        get = lambda key: audio[key][0] if key in audio else None  # noqa: E731
        result.update(
            title=get("title"), artist=get("artist"), album=get("album"),
            date=get("date"), comment=get("comment"),
        )
        number, total = get("tracknumber"), get("tracktotal")
        result["track"] = f"{number}/{total}" if number and total else number
        result["cover"] = bytes(audio.pictures[0].data) if audio.pictures else None

    elif fmt == "m4a":
        from mutagen.mp4 import MP4

        audio = MP4(path)
        tags = audio.tags or {}
        result["keys"] = set(tags.keys())
        get = lambda key: tags[key][0] if key in tags else None  # noqa: E731
        result.update(
            title=get("\xa9nam"), artist=get("\xa9ART"), album=get("\xa9alb"),
            date=get("\xa9day"), comment=get("\xa9cmt"),
        )
        if "trkn" in tags:
            number, total = tags["trkn"][0]
            result["track"] = f"{number}/{total}" if total else str(number)
        result["cover"] = bytes(tags["covr"][0]) if "covr" in tags else None

    elif fmt == "ape":
        from mutagen.monkeysaudio import MonkeysAudio

        audio = MonkeysAudio(path)
        tags = audio.tags or {}
        result["keys"] = set(tags.keys())
        get = lambda key: str(tags[key]) if key in tags else None  # noqa: E731
        result.update(
            title=get("Title"), artist=get("Artist"), album=get("Album"),
            track=get("Track"), date=get("Year"), comment=get("Comment"),
        )
        if "Cover Art (Front)" in tags:
            data = bytes(tags["Cover Art (Front)"].value)
            _name, _, image = data.partition(b"\x00")
            result["cover"] = image

    else:  # pragma: no cover
        raise ValueError(fmt)

    return result
