"""ダウンロード待ちの列（core）と、それを順に処理するコントローラの動き。"""

from pathlib import Path

import pytest
from PySide6.QtTest import QTest

from clipcatch.core.formats import DownloadFormat, VideoQuality
from clipcatch.core.models import DownloadResult, Phase, TransferProgress
from clipcatch.core.queue import DownloadQueue, QueueOptions, QueueStatus, extract_urls
from clipcatch.core.ytdlp import ProgressEvent

DROPPED = (
    "unable to download video data: ('Connection aborted.', "
    "ConnectionResetError(54, 'Connection reset by peer'))"
)
OPTIONS = QueueOptions(DownloadFormat.MP4, VideoQuality.UNLIMITED, Path("/tmp/out"))


class TestExtractUrls:
    def test_lines_spaces_and_dedupe(self):
        text = (
            "https://a.example/1\n"
            "  https://b.example/2?x=1&y=2 \r\n"
            "\n"
            "メモ https://c.example/3、https://a.example/1\t"
            "http://d.example/4"
        )
        assert extract_urls(text) == [
            "https://a.example/1",
            "https://b.example/2?x=1&y=2",
            "https://c.example/3",
            "http://d.example/4",
        ]

    def test_trailing_punctuation_is_dropped(self):
        assert extract_urls("(see https://a.example/v).") == ["https://a.example/v"]
        assert extract_urls("「https://a.example/v」") == ["https://a.example/v"]

    def test_nothing(self):
        assert extract_urls("") == []
        assert extract_urls("ftp://x.example a.example") == []


class TestDownloadQueue:
    def test_add_skips_pending_duplicates(self):
        q = DownloadQueue()
        assert len(q.add(["https://a", "https://b"], OPTIONS)) == 2
        assert [i.url for i in q.add(["https://a", "https://c"], OPTIONS)] == ["https://c"]
        assert len(q) == 3

    def test_finished_url_can_be_added_again(self):
        q = DownloadQueue()
        (item,) = q.add(["https://a"], OPTIONS)
        item.status = QueueStatus.DONE
        assert len(q.add(["https://a"], OPTIONS)) == 1

    def test_take_next_runs_one_at_a_time(self):
        q = DownloadQueue()
        q.add(["https://a", "https://b"], OPTIONS)
        first = q.take_next()
        assert first.url == "https://a" and first.status is QueueStatus.ACTIVE
        assert q.take_next() is None  # 実行中があるうちは次を出さない
        first.status = QueueStatus.DONE
        assert q.take_next().url == "https://b"

    def test_remove_and_retry(self):
        q = DownloadQueue()
        a, b, c = q.add(["https://a", "https://b", "https://c"], OPTIONS)
        q.take_next()
        assert not q.remove(a.id)  # 実行中は消せない
        assert q.remove(b.id)
        a.status = QueueStatus.FAILED
        a.error = "boom"
        assert q.retry(a.id)
        assert [i.url for i in q.items] == ["https://c", "https://a"]
        assert a.status is QueueStatus.WAITING and a.error is None
        assert not q.retry(c.id)  # 待ちのものは対象外

    def test_clear(self):
        q = DownloadQueue()
        a, _b, _c = q.add(["https://a", "https://b", "https://c"], OPTIONS)
        a.status = QueueStatus.DONE
        assert q.clear_finished() == 1
        assert q.clear_waiting() == 2
        assert len(q) == 0

    def test_title_only_for_single_add(self):
        q = DownloadQueue()
        (item,) = q.add(["https://a"], OPTIONS, title="Clip")
        assert item.display_title == "Clip"
        assert all(i.title is None for i in q.add(["https://b", "https://c"], OPTIONS, "X"))


@pytest.fixture
def controller(qapp, tmp_path):
    """yt-dlp を起動せず、エンジンの合図を手で送って確かめる。"""
    from PySide6.QtCore import QSettings

    from clipcatch.controller import AppController
    from clipcatch.services.settings import Settings
    from clipcatch.services.toolchain import ToolState, ToolStatus

    store = QSettings(str(tmp_path / "queue.ini"), QSettings.Format.IniFormat)
    settings = Settings(store)
    settings.output_directory = tmp_path / "out"
    settings.set_flag("revealWhenDone", False)
    c = AppController(settings)
    c.toolchain.ytdlp = ToolStatus(ToolState.READY, tmp_path / "yt-dlp")
    c.started = []
    c.engine.start = lambda request, _executable: c.started.append(request)
    c.engine.cancel = lambda: c.engine.cancelled.emit()
    c.alerts = []
    c.alert.connect(lambda title, _msg: c.alerts.append(title))
    c.notices = []
    c.notify.connect(lambda title, msg: c.notices.append((title, msg)))
    return c


