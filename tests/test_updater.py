"""Обновление программы (этап 1): подпись Ed25519, пакет, установка рядом со старой версией, откат, запускатель,
страница «Обновление» в «Администраторе»."""

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from azsfront import appdir, ed25519, launcher, release_key, updater  # noqa: E402
from azsfront.controller import Journal, Station, default_config  # noqa: E402
from azsfront.stationcfg import migrate  # noqa: E402
from azsfront.ui.mainmenu import MainMenu  # noqa: E402
from azsfront.users.journal import UserStore  # noqa: E402
from azsfront.users.model import UserData  # noqa: E402
from azsfront.users.rights import ADMIN, DEFAULTS, MANAGER, effective  # noqa: E402
from azsfront.users.session import Session  # noqa: E402
from azsfront.version import VERSION, full_version  # noqa: E402
from tests.qt_app import qapp  # noqa: E402

app = qapp()
SECRET = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
PUBLIC = ed25519.public_key(SECRET)
OTHER = bytes(range(32))


def make_app_dir(base: Path, marker: str = "a") -> Path:
    """Папка «версии»: AzsFrontApp.exe и файл во вложенной папке."""
    folder = base / f"app-{marker}"
    (folder / "_internal").mkdir(parents=True)
    (folder / updater.APP_EXE).write_bytes(b"MZ-exe-" + marker.encode())
    (folder / "_internal" / "lib.dll").write_bytes(b"dll-" + marker.encode() * 100)
    return folder


def make_package(base: Path, version: str, marker: str = "a", notes: str = "", secret: bytes = SECRET) -> Path:
    return updater.make_package(make_app_dir(base, marker), base / f"AzsFront-{version}.update.zip", version, secret,
                                built="03.11.2026", commit="abc1234", notes=notes)


def install_tree(root: Path, version: str = "0.1.0") -> None:
    """Установленная программа: versions/<версия> + current.txt."""
    target = updater.version_dir(root, version)
    target.mkdir(parents=True)
    (target / updater.APP_EXE).write_bytes(b"MZ-installed")
    updater.write_pointer(root, updater.CURRENT, version)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "station"
        self.root.mkdir()


class Ed25519Test(unittest.TestCase):
    def test_rfc8032_vectors(self):
        sig1 = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e3970"
                             "1cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertEqual(ed25519.public_key(SECRET).hex(),
                         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertEqual(ed25519.sign(SECRET, b""), sig1)
        self.assertTrue(ed25519.verify(PUBLIC, b"", sig1))
        sk2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        sig2 = bytes.fromhex("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613"
                             "d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")
        self.assertEqual(ed25519.sign(sk2, bytes([0x72])), sig2)

    def test_tampering_rejected(self):
        sig = ed25519.sign(SECRET, b"message")
        self.assertTrue(ed25519.verify(PUBLIC, b"message", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"messagf", sig))
        self.assertFalse(ed25519.verify(ed25519.public_key(OTHER), b"message", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"message", sig[:-1] + bytes([sig[-1] ^ 1])))
        self.assertFalse(ed25519.verify(PUBLIC, b"message", b"short"))
        self.assertFalse(ed25519.verify(b"x", b"message", sig))
        self.assertFalse(ed25519.verify(PUBLIC, b"message", bytes(64)))


class VersionTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(updater.parse_version("0.1.12"), (0, 1, 12))
        self.assertLess(updater.parse_version("0.1.9"), updater.parse_version("0.1.10"))
        for bad in ("", "a.b", "1..2", "1.2.3.4.5", "1.-2", "v1"):
            with self.assertRaises(updater.UpdateError, msg=bad):
                updater.parse_version(bad)

    def test_full_version_text(self):
        self.assertIn(VERSION, full_version())
        with mock.patch("azsfront.version.build_info", return_value={"date": "03.11.2026", "commit": "abc1234"}):
            self.assertEqual(full_version(), f"{VERSION} (сборка 03.11.2026, abc1234)")
        with mock.patch("azsfront.version.build_info", return_value={}):
            self.assertEqual(full_version(), f"{VERSION} (из исходников)")


