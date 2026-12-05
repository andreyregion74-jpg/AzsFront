"""Ключи подписи обновлений (Ed25519).

    python tools/release_keys.py gen    создать пару: закрытый ключ — в папку выпускающего (вне репозитория),
                                        открытый — в azsfront/release_key.py (его коммитят и собирают в программу)
    python tools/release_keys.py show   показать открытый ключ

Закрытый ключ (файл release.key) нельзя терять и нельзя показывать: им подписываются все обновления. Потерян —
обновить уже поставленные программы будет нечем (придётся переустановить с новым открытым ключом)."""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from azsfront import ed25519  # noqa: E402

DEFAULT_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".azsfront-release"
KEY_FILE = "release.key"
PUBLIC_FILE = ROOT / "azsfront" / "release_key.py"
TEMPLATE = '''"""Открытый ключ проверки обновлений (Ed25519, hex). Создаётся командой `python tools/release_keys.py gen`; закрытый
ключ лежит только у выпускающего (вне репозитория). Пусто — обновление из файла недоступно."""

PUBLIC_KEY_HEX = "{key}"
'''


def load_secret(folder: Path = DEFAULT_DIR) -> bytes | None:
    try:
        return bytes.fromhex((folder / KEY_FILE).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def generate(folder: Path = DEFAULT_DIR, public_file: Path = PUBLIC_FILE) -> str:
    """Создать пару ключей. Закрытый ключ уже есть — не перезаписывается (ошибка), чтобы не потерять его."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / KEY_FILE
    if path.exists():
        raise SystemExit(f"Закрытый ключ уже есть: {path}. Удалите его вручную, если действительно нужен новый.")
    seed = secrets.token_bytes(32)
    path.write_text(seed.hex(), encoding="ascii")
    public = ed25519.public_key(seed).hex()
    public_file.write_text(TEMPLATE.format(key=public), encoding="utf-8")
    return public


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command == "gen":
        public = generate()
        print(f"Закрытый ключ: {DEFAULT_DIR / KEY_FILE}  (СДЕЛАЙТЕ КОПИЮ И НЕ ПОКАЗЫВАЙТЕ)")
        print(f"Открытый ключ записан в {PUBLIC_FILE}: {public}")
        return 0
    if command == "show":
        seed = load_secret()
        if seed is None:
            print("Закрытого ключа нет — выполните: python tools/release_keys.py gen")
            return 1
        print(ed25519.public_key(seed).hex())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
