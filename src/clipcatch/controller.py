"""画面全体の状態と操作をまとめる。ビューはここだけを見る。"""

from __future__ import annotations

from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from clipcatch import APP_NAME, __version__
from clipcatch.core import formatters, ytdlp
from clipcatch.core.i18n import tr
from clipcatch.core.integrity import IntegrityReport
from clipcatch.core.models import (
    DownloadResult,
    LogEntry,
    LogLevel,
    MediaInfo,
    Phase,
    TransferProgress,
)
from clipcatch.core.queue import DownloadQueue, QueueItem, QueueOptions, QueueStatus, extract_urls
from clipcatch.services import system, updates
from clipcatch.services.engine import DownloadEngine
from clipcatch.services.inspection import fetch_metadata, inspect_file
from clipcatch.services.process import ProcessTask
from clipcatch.services.settings import Settings
from clipcatch.services.toolchain import Toolchain

LOG_LIMIT = 500
METADATA_DELAY_MS = 600
# 通信が切れたときに、同じ 1 件をやり直すまでの待ち時間。要素の数がやり直す回数になる。
RETRY_DELAYS_MS = (3_000, 10_000, 30_000)
# 前に数え直したときからこれだけ先へ進んでいれば、やり直しの回数を最初から数え直す。
RETRY_PROGRESS_BYTES = 1024 * 1024


