"""ダウンロードキューの表示と行ごとの操作。"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from clipcatch.controller import AppController
from clipcatch.core.i18n import tr
from clipcatch.core.queue import QueueItem, QueueStatus
from clipcatch.ui import theme
from clipcatch.ui.widgets import Card, ElidedLabel, IconLabel, label, section_header

_STATUS_ICONS = {
    QueueStatus.WAITING: ("ellipsis.circle", "secondary"),
    QueueStatus.ACTIVE: ("arrow.down.circle.fill", "accent"),
    QueueStatus.DONE: ("checkmark.circle.fill", "green"),
    QueueStatus.FAILED: ("exclamationmark.triangle.fill", "red"),
    QueueStatus.CANCELLED: ("minus.circle.fill", "orange"),
}


class QueuePanel(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.heading = section_header("")
        self.clear_finished = QPushButton(tr("完了を消去", "Clear Finished"))
        self.clear_finished.setObjectName("plain")
        self.clear_finished.clicked.connect(controller.clear_finished_queue)
        self.clear_waiting = QPushButton(tr("待ちを消去", "Clear Waiting"))
        self.clear_waiting.setObjectName("plain")
        self.clear_waiting.clicked.connect(controller.clear_waiting_queue)

        header = QHBoxLayout()
        header.addWidget(self.heading, 1)
        header.addWidget(self.clear_finished)
        header.addWidget(self.clear_waiting)

        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # カードの角丸の外側にスクロール領域の地の色が出ないよう、背景を透明にする
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(header)
        layout.addWidget(self.scroll)

        controller.queue_changed.connect(self.refresh)
        theme.notifier().changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        queue = self.controller.queue
        items = queue.items
        self.setVisible(bool(items))
        self.heading.setText(tr(f"キュー ({len(items)})", f"Queue ({len(items)})"))
        self.clear_finished.setVisible(queue.has_finished)
        self.clear_waiting.setVisible(bool(queue.waiting))

        scrollbar = self.scroll.verticalScrollBar()
        position = scrollbar.value()
        previous = self.scroll.takeWidget()
        if previous is not None:
            previous.hide()
            previous.deleteLater()
        card = Card()
        for item in items:
            card.add_row(self._make_row(item), padding=(10, 4))
        self.scroll.setWidget(card)
        # 件数が多くても、下にある保存形式を操作できる高さに収める。
        self.scroll.setFixedHeight(min(card.sizeHint().height(), 168))
        scrollbar.setValue(position)

    def _make_row(self, item: QueueItem) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        icon = IconLabel(*_STATUS_ICONS[item.status])
        status_text = {
            QueueStatus.WAITING: tr("待機中", "Waiting"),
            QueueStatus.ACTIVE: tr("ダウンロード中", "Downloading"),
            QueueStatus.DONE: tr("完了", "Done"),
            QueueStatus.FAILED: tr("失敗", "Failed"),
            QueueStatus.CANCELLED: tr("キャンセル済み", "Cancelled"),
        }[item.status]
        icon.setToolTip(status_text)
        icon.setAccessibleName(status_text)
        layout.addWidget(icon)
        title = ElidedLabel(item.display_title)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setToolTip(item.display_title)
        layout.addWidget(title, 1)
        caption = label(item.options.format.title, "caption")
        if item.status is QueueStatus.FAILED and item.error:
            caption.setToolTip(item.error)
        layout.addWidget(caption)
        if item.status in (QueueStatus.FAILED, QueueStatus.CANCELLED):
            retry = self._row_button("arrow.clockwise", "secondary", tr("再試行", "Retry"))
            retry.clicked.connect(partial(self.controller.retry_queue_item, item.id))
            layout.addWidget(retry)
        remove = self._row_button(
            "xmark.circle.fill", "tertiary", tr("キューから削除", "Remove from Queue")
        )
        if item.status is not QueueStatus.ACTIVE:
            remove.clicked.connect(partial(self.controller.remove_from_queue, item.id))
            layout.addWidget(remove)
        else:
            # 実行中は消せないのでボタンは出さないが、行の高さと右端の位置はほかの行と揃える
            spacer = QWidget()
            spacer.setFixedSize(remove.sizeHint())
            remove.deleteLater()
            layout.addWidget(spacer)
        return row

    @staticmethod
    def _row_button(icon: str, color: str, text: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("plain")
        button.setToolTip(text)
        button.setAccessibleName(text)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setIcon(theme.icon(icon, getattr(theme.current(), color), 14))
        button.setIconSize(theme.icon_size(14))
        return button
