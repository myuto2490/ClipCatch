"""画面を実際に組み立てて、状態の変化で壊れないことを確かめる（オフスクリーン）。"""

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QGuiApplication, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QToolButton

from clipcatch.core.formats import DownloadFormat
from clipcatch.core.models import Phase, TransferProgress
from clipcatch.core.queue import QueueStatus
from clipcatch.ui.widgets import ElidedLabel

URLS = ["https://a.example/1", "https://b.example/2"]


@pytest.fixture
def window(qapp, tmp_path):
    from PySide6.QtCore import QSettings

    from clipcatch.controller import AppController
    from clipcatch.services.settings import Settings
    from clipcatch.ui import theme
    from clipcatch.ui.main_window import MainWindow

    theme.apply(qapp, dark=False)
    store = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    controller = AppController(Settings(store))
    win = MainWindow(controller)
    win.show()
    yield win
    controller.phase = Phase.IDLE
    win.close()


def test_url_round_trip(window):
    c = window.controller
    window.url_field.setText("https://example.com/watch?v=1")
    assert c.url_text == "https://example.com/watch?v=1"
    assert not window.url_hint.isVisible()
    window.url_field.setText("not a url")
    assert window.url_hint.isVisible()
    c.clear_url()
    assert window.url_field.text() == ""


def test_format_selection_updates_settings(window):
    window.format_control.set_current_index(2, animate=False)
    assert window.settings.format is DownloadFormat.MP3
    assert not window.quality.isEnabled()  # 音声のみは解像度を選べない


def test_download_states_render(window):
    c = window.controller
    bar = window.action_bar
    c.phase = Phase.DOWNLOADING
    c.progress = TransferProgress(fraction=0.5, downloaded_bytes=5, total_bytes=10)
    c.status_text = "clip.mp4"
    c.changed.emit()
    assert bar.cancel.isVisible()
    assert "50.0%" in bar.status.full_text()
    assert window.format_control.isEnabled()
    assert window.quality.isEnabled()

    for phase in (Phase.FINISHED, Phase.FAILED, Phase.CANCELLED):
        c.phase = phase
        c.changed.emit()
        assert not bar.cancel.isVisible()
        assert bar.symbol.isVisible()


def test_start_disabled_until_ytdlp_ready(window):
    window.url_field.setText("https://example.com/v")
    assert not window.action_bar.start.isEnabled()


def test_queue_panel_rows_and_clear_actions(window):
    c = window.controller
    panel = window.queue_panel
    assert not panel.isVisible()

    c.add_urls("\n".join(URLS))
    assert panel.isVisible()
    assert panel.heading.text() == "Queue (2)"
    assert panel.clear_waiting.isVisible()
    assert not panel.clear_finished.isVisible()
    card = panel.scroll.widget()
    assert [title.full_text() for title in card.findChildren(ElidedLabel)] == URLS
    first, second = c.queue.items
    assert first.options.format.title in [label.text() for label in card.findChildren(QLabel)]
    remove, _ = card.findChildren(QToolButton)
    remove.click()
    assert c.queue.items == [second]

    c.add_urls(URLS[0])
    second.status = QueueStatus.DONE
    c.queue_changed.emit()
    assert panel.clear_finished.isVisible()
    panel.clear_finished.click()
    assert [item.url for item in c.queue.items] == [URLS[0]]
    assert not panel.clear_finished.isVisible()
    panel.clear_waiting.click()
    assert not panel.isVisible()


def test_queue_panel_failed_and_active_rows(window):
    c = window.controller
    c.add_urls("\n".join(URLS))
    active = c.queue.take_next()
    failed = c.queue.items[1]
    failed.status = QueueStatus.FAILED
    failed.error = "Download failed"
    c.phase = Phase.DOWNLOADING
    c.queue_changed.emit()

    card = window.queue_panel.scroll.widget()
    assert failed.error in [label.toolTip() for label in card.findChildren(QLabel)]
    retry, remove = card.findChildren(QToolButton)
    assert retry.toolTip() == "Retry"
    assert remove.toolTip() == "Remove from Queue"
    retry.click()
    assert c.queue.active == active
    assert c.queue.waiting == [failed]


