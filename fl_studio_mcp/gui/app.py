"""GUI entry point for the PostFader Setup Wizard and Maintenance Center."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .controller import GuiController
from .i18n import Language, load_language_preference
from .theme import DARK_STYLESHEET


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m fl_studio_mcp.gui",
        description="Launch the PostFader Setup Wizard and Maintenance Center.",
    )
    parser.add_argument(
        "--first-run",
        action="store_true",
        help="Open the guided setup wizard even if PostFader is already configured.",
    )
    parser.add_argument(
        "--lang",
        choices=["pt-BR", "en"],
        default=None,
        help="Override the display language for this session.",
    )
    parser.add_argument(
        "--smoke-exit",
        action="store_true",
        help="Quit automatically shortly after showing the window (for CI smoke tests).",
    )
    return parser


def resolve_install_root() -> Path | None:
    """Return the PostFader Windows installation root when running from it."""

    prefix_parent = Path(sys.prefix).parent
    if (prefix_parent / "install-manifest.json").is_file() or (
        prefix_parent / "assets" / "postfader.ico"
    ).is_file():
        return prefix_parent
    return None


def default_settings_path() -> Path:
    """Return the per-user location for ``gui-settings.json``."""

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "PostFader" / "gui-settings.json"
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "postfader" / "gui-settings.json"


def main(argv: list[str] | None = None) -> int:
    """Parse CLI flags, ensure PySide6 is available, and start the Qt event loop."""

    args = _build_parser().parse_args(argv)

    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "PySide6 is required to launch the PostFader GUI.\n"
            "Install the optional GUI extra with:\n"
            "  pip install 'postfader-fl-studio-mcp[gui]'",
            file=sys.stderr,
        )
        return 1

    install_root = resolve_install_root()
    settings_path = default_settings_path()
    language: Language = (
        args.lang
        if args.lang in ("pt-BR", "en")
        else load_language_preference(settings_path)
    )
    controller = GuiController(install_root=install_root)

    existing_app = QApplication.instance()
    argv0 = sys.argv[0] if sys.argv and sys.argv[0] else "postfader-gui"
    qt_app = (
        existing_app
        if isinstance(existing_app, QApplication)
        else QApplication([argv0])
    )
    qt_app.setApplicationName("PostFader")
    qt_app.setStyleSheet(DARK_STYLESHEET)

    if install_root is not None:
        icon_path = install_root / "assets" / "postfader.ico"
        if icon_path.is_file() and not icon_path.is_symlink():
            qt_app.setWindowIcon(QIcon(os.fspath(icon_path)))

    snapshot = controller.inspect_dashboard()
    if args.first_run or not snapshot.is_configured:
        from .wizard import SetupWizardWindow

        window = SetupWizardWindow(
            controller=controller,
            language=language,
            settings_path=settings_path,
        )
    else:
        from .dashboard import DashboardWindow

        window = DashboardWindow(
            controller=controller,
            language=language,
            settings_path=settings_path,
        )

    window.show()
    if args.smoke_exit:
        QTimer.singleShot(50, qt_app.quit)
    return int(qt_app.exec())
