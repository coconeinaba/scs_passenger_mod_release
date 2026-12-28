"""Guided first run; uses the app's single cancellable background job."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .game_data import game_archives, prepare_game
from .jobs import blender_job, discover_steam_games
from .paths import APP_DIR, check_location
from .state import save_settings
from .toolchain import install_all
from .ui_timers import OwnedAfter


class SetupWizard:
    TITLES = ("1 配置先の確認", "2 必要ツールの準備", "3 ゲームの選択",
              "4 車種データの準備", "5 動作確認")

    def __init__(self, app):
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.timers = OwnedAfter(self.window)
        self.window.title("初回セットアップ")
        self.window.geometry("820x600")
        self.window.minsize(720, 550)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.step = 0
        self.settings = dict(app.settings)
        candidates = discover_steam_games()
        self.games = {game: tk.StringVar(value=self.settings.get(game.lower() + "_game") or
                                        candidates.get(game.lower() + "_game", ""))
                      for game in ("ETS2", "ATS")}
        self.use = {game: tk.BooleanVar(value=bool(self.games[game].get())) for game in self.games}
        frame = ttk.Frame(self.window, padding=18)
        frame.pack(fill="both", expand=True)
        self.title = ttk.Label(frame, style="Title.TLabel")
        self.title.pack(anchor="w", pady=(0, 10))
        self.content = ttk.Frame(frame)
        self.content.pack(fill="both", expand=True)
        ttk.Label(frame, textvariable=app.status, wraplength=760).pack(anchor="w", pady=8)
        controls = ttk.Frame(frame)
        controls.pack(fill="x")
        self.back = ttk.Button(controls, text="戻る", command=self.go_back)
        self.back.pack(side="left")
        self.stop = ttk.Button(controls, text="処理を中止", command=app.cancel)
        self.stop.pack(side="left", padx=10)
        self.next = ttk.Button(controls, text="次へ", command=self.advance)
        self.next.pack(side="right")
        ttk.Button(controls, text="あとで設定", command=self.close).pack(side="right", padx=8)
        self.draw()
        self.tick()

    def text(self, text, color=None):
        options = {"foreground": color} if color else {}
        ttk.Label(self.content, text=text, wraplength=740, justify="left", **options).pack(anchor="w", pady=8)

    def draw(self):
        for child in self.content.winfo_children():
            child.destroy()
        self.title.configure(text=self.TITLES[self.step])
        self.next.configure(text="確認して完了" if self.step == 4 else "次へ")
        if self.step == 0:
            free = check_location()
            self.text(f"保存先: {APP_DIR}\n空き容量: {free / 1024**3:.1f} GiB")
            self.text("ZIPをすべて展開してから起動してください。\n外部ツールの導入には3 GiB以上の空き容量が必要です。人物・車種数に応じて処理時の空き容量も必要です。")
            self.text("設定、プロジェクト、ログ、一時データをこのフォルダ内に保存します。\nゲーム本体と人物モデルは読み取り専用で参照します。")
        elif self.step == 1:
            self.text("Blender 3.6.23、SCS Blender Tools 2.4.1、VRM 4.7.1、MMD 2.10.3、ConverterPIX、Conversion Tools 2.21を準備します。")
            self.text("Blender 3.6は2025年6月にサポート終了しています。互換性維持用の旧版で、最新の安全性を保証しません。信頼できるモデル・MODだけを使用してください。", "red")
            self.text("公式配布元から約450 MBを取得し、固定SHA-256で照合します。\n各ツールのライセンスはマニュアルの「ライセンス」に記載しています。導入先はこのツールのruntimeです。")
            self.text("通信が途切れた場合は「次へ」で再試行できます。取得中の中止は、通信のタイムアウトを待つ場合があります。通常のモデル処理では通信しません。")
            self.text("SCS Conversion ToolsはSCS独自の配布物です。本体を同梱・ミラー配布せず公式から取得します。アプリのGPLはゲームやモデルの改変・再配布の許可を与えません。")
            ttk.Button(self.content, text="ライセンスと使い方を開く", command=self.app.open_manual).pack(anchor="w", pady=8)
        elif self.step == 2:
            self.text("所有するゲームを選択してください。Steamで見つかった場所を候補として表示しています。片方だけでも使用できます。")
            for game in ("ETS2", "ATS"):
                row = ttk.Frame(self.content)
                row.pack(fill="x", pady=12)
                ttk.Checkbutton(row, text=game, variable=self.use[game]).pack(side="left")
                ttk.Entry(row, textvariable=self.games[game]).pack(side="left", fill="x", expand=True, padx=8)
                def choose(g=game):
                    path = filedialog.askdirectory(parent=self.window, title=g + "のインストール先")
                    if path:
                        self.games[g].set(path)
                        self.use[g].set(True)
                ttk.Button(row, text="選択…", command=choose).pack(side="right")
            self.text("ETS2／ATS 1.62系で、車種データの準備・代表車種のプレビュー・MOD出力を確認しています。ゲーム内の装着・表示は未確認です。\nbase.scsのあるゲーム本体フォルダを指定してください。")
        elif self.step == 3:
            self.text("ゲーム本体と導入済みの公式DLCから、車種一覧に必要なdefだけを準備します。\n元のゲーム、DLC、セーブデータは変更しません。")
            self.text("車種データはwork/game_defsに各ゲームの現行分だけを保持します。ゲーム更新後は自動的に作り直します。設定画面から再準備とキャッシュ削除もできます。")
        else:
            self.text("Blenderと必要なアドオンが起動できるか確認します。\n完了後、モデルを選んで車種を選択し、「Blenderで確認」へ進めます。")
            self.text("この環境チェックではゲーム内表示まで確認できません。出力MODの導入とゲーム内表示の確認方法はマニュアルをご覧ください。")

    def tick(self):
        if not self.window.winfo_exists():
            return
        busy = self.app.runner is not None
        self.next.configure(state="disabled" if busy else "normal")
        self.back.configure(state="disabled" if busy or self.step == 0 else "normal")
        self.stop.configure(state="normal" if busy else "disabled")
        self.timers.schedule("tick", self.tick, 250)

    def go_back(self):
        if not self.app.runner and self.step:
            self.step -= 1
            self.draw()

    def advance(self):
        if self.app.runner:
            return
        try:
            if self.step == 0:
                check_location(minimum_free=3 * 1024**3)
                self.move()
            elif self.step == 1:
                def done(settings):
                    self.settings.update(settings)
                    self.move()
                self.app.start("必要ツールの準備", lambda r: install_all(log=r.log, check=r.cancel.is_set), done)
            elif self.step == 2:
                if not any(v.get() for v in self.use.values()):
                    raise ValueError("使用するゲームを1つ以上選択してください。")
                # 全ゲームの入力を先に検証し、失敗時は以前の設定を保持する。
                selected = {}
                for game in self.games:
                    enabled = self.use[game].get()
                    path = self.games[game].get().strip() if enabled else ""
                    if enabled:
                        if not path:
                            raise ValueError(game + "のゲーム本体フォルダを指定してください。")
                        game_archives(path)
                    selected[game.lower() + "_game"] = path
                    # ウィザードで解除したゲームの手動defも一覧へ復活させない。
                    # 通常の設定画面／definitions_forの手動def利用には影響しない。
                    if not enabled:
                        selected[game.lower() + "_defs"] = ""
                self.settings.update(selected)
                self.move()
            elif self.step == 3:
                settings = dict(self.settings)
                def operation(runner):
                    for game in ("ETS2", "ATS"):
                        if settings.get(game.lower() + "_game"):
                            settings[game.lower() + "_defs"] = str(prepare_game(
                                game, settings[game.lower() + "_game"], settings["converter_pix"], runner))
                    return settings
                def done(settings):
                    self.settings.update(settings)
                    self.move()
                self.app.start("車種データの準備", operation, done)
            else:
                def done(result):
                    # 保存が失敗した場合はアプリ側の設定を更新しない。
                    committed = {**self.app.settings, **self.settings, "setup_complete": True}
                    save_settings(committed)
                    self.settings.update(committed)
                    self.app.settings.update(committed)
                    self.app.startup_check_pending = False
                    self.close()
                    self.app.scan()
                self.app.start("初回動作確認", lambda r: blender_job(self.settings, r, {"action": "preflight"}), done)
        except (OSError, ValueError) as exc:
            messagebox.showerror("準備を進められません", str(exc), parent=self.window)

    def move(self):
        self.step += 1
        if self.window.winfo_exists():
            self.draw()

    def close(self):
        if self.app.runner:
            self.app.cancel()
            self.app.status.set("処理を中止しています。終了後にこの画面を閉じてください。")
            return
        self.timers.close()
        self.window.grab_release()
        self.window.destroy()
        self.app.setup_window = None
