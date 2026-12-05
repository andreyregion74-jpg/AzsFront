"""Обновление программы: пакет `.update.zip`, проверка подписи и установка новой версии рядом со старой. Без Qt.

Раскладка установленной программы (`C:\\AzsFront`):
    AzsFront.exe              запускатель (`launcher.py`): запускает текущую версию, при сбое новой — откат
    versions\\<версия>\\        версия программы: AzsFrontApp.exe + _internal (у каждой версии своя папка)
    current.txt, previous.txt какая версия запускается / какая была до неё
    pending.json              новая версия ещё не доказала, что работает (снимается через 15 с работы программы)
    config.json, data\\, logs\\, backup\\   общие для всех версий — обновление их не трогает

Пакет — zip: `manifest.json` (версия, список файлов с SHA-256), `manifest.sig` (подпись Ed25519 манифеста, hex),
`files/…` (содержимое папки версии). Подпись проверяется открытым ключом из `release_key.py`: подделать пакет, не имея
закрытого ключа выпускающего, нельзя. Установка = распаковка в новую папку и переключение `current.txt`; программа
запускается новой версией при следующем старте (кнопка «Перезапустить» в «Администраторе»)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import ed25519

VERSIONS_DIR = "versions"
CURRENT, PREVIOUS, PENDING = "current.txt", "previous.txt", "pending.json"
APP_EXE = "AzsFrontApp.exe"
APP_NAME = "AzsFront"
RESTART_CODE = 42                    # код выхода программы: «запустите меня снова» (после обновления)
KEEP_OLD = 1                         # сверх текущей и предыдущей — ещё столько прошлых версий
MANIFEST, SIGNATURE, FILES = "manifest.json", "manifest.sig", "files/"
MAX_PACKAGE_FILES = 20000


class UpdateError(Exception):
    """Понятная оператору причина: пакет не подходит или не установился."""


@dataclass
class Manifest:
    version: str
    built: str = ""
    commit: str = ""
    notes: str = ""
    files: dict[str, str] = field(default_factory=dict)      # путь внутри версии -> SHA-256


@dataclass
class InstallResult:
    version: str
    previous: str | None
    folder: Path


# ---------- версии ----------

def parse_version(text: str) -> tuple[int, ...]:
    """«0.1.12» → (0, 1, 12); не число или пустая часть — UpdateError."""
    parts = str(text).strip().split(".")
    if not 1 <= len(parts) <= 4 or not all(p.isascii() and p.isdigit() for p in parts):
        raise UpdateError(f"Некорректный номер версии «{text}»")
    return tuple(int(p) for p in parts)


# ---------- раскладка ----------

def version_dir(root: Path, version: str) -> Path:
    return Path(root) / VERSIONS_DIR / version


def read_pointer(root: Path, name: str) -> str | None:
    try:
        text = (Path(root) / name).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def write_pointer(root: Path, name: str, value: str) -> None:
    """Запись целиком или никак: временный файл и замена (питание могло пропасть посреди записи)."""
    path = Path(root) / name
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, path)


def current_version(root: Path) -> str | None:
    return read_pointer(root, CURRENT)


def is_installed(root: Path) -> bool:
    """Программа поставлена через запускатель: есть текущая версия и её папка."""
    version = current_version(root)
    return version is not None and (version_dir(root, version) / APP_EXE).is_file()


def installed_versions(root: Path) -> list[str]:
    base = Path(root) / VERSIONS_DIR
    if not base.is_dir():
        return []
    found = []
    for p in base.iterdir():
        if p.is_dir() and not p.name.startswith("."):
            try:
                parse_version(p.name)
            except UpdateError:
                continue
            found.append(p.name)
    return sorted(found, key=parse_version)


def pending_version(root: Path) -> str | None:
    try:
        return json.loads((Path(root) / PENDING).read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None


def mark_healthy(root: Path, version: str) -> bool:
    """Версия проработала достаточно — откатываться с неё больше не нужно. True — отметка снята."""
    if pending_version(root) != version:
        return False
    try:
        (Path(root) / PENDING).unlink()
    except OSError:
        return False
    return True


def rollback(root: Path) -> str | None:
    """Вернуть прежнюю версию (она ещё на диске). Возвращает её номер; прежней нет — None."""
    previous = read_pointer(root, PREVIOUS)
    if previous is None or not (version_dir(root, previous) / APP_EXE).is_file():
        return None
    write_pointer(root, CURRENT, previous)
    try:
        (Path(root) / PENDING).unlink()
    except OSError:
        pass
    try:
        (Path(root) / PREVIOUS).unlink()                # чтобы откат не ходил по кругу
    except OSError:
        pass
    return previous


# ---------- пакет ----------

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_name(name: str) -> bool:
    """Путь внутри версии: относительный, без «..», без диска и обратных косых."""
    if not name or name.startswith("/") or "\\" in name or ":" in name:
        return False
    return all(part not in ("", ".", "..") for part in name.split("/"))


def _public_key() -> bytes:
    from .release_key import PUBLIC_KEY_HEX
    try:
        key = bytes.fromhex(PUBLIC_KEY_HEX)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise UpdateError("В программе нет ключа проверки обновлений — обновление недоступно")
    return key


def read_manifest(package: Path | str, public_key: bytes | None = None) -> Manifest:
    """Прочитать манифест пакета и проверить подпись. Файлы пакета при этом не читаются — это делает `install`."""
    key = _public_key() if public_key is None else public_key
    try:
        with zipfile.ZipFile(package) as z:
            names = z.namelist()
            if MANIFEST not in names or SIGNATURE not in names:
                raise UpdateError("Это не пакет обновления AzsFront (нет манифеста или подписи)")
            body, sig_text = z.read(MANIFEST), z.read(SIGNATURE).decode("ascii", "ignore").strip()
            try:
                signature = bytes.fromhex(sig_text)
            except ValueError:
                signature = b""
            if not ed25519.verify(key, body, signature):
                raise UpdateError("Подпись пакета не совпадает: пакет повреждён или подготовлен не выпускающим")
            data = json.loads(body.decode("utf-8"))
            extra = [n for n in names if n not in (MANIFEST, SIGNATURE) and not n.startswith(FILES)]
            if extra:
                raise UpdateError(f"В пакете лишний файл: {extra[0]}")
    except zipfile.BadZipFile as e:
        raise UpdateError("Файл не является архивом zip или повреждён") from e
    except (OSError, ValueError) as e:
        raise UpdateError(f"Пакет не читается: {e}") from e
    if not isinstance(data, dict) or data.get("app") != APP_NAME:
        raise UpdateError("Пакет предназначен не для AzsFront")
    files = data.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_PACKAGE_FILES:
        raise UpdateError("В манифесте нет списка файлов")
    for name in files:
        if not _safe_name(name):
            raise UpdateError(f"Недопустимое имя файла в пакете: {name}")
    if APP_EXE not in files:
        raise UpdateError(f"В пакете нет {APP_EXE}")
    parse_version(data.get("version", ""))
    return Manifest(str(data["version"]).strip(), str(data.get("built", "")), str(data.get("commit", "")),
                    str(data.get("notes", "")), {str(k): str(v) for k, v in files.items()})


def install(root: Path, package: Path | str, public_key: bytes | None = None,
            now: datetime | None = None) -> InstallResult:
    """Установить версию из пакета: проверить подпись и каждый файл, распаковать в `versions\\<версия>`, переключить
    `current.txt`. Прежняя версия остаётся на диске (`previous.txt`) для отката. Ошибка — ничего не меняется."""
    root = Path(root)
    manifest = read_manifest(package, public_key)
    target = version_dir(root, manifest.version)
    if target.exists():
        raise UpdateError(f"Версия {manifest.version} уже установлена")
    staging = root / VERSIONS_DIR / f".tmp-{manifest.version}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(package) as z:
            packed = {n[len(FILES):] for n in z.namelist() if n.startswith(FILES) and not n.endswith("/")}
            if packed != set(manifest.files):
                raise UpdateError("Состав пакета не совпадает с манифестом")
            for name, digest in manifest.files.items():
                data = z.read(FILES + name)
                if _sha256(data) != digest:
                    raise UpdateError(f"Файл повреждён: {name}")
                dest = staging / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        os.replace(staging, target)
    except UpdateError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001 — диск полон, нет прав и т. п.
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError(f"Не удалось распаковать пакет: {e}") from e
    previous = current_version(root)
    if previous is not None and previous != manifest.version:
        write_pointer(root, PREVIOUS, previous)
    write_pointer(root, CURRENT, manifest.version)
    write_pointer(root, PENDING, json.dumps({"version": manifest.version,
                                             "since": (now or datetime.now()).isoformat(timespec="seconds")}))
    prune(root)
    return InstallResult(manifest.version, previous, target)


def prune(root: Path) -> None:
    """Удалить старые версии: остаются текущая, предыдущая и ещё `KEEP_OLD` самых новых из прочих."""
    keep = {v for v in (current_version(root), read_pointer(root, PREVIOUS)) if v}
    others = [v for v in installed_versions(root) if v not in keep]
    for old in others[:max(0, len(others) - KEEP_OLD)]:
        shutil.rmtree(version_dir(root, old), ignore_errors=True)


# ---------- сборка пакета (выпускающий) ----------

def make_package(app_dir: Path, out: Path | str, version: str, secret: bytes, built: str = "", commit: str = "",
                 notes: str = "") -> Path:
    """Собрать подписанный пакет из папки версии (там должен лежать AzsFrontApp.exe)."""
    parse_version(version)
    app_dir = Path(app_dir)
    files: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    for path in sorted(p for p in app_dir.rglob("*") if p.is_file()):
        name = path.relative_to(app_dir).as_posix()
        blobs[name] = path.read_bytes()
        files[name] = _sha256(blobs[name])
    if APP_EXE not in files:
        raise UpdateError(f"В папке {app_dir} нет {APP_EXE}")
    body = json.dumps({"app": APP_NAME, "version": version, "built": built, "commit": commit, "notes": notes,
                       "files": files}, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST, body)
        z.writestr(SIGNATURE, ed25519.sign(secret, body).hex())
        for name, data in blobs.items():
            z.writestr(FILES + name, data)
    return out
