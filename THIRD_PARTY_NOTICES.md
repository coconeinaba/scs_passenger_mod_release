# 著作権と依存ソフト

Passenger MOD Builder: Copyright (C) 2026 coconeinaba. SPDX-License-Identifier: GPL-3.0-or-later。LICENSEの全文に従って利用・改変・再配布できる。無保証。

オリジナル練習用モデル・その説明画像: Copyright (C) 2026 coconeinaba。CC0-1.0。examples/README.md参照。他のモデル・ゲーム資産の権利は各権利者に帰属する。

## アプリZIPに含まれる実行環境

| ソフト | 版・権利者 | 条件・同梱表示 |
|---|---|---|
| CPython | 3.14.6 / Python Software Foundation | PSF License Version 2等。licenses/Python-LICENSE.txt |
| Tcl/Tk | Python 3.14.6公式Windows版に付属 / Tcl/Tk contributors | BSD系ライセンス。licenses/Tcl-license.terms、Tk-license.terms |
| PyInstaller bootloader | 6.22.3 / PyInstaller Development Team | GPL-2.0-or-laterと配布済みアプリの例外。licenses/PyInstaller-COPYING.txt |
| Python内蔵依存 | OpenSSL、zlib、libffi、expat等 | CPythonのライセンス集合に含む。Python-LICENSE.txt参照 |

Pythonソース: https://www.python.org/downloads/release/python-3146/
PyInstallerソース・例外: https://github.com/pyinstaller/pyinstaller/tree/v6.22.3
配布ソースZIPは同じアプリ版のソースとビルド資材を含む。外部ツールは各公式の対応ソースから取得できる。

## 初回に取得する外部ツール（アプリZIPには本体を同梱しない）

| ソフト | 固定版 | ライセンス・著作権 | 公式配布・ソース |
|---|---|---|---|
| Blender | 3.6.23 | Blender Foundation。GPL-2.0-or-later、GPL3以降互換の依存を含む。公式アーカイブのcopyright.txtとlicenseフォルダに各条件。Blender-COPYRIGHT.txtも添付 | https://download.blender.org/release/Blender3.6/ 、https://projects.blender.org/blender/blender/src/tag/v3.6.23 |
| SCS Blender Tools | 2.4.1 | SCS Software、Simon Lusenc、Milos Zajic。GPL-2.0-or-later | https://github.com/SCSSoftware/BlenderTools/releases/tag/v2.4.1 |
| MMD Tools | 2.10.3 | MMD-Blender contributors。GPL-3.0-or-later。取得物のLICENSEを保持 | https://github.com/MMD-Blender/blender_mmd_tools/releases/tag/v2.10.3 |
| VRM Add-on | 4.7.1 | saturday06 / VRM Add-on contributors。MITまたはGPL-3.0-or-laterの選択式。ここではMITとして利用。VRM-MIT.txtと取得物の表示を保持 | https://github.com/saturday06/VRM-Addon-for-Blender/releases/tag/v4.7.1 |
| ConverterPIX | 3cd4e73a86d0c6bd28e117664c50a36cabeccf38 | mwl4。LGPL v3。ConverterPIX-LGPL-3.txtとGPL全文を添付 | https://github.com/mwl4/ConverterPIX/tree/3cd4e73a86d0c6bd28e117664c50a36cabeccf38 |
| SCS Conversion Tools | 2.21 | SCS Softwareの独自配布ツール。アプリのGPLの対象ではない。公式の利用条件に従う。依存Compressonatorの表示はConversion-Compressonator.txt、取得物のlicensesにも残す | https://modding.scssoft.com/wiki/Documentation/Tools/Conversion_Tools |

各取得URLとSHA-256はtoolchain.lock.jsonに固定する。GPL-2.0の全文はlicenses/GPL-2.0.txt、GPL-3.0の全文はLICENSEに添付する。ミラーや非公式の差し替えを自動で取得しない。外部ツールのバージョン更新は配布版側で検証し、マニフェストを更新する。

## ビルド時だけの依存

ReportLab 4.4.9（BSD）、Pillow 11.3.0（HPND）、PyInstallerとそのビルド依存はrequirements-build.txtに固定する。ReportLab・PillowはHTML/PDFを作る開発時だけ使用し、アプリ実行環境には含めない。PDFにはWindowsのメイリオを文書表示用として部分埋め込みする。フォントファイル自体は再配布しない。

https://docs.reportlab.com/ 、https://pillow.readthedocs.io/en/stable/about.html


## 保守・独自条件・モデル権利

Blender 3.6のサポートは2025年6月に終了。3.6.23は互換性検証用の固定版であり、一般公開前にサポート中LTSへの移行検証が必要。SCS Conversion ToolsはGPLとして再配布せず公式から取得する。独自の包括的な再配布/自動取得許諾は未確認で、公開前に条件を確認する。アプリのGPLは人物・衣装・テクスチャ・ゲームの改変や再配布を許可しない。詳細と公式参照先はdocs/PUBLICATION_SAFETY.md。
