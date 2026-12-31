"""コントローラと実際の QProcess をつないでキューの引き継ぎを確認する。"""

import sys
from pathlib import Path

from PySide6.QtCore import QSettings

from clipcatch.controller import AppController
from clipcatch.core import ytdlp
from clipcatch.core.models import Phase
from clipcatch.core.queue import QueueStatus
from clipcatch.services.settings import Settings
from clipcatch.services.toolchain import ToolState, ToolStatus


def test_queue_advances_after_subprocess_exit(qapp, wait_for, tmp_path, monkeypatch):
    first = "https://example.com/first"
    failing = "https://example.com/failing"
    added_during_download = "https://example.com/added"
    visited = tmp_path / "visited.txt"
    continue_first = tmp_path / "continue"
    settings = Settings(QSettings(str(tmp_path / "queue.ini"), QSettings.Format.IniFormat))
    settings.output_directory = tmp_path
    controller = AppController(settings)
    controller.toolchain.ytdlp = ToolStatus(ToolState.READY, Path(sys.executable))
    program = """
import sys
import time
from pathlib import Path

url, first, failing, visited, continue_first = sys.argv[1:]
with Path(visited).open("a", encoding="utf-8") as log:
    print(url, file=log)
if url == first:
    deadline = time.monotonic() + 5
    while not Path(continue_first).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not Path(continue_first).exists():
        sys.exit("ERROR: timed out waiting to continue")
if url == failing:
    sys.exit("ERROR: test video unavailable")
"""

    def download_arguments(request):
        return ["-c", program, request.url, first, failing, str(visited), str(continue_first)]

    monkeypatch.setattr(ytdlp, "download_arguments", download_arguments)
    notifications = []
    controller.notify.connect(lambda title, message: notifications.append((title, message)))

    clipboard = qapp.clipboard()
    previous_clipboard = clipboard.text()
    try:
        clipboard.setText(f"{first}\n{failing}\n{first}")
        controller.paste_from_clipboard()
    finally:
        clipboard.setText(previous_clipboard)

    controller.start_download()
    try:
        wait_for(lambda: visited.exists() and first in visited.read_text(encoding="utf-8"))
        assert controller.engine.is_running
        assert controller.add_urls(added_during_download) == 1
        assert [item.url for item in controller.queue.waiting] == [failing, added_during_download]
    finally:
        continue_first.touch()

    wait_for(lambda: not controller.phase.is_busy)
    assert not controller.engine.is_running
    assert visited.read_text(encoding="utf-8").splitlines() == [
        first,
        failing,
        added_during_download,
    ]
    assert [item.status for item in controller.queue.items] == [
        QueueStatus.DONE,
        QueueStatus.FAILED,
        QueueStatus.DONE,
    ]
    assert controller.phase is Phase.FAILED
    assert notifications == [("Some downloads failed", "2 done, 1 failed")]


def test_dropped_connection_resumes_with_real_process(qapp, wait_for, tmp_path, monkeypatch):
    """1 回目だけ通信が切れた yt-dlp を起動し直し、1 件の成功として終わる。"""
    attempts = tmp_path / "attempts.txt"
    settings = Settings(QSettings(str(tmp_path / "retry.ini"), QSettings.Format.IniFormat))
    settings.output_directory = tmp_path
    controller = AppController(settings)
    controller.retry_delays_ms = (0,)
    controller.toolchain.ytdlp = ToolStatus(ToolState.READY, Path(sys.executable))
    program = """
import sys
from pathlib import Path

attempts = Path(sys.argv[1])
first = not attempts.exists()
with attempts.open("a") as log:
    print("run", file=log)
if first:
    sys.exit(
        "ERROR: unable to download video data: ('Connection aborted.', "
        "ConnectionResetError(54, 'Connection reset by peer'))"
    )
"""
    monkeypatch.setattr(
        ytdlp, "download_arguments", lambda _request: ["-c", program, str(attempts)]
    )
    controller.set_url("https://example.com/long")
    controller.start_download()
    wait_for(lambda: not controller.phase.is_busy)
    assert attempts.read_text().splitlines() == ["run", "run"]
    assert controller.phase is Phase.FINISHED
    assert [item.status for item in controller.queue.items] == [QueueStatus.DONE]
