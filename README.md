# Passenger MOD Builder — ETS2 / ATS

VRM・PMX・PMDの人物を固定ポーズで着座させ、ETS2／ATSの助手席用MODを作る日本語Windowsツールです。人物全体、手首、肘、左右連動、指、補助ボーン、アクセサリ非表示をBlenderのハンドルで調整し、ゲーム別ZIPを出力します。

## [Windows 64bit版をダウンロード](https://github.com/coconeinaba/scs_passenger_mod_release/releases/download/v1.1.0-beta.11/PassengerModBuilder-1.1.0-beta.11-windows-x64.zip)

**1.1.0-beta.11 公開ベータ版**　[日本語マニュアル（PDF）](https://github.com/coconeinaba/scs_passenger_mod_release/releases/download/v1.1.0-beta.11/manual.pdf) · [配布ファイルと更新内容](https://github.com/coconeinaba/scs_passenger_mod_release/releases/tag/v1.1.0-beta.11) · [不具合を報告](https://github.com/coconeinaba/scs_passenger_mod_release/issues)

> **ご利用の前に**　初回設定で取得する Blender 3.6.23 は保守が終了しています。信頼できるモデルとMODだけを使い、管理者権限で起動しないでください。保守中のBlenderへの移行検証、別の未導入PCでの全工程、初心者による手順確認は完了していません。

1. お持ちのETS2またはATSで、対象車種のDLCと助手席のアクセサリ機能を確認してください。
2. ファイル名が **windows-x64.zip** で終わるZIPを右クリックし、「すべて展開」を選びます。
3. 展開先の **PassengerModBuilder.exe** を起動します。初回は画面の案内に従って外部ツールとゲームデータを準備してください。

外部ツールは各配布元から取得します。[SCS Conversion Tools](https://modding.scssoft.com/wiki/Documentation/Tools/Conversion_Tools) 本体は同梱していません。各ツールの利用条件と、人物モデルの改変・変換・MOD配布の可否を事前に確認してください。

## 公開ベータ版の確認範囲

- Windows 11 x64で自動テスト117件が成功しました。Tkinterの終了時に残っていた予約処理を解除し、自動読込だけで保存確認が出る問題を修正しました。配布exeで初回起動、プロジェクト復元、未編集での終了、編集後の確認とセーブを確認しています。
- 同じベータ版の終了処理修正前に、サンプルモデルから作成したMODを実ゲームのプレビューで確認しました。ETS2 1.62のIVECO S-Wayは左右の助手席、ATS 1.62のVolvo VNL 2025は右助手席で車内表示を確認しています。視点によって頭の一部が画面外に出ます。
- 車種一覧には未検証の車種も含まれます。通常のショップでの装着、走行時の表示、全車種・全視点の動作は未確認です。ソースに含まれる開発時の検証メモは各試験時点の記録です。

## 配布exeの利用

Windows 10／11 x64向け。ZIPをすべて書込可能なフォルダへ展開し、PassengerModBuilder.exeを起動します。Pythonのインストールとコマンド入力は不要です。exeと_internalを同じ場所に置き、ZIP内から直接実行しないでください。

初回セットアップで、配置先確認、固定版ツールの取得とSHA-256照合、Steamゲームの選択、公式defの準備、動作確認を行います。初回取得はネット接続と3 GiB以上の空きを必要とします。通常のモデル処理はオフラインです。

操作は「モデルを選択 → 車種を選択 → Blenderで表示・確認 → 確認結果を反映 → セーブ → MODを出力 → ゲームへ手動導入」です。**Blenderで編集したら先にアプリへ反映し、正式プレビューの完了後にセーブします。** 左下のボタンは未表示の側では「Blenderで表示」、表示中の側では「確認結果を反映」になります。Blenderの「アプリへ反映」も引き続き使えます。

[オフラインHTMLマニュアル](docs/manual.html) / [同内容のPDF](docs/manual.pdf) / [練習用オリジナルモデル](examples/README.md)

アプリの「ヘルプ → 使い方」からHTMLを開けます。画面には不足の原因を赤字で表示し、次の操作へ案内します。多数の髪・服・非表示設定はスクロールできます。

## 保存と更新

設定・ログ・バックアップ・一時ファイルは配置したツール内へ保存します。必要な車種defは各ゲームの現行分だけ保持し、ゲーム更新時に準備し直します。「設定」から再準備、容量確認、キャッシュ削除を行えます。元モデル、ゲーム本体、登録したMODソースは読み取り専用です。

セーブはprojectsのJSON。最後の保存分を次回起動で開き、直前の1世代をbackupsに保持します。完成出力はoutputs、直近の診断ログはlogs。プレビューと変換中間データは通常終了時に片付けます。外部への手動保存では完成ZIP・プロジェクトJSON・結果レポートのみを渡します。
MOD出力の中止はZIP圧縮、CRC・SHA-256照合、完成先へのコピー中も受け付けます。中間データ・一時ファイルはツール内の作業領域にだけ置きます。指定した出力先には新規の完成名フォルダを排他作成し、ZIPとプロジェクトJSONを照合してから結果レポート（build_report.json）を最後に作成します。レポートのコピーと照合、最後の中止確認まで終えた時点で完了です。別ドライブでも一括公開は保証しないので、完了通知までは出力途中のファイルを使用・変更しないでください。中止・失敗時は今回作成したファイルだけを片付け、同名の既存出力を上書きしません。強制終了や削除自体が失敗した場合は不完全な出力が残る可能性があります。

新版ZIPは別フォルダへ展開してから、settings.json、projects、outputs、runtime、必要なwork/game_defs、backups、logsを移して確認します。exeだけを上書きしないでください。自動更新はありません。詳細はマニュアル第8章。

## 開発・再ビルド

Python 3.14.6（Tkinter付き）で、python app.pyから通常起動できます。外部ツールをコマンドで準備する場合はpython runtime_setup.py。システムへBlenderをインストールする必要はありません。

    python -m unittest discover -s tests -v
    python app.py --check-environment
    python app.py --scan

[exeのビルド手順](docs/BUILD.md) / [配布前の検証](docs/RELEASE_VALIDATION.md) / [リリース情報と制限](RELEASE_NOTES.md) / [変更履歴](CHANGELOG.md)

配布ZIPは設定・プロジェクト・人物の個人モデル・ゲーム資産・ログ・バックアップ・外部ツール本体を含めません。同じ版の公開用ソースZIPとSHA-256を添付します。

## ライセンスと問い合わせ

Copyright (C) 2026 coconeinaba. GPL-3.0-or-later。全文は[LICENSE](LICENSE)、依存ソフトは[著作権表示](THIRD_PARTY_NOTICES.md)。練習用モデルとその説明画像はCC0-1.0。第三者の人物モデルとゲーム資産の権利は各権利者に帰属します。

[公開リポジトリ](https://github.com/coconeinaba/scs_passenger_mod_release)

問い合わせは公開用リポジトリのIssuesで受け付けます。「ヘルプ → バージョン・診断情報」から内容を確認・編集して保存し、利用者が手動で添付します。自動送信はありません。モデルやゲームデータの添付は不要です。

## ボーンの直接編集（beta.6）

Blenderの「補助」→ ボーンを回転・移動 → 最上部の「アプリへ反映」で、髪・服・胴体・脚・腕・指を自動登録します。専用ハンドルとの最後の操作を優先し、腕と指は左右連動に対応します。形式13、旧形式1～12は従来の見た目で読み込みます。詳しい操作はオフラインマニュアル、検証はdocs/DIRECT_BONE_VALIDATION.mdを参照してください。


[安全上の注意と利用条件](https://github.com/coconeinaba/scs_passenger_mod_release/blob/main/docs/PUBLICATION_SAFETY.md)を確認してください。
