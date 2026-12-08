"""ダウンロード待ちの URL の列。Qt に依存しない純粋なデータ構造として持つ。

形式・解像度・保存先は追加した時点の設定を覚えておく。ダウンロード中に設定を変えても、
すでに並べた分は「並べたときに見ていた設定」のまま保存されるようにするため。
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from clipcatch.core.formats import DownloadFormat, VideoQuality

# 空白・改行・カンマなどで区切られた http(s) の URL を拾う。
# 末尾の閉じ括弧や句読点は文章から貼ったときに紛れ込みやすいので落とす。
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'、。，]+", re.IGNORECASE)
_TRAILING = ".,;:!?)]}>」』）"


def extract_urls(text: str) -> list[str]:
    """テキストから http(s) の URL を順番どおりに取り出す。重複は最初の 1 つだけ残す。"""
    seen: set[str] = set()
    urls: list[str] = []
    for match in _URL_IN_TEXT.finditer(text or ""):
        url = match.group(0).rstrip(_TRAILING)
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


class QueueStatus(Enum):
    WAITING = "waiting"
    ACTIVE = "active"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_finished(self) -> bool:
        return self in (QueueStatus.DONE, QueueStatus.FAILED, QueueStatus.CANCELLED)


@dataclass(frozen=True)
class QueueOptions:
    """並べた時点の保存の指定。"""

    format: DownloadFormat
    quality: VideoQuality
    output_directory: Path


@dataclass
class QueueItem:
    id: int
    url: str
    options: QueueOptions
    status: QueueStatus = QueueStatus.WAITING
    title: str | None = None  # 分かっていれば動画のタイトル
    error: str | None = None

    @property
    def display_title(self) -> str:
        return self.title or self.url


class DownloadQueue:
    """ダウンロード待ちの列。同時に動かすのは 1 件だけ。"""

    def __init__(self) -> None:
        self._items: list[QueueItem] = []
        self._ids = itertools.count(1)

    @property
    def items(self) -> list[QueueItem]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def get(self, item_id: int) -> QueueItem | None:
        return next((i for i in self._items if i.id == item_id), None)

    @property
    def active(self) -> QueueItem | None:
        return next((i for i in self._items if i.status is QueueStatus.ACTIVE), None)

    @property
    def waiting(self) -> list[QueueItem]:
        return [i for i in self._items if i.status is QueueStatus.WAITING]

    @property
    def has_finished(self) -> bool:
        return any(i.status.is_finished for i in self._items)

    def add(
        self, urls: list[str], options: QueueOptions, title: str | None = None
    ) -> list[QueueItem]:
        """待ち・実行中に同じ URL があるものは飛ばす。`title` は 1 件だけ足すときに使う。"""
        pending = {i.url for i in self._items if not i.status.is_finished}
        added: list[QueueItem] = []
        for url in urls:
            if url in pending:
                continue
            pending.add(url)
            item = QueueItem(next(self._ids), url, options)
            if title and len(urls) == 1:
                item.title = title
            self._items.append(item)
            added.append(item)
        return added

    def take_next(self) -> QueueItem | None:
        """先頭の待ちを実行中にして返す。実行中があるなら何もしない。"""
        if self.active is not None:
            return None
        waiting = self.waiting
        if not waiting:
            return None
        item = waiting[0]
        item.status = QueueStatus.ACTIVE
        item.error = None
        return item

    def remove(self, item_id: int) -> bool:
        """実行中のものは消せない（先にキャンセルする）。"""
        item = self.get(item_id)
        if item is None or item.status is QueueStatus.ACTIVE:
            return False
        self._items.remove(item)
        return True

    def retry(self, item_id: int) -> bool:
        """失敗・キャンセルしたものを待ちに戻し、列の最後に回す。"""
        item = self.get(item_id)
        if item is None or item.status not in (QueueStatus.FAILED, QueueStatus.CANCELLED):
            return False
        item.status = QueueStatus.WAITING
        item.error = None
        self._items.remove(item)
        self._items.append(item)
        return True

    def clear_finished(self) -> int:
        before = len(self._items)
        self._items = [i for i in self._items if not i.status.is_finished]
        return before - len(self._items)

    def clear_waiting(self) -> int:
        before = len(self._items)
        self._items = [i for i in self._items if i.status is not QueueStatus.WAITING]
        return before - len(self._items)
