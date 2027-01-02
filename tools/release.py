"""Выпуск версии: сборка exe, пакет первой установки и подписанный пакет обновления.

    python tools/release.py                   версия из azsfront/version.py
    python tools/release.py --version 0.2.0   (номер также запишите в azsfront/version.py и закоммитьте)
    python tools/release.py --notes "что нового"   (показывается оператору перед установкой)
    python tools/release.py --demo            только демо: один файл AzsFront-demo-<версия>.exe, работает на имитаторах

Результат — в `dist/release/<версия>/`:
    AzsFront-<версия>-install.zip   первая установка на АЗС: распаковать в папку (например C:\\AzsFront), запускать AzsFront.exe
    AzsFront-<версия>.update.zip    обновление уже стоящей программы: «Администратор → Обновление → Обновить из файла»
Обновление подписывается закрытым ключом (`python tools/release_keys.py gen` — один раз). Без ключа пакет обновления
не создаётся, первая установка — создаётся."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from azsfront import updater  # noqa: E402
from azsfront.version import VERSION  # noqa: E402
import release_keys  # noqa: E402

BUILD_FILE = ROOT / "azsfront" / "_build.py"
WORK = ROOT / "build" / "release"
APP_NAME = "AzsFrontApp"          # exe программы (внутри versions/<версия>)
LAUNCHER_NAME = "AzsFront"        # exe запускателя (корень установки)


def git_commit() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                             timeout=20)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


ICON = ROOT / "azsfront" / "ui" / "azsfront.ico"      # значок программы (tools/make_icon.py)


def pyinstaller(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", *args], cwd=ROOT, check=True)


def build_app(dist: Path) -> Path:
    """Папка программы: AzsFrontApp.exe + _internal."""
    pyinstaller("--windowed", "--name", APP_NAME, "--distpath", str(dist), "--workpath", str(WORK / "app"),
                "--specpath", str(WORK), "--add-data", f"{ROOT / 'azsfront' / 'kassa' / 'drvfr_bridge.ps1'};azsfront/kassa",
                "--add-data", f"{ICON};azsfront/ui", "--icon", str(ICON),
                "--collect-submodules", "azsfront", str(ROOT / "azsfront_exe.py"))
    return dist / APP_NAME


def build_launcher(dist: Path) -> Path:
    """Запускатель: один маленький exe (только стандартная библиотека)."""
    pyinstaller("--onefile", "--windowed", "--name", LAUNCHER_NAME, "--distpath", str(dist),
                "--workpath", str(WORK / "launcher"), "--specpath", str(WORK), "--icon", str(ICON),
                "--exclude-module", "PySide6", "--exclude-module", "serial", "--exclude-module", "openpyxl",
                str(ROOT / "azsfront_launcher.py"))
    return dist / f"{LAUNCHER_NAME}.exe"


def build_demo(dist: Path, name: str) -> Path:
    """Демо одним файлом: без установки, настроек и оборудования."""
    pyinstaller("--onefile", "--windowed", "--name", name, "--distpath", str(dist), "--workpath", str(WORK / "demo"),
                "--specpath", str(WORK), "--add-data", f"{ICON};azsfront/ui", "--icon", str(ICON),
                "--collect-submodules", "azsfront", str(ROOT / "azsfront_demo.py"))
    return dist / f"{name}.exe"


def assemble_install(out: Path, app: Path, launcher: Path, version: str) -> Path:
    """Папка первой установки: запускатель, versions/<версия>, current.txt, пример настроек, пустая data."""
    if out.exists():
        shutil.rmtree(out)
    target = out / updater.VERSIONS_DIR / version
    shutil.copytree(app, target)
    shutil.copy2(launcher, out / launcher.name)
    updater.write_pointer(out, updater.CURRENT, version)
    shutil.copy2(ROOT / "config.example.json", out / "config.example.json")
    (out / "data").mkdir()
    guide = ROOT / "docs" / "test_na_azs" / "instrukciya.md"
    if guide.is_file():
        shutil.copy2(guide, out / "Инструкция.md")
    return out


def zip_folder(folder: Path, archive: Path) -> Path:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            z.write(path, Path(folder.name) / path.relative_to(folder))
    return archive


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Выпуск версии AzsFront")
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--notes", default="")
    parser.add_argument("--key-dir", default=str(release_keys.DEFAULT_DIR))
    parser.add_argument("--demo", action="store_true", help="собрать только демо-программу")
    args = parser.parse_args(argv[1:])
    updater.parse_version(args.version)
    secret = None if args.demo else release_keys.load_secret(Path(args.key_dir))
    built = datetime.now().strftime("%d.%m.%Y")
    commit = git_commit()
    BUILD_FILE.write_text(f'DATE = "{built}"\nCOMMIT = "{commit}"\n', encoding="utf-8")
    out = ROOT / "dist" / "release" / args.version
    try:
        if args.demo:
            print(f"Демо: {build_demo(out, f'AzsFront-demo-{args.version}')}")
            return 0
        dist = WORK / "dist"
        app = build_app(dist)
        launcher = build_launcher(dist)
        install_dir = assemble_install(out / "AzsFront", app, launcher, args.version)
        install_zip = zip_folder(install_dir, out / f"AzsFront-{args.version}-install.zip")
        print(f"Первая установка: {install_zip}")
        if secret is None:
            print("Закрытого ключа нет — пакет обновления не создан (python tools/release_keys.py gen)")
        else:
            package = updater.make_package(app, out / f"AzsFront-{args.version}.update.zip", args.version, secret,
                                           built=built, commit=commit, notes=args.notes)
            print(f"Обновление:       {package}")
    finally:
        BUILD_FILE.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
