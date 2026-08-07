"""Тесты логики копирования тегов для MP3, FLAC, M4A и APE (GUI не требуется)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures import FORMATS, make_file, make_png, read_tags, write_tags  # noqa: E402

from audio_tag_copier.core import (  # noqa: E402
    Action,
    CopyMode,
    TagError,
    apply_plan,
    build_plan,
    copy_tags,
    load_file,
)

COVER_SOURCE = make_png((200, 30, 30))
COVER_TARGET = make_png((30, 30, 200))

SOURCE_TAGS = {
    "title": "Полёт над городом",
    "artist": "Ночные Радиостанции",
    "album": "Северные огни",
    "track": "4/11",
    "date": "2023",
    "comment": "Ремастер 2023",
}


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def fresh(self) -> None:
        """Чистый каталог для очередного подтеста."""
        self.tearDown()
        self.setUp()

    def source(self, fmt: str, *, cover: bytes | None = COVER_SOURCE, tags=None) -> Path:
        path = make_file(self.dir, "01", fmt)
        write_tags(path, fmt, dict(SOURCE_TAGS if tags is None else tags), cover)
        return path

    def target(self, fmt: str, *, tags=None, cover: bytes | None = None) -> Path:
        path = make_file(self.dir, "02", fmt)
        if tags or cover:
            write_tags(path, fmt, dict(tags or {}), cover)
        return path


class ReadTestCase(BaseCase):
    def test_reads_tags_of_every_format(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                data = load_file(self.source(fmt))
                self.assertTrue(data.has_tags)
                self.assertIsNotNone(data.audio)
                self.assertEqual(data.items["TITLE"].values, ("Полёт над городом",))
                self.assertEqual(data.items["TRACKNUMBER"].values, ("4/11",))
                self.assertIsNotNone(data.cover)
                self.assertEqual(data.cover.data, COVER_SOURCE)
                self.assertTrue(any("Название" in tag.label for tag in data.tags))

    def test_reads_file_without_tags(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                data = load_file(self.target(fmt))
                self.assertFalse(data.has_tags)
                self.assertEqual(data.tags, [])
                self.assertIsNone(data.cover)

    def test_format_names(self):
        names = {fmt: load_file(make_file(self.dir, fmt, fmt)).format_name for fmt in FORMATS}
        self.assertEqual(names["mp3"], "MP3 (ID3v2)")
        self.assertEqual(names["flac"], "FLAC")
        self.assertEqual(names["m4a"], "M4A / MP4")
        self.assertEqual(names["ape"], "APE (APEv2)")

    def test_missing_file(self):
        with self.assertRaises(TagError):
            load_file(self.dir / "нет-такого.mp3")

    def test_unsupported_format(self):
        path = self.dir / "заметка.txt"
        path.write_text("не аудио")
        with self.assertRaises(TagError):
            load_file(path)


class SameFormatTestCase(BaseCase):
    """Копирование внутри одного формата — для каждого из четырёх."""

    def test_copy_all_into_empty_file(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source, target = self.source(fmt), self.target(fmt)
                result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                self.assertGreaterEqual(result.added, 6)
                self.assertEqual(result.replaced, 0)

                tags = read_tags(target, fmt)
                self.assertEqual(tags["title"], SOURCE_TAGS["title"])
                self.assertEqual(tags["artist"], SOURCE_TAGS["artist"])
                self.assertEqual(tags["album"], SOURCE_TAGS["album"])
                self.assertEqual(tags["track"], "4/11")
                self.assertEqual(tags["comment"], SOURCE_TAGS["comment"])
                self.assertEqual(tags["cover"], COVER_SOURCE)

    def test_replace_all_overwrites_existing(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source = self.source(fmt)
                target = self.target(fmt, tags={"title": "Старое название"}, cover=COVER_TARGET)
                result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

                tags = read_tags(target, fmt)
                self.assertEqual(tags["title"], SOURCE_TAGS["title"])
                self.assertEqual(tags["cover"], COVER_SOURCE)
                self.assertEqual(result.replaced, 2)

    def test_fill_missing_keeps_existing(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source = self.source(fmt)
                target = self.target(fmt, tags={"title": "Своё название"}, cover=COVER_TARGET)
                result = copy_tags(source, target, CopyMode.FILL_MISSING, make_backup=False)

                tags = read_tags(target, fmt)
                self.assertEqual(tags["title"], "Своё название")   # не тронули
                self.assertEqual(tags["cover"], COVER_TARGET)      # обложку тоже
                self.assertEqual(tags["album"], SOURCE_TAGS["album"])  # альбом добавили
                self.assertEqual(result.replaced, 0)
                self.assertGreaterEqual(result.added, 4)

    def test_purge_removes_extra_tags(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source = self.source(fmt, tags={"title": "Только название"}, cover=None)
                target = self.target(fmt, tags={"album": "Лишний альбом"})

                kept = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                self.assertEqual(kept.removed, 0)
                self.assertEqual(read_tags(target, fmt)["album"], "Лишний альбом")

                purged = copy_tags(
                    source, target, CopyMode.REPLACE_ALL, purge_extra=True, make_backup=False
                )
                self.assertEqual(purged.removed, 1)
                tags = read_tags(target, fmt)
                self.assertIsNone(tags["album"])
                self.assertEqual(tags["title"], "Только название")

    def test_purge_removes_cover(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source = self.source(fmt, cover=None)
                target = self.target(fmt, tags={"title": "x"}, cover=COVER_TARGET)
                copy_tags(source, target, CopyMode.REPLACE_ALL, purge_extra=True, make_backup=False)
                self.assertIsNone(read_tags(target, fmt)["cover"])

    def test_repeated_copy_changes_nothing(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source, target = self.source(fmt), self.target(fmt)
                copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                plan = build_plan(load_file(source), load_file(target), CopyMode.REPLACE_ALL)
                self.assertEqual(plan.changes, 0, [item.key for item in plan.items])

    def test_audio_data_is_not_damaged(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source, target = self.source(fmt), self.target(fmt)
                copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                info = load_file(target).audio
                self.assertIsNotNone(info)
                self.assertGreater(info.duration, 0)

    def test_flac_textual_track_number_is_preserved(self):
        from mutagen.flac import FLAC

        source = make_file(self.dir, "01", "flac")
        audio = FLAC(source)
        audio["TRACKNUMBER"] = ["A1"]
        audio.save()
        target = make_file(self.dir, "02", "flac")

        copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

        self.assertEqual(FLAC(target)["TRACKNUMBER"], ["A1"])

    def test_same_format_copy_preserves_multiple_id3_comments(self):
        from mutagen.id3 import COMM, ID3

        source = make_file(self.dir, "01", "mp3")
        tags = ID3()
        tags.add(COMM(encoding=3, lang="eng", desc="", text=["English"]))
        tags.add(COMM(encoding=3, lang="rus", desc="", text=["Русский"]))
        tags.save(source)
        target = make_file(self.dir, "02", "mp3")

        copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

        comments = {(frame.lang, tuple(frame.text)) for frame in ID3(target).getall("COMM")}
        self.assertEqual(comments, {("eng", ("English",)), ("rus", ("Русский",))})


class CrossFormatTestCase(BaseCase):
    """Перенос тегов между разными форматами."""

    def test_every_direction(self):
        for source_fmt in FORMATS:
            for target_fmt in FORMATS:
                if source_fmt == target_fmt:
                    continue
                with self.subTest(source=source_fmt, target=target_fmt):
                    self.fresh()
                    source, target = self.source(source_fmt), self.target(target_fmt)
                    result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                    self.assertGreaterEqual(result.added, 6)

                    tags = read_tags(target, target_fmt)
                    self.assertEqual(tags["title"], SOURCE_TAGS["title"])
                    self.assertEqual(tags["artist"], SOURCE_TAGS["artist"])
                    self.assertEqual(tags["album"], SOURCE_TAGS["album"])
                    self.assertEqual(tags["date"], SOURCE_TAGS["date"])
                    self.assertEqual(tags["comment"], SOURCE_TAGS["comment"])
                    self.assertEqual(tags["track"], "4/11", "номер трека должен переноситься")
                    self.assertEqual(tags["cover"], COVER_SOURCE, "обложка должна переноситься")

    def test_plan_marks_cross_format(self):
        plan = build_plan(
            load_file(self.source("mp3")), load_file(self.target("flac")), CopyMode.REPLACE_ALL
        )
        self.assertTrue(plan.cross_format)

        plan_same = build_plan(
            load_file(self.source("mp3")), load_file(self.target("mp3")), CopyMode.REPLACE_ALL
        )
        self.assertFalse(plan_same.cross_format)

    def test_fill_missing_across_formats(self):
        source = self.source("flac")
        target = self.target("m4a", tags={"title": "Своё название"})
        copy_tags(source, target, CopyMode.FILL_MISSING, make_backup=False)
        tags = read_tags(target, "m4a")
        self.assertEqual(tags["title"], "Своё название")
        self.assertEqual(tags["artist"], SOURCE_TAGS["artist"])

    def test_id3_only_tags_are_not_transferred(self):
        from mutagen.id3 import ID3, POPM

        source = self.source("mp3")
        tags = ID3(source)
        tags.add(POPM(email="user@example.com", rating=255, count=3))
        tags.save(source)

        plan = build_plan(
            load_file(source), load_file(self.target("flac")), CopyMode.REPLACE_ALL
        )
        unsupported = {item.key for item in plan.unsupported}
        self.assertTrue(any(key.startswith("~id3:POPM") for key in unsupported), unsupported)

        # между двумя MP3 такой тег копируется
        plan_mp3 = build_plan(
            load_file(source), load_file(self.target("mp3")), CopyMode.REPLACE_ALL
        )
        self.assertEqual(plan_mp3.unsupported, [])
        result = copy_tags(source, self.target("mp3"), CopyMode.REPLACE_ALL, make_backup=False)
        self.assertEqual(result.unsupported, 0)
        self.assertIn("POPM:user@example.com", read_tags(self.dir / "02.mp3", "mp3")["keys"])

    def test_custom_tag_travels_between_formats(self):
        from mutagen.id3 import ID3, TXXX

        source = self.source("mp3")
        tags = ID3(source)
        tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text="-6.20 dB"))
        tags.save(source)

        for target_fmt in ("flac", "m4a", "ape"):
            with self.subTest(target=target_fmt):
                target = make_file(self.dir, f"02-{target_fmt}", target_fmt)
                copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                item = load_file(target).items["X:REPLAYGAIN_TRACK_GAIN"]
                self.assertEqual(item.values, ("-6.20 dB",))

    def test_tag_name_unsupported_by_target_format(self):
        """Кириллическое имя пользовательского тега нельзя записать во FLAC."""
        from mutagen.id3 import ID3, TXXX

        source = self.source("mp3")
        tags = ID3(source)
        tags.add(TXXX(encoding=3, desc="Оценка", text="отличная"))
        tags.save(source)

        plan = build_plan(
            load_file(source), load_file(self.target("flac")), CopyMode.REPLACE_ALL
        )
        self.assertIn("X:ОЦЕНКА", {item.key for item in plan.unsupported})

        # такой тег не переносится ни во FLAC, ни в M4A, ни в APE,
        # но остальные теги при этом копируются как обычно
        for fmt in ("flac", "m4a", "ape"):
            with self.subTest(target=fmt):
                target = make_file(self.dir, f"02-{fmt}", fmt)
                result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                self.assertEqual(result.unsupported, 1)
                self.assertEqual(read_tags(target, fmt)["title"], SOURCE_TAGS["title"])

        # между двумя MP3 тег с кириллическим именем сохраняется
        target = self.target("mp3")
        copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
        self.assertEqual(load_file(target).items["X:ОЦЕНКА"].values, ("отличная",))

    def test_track_without_total(self):
        """Номер трека без общего количества не должен превращаться в «3/0»."""
        from mutagen.mp4 import MP4

        source = make_file(self.dir, "01", "m4a")
        audio = MP4(source)
        audio["\xa9nam"] = ["Трек"]
        audio["trkn"] = [(3, 0)]
        audio.save()
        self.assertEqual(load_file(source).items["TRACKNUMBER"].values, ("3",))

        for fmt in ("mp3", "flac", "ape"):
            with self.subTest(target=fmt):
                target = make_file(self.dir, f"02-{fmt}", fmt)
                copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                self.assertEqual(read_tags(target, fmt)["track"], "3")

    def test_mp4_specific_values_are_converted(self):
        from mutagen.mp4 import MP4

        source = make_file(self.dir, "01", "m4a")
        audio = MP4(source)
        audio["\xa9nam"] = ["Трек"]
        audio["tmpo"] = [128]
        audio["cpil"] = True
        audio["disk"] = [(2, 3)]
        audio.save()

        target = self.target("flac")
        copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
        items = load_file(target).items
        self.assertEqual(items["BPM"].values, ("128",))
        self.assertEqual(items["COMPILATION"].values, ("1",))
        self.assertEqual(items["DISCNUMBER"].values, ("2/3",))

        back = make_file(self.dir, "03", "m4a")
        copy_tags(target, back, CopyMode.REPLACE_ALL, make_backup=False)
        audio = MP4(back)
        self.assertEqual(audio["tmpo"], [128])
        self.assertEqual(audio["cpil"], True)
        self.assertEqual(audio["disk"], [(2, 3)])

    def test_mp4_rejects_cover_format_it_cannot_represent(self):
        from mutagen.id3 import APIC, ID3
        from mutagen.mp4 import MP4

        source = make_file(self.dir, "01", "mp3")
        tags = ID3()
        tags.add(APIC(encoding=3, mime="image/gif", type=3, data=b"GIF89a-invalid"))
        tags.save(source)
        target = make_file(self.dir, "02", "m4a")

        plan = build_plan(load_file(source), load_file(target), CopyMode.REPLACE_ALL)
        self.assertEqual({item.key for item in plan.unsupported}, {"PICTURE"})
        result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

        self.assertEqual(result.unsupported, 1)
        self.assertNotIn("covr", MP4(target).tags)

    def test_mp4_keeps_untouched_cover_of_unknown_format(self):
        """Чужую обложку приёмника, которую мы не трогаем, нельзя ни потерять, ни перепометить."""
        from mutagen.id3 import APIC, ID3
        from mutagen.mp4 import MP4, MP4Cover

        source = make_file(self.dir, "01", "mp3")
        tags = ID3()
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=COVER_SOURCE))
        tags.save(source)

        target = make_file(self.dir, "02", "m4a")
        audio = MP4(target)
        audio.add_tags()
        exotic = b"BM" + b"\x00" * 40  # BMP: в covr такое бывает, а пересобрать мы не умеем
        audio["covr"] = [
            MP4Cover(b"\xff\xd8\xff" + b"\x00" * 40, imageformat=MP4Cover.FORMAT_JPEG),
            MP4Cover(exotic, imageformat=MP4Cover.FORMAT_JPEG),
        ]
        audio.save()

        copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

        covers = MP4(target)["covr"]
        self.assertEqual(bytes(covers[0]), COVER_SOURCE)                     # первую заменили
        self.assertEqual(bytes(covers[1]), exotic)                           # вторую сохранили
        self.assertEqual(covers[0].imageformat, MP4Cover.FORMAT_PNG)         # по реальным байтам
        self.assertEqual(covers[1].imageformat, MP4Cover.FORMAT_JPEG)        # пометка не изменилась

    def test_mp4_marks_non_numeric_bpm_as_unsupported(self):
        from mutagen.flac import FLAC
        from mutagen.mp4 import MP4

        source = make_file(self.dir, "01", "flac")
        audio = FLAC(source)
        audio["BPM"] = ["fast"]
        audio.save()
        target = make_file(self.dir, "02", "m4a")

        plan = build_plan(load_file(source), load_file(target), CopyMode.REPLACE_ALL)
        self.assertEqual({item.key for item in plan.unsupported}, {"BPM"})
        result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)

        self.assertEqual(result.unsupported, 1)
        self.assertNotIn("tmpo", MP4(target).tags)


class PlanTestCase(BaseCase):
    def test_actions(self):
        source = self.source("mp3", cover=None)
        target = self.target("mp3", tags={"title": "Своё название", "album": "Свой альбом"})
        source_data, target_data = load_file(source), load_file(target)

        replace_plan = build_plan(source_data, target_data, CopyMode.REPLACE_ALL)
        self.assertEqual({item.key for item in replace_plan.to_replace}, {"TITLE", "ALBUM"})
        self.assertEqual(
            {item.key for item in replace_plan.to_add}, {"ARTIST", "TRACKNUMBER", "DATE", "COMMENT"}
        )
        self.assertEqual(replace_plan.to_remove, [])

        fill_plan = build_plan(source_data, target_data, CopyMode.FILL_MISSING)
        self.assertEqual(fill_plan.to_replace, [])
        self.assertEqual({item.key for item in fill_plan.by_action(Action.SKIP)}, {"TITLE", "ALBUM"})

    def test_extra_target_tags(self):
        source = self.source("flac", tags={"title": "Название"}, cover=None)
        target = self.target("flac", tags={"comment": "Свой комментарий"})
        source_data, target_data = load_file(source), load_file(target)

        keep_plan = build_plan(source_data, target_data, CopyMode.REPLACE_ALL)
        self.assertEqual({item.key for item in keep_plan.by_action(Action.KEEP)}, {"COMMENT"})

        purge_plan = build_plan(source_data, target_data, CopyMode.REPLACE_ALL, purge_extra=True)
        self.assertEqual({item.key for item in purge_plan.to_remove}, {"COMMENT"})

    def test_purge_ignored_in_fill_missing_mode(self):
        source = self.source("ape", tags={"title": "Название"}, cover=None)
        target = self.target("ape", tags={"comment": "Свой комментарий"})
        plan = build_plan(
            load_file(source), load_file(target), CopyMode.FILL_MISSING, purge_extra=True
        )
        self.assertEqual(plan.to_remove, [])

    def test_plan_shows_old_value(self):
        source = self.source("mp3")
        target = self.target("mp3", tags={"title": "Старое название"})
        plan = build_plan(load_file(source), load_file(target), CopyMode.REPLACE_ALL)
        item = next(item for item in plan.to_replace if item.key == "TITLE")
        self.assertEqual(item.source_value, SOURCE_TAGS["title"])
        self.assertEqual(item.target_value, "Старое название")

    def test_identical_values_are_skipped(self):
        source = self.source("mp3")
        target = self.target("mp3", tags=SOURCE_TAGS, cover=COVER_SOURCE)
        plan = build_plan(load_file(source), load_file(target), CopyMode.REPLACE_ALL)
        self.assertEqual(plan.changes, 0)


class WriteOptionsTestCase(BaseCase):
    def test_backup_is_created_and_matches_original(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source, target = self.source(fmt), self.target(fmt)
                original = target.read_bytes()
                result = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=True)
                self.assertIsNotNone(result.backup_path)
                self.assertEqual(result.backup_path.read_bytes(), original)

    def test_second_backup_does_not_overwrite_first(self):
        source, target = self.source("mp3"), self.target("mp3")
        first = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=True)
        write_tags(target, "mp3", {"title": "Другое"})
        second = copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=True)
        self.assertNotEqual(first.backup_path, second.backup_path)
        self.assertTrue(first.backup_path.exists())

    def test_id3_version(self):
        from mutagen.id3 import ID3

        source, target = self.source("mp3"), self.target("mp3")
        copy_tags(source, target, CopyMode.REPLACE_ALL, id3_version=3, make_backup=False)
        self.assertEqual(ID3(target).version[:2], (2, 3))

        target = make_file(self.dir, "03", "mp3")
        copy_tags(source, target, CopyMode.REPLACE_ALL, id3_version=4, make_backup=False)
        self.assertEqual(ID3(target).version[:2], (2, 4))

    def test_id3_version_does_not_affect_other_formats(self):
        source, target = self.source("mp3"), self.target("flac")
        copy_tags(source, target, CopyMode.REPLACE_ALL, id3_version=4, make_backup=False)
        self.assertEqual(read_tags(target, "flac")["title"], SOURCE_TAGS["title"])

    def test_invalid_id3_version(self):
        source, target = load_file(self.source("mp3")), load_file(self.target("mp3"))
        plan = build_plan(source, target, CopyMode.REPLACE_ALL)
        with self.assertRaises(ValueError):
            apply_plan(source, target, plan, id3_version=2)

    def test_copy_onto_itself_is_rejected(self):
        source = self.source("mp3")
        with self.assertRaises(TagError):
            copy_tags(source, source, CopyMode.REPLACE_ALL, make_backup=False)

    def test_fill_missing_rejects_stale_plan(self):
        source = self.source("flac", tags={"title": "Источник"}, cover=None)
        target = self.target("flac")
        source_data, target_data = load_file(source), load_file(target)
        plan = build_plan(source_data, target_data, CopyMode.FILL_MISSING)
        write_tags(target, "flac", {"title": "Внешнее изменение"})

        with self.assertRaises(TagError):
            apply_plan(source_data, target_data, plan, make_backup=False)

        self.assertEqual(read_tags(target, "flac")["title"], "Внешнее изменение")

    def test_source_file_is_not_modified(self):
        for fmt in FORMATS:
            with self.subTest(fmt=fmt):
                self.fresh()
                source, target = self.source(fmt), self.target(fmt)
                before = source.read_bytes()
                copy_tags(source, target, CopyMode.REPLACE_ALL, make_backup=False)
                self.assertEqual(source.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