def finish(c, title="Clip"):
    c.engine.finished.emit([DownloadResult(title=title)])


class TestControllerQueue:
    def test_single_url_works_as_before(self, controller):
        c = controller
        c.set_url("https://a.example/v")
        c.start_download()
        assert [r.url for r in c.started] == ["https://a.example/v"]
        assert c.url_text == ""  # 列に移したので入力欄は空く
        assert c.phase is Phase.PREPARING
        assert c.queue_position is None
        finish(c, "A")
        assert c.phase is Phase.FINISHED
        assert c.status_text == "Done"
        assert c.notices == [("Download complete", "A")]
        assert c.queue.items[0].status is QueueStatus.DONE
        assert c.queue.items[0].title == "A"

    def test_pasted_urls_download_in_order(self, controller):
        c = controller
        assert c.add_urls("https://a.example/1\nhttps://b.example/2\nhttps://c.example/3") == 3
        assert not c.started  # 足しただけでは始めない
        assert c.can_start_download
        c.start_download()
        assert c.queue_position == (1, 3)
        finish(c)
        assert c.queue_position == (2, 3)
        finish(c)
        finish(c)
        assert [r.url for r in c.started] == [
            "https://a.example/1",
            "https://b.example/2",
            "https://c.example/3",
        ]
        assert c.phase is Phase.FINISHED
        assert c.status_text == "All 3 done"
        assert c.notices == [("Download complete", "3 items")]

    def test_add_while_downloading_runs_next(self, controller):
        c = controller
        c.set_url("https://a.example/1")
        c.start_download()
        c.set_url("https://b.example/2")
        assert c.can_enqueue and not c.can_start_download
        c.start_download()  # ダウンロード中は列に足すだけ
        assert len(c.started) == 1
        assert c.url_text == ""
        assert c.queue_position == (1, 2)
        finish(c)
        assert [r.url for r in c.started][-1] == "https://b.example/2"
        assert c.phase is Phase.PREPARING
        finish(c)
        assert c.phase is Phase.FINISHED

    def test_settings_are_snapshotted_when_added(self, controller):
        c = controller
        c.set_url("https://a.example/1")
        c.start_download()
        c.settings.format = DownloadFormat.MP3
        c.add_urls("https://b.example/2")
        finish(c)
        assert [r.format for r in c.started] == [DownloadFormat.MP4, DownloadFormat.MP3]

    def test_failure_continues_and_is_summarised(self, controller):
        c = controller
        c.add_urls("https://a.example/1 https://b.example/2")
        c.start_download()
        c.engine.failed.emit("Video unavailable")
        assert len(c.started) == 2  # 失敗しても次へ進む
        finish(c)
        assert c.phase is Phase.FAILED
        assert c.status_text == "1 of 2 failed"
        first = c.queue.items[0]
        assert first.status is QueueStatus.FAILED and first.error == "Video unavailable"
        assert c.notices == [("Some downloads failed", "1 done, 1 failed")]

    def test_single_failure_keeps_old_message(self, controller):
        c = controller
        c.set_url("https://a.example/1")
        c.start_download()
        c.engine.failed.emit("Video unavailable")
        assert c.status_text == "Error"
        assert c.notices == [("Download failed", "Video unavailable")]

    def test_cancel_stops_chain_and_resume(self, controller):
        c = controller
        c.add_urls("https://a.example/1\nhttps://b.example/2")
        c.start_download()
        c.cancel_download()
        assert c.phase is Phase.CANCELLED
        assert len(c.started) == 1
        assert [i.status for i in c.queue.items] == [QueueStatus.CANCELLED, QueueStatus.WAITING]
        assert c.can_start_download  # 待ちが残っているので再開できる
        c.start_download()
        assert c.started[-1].url == "https://b.example/2"

    def test_retry(self, controller):
        c = controller
        c.set_url("https://a.example/1")
        c.start_download()
        c.engine.failed.emit("boom")
        item = c.queue.items[0]
        c.retry_queue_item(item.id)  # 待機中なのですぐ始まる
        assert c.started[-1].url == "https://a.example/1"
        assert item.status is QueueStatus.ACTIVE

    def test_dropped_connection_retries_same_item(self, controller, wait_for):
        c = controller
        c.retry_delays_ms = (0, 0, 0)
        c.add_urls("https://a.example/1 https://b.example/2")
        c.start_download()
        c.engine.failed.emit(DROPPED)
        first = c.queue.items[0]
        assert c.phase.is_busy and first.status is QueueStatus.ACTIVE  # 失敗扱いにしない
        wait_for(lambda: len(c.started) == 2)
        finish(c, "A")
        finish(c, "B")
        # 順番は変わらず、件数にも失敗にも数えない
        assert [r.url for r in c.started] == [
            "https://a.example/1",
            "https://a.example/1",
            "https://b.example/2",
        ]
        assert [i.url for i in c.queue.items] == ["https://a.example/1", "https://b.example/2"]
        assert c.status_text == "All 2 done"
        assert c.notices == [("Download complete", "2 items")]

    def test_dropped_connection_gives_up_and_moves_on(self, controller, wait_for):
        c = controller
        c.retry_delays_ms = (0, 0)
        c.add_urls("https://a.example/1 https://b.example/2")
        c.start_download()
        for attempt in (2, 3):
            c.engine.failed.emit(DROPPED)
            wait_for(lambda n=attempt: len(c.started) == n)
        c.engine.failed.emit(DROPPED)
        assert c.queue.items[0].status is QueueStatus.FAILED
        assert c.started[-1].url == "https://b.example/2"
        c.engine.failed.emit(DROPPED)  # 回数は 1 件ごとに数え直す
        wait_for(lambda: len(c.started) == 5)
        finish(c)
        assert c.status_text == "1 of 2 failed"

    def test_keeps_retrying_while_progressing(self, controller, wait_for):
        c = controller
        c.retry_delays_ms = (0, 0)
        c.add_urls("https://a.example/1")
        c.start_download()

        def drop_at(megabytes):
            progress = TransferProgress(file_name="v.mp4", downloaded_bytes=megabytes * 1024**2)
            c.engine.progress.emit(ProgressEvent(progress))
            started = len(c.started)
            c.engine.failed.emit(DROPPED)
            if c.phase.is_busy:
                wait_for(lambda: len(c.started) == started + 1)

        for megabytes in range(10, 70, 10):  # 上限の 2 回を超えても、進んでいれば続ける
            drop_at(megabytes)
            assert c.phase.is_busy
        drop_at(30)  # 取り直しで同じ所までしか届かないのは、進んだうちに入れない
        drop_at(60)
        assert not c.phase.is_busy
        assert c.queue.items[0].status is QueueStatus.FAILED

    def test_cancel_while_waiting_to_retry(self, controller, qapp):
        c = controller
        # 待っている間は yt-dlp が動いていないので、本物の cancel は何も知らせない
        c.engine.cancel = lambda: None
        c.retry_delays_ms = (20,)
        c.add_urls("https://a.example/1 https://b.example/2")
        c.start_download()
        c.engine.failed.emit(DROPPED)
        c.cancel_download()
        assert c.phase is Phase.CANCELLED
        assert [i.status for i in c.queue.items] == [QueueStatus.CANCELLED, QueueStatus.WAITING]
        QTest.qWait(60)
        assert len(c.started) == 1  # あとから勝手に再開しない

    def test_duplicates_and_invalid_input(self, controller):
        c = controller
        assert c.add_urls("https://a.example/1") == 1
        assert c.add_urls("https://a.example/1") == 0
        assert c.add_urls("no urls here") == 0
        assert c.alerts == ["Check the URL"]

    def test_field_with_several_urls(self, controller):
        c = controller
        c.set_url("https://a.example/1 https://b.example/2")
        assert c.field_urls == ["https://a.example/1", "https://b.example/2"]
        assert not c.is_loading_metadata  # 複数のときはプレビューしない
        c.start_download()
        assert len(c.queue) == 2 and len(c.started) == 1

    def test_queue_signal(self, controller):
        c = controller
        seen = []
        c.queue_changed.connect(lambda: seen.append(True))
        c.add_urls("https://a.example/1")
        c.remove_from_queue(c.queue.items[0].id)
        assert len(seen) == 2 and len(c.queue) == 0

    def test_invalid_field_blocks_start_even_with_waiting(self, controller):
        c = controller
        c.add_urls("https://a.example/1")
        c.set_url("not a url")
        assert not c.can_start_download
        c.set_url("")
        assert c.can_start_download
