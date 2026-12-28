# 配布版の再ビルド

Windows x64、Python 3.14.6（公式版・Tkinter付き）で作成する。Python 3.14.6と同じ版のWindows用ソース・著作権表示は https://www.python.org/downloads/release/python-3146/ から取得できる。

利用者にはPythonを要求しない。以下は開発者用の操作。

1. 同じリリースのsource.zipを展開する。
2. Pythonのpipで packaging/requirements-build.txt の固定版を導入する。
3. ソースの直下に空の work フォルダを用意し、python -m unittest discover -s tests -v を実行する。
4. python packaging/build_release.py でexe、ソースZIP、チェックサムを作る。配布時に固定版の照合とHTML/PDF再生成（Windowsのメイリオ埋め込み、全章収録）を自動実行し、失敗時はZIP作成前に終了する（--skip-buildも同じ）。package_audit.json に実際のReportLab/Pillow版を記録する。生成後はPDFの全章、ページ送り、日本語と画像の表示を目視確認してから配布判断する。

HTML/PDFだけを先に確認したい場合は、任意で python packaging/build_manual.py を実行できる。配布ビルドの直前に手動実行する必要はない。

ビルド用ライブラリだけをツール内に置く場合:

    python -m pip install --target work/build_dependencies --cache-dir work/pip_cache -r packaging/requirements-build.txt
    $env:PYTHONPATH = (Resolve-Path work/build_dependencies).Path
    python packaging/build_release.py

配布構成はフォルダ形式。exeの隣を保存先、_internal を読み取り資材の参照先とする。Blenderには _internal/scripts の実ファイルを渡す。モデル処理用ライブラリはPython標準ライブラリとTkだけ。PDF生成とexe化のライブラリは利用者のexeへ含めない。

ソースZIPは固定のファイル一覧と6個のソース用フォルダから作る。設定・プロジェクト・ゲーム資産・外部ツール・ログ・バックアップ・別件アプリは除外する。PMXは新規制作したCC0の説明用モデルだけを許可する。ZIPのCRC、禁止データ、起動ファイルを検査し、SHA-256を計算する。

リリースごとに公開するソースZIPをexe ZIPと同時に掲載する。同じソースから機能を再構築できる手順であり、ビルド日時やPython実行ファイルの違いまで含むバイト単位の再現を保証するものではない。

ボーン操作のBlender回帰:

    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_bone_controls.py -- --settings settings.json
    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_bone_models.py -- --settings settings.json --inputs work/models.json --output work/bone_models --render

タイマーの再読込回帰はGUI版Blenderでtests/blender_viewer_reload.pyを実行し、--の後に検証専用preview_command.jsonを渡す。登録済み補助ボーンを含むblendが必要。元のblendを変更せず、IPCを無効化し、work/viewer_reload_test内だけへ結果を書く。VIEWER_RELOAD_PASS後は検証用プロセスだけを終了する。初期化の一時失敗・再試行、5回の読込、UndoによるRNA参照の更新、選択・重複登録・移動・反映を確認する。

ポーズモードから人物全体・腕・補助ハンドルへの切替回帰:

    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_edit_targets.py -- work/preview_command.json --bone EX_skirtB

--boneには検証用モデルに存在する補助ボーン名を渡す。IPCと元blendへの保存を行わず、60回の切替・同じ対象の選び直し、非表示ハンドルの再表示、調整値・姿勢の保持、肘・指の選択を検査する。結果はwork/edit_target_test/result.json。

初回準備済みの設定を使う。TEMP/TMPとBLENDER_USER_CONFIGはwork/test_tmp、BLENDER_USER_SCRIPTSはaddonsの親へ置く。fixtureの親子関係はテスト用シーン内だけで変更し、元PMXは変更しない。--project work/model_project.jsonを追加すると、その保存に登録済みの2本の衣服ボーンと実VRMで新規プレビュー・SCS出力を検証できる。車内・車外の実SCS中間出力を確認するが、実座面・ゲーム表示の確認とは区別する。

models.jsonは配列。各要素にpath、sha256、garments（衣服材質名）、body（体材質名）、必要ならexclude_objectsとtest_bones（試す既存ボーン名）を指定する。既存ボーンを少量動かす操作検証であり、自動で衣服をフィットさせるものではない。元メッシュ・UV・ウェイト・VRMを変更せず、結果と画像はwork内に置く。VRMの追加利用条件を確認済みのローカル検証だけで--confirm-license-warningを使用できる。

## beta.6 ボーン直接編集

初回セットアップ済みのsettings.jsonと固定版Blenderを使用する。以下は検証用シーンだけを生成し、元のモデルを変更しない。TEMP/TMP・BLENDER_USER_CONFIG・BLENDER_USER_SCRIPTSを上記のツール内パスへ指定して実行する。

    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_direct_bones.py --
    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_legacy_bones.py
    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_preview_repetition.py

5体の検証後、書込み済みPIMの座標も比較できる。

    blender.exe --background --factory-startup --disable-autoexec --python-exit-code 1 --python tests/blender_pim_bones.py -- work/bone_models

新しいviewerには、計算前・計算後の基準姿勢を持つ新規プレビューが必要。旧版で開いたままの編集は「アプリへ反映」して保存してからアプリを再起動し、プレビューを再生成する。既存の保存形式1～12のプロジェクトは読み込める。検証結果はDIRECT_BONE_VALIDATION.mdを参照。