class AppController(QObject):
    changed = Signal()  # 画面の状態が変わった
    metadata_changed = Signal()
    queue_changed = Signal()  # ダウンロード待ちの列が変わった
    log_appended = Signal(object)  # LogEntry
    log_cleared = Signal()
    alert = Signal(str, str)  # (title, message)
    notify = Signal(str, str)  # (title, message) 背面にいるときの完了通知
    app_update_available = Signal(object)  # updates.AppRelease

    def __init__(self, settings: Settings | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings or Settings(parent=self)
        self.toolchain = Toolchain(self)
        self.toolchain.log.connect(self.append_log)
        self.toolchain.changed.connect(self._on_toolchain_changed)

        self.url_text = ""
        self.phase = Phase.IDLE
        self.progress = TransferProgress()
        self.status_text = tr("待機中", "Ready")
        self.media_info: MediaInfo | None = None
        self.is_loading_metadata = False
        self.metadata_error: str | None = None
        self.last_saved_file: Path | None = None
        self.playlist_position: tuple[int, int] | None = None
        self.log: deque[LogEntry] = deque(maxlen=LOG_LIMIT)
        self._last_auto_pasted: str | None = None
        self._metadata_task: ProcessTask | None = None
        self.queue = DownloadQueue()
        self._current: QueueItem | None = None
        self._stop_after_current = False
        # 1 回の「ダウンロード」で続けて処理した件数（完了の知らせとステータスに使う）
        self._run_started = 0
        self._run_failed = 0
        self._run_titles: list[str] = []
        self._run_last_error: str | None = None

        self.retry_delays_ms: tuple[int, ...] = RETRY_DELAYS_MS
        self._auto_retries = 0  # 今の 1 件を、先へ進めないまま自動でやり直した回数
        self._furthest: dict[str | None, int] = {}  # 今の 1 件で、ファイルごとに届いた最大の位置
        self._retry_base = 0  # 最後に回数を数え直したときの `_furthest` の合計
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._launch_current)

        self._metadata_timer = QTimer(self)
        self._metadata_timer.setSingleShot(True)
        self._metadata_timer.setInterval(METADATA_DELAY_MS)
        self._metadata_timer.timeout.connect(self._fetch_metadata)

        self.engine = DownloadEngine(self)
        self.engine.progress.connect(self._on_progress)
        self.engine.stage.connect(self._on_stage)
        self.engine.log.connect(self.append_log)
        self.engine.finished.connect(self._on_finished)
        self.engine.failed.connect(self._on_failed)
        self.engine.cancelled.connect(self._on_cancelled)

        self.settings.changed.connect(self._on_setting_changed)

    # MARK: - 起動

    def bootstrap(self) -> None:
        self.append_log(f"{APP_NAME} {__version__}", LogLevel.DETAIL)
        self.toolchain.bootstrap()
        if self.settings.check_for_app_updates:
            updates.check_for_update(self._on_app_update)

    def _on_app_update(self, release: updates.AppRelease) -> None:
        self.append_log(
            tr(
                f"{APP_NAME} の新しいバージョン {release.version} が公開されています。",
                f"{APP_NAME} {release.version} is available.",
            ),
            LogLevel.WARNING,
        )
        self.app_update_available.emit(release)

    # MARK: - 状態

    @property
    def field_urls(self) -> list[str]:
        """入力欄にある URL。1 つの URL だけならそれを、文章や複数行なら中の URL を全部返す。"""
        text = self.url_text.strip()
        if system.is_web_url(text):
            return [text]
        return [url for url in extract_urls(text) if system.is_web_url(url)]

    @property
    def has_valid_url(self) -> bool:
        return bool(self.field_urls)

    @property
    def _single_url(self) -> str | None:
        """入力欄がちょうど 1 つの URL のとき、それを返す（動画情報のプレビュー用）。"""
        text = self.url_text.strip()
        return text if system.is_web_url(text) else None

    @property
    def can_start_download(self) -> bool:
        """待機中に「ダウンロード」を押せるか。入力欄か列のどちらかに URL があればよい。"""
        return (
            not self.phase.is_busy
            and self.toolchain.ytdlp.ready
            # 入力欄に URL でない文字が残っているときは、待ちがあっても先に直してもらう
            and (self.has_valid_url or (not self.url_text.strip() and bool(self.queue.waiting)))
        )

    @property
    def can_enqueue(self) -> bool:
        """入力欄の URL を列に足せるか。ダウンロード中でも足せる。"""
        return self.has_valid_url

    @property
    def queue_position(self) -> tuple[int, int] | None:
        """続けて処理している最中の「何件目 / 全体」。1 件だけのときは None。"""
        if not self.phase.is_busy or self._current is None:
            return None
        total = self._run_started + len(self.queue.waiting)
        return (self._run_started, total) if total > 1 else None

    @property
    def progress_fraction(self) -> float | None:
        """プログレスバーに渡す値。None なら不確定表示にする。"""
        if self.phase is Phase.FINISHED:
            return 1.0
        if self.phase in (Phase.IDLE, Phase.CANCELLED, Phase.FAILED):
            return 0.0
        if self.phase is Phase.DOWNLOADING:
            return self.progress.fraction
        return None

    # MARK: - ログ

    def append_log(self, message: str, level: LogLevel = LogLevel.INFO) -> None:
        entry = LogEntry(message, level)
        self.log.append(entry)
        self.log_appended.emit(entry)

    def clear_log(self) -> None:
        self.log.clear()
        self.log_cleared.emit()

    # MARK: - URL

    def set_url(self, text: str) -> None:
        if text == self.url_text:
            return
        self.url_text = text
        self._schedule_metadata_lookup()
        self.changed.emit()

    def auto_paste_if_appropriate(self) -> bool:
        """アプリが前面に来たとき、クリップボードの URL を入力欄に入れる。"""
        # ダウンロード中でも入れておけば、次の分としてそのまま列に足せる
        if not self.settings.auto_paste_url or self.url_text:
            return False
        clipboard = system.clipboard_text()
        if clipboard == self._last_auto_pasted or not system.is_web_url(clipboard):
            return False
        self._last_auto_pasted = clipboard
        self.set_url(clipboard)
        return True

    def paste_from_clipboard(self) -> None:
        clipboard = system.clipboard_text()
        if not clipboard:
            self.alert.emit(
                tr("クリップボードが空です", "The clipboard is empty"),
                tr("コピーした URL が見つかりませんでした。", "Copy a video URL and try again."),
            )
            return
        if len(extract_urls(clipboard)) > 1:
            self.add_urls(clipboard)
            return
        self.set_url(clipboard)

    def clear_url(self) -> None:
        self.set_url("")

    def _cancel_metadata(self) -> None:
        self._metadata_timer.stop()
        if self._metadata_task is not None:
            self._metadata_task.cancel()
            self._metadata_task = None

    def _schedule_metadata_lookup(self) -> None:
        """入力が落ち着いてから 1 回だけ動画情報を取りに行く。"""
        self._cancel_metadata()
        self.media_info = None
        self.metadata_error = None
        self.is_loading_metadata = self._single_url is not None and self.toolchain.ytdlp.ready
        if self.is_loading_metadata:
            self._metadata_timer.start()
        self.metadata_changed.emit()

    def _fetch_metadata(self) -> None:
        executable = self.toolchain.ytdlp.path
        target = self._single_url
        if executable is None or target is None:
            self.is_loading_metadata = False
            self.metadata_changed.emit()
            return

        def done(info: MediaInfo | None, error: str | None) -> None:
            if target != self.url_text.strip():
                return  # 結果が届く前に URL が変わった
            self._metadata_task = None
            self.is_loading_metadata = False
            self.media_info = info
            self.metadata_error = error
            self.metadata_changed.emit()

        self._metadata_task = fetch_metadata(
            target,
            executable,
            done,
            allow_playlist=self.settings.allow_playlist,
            js_runtime=self.toolchain.deno.path if self.toolchain.deno.ready else None,
            parent=self,
        )

    def _on_setting_changed(self, key: str) -> None:
        if key == "allowPlaylist" and self.url_text:
            self._schedule_metadata_lookup()
        self.changed.emit()

    def _on_toolchain_changed(self) -> None:
        # yt-dlp の準備が整う前に入力された URL のプレビューを取り直す
        if (
            self.toolchain.ytdlp.ready
            and self._single_url is not None
            and self.media_info is None
            and self.metadata_error is None
            and not self.is_loading_metadata
        ):
            self._schedule_metadata_lookup()
        self.changed.emit()

    # MARK: - 保存先

    def set_output_directory(self, path: Path) -> None:
        self.settings.output_directory = path

    def reveal_output(self) -> None:
        """直前に保存したファイルがあればそれを、無ければ保存先フォルダを開く。"""
        if self.last_saved_file and system.reveal_file(self.last_saved_file):
            return
        directory = self.settings.output_directory
        if not directory.exists():
            self.alert.emit(tr("フォルダが見つかりません", "Folder not found"), str(directory))
            return
        system.open_folder(directory)

    # MARK: - ダウンロード待ちの列

    def _current_options(self) -> QueueOptions:
        return QueueOptions(
            format=self.settings.format,
            quality=self.settings.quality,
            output_directory=self.settings.output_directory,
        )

    def add_urls(self, text: str | None = None) -> int:
        """URL を列に足す。`text` を省くと入力欄の URL を足し、入力欄を空にする。

        ダウンロード中なら今の分が終わったあとに続けて処理する。足した件数を返す。
        """
        from_field = text is None
        if from_field:
            urls = self.field_urls
        else:
            urls = [url for url in extract_urls(text) if system.is_web_url(url)]
        if not urls:
            self.alert.emit(
                tr("URL を確認してください", "Check the URL"),
                tr(
                    "http:// または https:// で始まる URL を入力してください。",
                    "Enter a URL that starts with http:// or https://.",
                ),
            )
            return 0

        # 入力欄でプレビュー済みの動画なら、列にもタイトルで出す
        title = None
        if len(urls) == 1 and self.media_info is not None and urls[0] == self._single_url:
            title = self.media_info.title
        added = self.queue.add(urls, self._current_options(), title=title)
        skipped = len(urls) - len(added)
        if added:
            self.append_log(
                tr(f"キューに追加: {len(added)} 件", f"Added to queue: {len(added)}"),
                LogLevel.DETAIL,
            )
        if skipped:
            self.append_log(
                tr(
                    f"すでにキューにある {skipped} 件は飛ばしました。",
                    f"Skipped {skipped} already in the queue.",
                ),
                LogLevel.WARNING,
            )
        if from_field:
            self.set_url("")
        self.queue_changed.emit()
        self.changed.emit()
        return len(added)

    def remove_from_queue(self, item_id: int) -> None:
        if self.queue.remove(item_id):
            self.queue_changed.emit()
            self.changed.emit()

    def retry_queue_item(self, item_id: int) -> None:
        """失敗・キャンセルしたものを待ちに戻す。待機中ならそのまま始める。"""
        if not self.queue.retry(item_id):
            return
        self.queue_changed.emit()
        self.changed.emit()
        if not self.phase.is_busy:
            self.start_download()

    def clear_finished_queue(self) -> None:
        if self.queue.clear_finished():
            self.queue_changed.emit()
            self.changed.emit()

    def clear_waiting_queue(self) -> None:
        if self.queue.clear_waiting():
            self.queue_changed.emit()
            self.changed.emit()

    # MARK: - ダウンロード

    def start_download(self) -> None:
        """入力欄の URL を列に足し、待機中なら列の先頭から順にダウンロードする。

        ダウンロード中に呼ばれたら、列に足すだけにする（今の分のあとに続けて処理される）。
        """
        if self.phase.is_busy:
            if self.has_valid_url:
                self.add_urls()
            return
        if not self.toolchain.ytdlp.ready or self.toolchain.ytdlp.path is None:
            self.alert.emit(
                tr("yt-dlp を準備できていません", "yt-dlp isn't ready"),
                tr(
                    "右上のツールメニューから取得し直してください。",
                    "Use the tools menu in the top-right corner to download it again.",
                ),
            )
            return
        if self.has_valid_url:
            self.add_urls()
        elif self.url_text.strip() or not self.queue.waiting:
            self.alert.emit(
                tr("URL を確認してください", "Check the URL"),
                tr(
                    "http:// または https:// で始まる URL を入力してください。",
                    "Enter a URL that starts with http:// or https://.",
                ),
            )
            return
        if not self.queue.waiting:
            return  # すべて列に入っていた URL だった

        self._stop_after_current = False
        self._run_started = 0
        self._run_failed = 0
        self._run_titles = []
        self._run_last_error = None
        self.last_saved_file = None
        self._start_next()

    def _start_next(self) -> None:
        executable = self.toolchain.ytdlp.path
        item = self.queue.take_next() if executable is not None else None
        if item is None:
            self._finish_run()
            return
        self._current = item
        self._run_started += 1
        self._auto_retries = 0
        self._furthest = {}
        self._retry_base = 0
        self._launch_current()

    def _launch_current(self) -> None:
        """今の 1 件を yt-dlp に渡す。通信が切れたときのやり直しでもここから始める。"""
        item, executable = self._current, self.toolchain.ytdlp.path
        if item is None:
            return
        if executable is None:
            self._on_failed(tr("yt-dlp を準備できていません", "yt-dlp isn't ready"))
            return
        settings = self.settings
        options = item.options
        target = item.url
        self.playlist_position = None
        self.progress = TransferProgress()
        self.phase = Phase.PREPARING
        self.status_text = tr("動画情報を取得中…", "Fetching video info…")
        self.queue_changed.emit()

        try:
            options.output_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.append_log(tr(f"開始: {target}", f"Start: {target}"), LogLevel.DETAIL)
            self._on_failed(tr(f"保存先を作成できません: {exc}", f"Can't create the folder: {exc}"))
            return

        if options.format.requires_ffmpeg and not self.toolchain.ffmpeg.ready:
            self.append_log(
                tr(
                    "ffmpeg なしで続行します。結合や MP3 変換に失敗する場合があります。",
                    "Continuing without ffmpeg. Merging or MP3 conversion may fail.",
                ),
                LogLevel.WARNING,
            )

        aria2c = self.toolchain.aria2c.path if settings.accelerate_with_aria2c else None
        if aria2c is not None and ytdlp.needs_range_requests(target):
            aria2c = None
            self.append_log(
                tr(
                    "このサイトは aria2c に対応していないため、内蔵ダウンローダで取得します。",
                    "This site doesn't work with aria2c, so the built-in downloader is used.",
                ),
                LogLevel.DETAIL,
            )
        if aria2c is not None:
            self.append_log(
                tr(
                    "aria2c で多重接続ダウンロードします。",
                    "Using aria2c with multiple connections.",
                ),
                LogLevel.DETAIL,
            )

        self.append_log(tr(f"開始: {target}", f"Start: {target}"), LogLevel.DETAIL)
        self.changed.emit()

        request = ytdlp.DownloadRequest(
            url=target,
            output_directory=options.output_directory,
            format=options.format,
            quality=options.quality,
            ffmpeg=self.toolchain.ffmpeg.path if self.toolchain.ffmpeg.ready else None,
            aria2c=aria2c,
            cookie_browser=settings.cookie_browser,
            use_user_config=settings.use_user_config,
            allow_playlist=settings.allow_playlist,
            js_runtime=self.toolchain.deno.path if self.toolchain.deno.ready else None,
        )
        self.engine.start(request, executable)

    def cancel_download(self) -> None:
        """今の分を中止し、列の続きも止める（待ちの分は残すので、もう一度押せば再開できる）。"""
        if not self.phase.is_busy:
            return
        self._stop_after_current = True
        self.append_log(tr("キャンセルしています…", "Cancelling…"), LogLevel.WARNING)
        if self._retry_timer.isActive():
            # やり直しを待つ間は yt-dlp が動いておらず、エンジンからは合図が来ない
            self._retry_timer.stop()
            self._on_cancelled()
            return
        self.engine.cancel()

    def _on_progress(self, event: ytdlp.ProgressEvent) -> None:
        self.progress = event.progress
        name, done = event.progress.file_name, event.progress.downloaded_bytes or 0
        self._furthest[name] = max(self._furthest.get(name, 0), done)
        if event.playlist_index and event.playlist_count and event.playlist_count > 1:
            self.playlist_position = (event.playlist_index, event.playlist_count)
        self.phase = Phase.DOWNLOADING
        self.status_text = event.progress.file_name or tr("ダウンロード中…", "Downloading…")
        self.changed.emit()

    def _on_stage(self, label: str) -> None:
        self.phase = Phase.PROCESSING
        self.status_text = label
        self.changed.emit()

    def _on_finished(self, results: list[DownloadResult]) -> None:
        for result in results:
            self.append_log(tr(f"完了: {result.title}", f"Done: {result.title}"), LogLevel.SUCCESS)
            details = []
            if result.resolution:
                details.append(tr(f"解像度 {result.resolution}", f"Resolution {result.resolution}"))
            if result.video_codec and result.video_codec != "none":
                details.append(
                    tr(f"コーデック {result.video_codec}", f"Codec {result.video_codec}")
                )
            if details:
                self.append_log("  ·  ".join(details), LogLevel.DETAIL)
            if result.file_path:
                path = Path(result.file_path)
                self.last_saved_file = path
                self.append_log(tr(f"保存先: {path}", f"Saved to: {path}"), LogLevel.DETAIL)
                self._verify_integrity(path)

        item = self._current
        if item is not None:
            item.status = QueueStatus.DONE
            if len(results) == 1:
                item.title = results[0].title
            elif item.title is None:
                item.title = tr(f"{len(results)} 件", f"{len(results)} items")
        self._run_titles.extend(r.title for r in results)
        self._advance()

    def _retry_after_drop(self, message: str) -> bool:
        """通信が切れただけなら、少し待って同じ 1 件をやり直す。やり直すときは True。

        yt-dlp の `--retries` は断片の一覧（m3u8）の取得には効かず、長い映像のあと
        音声に移るところで切られると、それだけで全体が失敗になる。落とし終えた分は
        残っていて次の起動で使われるので、起動し直せば続きから取れる。

        大きいファイルでは、進んではいても何度も切られて `--retries` を使い切る。
        そのたびに先へ進んでいるなら回数を数え直し、進めないまま続けて失敗した
        ときだけあきらめる。最初から取り直しになるサイトで繰り返し続けないよう、
        取った量ではなく、これまでで一番先まで届いたかどうかで判断する。
        """
        if self._current is None or not ytdlp.is_transient_failure(message):
            return False
        reached = sum(self._furthest.values())
        if reached - self._retry_base >= RETRY_PROGRESS_BYTES:
            self._auto_retries = 0
            self._retry_base = reached
        if self._auto_retries >= len(self.retry_delays_ms):
            return False
        delay = self.retry_delays_ms[self._auto_retries]
        self._auto_retries += 1
        seconds, count, limit = delay // 1000, self._auto_retries, len(self.retry_delays_ms)
        self.append_log(
            tr(
                f"通信が切れたため、{seconds} 秒後に続きから再試行します（{count}/{limit}）。",
                f"The connection was lost. Resuming in {seconds} s ({count}/{limit}).",
            ),
            LogLevel.WARNING,
        )
        self.phase = Phase.PREPARING
        self.progress = TransferProgress()
        self.status_text = tr("再試行を待っています…", "Waiting to retry…")
        self._retry_timer.start(delay)
        self.changed.emit()
        return True

    def _on_failed(self, message: str) -> None:
        if self._retry_after_drop(message):
            return
        self.append_log(message, LogLevel.ERROR)
        self.append_log(ytdlp.failure_hint(message), LogLevel.DETAIL)
        if self._current is not None:
            self._current.status = QueueStatus.FAILED
            self._current.error = message
        self._run_failed += 1
        self._run_last_error = message
        self._advance()

    def _on_cancelled(self) -> None:
        if self._current is not None:
            self._current.status = QueueStatus.CANCELLED
        self._current = None
        self.phase = Phase.CANCELLED
        self.progress = TransferProgress()
        self.status_text = tr("キャンセルしました", "Cancelled")
        self.append_log(
            tr("ダウンロードをキャンセルしました。", "Download cancelled."), LogLevel.WARNING
        )
        self.queue_changed.emit()
        self.changed.emit()

    def _advance(self) -> None:
        """1 件終わったら、待ちがあれば続けて始め、無ければまとめて知らせる。"""
        self._current = None
        self.queue_changed.emit()
        if self.queue.waiting and not self._stop_after_current:
            self._start_next()
            return
        self._finish_run()

    def _finish_run(self) -> None:
        started, failed = self._run_started, self._run_failed
        succeeded = started - failed
        if failed == 0:
            self.phase = Phase.FINISHED
            self.progress.fraction = 1.0
            self.status_text = (
                tr("完了", "Done")
                if started <= 1
                else tr(f"{started} 件すべて完了", f"All {started} done")
            )
        else:
            self.phase = Phase.FAILED
            self.progress = TransferProgress()
            self.status_text = (
                tr("エラー", "Error")
                if started <= 1
                else tr(f"{started} 件中 {failed} 件が失敗", f"{failed} of {started} failed")
            )
        self.changed.emit()

        if failed and started <= 1:
            self.notify.emit(
                tr("ダウンロードできませんでした", "Download failed"), self._run_last_error or ""
            )
            return
        if failed:
            self.notify.emit(
                tr("一部のダウンロードに失敗しました", "Some downloads failed"),
                tr(
                    f"{succeeded} 件完了・{failed} 件失敗",
                    f"{succeeded} done, {failed} failed",
                ),
            )
        else:
            titles = self._run_titles
            title = (
                titles[-1] if len(titles) == 1 else tr(f"{len(titles)} 件", f"{len(titles)} items")
            )
            self.notify.emit(tr("ダウンロードが完了しました", "Download complete"), title)
        if succeeded and self.settings.reveal_when_done:
            self.reveal_output()

    def _verify_integrity(self, file: Path) -> None:
        """完成したファイルの映像が途中で尽きていないか確かめ、おかしければ知らせる。

        取りこぼしを黙って渡すと、再生して初めて気づくことになるため。
        """
        ffprobe = self.toolchain.ffprobe_path
        if self.settings.format.is_audio_only or ffprobe is None or not file.exists():
            return

        def done(report: IntegrityReport | None) -> None:
            if report is None or not report.is_truncated:
                return
            total = formatters.duration(report.container_duration)
            video = formatters.duration(report.video_duration)
            percent = int(report.coverage * 100)
            self.append_log(
                tr(
                    f"⚠️ 映像が途中で終わっています（全体 {total} のうち映像は {video} ＝ 約"
                    f"{percent}%）。この先は音声だけで真っ黒になります。",
                    f"⚠️ The video track ends early ({video} of {total}, about {percent}%). "
                    "The rest will be black with audio only.",
                ),
                LogLevel.ERROR,
            )
            self.append_log(
                tr(
                    "ダウンロードし直してください。続くようなら設定で"
                    "「aria2c で高速ダウンロード」を切って試してください。",
                    "Please download it again. If it keeps happening, turn off "
                    '"Faster downloads with aria2c" in Settings.',
                ),
                LogLevel.WARNING,
            )

        inspect_file(file, ffprobe, done, parent=self)