def test_busy_action_bar_adds_to_queue(window, monkeypatch):
    c = window.controller
    bar = window.action_bar
    assert bar.start.text() == "Download"
    c.phase = Phase.DOWNLOADING
    c.playlist_position = (2, 4)
    monkeypatch.setattr(type(c), "queue_position", property(lambda self: (1, 3)))
    c.changed.emit()
    assert bar.status.full_text().startswith("[1/3]  [2/4]")
    assert bar.start.text() == "Add to Queue"
    assert not bar.start.isEnabled()
    assert "add more URLs" in window.url_hint.text()

    window.url_field.setText(" ".join(URLS))
    assert bar.start.isEnabled()
    assert window.act_start.isEnabled()
    assert window.url_hint.text() == "2 URLs will be added to the queue."
    bar.start.click()
    assert [item.url for item in c.queue.items] == URLS
    assert not bar.start.isEnabled()
    assert not window.act_start.isEnabled()


@pytest.mark.parametrize("use_menu", [False, True])
def test_url_field_multi_paste(window, use_menu):
    c = window.controller
    field = window.url_field
    clipboard = QGuiApplication.clipboard()

    def paste():
        if use_menu:
            menu = field.createStandardContextMenu()
            next(
                action for action in menu.actions() if action.objectName() == "edit-paste"
            ).trigger()
            menu.deleteLater()
        else:
            QTest.keySequence(field, QKeySequence(QKeySequence.StandardKey.Paste))

    clipboard.setText("https://example.com/original")
    paste()
    assert field.text() == "https://example.com/original"

    clipboard.setText("\n".join(URLS))
    field.selectAll()
    paste()
    assert field.text() == "https://example.com/original"
    assert [item.url for item in c.queue.items] == URLS


@pytest.mark.parametrize("use_mime_urls", [False, True])
@pytest.mark.parametrize("busy, urls", [(False, URLS[:1]), (True, URLS[:1]), (False, URLS)])
def test_url_drop(window, use_mime_urls, busy, urls):
    c = window.controller
    if busy:
        c.phase = Phase.DOWNLOADING
        c.changed.emit()
    mime = QMimeData()
    if use_mime_urls:
        mime.setUrls([QUrl.fromLocalFile("/example.txt"), *(QUrl(url) for url in urls)])
    else:
        mime.setText("\n".join(urls))
    drag_args = (
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    drag = QDragEnterEvent(QPointF(), *drag_args)
    window.dragEnterEvent(drag)
    assert drag.isAccepted()
    drop = QDropEvent(QPointF(), *drag_args)
    window.dropEvent(drop)
    assert drop.isAccepted()
    if busy or len(urls) > 1:
        assert c.url_text == ""
        assert [item.url for item in c.queue.items] == urls
    else:
        assert c.url_text == urls[0]
        assert not c.queue.items


def test_log_panel(window):
    from clipcatch.core.models import LogLevel

    c = window.controller
    c.append_log("hello", LogLevel.ERROR)
    panel = window.log_panel
    assert panel.count.text() == str(len(c.log))
    panel.set_expanded(True)
    assert "hello" in panel.view.toPlainText()
    c.clear_log()
    assert panel.view.toPlainText() == ""


def test_theme_switch_keeps_working(qapp, window):
    from clipcatch.ui import theme

    theme.apply(qapp, dark=True)
    assert theme.current().dark
    theme.apply(qapp, dark=False)
    assert not theme.current().dark


def test_settings_and_about_open(window):
    from clipcatch.ui.about_dialog import AboutDialog
    from clipcatch.ui.settings_window import SettingsWindow

    settings = SettingsWindow(window.controller, window)
    settings.show()
    settings.close()
    about = AboutDialog(window)
    about.show()
    about.close()


def test_every_icon_renders(qapp):
    from clipcatch.ui import theme

    for name in theme._ICONS:
        assert not theme.pixmap(name, "#000000", 16).isNull(), name
