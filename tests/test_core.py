"""Тесты логики копирования тегов (GUI не требуется)."""

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mutagen.id3 import APIC, COMM, ID3, TALB, TCON, TDRC, TIT2, TPE1, TRCK  # noqa: E402

from mp3_tag_copier.core import (  # noqa: E402
    Action,
    CopyMode,
    TagError,
    apply_plan,
    build_plan,
    copy_tags,
    load_file,
)

# MPEG-1 Layer III, 128 kbps, 44100 Hz, стерео — валидный «тихий» кадр.
MP3_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


def make_mp3(path: Path) -> Path:
    path.write_bytes(MP3_FRAME * 20)
    return path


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
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


COVER_SOURCE = make_png((200, 30, 30))
COVER_TARGET = make_png((30, 30, 200))


class TagCopyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.source = make_mp3(self.dir / "01.mp3")
        self.target = make_mp3(self.dir / "02.mp3")

        tags = ID3()
        tags.add(TIT2(encoding=3, text="Песня источника"))
        tags.add(TPE1(encoding=3, text="Исполнитель"))
        tags.add(TALB(encoding=3, text="Альбом"))
        tags.add(TCON(encoding=3, text="Rock"))
        tags.add(TRCK(encoding=3, text="7/12"))
        tags.add(TDRC(encoding=3, text="2001"))
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=COVER_SOURCE))
        tags.save(self.source)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -- помощники --------------------------------------------------------
    def add_target_tags(self, *frames) -> None:
        tags = ID3()
        for frame in frames:
            tags.add(frame)
        tags.save(self.target)

    def target_tags(self) -> ID3:
        return ID3(self.target)

    # -- чтение -----------------------------------------------------------
    def test_load_file_without_tags(self):
        data = load_file(self.target)
        self.assertFalse(data.has_tags)
        self.assertEqual(data.frames, [])
        self.assertIsNone(data.cover)
        self.assertIsNotNone(data.audio)

    def test_load_file_reads_tags_and_cover(self):
        data = load_file(self.source)
        self.assertTrue(data.has_tags)
        self.assertEqual(data.frame_count, 7)
        self.assertIsNotNone(data.cover)
        self.assertEqual(data.cover.data, COVER_SOURCE)
        titles = [frame for frame in data.frames if frame.key == "TIT2"]
        self.assertEqual(titles[0].value, "Песня источника")

    def test_load_missing_file(self):
        with self.assertRaises(TagError):
            load_file(self.dir / "нет-такого.mp3")

    # -- копирование в пустой файл ---------------------------------------
    def test_copy_all_into_empty_file(self):
        result = copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=False)
        self.assertEqual(result.added, 7)
        self.assertEqual(result.replaced, 0)

        tags = self.target_tags()
        self.assertEqual(str(tags["TIT2"]), "Песня источника")
        self.assertEqual(str(tags["TPE1"]), "Исполнитель")
        self.assertEqual(str(tags["TALB"]), "Альбом")
        self.assertEqual(str(tags["TRCK"]), "7/12")
        self.assertEqual(tags["APIC:Cover"].data, COVER_SOURCE)

    def test_fill_missing_into_empty_file_copies_everything(self):
        result = copy_tags(self.source, self.target, CopyMode.FILL_MISSING, make_backup=False)
        self.assertEqual(result.added, 7)
        self.assertEqual(self.target_tags()["APIC:Cover"].data, COVER_SOURCE)

    def test_audio_stream_is_not_damaged(self):
        original = self.target.read_bytes()
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=False)
        self.assertIn(original, self.target.read_bytes())

    # -- режим «всё с заменой» -------------------------------------------
    def test_replace_all_overwrites_existing_tags(self):
        self.add_target_tags(
            TIT2(encoding=3, text="Старое название"),
            APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=COVER_TARGET),
        )
        result = copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=False)

        tags = self.target_tags()
        self.assertEqual(str(tags["TIT2"]), "Песня источника")
        self.assertEqual(tags["APIC:Cover"].data, COVER_SOURCE)
        self.assertEqual(result.replaced, 2)
        self.assertEqual(result.added, 5)

    def test_replace_all_keeps_extra_tags_by_default(self):
        self.add_target_tags(COMM(encoding=3, lang="rus", desc="", text="Мой комментарий"))
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=False)
        self.assertEqual(str(self.target_tags()["COMM::rus"]), "Мой комментарий")

    def test_replace_all_with_purge_removes_extra_tags(self):
        self.add_target_tags(COMM(encoding=3, lang="rus", desc="", text="Мой комментарий"))
        result = copy_tags(
            self.source, self.target, CopyMode.REPLACE_ALL, purge_extra=True, make_backup=False
        )
        self.assertEqual(result.removed, 1)
        self.assertNotIn("COMM::rus", self.target_tags())
        self.assertEqual(str(self.target_tags()["TIT2"]), "Песня источника")

    # -- режим «только отсутствующие» ------------------------------------
    def test_fill_missing_does_not_touch_existing_tags(self):
        self.add_target_tags(
            TIT2(encoding=3, text="Своё название"),
            APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=COVER_TARGET),
        )
        result = copy_tags(self.source, self.target, CopyMode.FILL_MISSING, make_backup=False)

        tags = self.target_tags()
        self.assertEqual(str(tags["TIT2"]), "Своё название")          # не тронули
        self.assertEqual(tags["APIC:Cover"].data, COVER_TARGET)       # обложку тоже
        self.assertEqual(str(tags["TALB"]), "Альбом")                 # а альбом добавили
        self.assertEqual(result.added, 5)
        self.assertEqual(result.replaced, 0)

    def test_fill_missing_ignores_purge_flag(self):
        self.add_target_tags(COMM(encoding=3, lang="rus", desc="", text="Мой комментарий"))
        result = copy_tags(
            self.source, self.target, CopyMode.FILL_MISSING, purge_extra=True, make_backup=False
        )
        self.assertEqual(result.removed, 0)
        self.assertIn("COMM::rus", self.target_tags())

    # -- план -------------------------------------------------------------
    def test_plan_actions(self):
        self.add_target_tags(
            TIT2(encoding=3, text="Своё название"),
            COMM(encoding=3, lang="rus", desc="", text="Комментарий"),
        )
        source, target = load_file(self.source), load_file(self.target)

        replace_plan = build_plan(source, target, CopyMode.REPLACE_ALL)
        self.assertEqual({item.key for item in replace_plan.to_replace}, {"TIT2"})
        self.assertEqual(len(replace_plan.to_add), 6)
        self.assertEqual(replace_plan.to_remove, [])
        self.assertEqual(replace_plan.changes, 7)

        fill_plan = build_plan(source, target, CopyMode.FILL_MISSING)
        self.assertEqual(fill_plan.to_replace, [])
        self.assertEqual(len(fill_plan.to_add), 6)
        skipped = {item.key for item in fill_plan.by_action(Action.SKIP)}
        self.assertEqual(skipped, {"TIT2"})

        purge_plan = build_plan(source, target, CopyMode.REPLACE_ALL, purge_extra=True)
        self.assertEqual({item.key for item in purge_plan.to_remove}, {"COMM::rus"})

    def test_plan_skips_identical_values(self):
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=False)
        plan = build_plan(load_file(self.source), load_file(self.target), CopyMode.REPLACE_ALL)
        self.assertEqual(plan.changes, 0)
        self.assertEqual(len(plan.by_action(Action.SKIP)), 7)

    def test_plan_shows_old_value_for_replace(self):
        self.add_target_tags(TIT2(encoding=3, text="Старое название"))
        plan = build_plan(load_file(self.source), load_file(self.target), CopyMode.REPLACE_ALL)
        item = plan.to_replace[0]
        self.assertEqual(item.source_value, "Песня источника")
        self.assertEqual(item.target_value, "Старое название")

    # -- резервная копия и версии ----------------------------------------
    def test_backup_is_created_and_matches_original(self):
        original = self.target.read_bytes()
        result = copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=True)
        self.assertIsNotNone(result.backup_path)
        self.assertTrue(result.backup_path.exists())
        self.assertEqual(result.backup_path.read_bytes(), original)

    def test_second_backup_does_not_overwrite_first(self):
        first = copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=True)
        self.add_target_tags(TIT2(encoding=3, text="Другое"))
        second = copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, make_backup=True)
        self.assertNotEqual(first.backup_path, second.backup_path)
        self.assertTrue(first.backup_path.exists())

    def test_saves_id3v23_and_id3v24(self):
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, id3_version=3, make_backup=False)
        self.assertEqual(ID3(self.target).version[:2], (2, 3))

        make_mp3(self.target)
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, id3_version=4, make_backup=False)
        self.assertEqual(ID3(self.target).version[:2], (2, 4))

    def test_year_survives_id3v23_conversion(self):
        copy_tags(self.source, self.target, CopyMode.REPLACE_ALL, id3_version=3, make_backup=False)
        self.assertEqual(str(self.target_tags()["TDRC"]), "2001")

    # -- защита от ошибок -------------------------------------------------
    def test_copy_onto_itself_is_rejected(self):
        with self.assertRaises(TagError):
            copy_tags(self.source, self.source, CopyMode.REPLACE_ALL, make_backup=False)

    def test_invalid_id3_version(self):
        source, target = load_file(self.source), load_file(self.target)
        plan = build_plan(source, target, CopyMode.REPLACE_ALL)
        with self.assertRaises(ValueError):
            apply_plan(source, target, plan, id3_version=2)

    def test_source_frames_are_deep_copied(self):
        source = load_file(self.source)
        target = load_file(self.target)
        plan = build_plan(source, target, CopyMode.REPLACE_ALL)
        apply_plan(source, target, plan, make_backup=False)
        self.assertIsNot(source.tags["TIT2"], self.target_tags()["TIT2"])
        self.assertEqual(str(source.tags["TIT2"]), "Песня источника")


if __name__ == "__main__":
    unittest.main(verbosity=2)
