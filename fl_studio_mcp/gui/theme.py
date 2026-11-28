"""Dark studio PySide6 stylesheet aligned to the PostFader brand palette."""

from __future__ import annotations


COLOR_BG_PRIMARY = "#0d1117"
COLOR_BG_SURFACE = "#161b22"
COLOR_BG_ELEVATED = "#1f2633"
COLOR_BORDER = "#30363d"
COLOR_ACCENT_ORANGE = "#ffa53a"
COLOR_ACCENT_RED = "#ff5c6c"
COLOR_STATUS_GREEN = "#2fd17a"
COLOR_STATUS_YELLOW = "#ffd23f"
COLOR_TEXT_MUTED = "#9aa4b2"
COLOR_TEXT_PRIMARY = "#f4f6f9"

DARK_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #0d1117;
    color: #f4f6f9;
    font-family: "Segoe UI", "Inter", "Noto Sans", sans-serif;
    font-size: 13px;
}

QFrame[card="true"] {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 10px;
}

QFrame[banner="error"] {
    background-color: #1f2633;
    border: 1px solid #ff5c6c;
    border-radius: 8px;
}

QFrame[banner="warning"] {
    background-color: #1f2633;
    border: 1px solid #ffd23f;
    border-radius: 8px;
}

QFrame[banner="success"] {
    background-color: #1f2633;
    border: 1px solid #2fd17a;
    border-radius: 8px;
}

QLabel {
    background-color: transparent;
    color: #f4f6f9;
}

QLabel[role="title"] {
    font-size: 20px;
    font-weight: 700;
    color: #f4f6f9;
}

QLabel[role="heading"] {
    font-size: 15px;
    font-weight: 600;
    color: #f4f6f9;
}

QLabel[role="muted"] {
    color: #9aa4b2;
    font-size: 12px;
}

QLabel[pill="ok"] {
    background-color: #1f2633;
    border: 1px solid #2fd17a;
    border-radius: 10px;
    color: #2fd17a;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
}

QLabel[pill="warn"] {
    background-color: #1f2633;
    border: 1px solid #ffd23f;
    border-radius: 10px;
    color: #ffd23f;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
}

QLabel[pill="error"] {
    background-color: #1f2633;
    border: 1px solid #ff5c6c;
    border-radius: 10px;
    color: #ff5c6c;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
}

QLabel[pill="accent"] {
    background-color: #1f2633;
    border: 1px solid #ffa53a;
    border-radius: 10px;
    color: #ffa53a;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
}

QLabel[pill="neutral"] {
    background-color: #1f2633;
    border: 1px solid #30363d;
    border-radius: 10px;
    color: #9aa4b2;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 9px;
}

QPushButton {
    background-color: #1f2633;
    border: 1px solid #30363d;
    border-radius: 7px;
    color: #f4f6f9;
    font-weight: 600;
    padding: 7px 14px;
    min-height: 18px;
}

QPushButton:hover {
    background-color: #262f40;
    border-color: #9aa4b2;
}

QPushButton:pressed {
    background-color: #161b22;
}

QPushButton:disabled {
    background-color: #161b22;
    border-color: #30363d;
    color: #9aa4b2;
}

QPushButton[primary="true"] {
    background-color: #ffa53a;
    border: 1px solid #ffa53a;
    color: #0d1117;
}

QPushButton[primary="true"]:hover {
    background-color: #ffb85c;
    border-color: #ffb85c;
}

QPushButton[primary="true"]:disabled {
    background-color: #30363d;
    border-color: #30363d;
    color: #9aa4b2;
}

QPushButton[danger="true"] {
    background-color: #1f2633;
    border: 1px solid #ff5c6c;
    color: #ff5c6c;
}

QPushButton[danger="true"]:hover {
    background-color: #ff5c6c;
    color: #0d1117;
}

QLineEdit, QComboBox, QPlainTextEdit, QTextEdit {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 6px;
    color: #f4f6f9;
    padding: 6px 10px;
    selection-background-color: #ffa53a;
    selection-color: #0d1117;
}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border-color: #ffa53a;
}

QComboBox QAbstractItemView {
    background-color: #161b22;
    border: 1px solid #30363d;
    color: #f4f6f9;
    selection-background-color: #1f2633;
    selection-color: #ffa53a;
}

QCheckBox {
    color: #f4f6f9;
    spacing: 8px;
}

QCheckBox::indicator {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 4px;
    width: 16px;
    height: 16px;
}

QCheckBox::indicator:checked {
    background-color: #ffa53a;
    border-color: #ffa53a;
}

QProgressBar {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 5px;
    text-align: center;
    color: #f4f6f9;
    height: 10px;
}

QProgressBar::chunk {
    background-color: #2fd17a;
    border-radius: 4px;
}

QScrollArea {
    border: none;
    background-color: transparent;
}

QScrollBar:vertical {
    background-color: #0d1117;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background-color: #30363d;
    border-radius: 5px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background-color: #9aa4b2;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
""".strip()
