# Changelog

このプロジェクトの変更点を記録します。書式は [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/) に、
バージョンは [Semantic Versioning](https://semver.org/lang/ja/) に従います。
1.0.0 に達するまでは、マイナーバージョン（0.x）の更新で設定や動作が変わることがあります。

## [Unreleased]

## [0.2.3] - 2027-01-01

### Fixed

- 大きい動画で通信が何度も切れると、0.2.2 の自動の再試行が働かずに失敗していた。yt-dlp の最後の
  エラーが行の途中で分かれて届くと、通信が切れたと見分けられなかったのを直した
- 自動の再試行は、ダウンロードが先へ進んでいる限り何度でも続ける。進めないまま続けて 3 回
  失敗したときだけあきらめる

## [0.2.2] - 2026-12-31

### Fixed

- 長い動画で、映像のあと音声に移るところで通信が切れると、それだけで失敗になっていた。
  通信が切れたときは少し待って自動で続きから再試行する（最大 3 回）。それでも失敗したときは、
  URL の確認ではなく、時間をおいた再試行を案内する

## [0.2.1] - 2026-12-09

### Fixed

- bilibili の動画が「status=567」「403」で必ず失敗していた。配信サーバーが範囲指定のない取得を
  拒むようになったため、範囲を区切って取得するようにした（bilibili では aria2c を使わない）
- ダウンロード失敗時の案内を原因に合わせた内容に。Safari の Cookie を読めないときは
  フルディスクアクセスの設定方法を案内する

## [0.2.0] - 2026-12-08

### Added

- ダウンロードのキュー: 複数の URL をまとめて貼り付け・ドロップすると、順にダウンロード
- ダウンロード中も URL をキューに追加でき、今の分が終わると続けて開始
- キューの一覧で、待ちの取り消し・失敗したものの再試行・完了分の消去ができる

### Changed

- ダウンロード中も形式と最大解像度を変更できるように（キューに入れた時点の設定で保存）
- 失敗した URL があっても次へ進み、最後に「N 件中 M 件が失敗」とまとめて知らせる

### Fixed

- 動画情報を切り替えたとき、古いバッジがカードの左上に一瞬重なって見えることがあった

## [0.1.0] - 2026-10-10

最初の公開版です。[VideoDownloader](https://github.com/myuto2490/VideoDownloader) の macOS 版（Swift）の機能を
引き継ぎ、Python と Qt で macOS と Windows の両方に対応させました。

### Added

- URL を入れると、サムネイル・タイトル・投稿者・再生時間をカードで表示
- 形式（MP4 / 最高画質 / MP3 / M4A）と最大解像度（4K〜480p）の選択
- 進捗・転送量・速度・残り時間・後処理の段階の表示とキャンセル
- yt-dlp・ffmpeg・Deno の自動取得と更新（yt-dlp・Deno・Windows 版 ffmpeg は公式のチェックサムで検証）
- aria2c による多重接続の高速化（macOS は Homebrew、Windows は公式リリースから導入）
- 保存後の映像の途切れの検査
- ブラウザの Cookie の利用、プレイリストの一括保存、yt-dlp の個人設定ファイルの読み込み
- クリップボードの URL の自動入力、ドラッグ＆ドロップ、キーボードショートカット
- 背面にいるときの完了通知、ClipCatch 自身の更新の確認
- ライト／ダークとアクセントカラーへの追従
- 日本語と英語の表示（OS の設定に合わせるか、設定で選択）
- macOS 用 .dmg（Apple シリコン / Intel）と Windows 用インストーラ・ポータブル版
- 配布物への LGPL-3.0 などのライセンス全文の同梱

[Unreleased]: https://github.com/myuto2490/ClipCatch/compare/v0.2.3...HEAD
[0.2.3]: https://github.com/myuto2490/ClipCatch/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/myuto2490/ClipCatch/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/myuto2490/ClipCatch/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/myuto2490/ClipCatch/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/myuto2490/ClipCatch/releases/tag/v0.1.0
