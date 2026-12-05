"""Снимки окон модуля «Пользователи и права» из демо-режима (окна не показываются на экране).

Запуск: python tools/ui_shots_users.py <папка для PNG>. Демо-конфигурация и база во временной папке,
config.json не читается."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from azsfront.controller import Journal, Station, default_config, runtime  # noqa: E402
from azsfront.ui import theme  # noqa: E402
from azsfront.ui.adminpage import AdminPage  # noqa: E402
from azsfront.ui.logindialog import LoginDialog  # noqa: E402
from azsfront.ui.mainmenu import DEMO_ADMIN, MainMenu, demo_kassa, demo_session, demo_tanks  # noqa: E402
from azsfront.ui.shiftpage import OpenDialog  # noqa: E402
from azsfront.ui.userdialog import UserDialog  # noqa: E402
from azsfront.ui.workstation import Workstation  # noqa: E402
from azsfront.users.session import Session  # noqa: E402


def grab(widget, out: Path, name: str, size: tuple[int, int] | None = None) -> None:
    if size:
        widget.resize(*size)
    widget.setAttribute(Qt.WA_DontShowOnScreen, True)
    widget.show()
    QApplication.processEvents()
    path = out / f"ui_users_{name}.png"
    widget.grab().save(str(path))
    print(path)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("Укажите папку для снимков: python tools/ui_shots_users.py <папка>")
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app, "light", False)
    tmp = Path(tempfile.mkdtemp(prefix="azsfront-shots-"))
    raw = demo_tanks(demo_kassa(default_config(), tmp))
    journal = Journal(tmp / "journal.sqlite3")
    session = demo_session(journal)                       # вошёл «Демо Кассир»
    menu = MainMenu(Station(runtime(raw), journal), raw, journal, tmp / "config.json", demo=True, session=session)
    admin = Session(session.store)                        # отдельная сессия: «Демо Администратор»
    users = {u.full_name: u for u in session.store.active()}
    admin.login_trusted(users[DEMO_ADMIN].id)
    try:
        # 1. окно входа (никто не вошёл)
        login = LoginDialog(menu, Session(session.store))
        login.password.setText("1")
        grab(login, out, "login", (420, 420))
        login.close()
        # 2. главное меню оператора: «Администратор» и «Настройка» серые
        grab(menu, out, "menu_operator", (700, 700))
        # 3. «Администратор → Пользователи» под администратором
        menu.session = admin
        page = AdminPage(menu)
        page.show_main()
        grab(page, out, "admin_users", (1000, 560))
        # 4. карточка пользователя (новый менеджер)
        card = UserDialog(page, admin, None)
        card.full_name.setText("Иванова Мария Петровна")
        grab(card, out, "user_card")
        card.close()
        # 5. журнал пользователей
        page.sections.setCurrentRow(1)
        grab(page, out, "admin_journal", (1000, 560))
        page.close()
        # 6. «Открытие смены»: выбор пользователя и пароль (демо-кассир уже вошёл)
        opening = OpenDialog(menu, session)
        opening.password.setText("1")
        grab(opening, out, "open_shift", (420, 420))
        opening.close()
        # 7. «Управление»: шапка с подписью смены (демо-смену открыл кассир, вошёл администратор)
        ws = Workstation(menu.station, runtime(raw), journal, shift=menu.shift, session=admin)
        grab(ws, out, "workstation_header", (1280, 720))
        ws.close()
    finally:
        menu.gauges.stop()
        if menu.kassa is not None:
            menu.kassa.stop()
        journal.close()


if __name__ == "__main__":
    main()