class AppDirTest(unittest.TestCase):
    def test_station_root(self):
        self.assertEqual(appdir.station_root(Path("C:/AzsFront/versions/0.1.0/AzsFrontApp.exe")), Path("C:/AzsFront"))
        self.assertEqual(appdir.station_root(Path("C:/AzsFront/AzsFront.exe")), Path("C:/AzsFront"))


class PackageTest(Base):
    def test_read_manifest(self):
        package = make_package(self.base, "0.2.0", notes="Новое: сигнал при снятии пистолета")
        manifest = updater.read_manifest(package, PUBLIC)
        self.assertEqual((manifest.version, manifest.commit, manifest.built), ("0.2.0", "abc1234", "03.11.2026"))
        self.assertIn("сигнал", manifest.notes)
        self.assertEqual(sorted(manifest.files), ["AzsFrontApp.exe", "_internal/lib.dll"])

    def test_wrong_key_rejected(self):
        package = make_package(self.base, "0.2.0", secret=OTHER)
        with self.assertRaisesRegex(updater.UpdateError, "Подпись"):
            updater.read_manifest(package, PUBLIC)

    def test_edited_manifest_rejected(self):
        package = make_package(self.base, "0.2.0")
        forged = self.base / "forged.zip"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(forged, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == updater.MANIFEST:
                    data = data.replace(b'"0.2.0"', b'"9.9.9"')          # версию подменили, подпись осталась
                dst.writestr(item.filename, data)
        with self.assertRaisesRegex(updater.UpdateError, "Подпись"):
            updater.read_manifest(forged, PUBLIC)

    def test_not_a_package(self):
        for name, data in (("text.zip", b"just text"), ("empty.zip", b"")):
            path = self.base / name
            path.write_bytes(data)
            with self.assertRaises(updater.UpdateError, msg=name):
                updater.read_manifest(path, PUBLIC)
        plain = self.base / "plain.zip"
        with zipfile.ZipFile(plain, "w") as z:
            z.writestr("readme.txt", "x")
        with self.assertRaisesRegex(updater.UpdateError, "нет манифеста"):
            updater.read_manifest(plain, PUBLIC)

    def test_unsafe_names_rejected(self):
        for bad in ("../evil.exe", "/abs.exe", "C:/evil.exe", "a\\b.exe", "a//b"):
            body = json.dumps({"app": "AzsFront", "version": "0.2.0",
                               "files": {"AzsFrontApp.exe": "0", bad: "0"}}).encode()
            package = self.base / "bad.zip"
            with zipfile.ZipFile(package, "w") as z:
                z.writestr(updater.MANIFEST, body)
                z.writestr(updater.SIGNATURE, ed25519.sign(SECRET, body).hex())
            with self.assertRaisesRegex(updater.UpdateError, "Недопустимое имя", msg=bad):
                updater.read_manifest(package, PUBLIC)

    def test_other_application_rejected(self):
        body = json.dumps({"app": "Другое", "version": "1.0.0", "files": {"AzsFrontApp.exe": "0"}}).encode()
        package = self.base / "other.zip"
        with zipfile.ZipFile(package, "w") as z:
            z.writestr(updater.MANIFEST, body)
            z.writestr(updater.SIGNATURE, ed25519.sign(SECRET, body).hex())
        with self.assertRaisesRegex(updater.UpdateError, "не для AzsFront"):
            updater.read_manifest(package, PUBLIC)

    def test_package_without_exe_rejected(self):
        folder = self.base / "noexe"
        folder.mkdir()
        (folder / "x.txt").write_text("x")
        with self.assertRaisesRegex(updater.UpdateError, "нет AzsFrontApp.exe"):
            updater.make_package(folder, self.base / "p.zip", "0.1.0", SECRET)

    def test_no_public_key_in_program_means_unavailable(self):
        with mock.patch.object(release_key, "PUBLIC_KEY_HEX", ""):
            with self.assertRaisesRegex(updater.UpdateError, "нет ключа"):
                updater.read_manifest(make_package(self.base, "0.2.0"))


class InstallTest(Base):
    def test_install_next_to_old_version(self):
        install_tree(self.root, "0.1.0")
        package = make_package(self.base, "0.2.0")
        result = updater.install(self.root, package, PUBLIC)
        self.assertEqual((result.version, result.previous), ("0.2.0", "0.1.0"))
        self.assertEqual(updater.current_version(self.root), "0.2.0")
        self.assertEqual(updater.read_pointer(self.root, updater.PREVIOUS), "0.1.0")
        self.assertTrue((updater.version_dir(self.root, "0.1.0") / updater.APP_EXE).is_file())    # старая — на месте
        new = updater.version_dir(self.root, "0.2.0")
        self.assertEqual((new / "_internal" / "lib.dll").read_bytes(), b"dll-" + b"a" * 100)
        self.assertEqual(updater.pending_version(self.root), "0.2.0")
        self.assertEqual(updater.installed_versions(self.root), ["0.1.0", "0.2.0"])
        self.assertFalse(any(p.name.startswith(".tmp") for p in (self.root / "versions").iterdir()))

    def test_shared_files_untouched(self):
        install_tree(self.root)
        for name in ("config.json", "data/journal.sqlite3", "backup/x"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        for name in ("config.json", "data/journal.sqlite3", "backup/x"):
            self.assertEqual((self.root / name).read_text(), name)

    def test_already_installed_version_refused(self):
        install_tree(self.root, "0.2.0")
        with self.assertRaisesRegex(updater.UpdateError, "уже установлена"):
            updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        self.assertEqual(updater.current_version(self.root), "0.2.0")

    def test_corrupted_file_changes_nothing(self):
        install_tree(self.root, "0.1.0")
        package = make_package(self.base, "0.2.0")
        broken = self.base / "broken.zip"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(broken, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename.endswith("lib.dll"):
                    data = data[:-1] + b"X"                                 # файл испорчен, подпись манифеста цела
                dst.writestr(item.filename, data)
        with self.assertRaisesRegex(updater.UpdateError, "повреждён"):
            updater.install(self.root, broken, PUBLIC)
        self.assertEqual(updater.current_version(self.root), "0.1.0")
        self.assertEqual(updater.installed_versions(self.root), ["0.1.0"])
        self.assertFalse(any(p.name.startswith(".tmp") for p in (self.root / "versions").iterdir()))
        self.assertIsNone(updater.pending_version(self.root))

    def test_extra_file_in_package_refused(self):
        install_tree(self.root, "0.1.0")
        package = make_package(self.base, "0.2.0")
        extra = self.base / "extra.zip"
        with zipfile.ZipFile(package) as src, zipfile.ZipFile(extra, "w") as dst:
            for item in src.infolist():
                dst.writestr(item.filename, src.read(item.filename))
            dst.writestr("files/evil.dll", b"evil")                         # лишний файл, которого нет в манифесте
        with self.assertRaisesRegex(updater.UpdateError, "не совпадает"):
            updater.install(self.root, extra, PUBLIC)
        self.assertEqual(updater.installed_versions(self.root), ["0.1.0"])

    def test_first_install_without_previous(self):
        result = updater.install(self.root, make_package(self.base, "0.1.0"), PUBLIC)
        self.assertIsNone(result.previous)
        self.assertIsNone(updater.read_pointer(self.root, updater.PREVIOUS))
        self.assertTrue(updater.is_installed(self.root))

    def test_prune_keeps_current_previous_and_one_more(self):
        install_tree(self.root, "0.1.0")
        for n, version in enumerate(("0.2.0", "0.3.0", "0.4.0", "0.5.0")):
            updater.install(self.root, make_package(self.base, version, marker=str(n)), PUBLIC)
        self.assertEqual(updater.installed_versions(self.root), ["0.3.0", "0.4.0", "0.5.0"])

    def test_healthy_clears_pending(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        self.assertFalse(updater.mark_healthy(self.root, "0.1.0"))           # чужая версия
        self.assertEqual(updater.pending_version(self.root), "0.2.0")
        self.assertTrue(updater.mark_healthy(self.root, "0.2.0"))
        self.assertIsNone(updater.pending_version(self.root))
        self.assertFalse(updater.mark_healthy(self.root, "0.2.0"))

    def test_rollback(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        self.assertEqual(updater.rollback(self.root), "0.1.0")
        self.assertEqual(updater.current_version(self.root), "0.1.0")
        self.assertIsNone(updater.pending_version(self.root))
        self.assertIsNone(updater.rollback(self.root))                       # откатываться больше некуда

    def test_is_installed_needs_exe(self):
        self.assertFalse(updater.is_installed(self.root))
        install_tree(self.root)
        self.assertTrue(updater.is_installed(self.root))
        (updater.version_dir(self.root, "0.1.0") / updater.APP_EXE).unlink()
        self.assertFalse(updater.is_installed(self.root))


class FakeProc:
    def __init__(self, code):
        self.code = code

    def wait(self):
        return self.code


class LauncherTest(Base):
    def setUp(self):
        super().setUp()
        self.notes = []
        self.started = []

    def run_launcher(self, codes, args=()):
        """codes — коды выхода запусков по порядку; запуск записывает, какая версия стартовала."""
        queue = list(codes)

        def popen(cmd, cwd=None):
            self.started.append(Path(cmd[0]).parent.name)
            self.assertEqual(Path(cwd), self.root)
            code = queue.pop(0)
            if isinstance(code, Exception):
                raise code
            return FakeProc(code)
        return launcher.run(self.root, list(args), popen=popen, notify=lambda t, m: self.notes.append(m))

    def test_normal_run(self):
        install_tree(self.root, "0.1.0")
        self.assertEqual(self.run_launcher([0], ["--demo"]), 0)
        self.assertEqual(self.started, ["0.1.0"])
        self.assertEqual(self.notes, [])

    def test_restart_after_update_starts_new_version(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        updater.write_pointer(self.root, updater.CURRENT, "0.1.0")           # как будто ещё работала старая
        self.assertEqual(self.run_launcher([updater.RESTART_CODE, 0]), 0)
        self.assertEqual(self.started, ["0.1.0", "0.1.0"])                   # указатель не менялся — та же версия
        updater.write_pointer(self.root, updater.CURRENT, "0.2.0")
        self.started.clear()
        self.assertEqual(self.run_launcher([0]), 0)
        self.assertEqual(self.started, ["0.2.0"])

    def test_crashing_new_version_rolls_back(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        self.assertEqual(self.run_launcher([1, 0]), 0)                       # 0.2.0 упала, 0.1.0 отработала
        self.assertEqual(self.started, ["0.2.0", "0.1.0"])
        self.assertEqual(updater.current_version(self.root), "0.1.0")
        self.assertEqual(len(self.notes), 1)
        self.assertIn("0.2.0", self.notes[0])
        self.assertIn("0.1.0", self.notes[0])

    def test_unstartable_new_version_rolls_back(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        self.assertEqual(self.run_launcher([OSError("не запускается"), 0]), 0)
        self.assertEqual(self.started, ["0.2.0", "0.1.0"])

    def test_crash_of_proven_version_is_not_rolled_back(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        updater.mark_healthy(self.root, "0.2.0")                             # проработала 15 с — «исправна»
        self.assertEqual(self.run_launcher([3]), 3)                          # упала позже — не откат, код наружу
        self.assertEqual(self.started, ["0.2.0"])
        self.assertEqual(updater.current_version(self.root), "0.2.0")
        self.assertEqual(self.notes, [])

    def test_missing_exe_falls_back(self):
        install_tree(self.root, "0.1.0")
        updater.install(self.root, make_package(self.base, "0.2.0"), PUBLIC)
        (updater.version_dir(self.root, "0.2.0") / updater.APP_EXE).unlink()
        self.assertEqual(self.run_launcher([0]), 0)
        self.assertEqual(self.started, ["0.1.0"])
        self.assertEqual(len(self.notes), 1)

    def test_nothing_installed(self):
        self.assertEqual(self.run_launcher([]), 1)
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.started, [])

    def test_restart_loop_is_bounded(self):
        install_tree(self.root, "0.1.0")
        self.assertEqual(self.run_launcher([updater.RESTART_CODE] * 20), 1)
        self.assertEqual(len(self.started), launcher.MAX_STARTS)

    def test_log_written(self):
        install_tree(self.root, "0.1.0")
        self.run_launcher([0])
        text = (self.root / "logs" / launcher.LOG_NAME).read_text(encoding="utf-8")
        self.assertIn("запуск версии 0.1.0", text)


def make_menu(root_dir: Path, kind=ADMIN, rights=None):
    """Главное меню с вошедшим пользователем; программа «установлена» в папку `root_dir`."""
    cfg = migrate(default_config())[0]
    journal = Journal(root_dir / "journal.sqlite3")
    store = UserStore(journal)
    user = store.add(None, UserData("Админов А. А.", kind, DEFAULTS[ADMIN] if rights is None else rights), "1", "1")
    session = Session(store)
    session.login_trusted(user.id)
    menu = MainMenu(Station(cfg, journal), cfg, journal, root_dir / "config.json", session=session)
    menu.app_root = root_dir
    return menu, journal


class AdminPageTest(Base):
    def setUp(self):
        super().setUp()
        install_tree(self.root, "0.1.0")
        self.menu, self.journal = make_menu(self.root)
        self.addCleanup(self.journal.db.close)
        self.addCleanup(self.menu.close)
        key = mock.patch.object(release_key, "PUBLIC_KEY_HEX", PUBLIC.hex())
        key.start()
        self.addCleanup(key.stop)
        self.page = self.menu.admin_page or self._open()
        self.messages = []
        self.page.warn = lambda parent, text: self.messages.append(text)
        self.page.inform = lambda parent, text: self.messages.append(text)
        self.asked = []
        self.answer = True
        self.page.ask_yes = lambda parent, text: (self.asked.append(text), self.answer)[1]

    def _open(self):
        self.menu.open_admin_page()
        return self.menu.admin_page

    def choose(self, path):
        self.page.choose_package = lambda parent, start: str(path)

    def test_section_visible_with_right(self):
        titles = [self.page.sections.item(i).text() for i in range(self.page.sections.count())]
        self.assertIn("Обновление", titles)
        self.page.sections.setCurrentRow(titles.index("Обновление"))
        self.assertIn(VERSION, self.page.version_text.text())
        self.assertIn("0.1.0", self.page.versions_text.text())
        self.assertTrue(self.page.btn_update.isEnabled())

    def test_installs_newer_version(self):
        package = make_package(self.base, "0.2.0", notes="Звук при снятии пистолета")
        self.choose(package)
        self.page.install_from_file()
        self.assertEqual(updater.current_version(self.root), "0.2.0")
        self.assertEqual(updater.pending_version(self.root), "0.2.0")
        self.assertIn("0.2.0", self.asked[0])
        self.assertIn("Звук при снятии пистолета", self.asked[0])            # «что нового» — перед установкой
        self.assertIn("установлена", self.page.update_status.text())
        self.assertFalse(self.page.btn_restart.isHidden())
        self.assertTrue(list((self.root / "backup").iterdir()))              # копия базы и настроек перед обновлением
        events = [e for e in self.menu.session.store.events("0000", "9999") if e.event == "Обновление программы"]
        self.assertEqual(len(events), 1)
        self.assertIn("0.2.0", events[0].details)

    def test_declined_changes_nothing(self):
        self.choose(make_package(self.base, "0.2.0"))
        self.answer = False
        self.page.install_from_file()
        self.assertEqual(updater.current_version(self.root), "0.1.0")

    def test_older_version_needs_explicit_confirmation(self):
        self.choose(make_package(self.base, "0.0.5"))
        self.page.install_from_file()
        self.assertIn("не новее", self.asked[0])
        self.assertEqual(updater.current_version(self.root), "0.0.5")        # можно вернуться на прежнюю

    def test_forged_package_refused(self):
        self.choose(make_package(self.base, "0.2.0", secret=OTHER))
        self.page.install_from_file()
        self.assertIn("Подпись", self.page.update_status.text())
        self.assertEqual(updater.current_version(self.root), "0.1.0")
        self.assertEqual(self.asked, [])

    def test_open_shift_blocks_update(self):
        self.menu.shift.sj.open("Иванов", "", "2026-11-03T08:00:00")
        self.choose(make_package(self.base, "0.2.0"))
        self.page.install_from_file()
        self.assertIn("смена открыта", self.messages[0])
        self.assertEqual(updater.current_version(self.root), "0.1.0")

    def test_not_installed_layout_disables(self):
        self.menu.app_root = self.base / "elsewhere"
        self.page.show_update()
        self.assertFalse(self.page.btn_update.isEnabled())
        self.assertIn("недоступно", self.page.versions_text.text())

    def test_without_right_no_update(self):
        menu, journal = make_menu(self.base / "manager", kind=MANAGER, rights=DEFAULTS[MANAGER]) \
            if (self.base / "manager").mkdir() is None else (None, None)
        self.addCleanup(journal.db.close)
        self.addCleanup(menu.close)
        menu.open_admin_page()
        titles = [menu.admin_page.sections.item(i).text() for i in range(menu.admin_page.sections.count())]
        self.assertNotIn("Обновление", titles)
        self.assertNotIn("update", effective(MANAGER, DEFAULTS[MANAGER]))
        self.assertIn("update", effective(ADMIN, []))

    def test_restart_sets_exit_flag(self):
        with mock.patch.object(self.menu, "close") as close:
            self.page.restart()
        close.assert_called_once()
        self.assertTrue(app.property("azsfront_restart"))
        app.setProperty("azsfront_restart", False)


class HealthyMarkTest(Base):
    def test_menu_marks_version_healthy_after_a_while(self):
        """Программа из «установленной» раскладки через 15 с работы снимает отметку «версия не проверена»."""
        calls = []
        with mock.patch.object(updater, "is_installed", return_value=True),                 mock.patch.object(updater, "mark_healthy", side_effect=lambda root, version: calls.append(version)),                 mock.patch("azsfront.ui.mainmenu.QTimer.singleShot") as single:
            menu, journal = make_menu(self.root)
            self.addCleanup(journal.db.close)
            self.addCleanup(menu.close)
            delays = {c.args[0]: c.args[1] for c in single.call_args_list if len(c.args) == 2 and callable(c.args[1])}
            self.assertIn(15_000, delays)
            delays[15_000]()
        self.assertEqual(calls, [VERSION])

    def test_not_scheduled_when_run_from_source(self):
        with mock.patch.object(updater, "is_installed", return_value=False),                 mock.patch("azsfront.ui.mainmenu.QTimer.singleShot") as single:
            menu, journal = make_menu(self.root)
            self.addCleanup(journal.db.close)
            self.addCleanup(menu.close)
        self.assertNotIn(15_000, [c.args[0] for c in single.call_args_list if c.args])


class MenuVersionTest(Base):
    def test_version_in_menu_and_diag(self):
        menu, journal = make_menu(self.root)
        self.addCleanup(journal.db.close)
        self.addCleanup(menu.close)
        self.assertIn(VERSION, menu.version_label.text())
        from azsfront import diag
        self.assertIn(f"Версия программы: {full_version()}", diag.program_info({"station": "А"}))


if __name__ == "__main__":
    unittest.main()
