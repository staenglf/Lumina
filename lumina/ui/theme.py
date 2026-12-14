"""Dark theme: palette + stylesheet. Colors are defined once here."""

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

BG0 = "#111214"      # window / deepest
BG1 = "#18191c"      # panels
BG2 = "#202226"      # controls
BG3 = "#2a2d32"      # hover
BG4 = "#34383f"      # pressed / borders strong
BORDER = "#2c2f35"
TEXT = "#d5d8dd"
TEXT_DIM = "#868c96"
TEXT_FAINT = "#5b616b"
ACCENT = "#22b8cf"
ACCENT_DIM = "#18808f"
WARN = "#f0a030"
DANGER = "#e5484d"

STYLE = f"""
* {{ outline: 0; }}
QWidget {{ background: {BG1}; color: {TEXT}; font-size: 9pt; }}
QMainWindow, QMainWindow::separator {{ background: {BG0}; }}
QMainWindow::separator {{ width: 3px; height: 3px; }}
QMainWindow::separator:hover {{ background: {ACCENT_DIM}; }}
QToolTip {{ background: {BG3}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}

QDockWidget {{ color: {TEXT_DIM}; titlebar-close-icon: none; }}
QDockWidget::title {{ background: {BG0}; padding: 5px 8px; text-transform: uppercase; }}
QDockWidget > QWidget {{ border-top: 1px solid {BORDER}; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {BORDER}; }}
QTabBar {{ background: {BG0}; }}
QTabBar::tab {{ background: {BG0}; color: {TEXT_DIM}; padding: 6px 14px; border: none;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; background: {BG1}; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}

QMenuBar {{ background: {BG0}; }}
QMenuBar::item {{ padding: 4px 10px; background: transparent; }}
QMenuBar::item:selected {{ background: {BG3}; }}
QMenu {{ background: {BG2}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 24px 5px 12px; }}
QMenu::item:selected {{ background: {ACCENT_DIM}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}

QPushButton, QToolButton {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 3px;
                            padding: 4px 10px; color: {TEXT}; }}
QToolButton {{ padding: 3px; }}
QPushButton:hover, QToolButton:hover {{ background: {BG3}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {BG4}; }}
QPushButton:checked, QToolButton:checked {{ background: {ACCENT_DIM}; border-color: {ACCENT}; color: white; }}
QPushButton:disabled, QToolButton:disabled {{ color: {TEXT_FAINT}; }}
QPushButton#primary {{ background: {ACCENT_DIM}; border-color: {ACCENT}; color: white; }}
QPushButton#primary:hover {{ background: {ACCENT}; }}
QToolButton::menu-indicator {{ image: none; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {BG0}; border: 1px solid {BORDER};
    border-radius: 3px; padding: 3px 6px; selection-background-color: {ACCENT_DIM}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT_DIM}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox::down-arrow {{ image: url(@ARROW@); width: 8px; height: 8px; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}
QSpinBox {{ padding-right: 6px; }}
QComboBox QAbstractItemView {{ background: {BG2}; border: 1px solid {BORDER};
    selection-background-color: {ACCENT_DIM}; }}

QCheckBox {{ spacing: 6px; background: transparent; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid {BG4}; border-radius: 2px; background: {BG0}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {BG1}; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: {BG1}; height: 10px; margin: 0; }}
QScrollBar::handle {{ background: {BG4}; border-radius: 4px; min-height: 24px; min-width: 24px; margin: 2px; }}
QScrollBar::handle:hover {{ background: #4a4f58; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QListView, QListWidget, QTreeView {{ background: {BG0}; border: none; }}
QListWidget::item {{ padding: 4px 6px; }}
QListView::item:selected, QListWidget::item:selected {{ background: {ACCENT_DIM}; color: white; }}
QListWidget::item:hover {{ background: {BG2}; }}

QStatusBar {{ background: {BG0}; color: {TEXT_DIM}; }}
QStatusBar::item {{ border: none; }}
QLabel {{ background: transparent; }}
QLabel#dim {{ color: {TEXT_DIM}; }}
QLabel#section {{ color: {TEXT_DIM}; font-size: 8pt; font-weight: 600; letter-spacing: 1px; }}
QLabel#title {{ font-size: 10pt; font-weight: 600; }}
QSplitter::handle {{ background: {BG0}; }}
QFrame#card {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 4px; }}
QFrame#strip {{ background: {BG2}; border: 1px solid {BORDER}; border-radius: 3px; }}
QFrame#strip[selected="true"] {{ border: 1px solid {ACCENT}; background: #1f2a2d; }}
QFrame#toolbar {{ background: {BG1}; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle(QStyleFactory.create("Fusion"))
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG1))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Base, QColor(BG0))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(BG2))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(BG2))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT_DIM))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("white"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(BG3))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_FAINT))
    app.setPalette(pal)
    font = QFont("Segoe UI", 9)
    app.setFont(font)
    app.setStyleSheet(STYLE.replace("@ARROW@", _arrow_image()))


def _arrow_image() -> str:
    """Stylesheets need image files; render the combo box arrow once into the user data folder."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QPainter, QPixmap, QPolygonF

    from lumina.core.paths import user_data_dir

    path = user_data_dir() / "ui_arrow_down.png"
    pm = QPixmap(16, 16)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(TEXT_DIM))
    p.drawPolygon(QPolygonF([QPointF(2, 5), QPointF(14, 5), QPointF(8, 12)]))
    p.end()
    pm.save(str(path))
    return path.as_posix()
