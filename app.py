"""日本語GUI。通常のPythonでこのファイルを実行してください。"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import uuid
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from passenger.assets import prepare_vehicle
from passenger.build import build_project, unique_folder
from passenger.catalog import (Vehicle, legacy_vehicle_selection, records_by_passenger_side,
                               records_by_vehicle_side, records_for_selections, records_for_vehicle,
                               representative_record, scan_game, vehicle_choice)
from passenger.jobs import Runner, blender_job, blender_environment, discover_steam_games
from passenger.external import external_popen
from passenger.paths import RESOURCE_DIR, SCRIPT_DIR, check_location, owned_path
from passenger.game_data import definitions_for, clear_game_cache, storage_sizes
from passenger import __version__
from passenger.ui_timers import OwnedAfter
from passenger.storage import (copy_new, load_last_project, publish_build,
                               save_project as save_local_project)
from passenger.state import (APP_DIR, APPEARANCE_DEFAULTS, ARM_CONTROL_TARGETS,
                             BONES,
                             POSE_DEFAULTS, POSE_MODE_DEFAULT, POSE_MODE_LEGACY, TRANSFORM_DEFAULTS,
                             WRIST_OFFSET_DEFAULTS, normalized_arm_control,
                             atomic_json, fingerprint, load_model_presets, load_project, load_settings,
                             arm_control_for, new_project, normalized_bone_adjustment,
                             placement, placement_key, preserve_bone_roundoff, review_signature,
                             save_settings, snapshot, validate_project)


def vehicle_sort_key(item, column, selected):
    key, record = item
    passenger = "左助手席" if record.rhd else "右助手席"
    values = {
        "output": key in selected,
        "game": record.game.casefold(),
        "truck": record.truck.casefold(),
        "interior": record.label.casefold(),
        "hand": passenger,
    }
    return (values[column], record.game.casefold(), record.truck.casefold(),
            record.label.casefold(), passenger, key)


def output_requirement_text(issues):
    """Keep the guided output area readable even for an all-vehicle selection."""
    return "出力準備完了" if not issues else "出力前に必要: " + str(issues[0])


class App:
    def __init__(self, root, auto_scan=True):
        self.root = root
        self.root_timers = OwnedAfter(root)
        self.settings, warning = load_settings()
        self.model_presets, preset_warning = load_model_presets()
        for key, value in discover_steam_games().items():
            if not self.settings.get(key):
                self.settings[key] = value
        self.project = new_project()
        self.project_path = None
        try:
            restored = load_last_project()
            if restored:
                self.project = restored
        except (OSError, ValueError, KeyError) as exc:
            warning = (warning + "\n" if warning else "") + f"前回保存を開けません: {exc}"
        self.saved_snapshot = None
        self.closing = False
        self.records = {}
        self.current = None
        self.model_report = None
        self.vehicle_options = {}
        self.detail_window = None
        self.setup_window = None
        self.loading = False
        self.runner = None
        self.worker = None
        self.job_label = None
        self.events = queue.Queue()
        self.previews = {}
        self.scan_folder = None
        self.active_preview_id = None
        self.viewer = None
        self.viewer_stream = None
        self.work_dir = APP_DIR / "work"
        self.session_dir = self.work_dir / ("session_" + str(os.getpid()) + "_" + uuid.uuid4().hex[:8])
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.preview_command = self.session_dir / "preview_command.json"
        self.preview_ack = self.session_dir / "preview_ack.json"
        self.preview_dirty = self.session_dir / "preview_dirty.json"
        self.preview_ack_revision = None
        self.viewer_preview_id = None
        self.unapplied_preview_id = None
        self.pending_apply_request = None
        self.viewer_status_revision = None
        self.pending_preview_cleanup = []
        self.arm_result_path = self.session_dir / "arm_control_result.json"
        self.arm_result_revision = None
        self.pending_arm_result = None
        self.pending_arm_refresh = False
        self.last_folder = APP_DIR / "outputs"
        self.root.title("Passenger MOD Builder — ETS2 / ATS")
        self.root.geometry("1260x950")
        self.root.minsize(1050, 880)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.style = ttk.Style(root)
        self.style.configure(".", font=("Yu Gothic UI", 10))
        self.style.configure("Treeview", rowheight=27)
        self.style.configure("Title.TLabel", font=("Yu Gothic UI", 17, "bold"))
        self.style.configure("Hint.TLabel", foreground="#506071")
        self.style.configure("Error.TLabel", foreground="#b42318", font=("Yu Gothic UI", 10, "bold"))
        self.name = tk.StringVar(value=self.project["name"])
        self.model = tk.StringVar()
        self.vpd = tk.StringVar()
        self.search = tk.StringVar()
        self.game_filter = tk.StringVar(value="ETS2")
        self.vehicle_value = tk.StringVar()
        self.side_choice = tk.StringVar(value="right")
        self.status = tk.StringVar(value="1. 人物モデルを選択してください。")
        self.count = tk.StringVar(value="車種が未選択です")
        self.vehicle_title = tk.StringVar(value="車種を選択してください")
        self.confirmed = tk.BooleanVar()
        self.review_text = tk.StringVar(value="確認状態: 未確認")
        self.model_check_text = tk.StringVar(value="未選択")
        self.side_summary = tk.StringVar(value="車種を選ぶと左右の対象仕様数を表示します。")
        self.right_review_text = tk.StringVar(value="右助手席: 車種未選択")
        self.left_review_text = tk.StringVar(value="左助手席: 車種未選択")
        self.requirements_text = tk.StringVar(value="出力前に必要: 人物モデル、車種、Blenderで確認")
        self.next_step_text = tk.StringVar(value="次に実行する内容: 人物モデルを選択")
        self.next_action = self.pick_model
        self.preset_name = tk.StringVar()
        self.transform = {k: tk.StringVar(value=str(v)) for k, v in TRANSFORM_DEFAULTS.items()}
        self.pose = {k: tk.StringVar(value=str(v)) for k, v in POSE_DEFAULTS.items()}
        self.wrist_offsets = {k: tk.StringVar(value=str(v)) for k, v in WRIST_OFFSET_DEFAULTS.items()}
        self.arm_mode_text = tk.StringVar()
        self.appearance = {k: tk.StringVar(value=str(v)) for k, v in APPEARANCE_DEFAULTS.items()}
        self.bones = {k: tk.StringVar() for k in BONES}
        self.bone_names = []
        self.adjustment_rows = []
        self.hidden_bone_rows = []
        self.buttons = []
        self.startup_check_pending = auto_scan
        self.widgets()
        self.apply_project(clean=True)
        for variable in self.transform.values():
            variable.trace_add("write", lambda *_: self.invalidate(current_only=True))
        for variable in [*self.pose.values(), *self.wrist_offsets.values(),
                         *self.bones.values(), *self.appearance.values()]:
            variable.trace_add("write", lambda *_: self.invalidate(current_only=False))
        self.game_filter.trace_add("write", lambda *_: self.refresh_vehicle_choices())
        if warning:
            self.log(warning)
        if preset_warning:
            self.log(preset_warning)
        self.root_timers.schedule("poll", self.poll, 80)
        if auto_scan:
            if self.settings.get("setup_complete"):
                self.root_timers.schedule("startup_scan", self.startup_scan, 150)
            else:
                self.root_timers.schedule("setup", self.setup, 150)

    def widgets(self):
        menu = tk.Menu(self.root)
        files = tk.Menu(menu, tearoff=False)
        for title, callback in (("新規プロジェクト", self.new), ("モデルを選択…", self.pick_model),
                                ("VPDポーズを選択…", self.pick_vpd), ("VPDを解除", self.clear_vpd),
                                ("プロジェクトを開く…", self.open_project), ("プロジェクトを保存", self.save_project),
                                ("名前を付けて保存…", lambda: self.save_project(True)),
                                ("旧プリセットを読み込む…", self.import_legacy_preset),
                                ("出力先を選択…", self.pick_output)):
            files.add_command(label=title, command=callback)
        files.add_separator()
        files.add_command(label="終了", command=self.close)
        menu.add_cascade(label="ファイル", menu=files)
        settings = tk.Menu(menu, tearoff=False)
        settings.add_command(label="外部ツール・ゲームの場所…", command=self.settings_dialog)
        settings.add_command(label="環境チェック", command=self.preflight)
        settings.add_command(label="車種一覧を再読み込み", command=self.scan)
        settings.add_command(label="初回セットアップ・必要ツールの準備…", command=self.setup)
        settings.add_command(label="車種データを再準備", command=lambda: self.scan(force=True))
        settings.add_command(label="保存容量・キャッシュを削除…", command=self.storage_dialog)
        menu.add_cascade(label="設定", menu=settings)
        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="使い方", command=self.open_manual)
        help_menu.add_command(label="バージョン・診断情報…", command=self.diagnostics_dialog)
        help_menu.add_command(label="作業フォルダまたは出力先", command=self.open_folder)
        menu.add_cascade(label="ヘルプ", menu=help_menu)
        self.root.config(menu=menu)

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)
        ttk.Label(outer, text="Passenger MOD Builder", style="Title.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(outer, text="1. モデル選択  →  2. 車種選択  →  3. Blenderで確認・調整  →  4. MOD出力",
                  style="Hint.TLabel").grid(row=1, column=0, sticky="w", pady=(1, 9))

        flow = ttk.Frame(outer)
        flow.grid(row=3, column=0, sticky="nsew")
        flow.columnconfigure(0, weight=1)
        flow.rowconfigure(2, weight=1)

        source = ttk.LabelFrame(flow, text="1  人物モデルを選択", padding=8)
        source.grid(row=0, column=0, sticky="ew", pady=(0, 7))
        source.columnconfigure(1, weight=1)
        self.source_frame = source
        ttk.Label(source, text="モデル").grid(row=0, column=0, padx=(0, 8), sticky="w")
        ttk.Entry(source, textvariable=self.model, state="readonly").grid(row=0, column=1, sticky="ew", pady=3)
        self.button(source, "モデルを選択…", self.pick_model).grid(row=0, column=2, padx=(8, 0))
        ttk.Label(source, text="MOD名").grid(row=1, column=0, sticky="w")
        ttk.Entry(source, textvariable=self.name).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(source, textvariable=self.model_check_text, wraplength=830).grid(
            row=1, column=2, padx=(8, 0), sticky="w")
        ttk.Label(source, textvariable=self.vpd, style="Hint.TLabel", wraplength=800).grid(
            row=2, column=1, columnspan=2, sticky="w")
        ttk.Label(source, text="モデルの改変・変換・ゲーム利用・MOD再配布の許可を確認してください（使い方の利用条件参照）。",
                  style="Hint.TLabel", wraplength=940).grid(row=3, column=0, columnspan=3, sticky="w")

        vehicle = ttk.LabelFrame(flow, text="2  車種を選択（複数選択・全車種選択に対応）", padding=8)
        vehicle.grid(row=1, column=0, sticky="ew", pady=(0, 7))
        ttk.Label(vehicle, text="対象車種").grid(row=0, column=0, sticky="w")
        self.button(vehicle, "車種を選択…", self.choose_vehicles_dialog).grid(row=0, column=1, padx=(8, 0), sticky="w")
        self.button(vehicle, "車種を再読込", self.scan).grid(row=0, column=2, padx=(8, 0), sticky="w")
        ttk.Label(vehicle, textvariable=self.side_summary, wraplength=900).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        blender = ttk.LabelFrame(flow, text="3  Blenderで確認・調整", padding=8)
        blender.grid(row=2, column=0, sticky="nsew", pady=(0, 7))
        # Keep the preview and per-vehicle review pane equally useful at the
        # minimum window size as well as on wider screens.
        blender.columnconfigure(0, weight=1, uniform="blender-review")
        blender.columnconfigure(1, weight=1, uniform="blender-review")
        blender.rowconfigure(1, weight=1)
        side_row = ttk.Frame(blender)
        side_row.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(side_row, text="下のタブで調整する助手席側を切り替えます。").pack(side="left")
        ttk.Label(side_row, textvariable=self.vehicle_title, style="Hint.TLabel").pack(side="left", padx=12)
        self.preview_button = self.button(side_row, "Blenderで確認", self.preview, "着座プレビュー")
        self.preview_button.pack(side="right")
        self.button(side_row, "モデルの詳細設定", self.show_details).pack(side="right", padx=(0, 8))

        side_tabs = ttk.Notebook(blender, width=480, height=330)
        side_tabs.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=(7, 0))
        self.side_tabs = side_tabs
        self.preview_frame = side_tabs
        self.side_tab_frames = {}
        self.preview_labels = {}
        for side, title, status_var in (("right", "右助手席", self.right_review_text),
                                        ("left", "左助手席", self.left_review_text)):
            tab = ttk.Frame(side_tabs, padding=4)
            tab.columnconfigure(0, weight=1)
            tab.rowconfigure(0, weight=1)
            label = ttk.Label(tab, text="車種と助手席側を選ぶとプレビューできます。", anchor="center")
            label.grid(row=0, column=0, sticky="nsew")
            ttk.Label(tab, textvariable=status_var, style="Hint.TLabel").grid(
                row=1, column=0, sticky="w", padx=4, pady=(2, 0))
            side_tabs.add(tab, text=title)
            self.side_tab_frames[side] = tab
            self.preview_labels[side] = label
        self.preview_label = self.preview_labels["right"]
        self.preview_images = {}
        self.preview_image_paths = {}
        side_tabs.bind("<<NotebookTabChanged>>", self.choose_side_tab)
        side_status = ttk.LabelFrame(blender, text="左右の確認状態", padding=10, width=480)
        side_status.grid(row=1, column=1, sticky="nsew", padx=(6, 0), pady=(7, 0))
        self.side_status = side_status
        ttk.Label(side_status, textvariable=self.right_review_text, wraplength=330).pack(anchor="w", pady=4)
        ttk.Label(side_status, textvariable=self.left_review_text, wraplength=330).pack(anchor="w", pady=4)
        ttk.Label(side_status, text="選択車種ごとの確認状態（行をクリックして確認対象を切り替えます）",
                  style="Hint.TLabel", wraplength=400).pack(anchor="w", pady=(6, 2))
        review_list = ttk.Frame(side_status)
        review_list.pack(fill="both", expand=True, pady=(0, 4))
        self.vehicle_review_tree = ttk.Treeview(review_list, columns=("game", "truck", "right", "left"),
                                                show="headings", height=6)
        for column, title, width in (("game", "ゲーム", 48), ("truck", "車種", 104),
                                     ("right", "右", 166), ("left", "左", 166)):
            self.vehicle_review_tree.heading(column, text=title)
            self.vehicle_review_tree.column(column, width=width, anchor="center" if column != "truck" else "w")
        review_scroll = ttk.Scrollbar(review_list, command=self.vehicle_review_tree.yview)
        self.vehicle_review_tree.configure(yscrollcommand=review_scroll.set)
        self.vehicle_review_tree.tag_configure("current", background="#dceeff")
        self.vehicle_review_tree.bind("<<TreeviewSelect>>", self.choose_review_vehicle)
        self.vehicle_review_tree.pack(side="left", fill="both", expand=True)
        review_scroll.pack(side="right", fill="y")
        ttk.Separator(side_status).pack(fill="x", pady=8)
        ttk.Label(side_status, text="人物全体の移動・回転・Scaleと、腕・手首・指をBlender右側の「助手席」パネルで調整します。",
                  style="Hint.TLabel").pack(anchor="w")

        output = ttk.LabelFrame(flow, text="4  MODを出力", padding=8)
        output.grid(row=3, column=0, sticky="ew", pady=(0, 7))
        self.output_frame = output
        output.columnconfigure(0, weight=1)
        # The full issue list can be dozens of rows when all vehicles are
        # selected.  This area deliberately stays at two concise lines.
        output.configure(height=72)
        output.grid_propagate(False)
        ttk.Label(output, textvariable=self.requirements_text, wraplength=960).grid(row=0, column=0, sticky="w")
        ttk.Label(output, textvariable=self.next_step_text, style="Hint.TLabel", wraplength=960).grid(
            row=1, column=0, sticky="w", pady=(4, 0))

        footer = ttk.Frame(outer)
        footer.grid(row=4, column=0, sticky="ew")
        self.next_button = self.button(footer, "人物モデルを選択", self.run_next_action)
        self.next_button.pack(side="left", padx=(0, 8), ipady=4)
        self.button(footer, "セーブ", self.save_project).pack(side="left", padx=(0, 8), ipady=4)
        self.button(footer, "処理ログ", lambda: self.show_details("処理ログ")).pack(side="left", ipady=4)
        self.cancel_button = ttk.Button(footer, text="処理を中止", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="right")
        self.footer = footer
        self.progress = ttk.Progressbar(outer, mode="indeterminate")
        self.progress.grid(row=5, column=0, sticky="ew", pady=(8, 3))
        self.status_label = ttk.Label(outer, textvariable=self.status, wraplength=1120)
        self.status_label.grid(row=6, column=0, sticky="w")

        self.build_details()
        self.update_arm_controls_ui()
        self.update_workflow()

    def build_details(self):
        window = tk.Toplevel(self.root)
        window.title("モデルの詳細設定 — Passenger MOD Builder")
        window.geometry("900x760")
        window.withdraw()
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        self.detail_window = window
        self.tabs = ttk.Notebook(window)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=10)
        pose_tab, bone_tab = ttk.Frame(self.tabs, padding=10), ttk.Frame(self.tabs, padding=10)
        adjustment_tab, appearance_tab = ttk.Frame(self.tabs, padding=10), ttk.Frame(self.tabs, padding=10)
        log_tab = ttk.Frame(self.tabs, padding=8)
        for frame, title in ((pose_tab, "姿勢"), (bone_tab, "骨の対応"),
                             (adjustment_tab, "髪・しっぽ・耳・服"), (appearance_tab, "見え方"),
                             (log_tab, "処理ログ")):
            self.tabs.add(frame, text=title)
        self.detail_tabs = {self.tabs.tab(tab, "text"): tab for tab in self.tabs.tabs()}

        ttk.Label(pose_tab, text="人物全体の位置・回転・ScaleはBlenderで調整します。",
                  style="Hint.TLabel").pack(anchor="w", pady=(0, 8))
        pose_frame = ttk.LabelFrame(pose_tab, text="着座姿勢補正（度・左右共通）", padding=8)
        pose_frame.pack(fill="x")
        self.pose_frame = pose_frame
        self.position_form = pose_frame
        self.arm_angle_widgets, self.wrist_widgets = {}, {}
        for row, (key, label) in enumerate((("back", "背中"), ("hip", "股関節"), ("knee", "膝"))):
            ttk.Label(pose_frame, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Spinbox(pose_frame, textvariable=self.pose[key], from_=-90, to=90,
                        increment=2, width=10).grid(row=row, column=1, padx=8, pady=3)
        self.button(pose_tab, "姿勢を初期値へ", self.reset_pose).pack(anchor="w", pady=10)

        self.analysis_label = ttk.Label(
            bone_tab, text="モデル選択後に自動検出します。空欄の主要骨を補ってください。",
            wraplength=820, style="Hint.TLabel")
        self.analysis_label.pack(anchor="w", pady=(0, 6))
        bone_form = ttk.Frame(bone_tab)
        bone_form.pack(fill="x")
        bone_form.columnconfigure(1, weight=1)
        self.bone_boxes = {}
        for row, (key, label) in enumerate(BONES.items()):
            ttk.Label(bone_form, text=label).grid(row=row, column=0, sticky="w", pady=2)
            widget = ttk.Combobox(bone_form, textvariable=self.bones[key], values=("",), width=40)
            widget.grid(row=row, column=1, sticky="ew", padx=(6, 0), pady=2)
            self.bone_boxes[key] = widget

        adjustment_canvas = tk.Canvas(adjustment_tab, highlightthickness=0)
        adjustment_timers = self.adjustment_timers = OwnedAfter(adjustment_canvas)
        adjustment_scroll = ttk.Scrollbar(adjustment_tab, orient="vertical", command=adjustment_canvas.yview)
        adjustment_canvas.configure(yscrollcommand=adjustment_scroll.set)
        adjustment_scroll.pack(side="right", fill="y")
        adjustment_canvas.pack(side="left", fill="both", expand=True)
        adjustment_body = ttk.Frame(adjustment_canvas)
        adjustment_item = adjustment_canvas.create_window((0, 0), window=adjustment_body, anchor="nw")
        scroll_tag = "PassengerAdjustmentWheel" + str(adjustment_canvas)
        def update_adjustment_scroll(_event=None):
            # A region shorter than the viewport can move away from its origin.
            height = max(adjustment_body.winfo_reqheight(), adjustment_canvas.winfo_height())
            adjustment_canvas.configure(scrollregion=(0, 0, adjustment_canvas.winfo_width(), height))
            if adjustment_body.winfo_reqheight() <= adjustment_canvas.winfo_height():
                adjustment_canvas.yview_moveto(0)
            # Scroll before combobox class bindings can change a bone selection.
            # This tag belongs only to descendants of this pane.
            pending = [adjustment_body]
            while pending:
                widget = pending.pop()
                tags = widget.bindtags()
                if scroll_tag not in tags:
                    widget.bindtags((scroll_tag, *tags))
                pending.extend(widget.winfo_children())

        def resize_adjustment_canvas(event):
            adjustment_canvas.itemconfigure(adjustment_item, width=event.width)
            update_adjustment_scroll()

        adjustment_body.bind("<Configure>", update_adjustment_scroll)
        adjustment_canvas.bind("<Configure>", resize_adjustment_canvas)
        adjustment_canvas.bind_class(scroll_tag, "<Configure>",
                                     lambda _event: adjustment_timers.schedule("scroll", update_adjustment_scroll))
        self.update_adjustment_scroll = update_adjustment_scroll
        def wheel(event):
            if not adjustment_canvas.winfo_viewable():
                return None
            pointer_x, pointer_y = adjustment_canvas.winfo_pointerxy()
            left, top = adjustment_canvas.winfo_rootx(), adjustment_canvas.winfo_rooty()
            if not (left <= pointer_x < left + adjustment_canvas.winfo_width() and
                    top <= pointer_y < top + adjustment_canvas.winfo_height()):
                return None
            if adjustment_body.winfo_reqheight() <= adjustment_canvas.winfo_height():
                adjustment_canvas.yview_moveto(0)
                return "break"
            if event.delta:
                adjustment_canvas.yview_scroll(-int(event.delta / 120), "units")
            elif event.num in (4, 5):
                adjustment_canvas.yview_scroll(-1 if event.num == 4 else 1, "units")
            return "break"
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            adjustment_canvas.bind(sequence, wheel)
            adjustment_canvas.bind_class(scroll_tag, sequence, wheel)
        self.adjustment_canvas = adjustment_canvas
        ttk.Label(adjustment_body, text="服・髪や胴体・脚・腕・指のボーンを、Blenderの「補助」で回転・移動してください。\n"
                  "「アプリへ反映」で変更した全ボーンを自動登録します。調整は全車種で共通です。\n"
                  "編集後はBlenderの「アプリへ反映」を押してからセーブしてください。",
                  style="Hint.TLabel").pack(anchor="w", pady=(0, 6))
        adjustment_buttons = ttk.Frame(adjustment_body)
        adjustment_buttons.pack(fill="x")
        self.button(adjustment_buttons, "調整を追加", self.add_adjustment).pack(side="left")
        self.button(adjustment_buttons, "左右ペアを複製", self.duplicate_adjustment_pair).pack(side="left", padx=5)
        self.button(adjustment_buttons, "すべてリセット", self.clear_adjustments).pack(side="left")
        ttk.Label(adjustment_body, text="ボーン").pack(anchor="w", pady=(7, 1))
        self.adjustment_form = ttk.Frame(adjustment_body)
        self.adjustment_form.pack(fill="x")

        hidden = ttk.LabelFrame(adjustment_body, text="非表示アクセサリ（プレビュー・MOD出力に反映）", padding=8)
        hidden.pack(fill="x", pady=(14, 0))
        ttk.Label(hidden, text="選んだボーンと同名グループ・子ボーンの面を除外します。"
                  "例: Witch_Hat.001 は Witch_Hat 系全体を対象にします。",
                  style="Hint.TLabel", wraplength=780).pack(anchor="w", pady=(0, 6))
        hidden_buttons = ttk.Frame(hidden)
        hidden_buttons.pack(fill="x")
        self.button(hidden_buttons, "非表示に追加", self.add_hidden_bone).pack(side="left")
        self.button(hidden_buttons, "すべて表示", self.clear_hidden_bones).pack(side="left", padx=5)
        self.hidden_bone_form = ttk.Frame(hidden)
        self.hidden_bone_form.pack(fill="x", pady=(5, 0))

        ttk.Label(appearance_tab, text="ゲーム内照明への人物の反応を調整します。",
                  style="Hint.TLabel").pack(anchor="w", pady=(0, 8))
        appearance_form = ttk.Frame(appearance_tab)
        appearance_form.pack(fill="x")
        for row, (key, label, start, end, step) in enumerate((
                ("brightness", "明るさ (%)", 50, 150, 5),
                ("ambient", "暗所補正", 0, 1, 0.05))):
            ttk.Label(appearance_form, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Spinbox(appearance_form, textvariable=self.appearance[key], from_=start, to=end,
                        increment=step, width=10).grid(row=row, column=1, padx=8)
        self.button(appearance_tab, "見え方を初期値へ", self.reset_appearance).pack(anchor="w", pady=10)

        self.logbox = tk.Text(log_tab, wrap="word", state="disabled", font=("Yu Gothic UI", 9), width=45)
        log_scroll = ttk.Scrollbar(log_tab, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=log_scroll.set)
        self.logbox.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def show_details(self, tab_name=None):
        if tab_name and tab_name in self.detail_tabs:
            self.tabs.select(self.detail_tabs[tab_name])
        self.detail_window.deiconify()
        self.detail_window.lift()

    def update_arm_controls_ui(self):
        control = normalized_arm_control(self.project.get("arm_control"),
                                         legacy="arm_control" not in self.project)
        target_mode = control["mode"] == ARM_CONTROL_TARGETS
        state = "disabled" if target_mode else "normal"
        for widget in [*self.arm_angle_widgets.values(), *self.wrist_widgets.values()]:
            widget.configure(state=state)
        if target_mode:
            linked = "左右連動" if control["linked"] else "左右個別"
            self.arm_mode_text.set(f"Blenderハンドル方式（{linked}）。手首回転と指もBlenderで調整します。")
        else:
            self.arm_mode_text.set("従来方式。Blenderで手を反映するとハンドル方式へ切り替わります。")

    def button(self, parent, text, command, failure_label="入力"):
        def guarded():
            if self.runner is None:
                try:
                    command()
                except (ValueError, OSError, KeyError) as exc:
                    self.show_failure(failure_label, str(exc), self.last_folder)
        widget = ttk.Button(parent, text=text, command=guarded)
        self.buttons.append(widget)
        return widget

    def set_buttons_state(self, state):
        # Accessory/adjustment rows destroy their buttons when removed.
        self.buttons = [widget for widget in self.buttons if widget.winfo_exists()]
        for widget in self.buttons:
            widget.configure(state=state)

    def log(self, message):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", str(message) + "\n")
        if int(self.logbox.index("end-1c").split(".")[0]) > 1800:
            self.logbox.delete("1.0", "300.0")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def start(self, label, operation, done):
        if self.runner is not None:
            return
        self.work_dir.mkdir(parents=True, exist_ok=True)
        if label == "着座プレビュー":
            free = shutil.disk_usage(self.work_dir).free
            minimum = 1024 ** 3
            if free < minimum:
                raise OSError(f"作業フォルダ {self.work_dir} の空き容量が不足しています "
                              f"(現在 {free / 1024 ** 3:.2f} GiB、プレビュー開始には 1 GiB 必要)。"
                              "ツールを置いたドライブの空き容量を増やしてください。")
        folder = unique_folder(getattr(self, "session_dir", self.work_dir), label)
        self.last_folder = folder
        runner = Runner(folder, lambda text: self.events.put(("log", text)))
        self.set_buttons_state("disabled")
        self.runner = runner
        self.job_label = label
        self.status.set(label + "…")
        self.progress.start(12)
        self.cancel_button.configure(state="normal")
        def work():
            try:
                result = operation(runner)
                self.events.put(("done", (done, result)))
            except InterruptedError as exc:
                self.events.put(("cancelled", (label, str(exc), folder)))
            except Exception as exc:
                import traceback
                try:
                    (folder / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
                except OSError as log_error:
                    self.events.put(("log", f"エラーログを保存できません: {log_error}"))
                self.events.put(("failed", (label, str(exc), folder)))
        self.worker = threading.Thread(target=work, daemon=True)
        try:
            self.worker.start()
        except Exception:
            self.worker = None
            self.runner = None
            self.job_label = None
            self.progress.stop()
            self.cancel_button.configure(state="disabled", text="処理を中止")
            self.set_buttons_state("normal")
            raise

    def show_failure(self, label, message, folder):
        titles = {"着座プレビュー": "プレビューを作成できません",
                  "MOD出力": "MODを出力できません",
                  "モデル確認": "モデルを確認できません",
                  "車種読込": "車種を読み込めません",
                  "環境確認": "外部ツールを確認できません",
                  "入力": "入力内容を確認してください"}
        title = titles.get(label, label + "を完了できません")
        lower = message.casefold()
        toyseat_error = "toyseat" in lower
        action_text = "該当設定を開く"
        if any(word in lower for word in ("空き容量", "空き領域", "no space left", "disk is full", "winerror 112")):
            next_text, action = "ツールを置いたドライブの空き容量を増やしてください。", lambda: None
        elif toyseat_error:
            next_text, action = ("この車種・助手席側の基準点を検出できません。車種データを更新して「車種を再読込」するか、"
                                 "この車種を出力対象から外してください。"), self.scan
        elif "先に車種を再読込" in message:
            next_text, action = "車種一覧を読み込んでから、対象車種を選択してください。", self.scan
            action_text = "車種を読み込む"
        elif any(word in lower for word in ("blender", "conversion tools", "converterpix", "パス", "場所")):
            next_text, action = "外部ツール・ゲームの場所を確認してください。", self.settings_dialog
        elif "車外側にtoyseat" in message:
            next_text, action = ("この車種は車外基準点がありません。更新後は車内プレビューだけで確認できます。"
                                 "アプリを再起動して、もう一度Blenderで確認してください。"), lambda: None
        elif any(word in message for word in ("骨", "テクスチャ", "モデル")):
            next_text, action = "詳細設定の「骨の対応」と元モデルを確認してください。", \
                lambda: self.show_details("骨の対応")
        elif "プレビュー" in message or "確認" in message:
            next_text, action = "画面の不足項目に従い、右・左助手席をBlenderで確認してください。", \
                lambda: None
        else:
            next_text, action = "処理ログの末尾を確認してください。", lambda: self.show_details("処理ログ")
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.columnconfigure(0, weight=1)
        body = ttk.Frame(dialog, padding=16)
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=title, font=("Yu Gothic UI", 13, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(body, text="原因", font=("Yu Gothic UI", 10, "bold")).grid(row=1, column=0, sticky="w", pady=(12, 2))
        ttk.Label(body, text=message[:2500], style="Error.TLabel", wraplength=680,
                  justify="left").grid(row=2, column=0, sticky="w")
        missing = self.workflow_issues(for_build=label == "MOD出力")
        missing_text = ("・" + message[:1000] if toyseat_error
                        else "\n".join("・" + item for item in missing) if missing
                        else "・" + message[:1000])
        ttk.Label(body, text="不足している項目", font=("Yu Gothic UI", 10, "bold")).grid(
            row=3, column=0, sticky="w", pady=(12, 2))
        ttk.Label(body, text=missing_text, wraplength=680, justify="left").grid(row=4, column=0, sticky="w")
        ttk.Label(body, text="次の操作", font=("Yu Gothic UI", 10, "bold")).grid(row=5, column=0, sticky="w", pady=(12, 2))
        ttk.Label(body, text=next_text, wraplength=680).grid(row=6, column=0, sticky="w")
        ttk.Label(body, text="作業フォルダ: " + str(folder), style="Hint.TLabel",
                  wraplength=680).grid(row=7, column=0, sticky="w", pady=(12, 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=8, column=0, sticky="e", pady=(16, 0))
        ttk.Button(buttons, text=action_text, command=lambda: (dialog.destroy(), action())).pack(side="left")
        ttk.Button(buttons, text="処理ログを開く",
                   command=lambda: (dialog.destroy(), self.show_details("処理ログ"))).pack(side="left", padx=6)
        ttk.Button(buttons, text="閉じる", command=dialog.destroy).pack(side="left")

    def read_arm_result(self):
        if not self.arm_result_path.is_file():
            return
        try:
            data = json.loads(self.arm_result_path.read_text(encoding="utf-8-sig"))
            revision = int(data.get("revision", 0))
        except (OSError, ValueError, TypeError):
            return
        if revision and revision != self.arm_result_revision:
            self.arm_result_revision = revision
            self.pending_arm_result = data

    def apply_arm_result(self, data):
        self.gather()
        # A user can switch the UI tab while Blender keeps its current preview.
        # Route edits by their preview's vehicle, never by the selected tab.
        current_record = self.records.get(data.get("vehicle_key"))
        preview = self.previews.get(data.get("vehicle_key"), {})
        current_signature = review_signature(self.project, current_record) if current_record else None
        active_id = getattr(self, "active_preview_id", None)
        expected_model = str(Path(self.model.get()).resolve()) if self.model.get() else ""
        received_model = str(Path(data.get("model", "")).resolve()) if data.get("model") else ""
        if (current_record is None or current_record.key not in self.project.get("selected", []) or
                (active_id is not None and data.get("preview_id") != active_id) or
                not data.get("preview_id") or data.get("preview_id") != preview.get("preview_id") or
                data.get("review_signature") != preview.get("signature") or
                data.get("review_signature") != current_signature or
                received_model != expected_model):
            self.log("古い、または別モデル・別車両の腕調整結果を無視しました。")
            if hasattr(self, "preview_dirty"):
                atomic_json(self.preview_dirty, {"preview_id": data.get("preview_id"), "dirty": True})
            return
        control = normalized_arm_control(data.get("arm_control"))
        control["mode"] = ARM_CONTROL_TARGETS
        candidate = copy.deepcopy(self.project)
        candidate["arm_control"] = control
        candidate["pose"]["arm"] = 0.0
        candidate["pose"]["elbow"] = 0.0
        candidate["wrist_offsets"] = copy.deepcopy(WRIST_OFFSET_DEFAULTS)
        adjustments = data.get("bone_adjustments")
        bones_changed = False
        if isinstance(adjustments, list):
            mode = data.get("bone_adjustment_mode", "legacy_local_matrix")
            previous_mode = candidate.get("bone_adjustment_mode", "legacy_local_matrix")
            if mode == previous_mode:
                adjustments = preserve_bone_roundoff(candidate.get("bone_adjustments", []), adjustments)
            bones_changed = (adjustments != candidate.get("bone_adjustments", []) or mode != previous_mode)
            candidate["bone_adjustments"] = copy.deepcopy(adjustments)
            candidate["bone_adjustment_mode"] = mode
        candidate.pop("hand_shape", None)
        # A Blender edit belongs to this vehicle/side.  Freeze the pose used
        # by every already reviewed vehicle before changing the default for
        # unreviewed ones, so their confirmation remains meaningful.
        current_key = placement_key(current_record)
        seen = set()
        for known in self.records.values():
            key = placement_key(known)
            if key in seen or key == current_key:
                continue
            seen.add(key)
            previous = self.project.get("placements", {}).get(key)
            saved = candidate.get("placements", {}).get(key)
            if previous and saved and saved.get("confirmed"):
                saved.setdefault("arm_control", copy.deepcopy(
                    normalized_arm_control(previous.get("arm_control", self.project.get("arm_control")))))
        config = placement(candidate, current_record)
        config["arm_control"] = copy.deepcopy(control)
        config["confirmed"] = False
        config.pop("review_signature", None)
        received_transform = data.get("transform")
        if isinstance(received_transform, dict):
            for key, default in TRANSFORM_DEFAULTS.items():
                config[key] = float(received_transform.get(key, config.get(key, default)))
        validate_project(candidate)
        if self.current != current_record.key:
            self.select_vehicle_side(current_record.game, current_record.truck,
                                     "left" if current_record.rhd else "right")
        self.loading = True
        self.project = candidate
        self.pose["arm"].set("0.0")
        self.pose["elbow"].set("0.0")
        for key, variable in self.wrist_offsets.items():
            variable.set(str(WRIST_OFFSET_DEFAULTS[key]))
        current_config = placement(candidate, self.records[self.current])
        for key, variable in getattr(self, "transform", {}).items():
            variable.set(str(current_config.get(key, TRANSFORM_DEFAULTS[key])))
        if bones_changed:
            self.load_adjustments(candidate["bone_adjustments"])
        self.update_arm_controls_ui()
        self.loading = False
        self.invalidate(not bones_changed)
        self.status.set("Blenderの人物配置・腕・指・補助ボーンを反映しました。正式なプレビューを再生成します。")
        self.pending_arm_refresh = True

    def poll(self):
        try:
            self._poll()
        finally:
            self.root_timers.schedule("poll", self.poll, 100)

    def _poll(self):
        try:
            while True:
                try:
                    kind, value = self.events.get_nowait()
                except queue.Empty:
                    if self.runner is None or self.worker is None or self.worker.is_alive():
                        break
                    # 終了確認より前の空キューは、結果がない証拠ではない。
                    # 終了したワーカーからはもう通知されないので、再確認して
                    # 本当に結果がない場合だけ疑似失敗を一度生成する。
                    try:
                        kind, value = self.events.get_nowait()
                    except queue.Empty:
                        self.events.put(("failed", (self.job_label or "処理",
                                                    "作業スレッドが結果を返さず終了しました。",
                                                    self.last_folder)))
                        break
                if kind == "log":
                    self.log(value)
                else:
                    finished_folder = self.runner.folder if self.runner else self.last_folder
                    finished_label = self.job_label
                    self.runner = None
                    self.worker = None
                    self.job_label = None
                    self.progress.stop()
                    self.cancel_button.configure(state="disabled", text="処理を中止")
                    self.set_buttons_state("normal")
                    if kind == "done":
                        callback, result = value
                        if finished_label == "MOD出力":
                            # Publishing has finished; free conversion data before
                            # the completion dialog can remain open.
                            self.remove_job_folder(finished_folder)
                        self.status.set("処理が完了しました。")
                        try:
                            callback(result)
                            if finished_label not in {"MOD出力", "着座プレビュー", "車種読込"}:
                                self.remove_job_folder(finished_folder)
                        except Exception as exc:
                            self.log(str(exc))
                            self.status.set("結果の表示に失敗しました。ログを確認してください。")
                    elif kind == "cancelled":
                        label, message, folder = value
                        self.log(message)
                        self.archive_failed_job(folder)
                        self.status.set(f"{label}を中止しました。ログ: {APP_DIR / 'logs'}")
                    else:
                        label, message, folder = value
                        self.log(message)
                        self.archive_failed_job(folder)
                        self.status.set("処理を終了しました。ログ: " + str(APP_DIR / "logs"))
                        self.show_failure(label, message, APP_DIR / "logs")
                    self.update_workflow()
        except queue.Empty:
            pass
        self.read_arm_result()
        if hasattr(self, "preview_ack"):
            self.read_preview_ack()
            self.read_viewer_status()
        if self.pending_arm_result is not None and self.runner is None:
            data, self.pending_arm_result = self.pending_arm_result, None
            try:
                self.apply_arm_result(data)
            except (OSError, ValueError, KeyError) as exc:
                self.log("腕調整結果を適用できません: " + str(exc))
                self.status.set("腕調整結果を適用できません。処理ログを確認してください。")
        if self.pending_arm_refresh and self.runner is None:
            self.pending_arm_refresh = False
            try:
                # Only a preview regenerated after Blender's explicit
                # \"アプリへ反映\" becomes a formal confirmation.
                self.preview(confirm=True)
            except (OSError, ValueError, KeyError) as exc:
                self.log("腕調整後のプレビューを開始できません: " + str(exc))
                self.status.set("腕調整を反映しましたが、プレビューを開始できませんでした。")

    def cancel(self):
        if self.runner:
            self.runner.cancel.set()
            self.cancel_button.configure(state="disabled", text="中止処理中…")
            self.status.set("中止しています…")

    def remove_job_folder(self, folder):
        folder = Path(folder).resolve()
        if folder.parent != self.session_dir.resolve():
            return
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            self.log(f"作業データを削除できません: {folder}: {exc}")

    def archive_failed_job(self, folder):
        folder = Path(folder)
        logs = APP_DIR / "logs"
        logs.mkdir(exist_ok=True)
        for name in ("error.log", "process.log"):
            source = folder / name
            if source.is_file():
                try:
                    shutil.copy2(source, logs / ("last_" + name))
                except OSError as exc:
                    self.log(f"ログを保管できません: {exc}")
        self.remove_job_folder(folder)

    def read_preview_ack(self):
        if not self.preview_ack.is_file():
            return
        try:
            data = json.loads(self.preview_ack.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("preview_id") != self.active_preview_id:
            return
        self.viewer_preview_id = data.get("preview_id")
        pending = getattr(self, "pending_apply_request", None)
        if pending and data.get("apply_request_id") == pending["request_id"]:
            self.pending_apply_request = None
            if data.get("apply_error"):
                self.log("Blenderの確認結果を反映できません: " + data["apply_error"])
                self.status.set(data["apply_error"])
        current = Path(data.get("blend", "")).resolve().parent
        for folder in self.pending_preview_cleanup:
            if Path(folder).resolve() != current:
                self.remove_job_folder(folder)
        self.pending_preview_cleanup.clear()

    def read_viewer_status(self):
        dirty_id = None
        try:
            data = json.loads(self.preview_dirty.read_text(encoding="utf-8"))
            if data.get("dirty"):
                dirty_id = data.get("preview_id")
        except (OSError, ValueError):
            pass
        self.unapplied_preview_id = dirty_id
        running = bool(self.viewer and self.viewer.poll() is None)
        if not running and self.pending_apply_request:
            self.pending_apply_request = None
            self.status.set("Blenderが終了しました。次のボタンで表示し直してください。")
        revision = (self.viewer_preview_id, dirty_id, running,
                    bool(self.pending_apply_request), bool(self.runner))
        if revision != self.viewer_status_revision:
            self.viewer_status_revision = revision
            self.update_workflow()

    def gather(self):
        self.project["name"] = self.name.get().strip() or "Passenger"
        self.project["model"] = self.model.get()
        self.project["vpd"] = self.vpd.get()
        self.project["pose"] = {k: float(v.get()) for k, v in self.pose.items()}
        self.project["wrist_offsets"] = {k: float(v.get()) for k, v in self.wrist_offsets.items()}
        self.project.pop("hand_shape", None)
        self.project["appearance"] = {k: float(v.get()) for k, v in self.appearance.items()}
        self.project["bone_map"] = {k: v.get().strip() for k, v in self.bones.items() if v.get().strip()}
        self.project["bone_adjustments"] = [
            normalized_bone_adjustment({"bone": row["bone"].get().strip(),
             "x": row["x"].get(), "y": row["y"].get(), "z": row["z"].get(),
             "translation": row["translation"]})
            for row in self.adjustment_rows if row["bone"].get().strip()]
        self.project["hidden_bone_groups"] = list(dict.fromkeys(
            row["bone"].get().strip() for row in self.hidden_bone_rows
            if row["bone"].get().strip()))
        if self.current:
            config = placement(self.project, self.records.get(self.current, self.current))
            config.update({k: float(v.get()) for k, v in self.transform.items()})
            config["confirmed"] = self.confirmed.get()

    def mark_project_clean(self):
        # 保存/読込/新規時も実際のUIから同じ正規化を通す。
        self.gather()
        self.saved_snapshot = copy.deepcopy(self.project)

    def project_has_changes(self):
        try:
            self.gather()
        except (ValueError, KeyError, tk.TclError):
            # 数値入力途中などの不正値を未編集扱いにしない。
            return True
        return self.saved_snapshot != self.project

    def invalidate(self, current_only):
        if self.loading:
            return
        try:
            self.gather()
        except (ValueError, KeyError):
            pass
        keys = [self.current] if current_only else list(self.project["placements"])
        for key in keys:
            if key:
                vehicle = self.records.get(key, key)
                placement(self.project, vehicle)["confirmed"] = False
        for key, preview in self.previews.items():
            if not current_only or key == self.current:
                preview["invalidated"] = True
        self.confirmed.set(False)
        self.review_text.set("確認状態: 未確認（プレビュー更新が必要）")
        self.update_workflow()

    def selected_vehicle_records(self):
        return records_for_selections(list(self.records.values()), self.project)

    def current_vehicle_records(self):
        current = [record for record in self.selected_vehicle_records()
                   if record.game == self.game_filter.get() and record.truck == self.vehicle_value.get()]
        if current:
            return current
        selected = self.selected_vehicle_records()
        if selected:
            first = selected[0]
            return [record for record in selected if record.game == first.game and record.truck == first.truck]
        return []

    def selected_side_records(self):
        return records_by_passenger_side(self.current_vehicle_records())

    def selected_vehicle_sides(self):
        return records_by_vehicle_side(self.selected_vehicle_records())

    def next_pending_vehicle_side(self, groups=None):
        groups = groups if groups is not None else self.selected_vehicle_sides()
        # Finish a displayed, unreflected side before opening another preview.
        if getattr(self, "viewer_preview_id", None):
            for key, records in groups.items():
                if self.side_review_stage(key[2], records) in {"waiting", "edited"}:
                    return (*key, records)
        order = {"right": 0, "left": 1}
        for key in sorted(groups, key=lambda item: (item[0], item[1], order.get(item[2], 9))):
            records = groups[key]
            if not self.side_is_confirmed(key[2], records):
                return (*key, records)
        return None

    def model_issues(self):
        path = Path(self.model.get()) if self.model.get() else None
        if path is None or not path.is_file():
            return ["人物モデルが未選択です"]
        if self.model_report is None:
            return ["人物モデルの骨とテクスチャを確認中、または未確認です"]
        target_mode = normalized_arm_control(self.project.get("arm_control"))["mode"] == ARM_CONTROL_TARGETS
        arm_keys = {side + key for side in ("left", "right")
                    for key in ("UpperArm", "LowerArm", "Hand")}
        blocking = [key for key in self.model_report.get("missing_bones", [])
                    if (not target_mode or key not in arm_keys)
                    and (key not in self.bones or not self.bones[key].get().strip())]
        issues = []
        if blocking:
            issues.append("主要骨が未対応です: " + "、".join(BONES.get(key, key) for key in blocking))
        invalid = [BONES.get(key, key) for key, variable in self.bones.items()
                   if variable.get().strip() and self.bone_names
                   and variable.get().strip() not in self.bone_names]
        if invalid:
            issues.append("指定した骨がモデル内にありません: " + "、".join(invalid))
        invalid_hidden = [row["bone"].get().strip() for row in getattr(self, "hidden_bone_rows", [])
                          if row["bone"].get().strip() and self.bone_names
                          and row["bone"].get().strip() not in self.bone_names]
        if invalid_hidden:
            issues.append("非表示対象のボーンがモデル内にありません: " + "、".join(invalid_hidden))
        if self.model_report.get("missing_images"):
            issues.append(f"テクスチャが{len(self.model_report['missing_images'])}件不足しています")
        return issues

    def side_is_confirmed(self, side, records=None):
        records = records if records is not None else self.selected_side_records().get(side, [])
        record = representative_record(records)
        if record is None:
            return True
        preview = getattr(self, "previews", {}).get(record.key, {})
        if (getattr(self, "unapplied_preview_id", None) is not None and
                preview.get("preview_id") == self.unapplied_preview_id):
            return False
        config = placement(self.project, record)
        return bool(config.get("confirmed") and
                    (config.get("review_signature") == review_signature(self.project, record) or
                     config.get("legacy_direct_review")))

    def side_review_stage(self, side, records=None):
        records = records if records is not None else self.selected_side_records().get(side, [])
        record = representative_record(records)
        if record is None:
            return "none"
        preview = self.previews.get(record.key, {})
        live = (preview.get("preview_id") is not None and
                preview.get("preview_id") == getattr(self, "active_preview_id", None) and
                preview.get("preview_id") == getattr(self, "viewer_preview_id", None) and
                getattr(self, "viewer", None) and self.viewer.poll() is None)
        if live and preview.get("preview_id") == getattr(self, "unapplied_preview_id", None):
            return "edited"
        if self.side_is_confirmed(side, records):
            return "confirmed"
        if preview.get("invalidated") or preview.get("signature") != review_signature(self.project, record):
            return "stale" if preview else "pending"
        return "waiting" if live else "pending"

    def side_review_label(self, stage):
        return {"none": "対象なし", "pending": "未確認（Blenderで表示）",
                "waiting": "Blender表示中・反映待ち", "edited": "Blender調整中・反映待ち",
                "stale": "設定変更・再確認が必要", "confirmed": "確認済み"}[stage]

    def refresh_side_preview(self, side, records):
        record = representative_record(records)
        stage = self.side_review_stage(side, records)
        side_label = "左助手席" if side == "left" else "右助手席"
        label = self.preview_labels[side]
        preview = self.previews.get(record.key, {}) if record else {}
        path = preview.get("image", "")
        valid = record and not preview.get("invalidated") and preview.get("signature") == review_signature(self.project, record)
        if valid and stage in {"waiting", "confirmed"} and Path(path).is_file():
            if self.preview_image_paths.get(side) != path:
                self.preview_images[side] = tk.PhotoImage(file=path).subsample(3)
                self.preview_image_paths[side] = path
            label.configure(image=self.preview_images[side], text="")
        else:
            self.preview_image_paths.pop(side, None)
            text = side_label + ": " + self.side_review_label(stage)
            if stage == "edited":
                text += "\n確認結果を反映すると画像を更新します。"
            elif stage == "confirmed":
                text += "\n保存済みの確認状態です。"
            label.configure(image="", text=text)

    def environment_issues(self, for_build=False):
        issues = []
        if not Path(self.settings.get("blender", "")).is_file():
            issues.append("Blenderの場所が未設定です")
        if not Path(self.settings.get("addons", "")).is_dir():
            issues.append("Blenderアドオンの場所が未設定です")
        if self.selected_vehicle_records():
            if not Path(self.settings.get("converter_pix", "")).is_file():
                issues.append("ConverterPIXの場所が未設定です")
            for game in sorted({record.game.lower() for record in self.selected_vehicle_records()}):
                if not Path(self.settings.get(game + "_defs", "")).is_dir():
                    issues.append(game.upper() + "の展開済みdefが利用できません")
                game_path = Path(self.settings.get(game + "_game", ""))
                if not (game_path / "base.scs").is_file():
                    issues.append(game.upper() + "のゲーム本体が利用できません")
        if for_build:
            tools = Path(self.settings.get("conversion_tools", ""))
            if not (tools / "bin/win_x64/tools/resconvert.exe").is_file():
                issues.append("Conversion Toolsの場所が未設定です")
            output = Path(self.settings.get("output", ""))
            if not output.parent.exists() and not output.exists():
                issues.append("MOD出力先が利用できません")
        return issues

    def workflow_issues(self, for_build=False):
        issues = self.model_issues()
        groups = self.selected_vehicle_sides()
        if not self.records:
            issues.append("車種一覧を読み込む必要があります")
        elif not groups:
            issues.append("車種が未選択です")
        else:
            for (_, truck, side), records in sorted(
                    groups.items(), key=lambda item: (
                        item[0][0], item[0][1], {"right": 0, "left": 1}.get(item[0][2], 9))):
                if not self.side_is_confirmed(side, records):
                    label = "左助手席" if side == "left" else "右助手席"
                    issues.append(f"{truck} / {label}をBlenderで確認する必要があります")
        issues.extend(self.environment_issues(for_build=for_build))
        return issues

    def update_workflow(self):
        if not hasattr(self, "requirements_text"):
            return
        groups = self.selected_side_records()
        all_groups = self.selected_vehicle_sides()
        right_count, left_count = len(groups["right"]), len(groups["left"])
        selected_trucks = {(record.game, record.truck) for record in self.selected_vehicle_records()}
        if selected_trucks:
            self.side_summary.set(
                f"{len(selected_trucks)}車種を選択中。現在の車種: 右助手席 {right_count}仕様 / 左助手席 {left_count}仕様。")
        else:
            self.side_summary.set("車種を選ぶと左右の対象仕様数を表示します。")
        self.side_tabs.tab(self.side_tab_frames["right"], state="normal" if right_count else "disabled")
        self.side_tabs.tab(self.side_tab_frames["left"], state="normal" if left_count else "disabled")
        available_tabs = [self.side_tab_frames[side] for side, count in
                          (("right", right_count), ("left", left_count)) if count]
        if available_tabs and self.side_tabs.select() not in {str(tab) for tab in available_tabs}:
            # Both tabs start disabled. Enabling one does not select its page
            # in Tk, so explicitly map a valid preview page when targets appear.
            self.side_tabs.select(available_tabs[0])
        for side, variable in (("right", self.right_review_text), ("left", self.left_review_text)):
            stage = self.side_review_stage(side, groups[side])
            side_label = "左助手席" if side == "left" else "右助手席"
            variable.set(side_label + ": " + self.side_review_label(stage))
            if hasattr(self, "preview_labels"):
                self.refresh_side_preview(side, groups[side])
        if hasattr(self, "vehicle_review_tree"):
            tree = self.vehicle_review_tree
            tree.delete(*tree.get_children())
            by_truck = {}
            for (game, truck, side), records in all_groups.items():
                row = by_truck.setdefault((game, truck), {"right": "対象なし", "left": "対象なし"})
                row[side] = self.side_review_label(self.side_review_stage(side, records))
            for (game, truck), row in sorted(by_truck.items()):
                current = game == self.game_filter.get() and truck == self.vehicle_value.get()
                tree.insert("", "end", iid=game + "|" + truck,
                            values=(game, truck, row["right"], row["left"]),
                            tags=("current",) if current else ())
        model_issues = self.model_issues()
        if not self.model.get():
            self.model_check_text.set("未選択")
        elif model_issues:
            self.model_check_text.set("確認が必要: " + " / ".join(model_issues))
        else:
            self.model_check_text.set("骨・テクスチャ確認済み")

        issues = self.workflow_issues(for_build=True)
        if not self.model.get():
            text, action = "人物モデルを選択", self.pick_model
        elif self.model_report is None:
            text, action = "人物モデルを確認", self.inspect
        elif model_issues:
            if any(issue.startswith("非表示対象のボーン") for issue in model_issues):
                text, action = "非表示アクセサリを確認", lambda: self.show_details("髪・しっぽ・耳・服")
            else:
                text, action = "骨の対応または元モデルを確認", lambda: self.show_details("骨の対応")
        elif not self.records:
            text, action = "車種を読み込む", self.scan
        elif not all_groups:
            text, action = "車種を選択", self.choose_vehicles_dialog
        else:
            pending_item = self.next_pending_vehicle_side(all_groups)
            if pending_item:
                game, truck, pending, records = pending_item
                label = "左助手席" if pending == "left" else "右助手席"
                stage = self.side_review_stage(pending, records)
                if stage in {"waiting", "edited"}:
                    text = f"{truck} / {label}の確認結果を反映"
                    action = lambda g=game, t=truck, s=pending: self.apply_preview_vehicle_side(g, t, s)
                else:
                    text = f"{truck} / {label}をBlenderで表示"
                    action = lambda g=game, t=truck, s=pending: self.preview_vehicle_side(g, t, s)
            elif self.environment_issues(for_build=True):
                text, action = "外部ツール・出力先を設定", self.settings_dialog
            else:
                text, action = "MODを出力", self.build
        self.requirements_text.set("出力準備完了" if not issues else "出力前に必要: " + text)
        self.next_step_text.set("次に実行する内容: " + text)
        self.next_action = action
        if hasattr(self, "next_button"):
            self.next_button.configure(state="disabled" if getattr(self, "runner", None) or
                                       getattr(self, "pending_apply_request", None) else "normal")
            self.next_button.configure(text=text)

    def run_next_action(self):
        self.next_action()

    def filter_rows(self):
        self.refresh_vehicle_choices()

    def sort_rows(self, column):
        self.refresh_vehicle_choices()

    def refresh_vehicle_choices(self):
        self.update_workflow()

    def startup_scan(self):
        # A restored model can still be under inspection when startup reaches here.
        if self.runner:
            self.root_timers.schedule("startup_scan", self.startup_scan, 300)
        else:
            self.scan()

    def scan(self, force=False):
        if self.runner:
            return
        settings = dict(self.settings)
        def operation(runner):
            records, problems = [], []
            for game in ("ETS2", "ATS"):
                try:
                    folder = definitions_for(game, settings, runner, force=force)
                    if folder is None:
                        continue
                    rows, errors = scan_game(game, folder, runner.log,
                                             runner.cancel.is_set, settings.get("vehicle_mod_sources", []),
                                             runner.folder / "mod_sources")
                except ValueError as exc:
                    runner.log(str(exc))
                    problems.append(str(exc))
                    continue
                records.extend(rows)
                problems.extend(errors)
            atomic_json(runner.folder / "catalog.json", [v.to_dict() for v in records])
            return records, problems, runner.folder
        def done(result):
            records, problems, folder = result
            # 自動再読込による車種ID/確認状態の正規化だけなら基準を更新。
            # 作業中にユーザーが編集した場合は旧基準を維持する。
            was_clean = not self.project_has_changes()
            previous_scan = self.scan_folder
            self.scan_folder = folder
            if previous_scan and previous_scan != folder:
                self.remove_job_folder(previous_scan)
            self.apply_handedness_overrides(records)
            self.records = {v.key: v for v in records}
            selection = self.project.get("vehicle_selection", {})
            if not self.project.get("selected_vehicles") and not records_for_vehicle(records, selection) and self.project.get("selected"):
                migrated, conflict = legacy_vehicle_selection(records, self.project["selected"])
                self.project["vehicle_selection"] = migrated
                if migrated:
                    self.project["selected_vehicles"] = [migrated]
                if conflict:
                    self.status.set("旧プロジェクトには複数車種があります。出力する1車種を選び直してください。")
            selection = self.project.get("vehicle_selection", {})
            selected_entries = self.project.get("selected_vehicles", [])
            if selected_entries:
                self.vehicle_value.set(selected_entries[0]["truck"])
                self.game_filter.set(selected_entries[0]["game"])
            self.refresh_vehicle_choices()
            selected_records = records_for_selections(records, self.project)
            if selected_records:
                self.project["selected"] = [record.key for record in selected_records]
                self.choose_side()
            trucks = len({(v.game, v.truck) for v in records})
            if not self.status.get().startswith("旧プロジェクト"):
                self.status.set(f"{trucks}車種を読み込みました。内部対象 {len(records)}車内仕様、読込除外 {len(problems)}件。")
            if was_clean:
                self.mark_project_clean()
            if self.startup_check_pending:
                self.startup_check_pending = False
                self.root_timers.schedule("preflight", self.preflight, 100)
        self.start("車種読込", operation, done)

    @staticmethod
    def handedness_override_key(record):
        return f"{record.game}:{record.truck}:{record.source_id}"

    def apply_handedness_overrides(self, records):
        overrides = self.project.get("handedness_overrides", {})
        for record in records:
            choice = overrides.get(self.handedness_override_key(record))
            if not record.hand_known and choice in {"right", "left"}:
                record.rhd = choice == "left"

    def choose_vehicles_dialog(self):
        if not self.records:
            raise ValueError("先に車種を再読込してください。")
        dialog = tk.Toplevel(self.root)
        dialog.title("対象車種を選択")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("900x650")
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        filter_text = tk.StringVar()
        selected = {(item["game"], item["truck"]) for item in self.project.get("selected_vehicles", [])}
        visible_keys = set()
        count_text = tk.StringVar()
        columns = ("selected", "game", "truck", "specs", "source")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        headings = {"selected": "選択", "game": "ゲーム", "truck": "車種", "specs": "車内仕様", "source": "読込元"}
        for column, title in headings.items():
            tree.heading(column, text=title)
        tree.column("selected", width=54, anchor="center", stretch=False)
        tree.column("game", width=70, anchor="center", stretch=False)
        tree.column("truck", width=230)
        tree.column("specs", width=100, anchor="center", stretch=False)
        tree.column("source", width=260)
        scrollbar = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        ttk.Label(frame, text="検索").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=filter_text, width=42).grid(row=0, column=1, sticky="ew", padx=(6, 10))
        ttk.Label(frame, textvariable=count_text, style="Hint.TLabel").grid(row=0, column=2, sticky="e")
        tree.grid(row=1, column=0, columnspan=3, sticky="nsew", pady=(8, 0))
        scrollbar.grid(row=1, column=3, sticky="ns", pady=(8, 0))
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(1, weight=1)

        grouped = {}
        for record in self.records.values():
            grouped.setdefault((record.game, record.truck), []).append(record)

        def redraw(*_):
            query = filter_text.get().casefold().strip()
            visible_keys.clear()
            tree.delete(*tree.get_children())
            for (game, truck), records in sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1].casefold())):
                label = " ".join((game, truck, " ".join(record.source_label for record in records))).casefold()
                if query and query not in label:
                    continue
                visible_keys.add((game, truck))
                sources = "、".join(sorted({record.source_label for record in records}))
                unspecified = [record for record in records if not record.hand_known and
                               self.handedness_override_key(record) not in self.project.get("handedness_overrides", {})]
                manual = [record for record in records if not record.hand_known and
                          self.handedness_override_key(record) in self.project.get("handedness_overrides", {})]
                if unspecified:
                    sources += "（助手席側未指定）"
                elif manual:
                    sources += "（助手席側を手動指定）"
                tree.insert("", "end", iid=game + "|" + truck,
                            values=("☑" if (game, truck) in selected else "☐", game, truck,
                                    f"{len(records)}仕様", sources))
            count_text.set(f"{len(selected)}車種を選択中。先頭のチェック欄で対象車種を切り替えます。")

        def toggle(event=None):
            row = tree.identify_row(event.y) if event else tree.focus()
            if not row:
                return
            # A row click selects the vehicle for its passenger-side setting.
            # Only the leading checkbox changes whether it is output target.
            if event is not None and tree.identify_column(event.x) != "#1":
                tree.focus(row)
                tree.selection_set(row)
                return
            game, truck = row.split("|", 1)
            key = (game, truck)
            if key in selected:
                selected.remove(key)
            else:
                selected.add(key)
            redraw()

        def select_where(predicate):
            for key in grouped:
                if predicate(key):
                    selected.add(key)
            redraw()

        def set_passenger_side(side):
            row = tree.focus()
            if not row:
                raise ValueError("一覧から車種を選んでください。")
            game, truck = row.split("|", 1)
            records = grouped[(game, truck)]
            missing = [record for record in records if not record.hand_known]
            if not missing:
                raise ValueError("この車種の助手席側はdefに指定されています。")
            for record in missing:
                self.project.setdefault("handedness_overrides", {})[
                    self.handedness_override_key(record)] = side
            self.apply_handedness_overrides(self.records.values())
            self.invalidate(False)
            redraw()
            self.update_workflow()
            side_text = "左" if side == "left" else "右"
            self.status.set(f"{game} / {truck} の助手席側を{side_text}に指定しました。Blenderで確認してください。")

        ttk.Label(frame,
                  text="チェック: MOD出力に含める車種。行の選択: 助手席側を手動指定する対象。"
                       "右／左の指定は「助手席側未指定」と表示された車種だけに使います。",
                  style="Hint.TLabel", wraplength=820).grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        controls = ttk.Frame(frame)
        controls.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        selection_controls = ttk.Frame(controls)
        selection_controls.grid(row=0, column=0, sticky="w")
        ttk.Button(selection_controls, text="表示中をすべて選択", command=lambda: select_where(
            lambda key: key in visible_keys)).pack(side="left")
        ttk.Button(selection_controls, text="ETS2全車種", command=lambda: select_where(
            lambda key: key[0] == "ETS2")).pack(side="left", padx=6)
        ttk.Button(selection_controls, text="ATS全車種", command=lambda: select_where(
            lambda key: key[0] == "ATS")).pack(side="left")
        ttk.Button(selection_controls, text="全解除", command=lambda: (selected.clear(), redraw())).pack(side="left", padx=6)
        side_controls = ttk.Frame(controls)
        side_controls.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(side_controls, text="選択行の助手席側を右に指定", command=lambda: set_passenger_side("right")).pack(
            side="left")
        ttk.Button(side_controls, text="選択行の助手席側を左に指定", command=lambda: set_passenger_side("left")).pack(
            side="left", padx=6)
        ttk.Button(side_controls, text="キャンセル", command=dialog.destroy).pack(side="right")

        def apply():
            if not selected:
                messagebox.showwarning("車種を選択してください", "少なくとも1車種を選択してください。", parent=dialog)
                return
            entries = [{"game": game, "truck": truck} for game, truck in sorted(selected)]
            self.project["selected_vehicles"] = entries
            self.project["vehicle_selection"] = dict(entries[0])
            self.project["selected"] = [record.key for record in records_for_selections(self.records.values(), self.project)]
            self.vehicle_value.set(entries[0]["truck"])
            self.game_filter.set(entries[0]["game"])
            self.invalidate(False)
            self.side_choice.set("right")
            self.choose_side()
            self.status.set(f"{len(entries)}車種を選択しました。基準車種をBlenderで確認してください。")
            dialog.destroy()
            self.update_workflow()

        ttk.Button(side_controls, text="選択を確定", command=apply).pack(side="right", padx=(0, 6))
        tree.bind("<ButtonRelease-1>", toggle)
        tree.bind("<space>", lambda _event: toggle())
        filter_text.trace_add("write", redraw)
        redraw()

    def select_vehicle_side(self, game, truck, side):
        self.vehicle_value.set(truck)
        self.game_filter.set(game)
        self.side_choice.set(side)
        self.side_tabs.select(self.side_tab_frames[side])
        self.choose_side()

    def preview_vehicle_side(self, game, truck, side):
        self.select_vehicle_side(game, truck, side)
        self.preview(confirm=False)

    def apply_preview_vehicle_side(self, game, truck, side):
        if self.runner or self.pending_apply_request:
            return
        self.gather()
        records = self.selected_vehicle_sides().get((game, truck, side), [])
        record = representative_record(records)
        if record is None or self.side_review_stage(side, records) not in {"waiting", "edited"}:
            self.update_workflow()
            raise ValueError("表示中のBlenderと設定が一致しません。次の操作を確認してください。")
        preview = self.previews[record.key]
        if preview.get("signature") != review_signature(self.project, record):
            raise ValueError("設定が変わっています。現在の設定でBlenderを表示し直してください。")
        self.select_vehicle_side(game, truck, side)
        request_id = uuid.uuid4().hex
        self.pending_apply_request = {"request_id": request_id, "preview_id": preview["preview_id"]}
        atomic_json(self.preview_command, {"action": "apply", "request_id": request_id,
                    "preview_id": preview["preview_id"], "blend": str(Path(preview["blend"]).resolve()),
                    "settings": self.settings})
        self.status.set("Blenderの確認結果を反映しています。正式なプレビューの完了をお待ちください。")
        self.update_workflow()

    def choose_review_vehicle(self, _event=None):
        """Make the status list a direct selector without changing output targets."""
        if self.loading or not hasattr(self, "vehicle_review_tree"):
            return
        tree = self.vehicle_review_tree
        selection = tree.selection()
        if not selection:
            return
        values = tree.item(selection[0], "values")
        if len(values) < 2:
            return
        game, truck = values[0], values[1]
        if game == self.game_filter.get() and truck == self.vehicle_value.get():
            return
        records = [record for record in self.selected_vehicle_records()
                   if record.game == game and record.truck == truck]
        if not records:
            return
        try:
            if self.current and self.current in self.records:
                self.gather()
        except ValueError:
            self.status.set("現在の詳細設定の数値を修正してから車種を切り替えてください。")
            return
        self.vehicle_value.set(truck)
        self.game_filter.set(game)
        sides = records_by_passenger_side(records)
        side = self.side_choice.get()
        if not sides.get(side):
            side = "right" if sides["right"] else "left"
            self.side_choice.set(side)
        self.side_tabs.select(self.side_tab_frames[side])
        self.preview_label = self.preview_labels[side]
        self.choose_side()
        label = "左助手席" if side == "left" else "右助手席"
        self.status.set(f"確認対象を {game} / {truck} / {label} に切り替えました。Blenderで確認できます。")

    def choose_vehicle(self, _event=None):
        game, truck = self.game_filter.get(), self.vehicle_value.get()
        chosen = [record for record in self.records.values()
                  if record.game == game and record.truck == truck]
        if not chosen:
            return
        try:
            self.gather()
        except ValueError:
            self.status.set("詳細設定の数値を修正してから車種を選び直してください。")
            return
        self.project["vehicle_selection"] = {"game": game, "truck": truck}
        self.project["selected_vehicles"] = [{"game": game, "truck": truck}]
        self.project["selected"] = [record.key for record in chosen]
        sides = records_by_passenger_side(chosen)
        if not sides.get(self.side_choice.get()):
            self.side_choice.set("right" if sides["right"] else "left")
        self.side_tabs.select(self.side_tab_frames[self.side_choice.get()])
        self.choose_side()
        self.status.set(f"{game} / {truck}を選択しました。左右を順にBlenderで確認してください。")
        self.update_workflow()

    def choose_side_tab(self, _event=None):
        selected = self.side_tabs.select()
        side = next((name for name, frame in self.side_tab_frames.items()
                     if str(frame) == selected), self.side_choice.get())
        self.side_choice.set(side)
        self.preview_label = self.preview_labels[side]
        self.choose_side()

    def choose_side(self):
        try:
            if self.current and self.current in self.records:
                self.gather()
        except ValueError:
            return
        side_key = self.side_choice.get()
        record = representative_record(self.selected_side_records().get(side_key, []))
        if record is None:
            return
        self.current = record.key
        config = placement(self.project, record)
        self.loading = True
        for name, variable in self.transform.items():
            variable.set(str(config.get(name, TRANSFORM_DEFAULTS[name])))
        self.confirmed.set(self.side_is_confirmed(side_key, [record]))
        self.review_text.set("確認状態: " + self.side_review_label(self.side_review_stage(side_key, [record])))
        self.loading = False
        side_label = "左助手席" if record.rhd else "右助手席"
        self.vehicle_title.set(f"{record.game} / {record.truck} / {side_label}")
        self.update_workflow()

    def preview_side(self, side):
        self.side_choice.set(side)
        self.side_tabs.select(self.side_tab_frames[side])
        self.preview_label = self.preview_labels[side]
        self.choose_side()
        self.preview()

    def change_targets(self, add):
        self.choose_vehicle()

    def apply_transform_to_selection(self):
        raise ValueError("人物全体の位置はBlenderで調整してください。")

    def toggle_output(self, event):
        self.choose_vehicle()

    def pick_model(self):
        if self.runner:
            return
        path = filedialog.askopenfilename(parent=self.root, title="人物モデルを選択", filetypes=[
            ("VRM / MMD モデル", "*.vrm *.pmx *.pmd"), ("すべて", "*.*")])
        if path:
            self.model.set(path)
            self.project["model"] = path
            self.project["arm_control"] = normalized_arm_control()
            self.model_report = None
            self.bone_names = []
            for var in self.bones.values():
                var.set("")
            for box in self.bone_boxes.values():
                box.configure(values=("",))
            self.clear_adjustments()
            self.reset_pose()
            self.reset_appearance()
            self.invalidate(False)
            self.previews.clear()
            matches = [name for name, preset in self.model_presets.items()
                       if preset.get("model_sha256") == fingerprint(path)]
            if matches:
                self.preset_name.set(matches[0])
                self.status.set("一致するモデル別プリセットがあります。詳細設定から適用できます。モデルを確認します。")
            else:
                self.preset_name.set("")
                self.status.set("モデルの骨とテクスチャを確認します。")
            self.update_workflow()
            self.root_timers.schedule("inspect", self.inspect, 50)

    def pick_vpd(self):
        if self.runner:
            return
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("MMDポーズ", "*.vpd")])
        if path:
            self.vpd.set(path)
            self.invalidate(False)

    def clear_vpd(self):
        if not self.runner:
            self.vpd.set("")
            self.invalidate(False)

    def reset_transform(self):
        for name, variable in self.transform.items():
            variable.set(str(TRANSFORM_DEFAULTS[name]))

    def reset_pose(self):
        self.project["pose_mode"] = POSE_MODE_DEFAULT
        for name, variable in self.pose.items():
            variable.set(str(POSE_DEFAULTS[name]))
        for name, variable in self.wrist_offsets.items():
            variable.set(str(WRIST_OFFSET_DEFAULTS[name]))
        control = normalized_arm_control(self.project.get("arm_control"))
        if control["mode"] == ARM_CONTROL_TARGETS:
            linked = control["linked"]
            control = normalized_arm_control()
            control["linked"] = linked
            self.project["arm_control"] = control
        if hasattr(self, "arm_angle_widgets"):
            self.update_arm_controls_ui()
        self.invalidate(False)

    def reset_appearance(self):
        for name, variable in self.appearance.items():
            variable.set(str(APPEARANCE_DEFAULTS[name]))

    def add_adjustment(self, values=None):
        values = values or {"bone": "", "x": 0, "y": 0, "z": 0}
        self.adjustment_form.pack_propagate(True)
        frame = ttk.Frame(self.adjustment_form)
        frame.pack(fill="x", pady=1)
        row = {"frame": frame, "bone": tk.StringVar(value=str(values.get("bone", ""))),
               "x": tk.StringVar(value=str(values.get("x", 0))),
               "y": tk.StringVar(value=str(values.get("y", 0))),
               "z": tk.StringVar(value=str(values.get("z", 0))),
               "translation": copy.deepcopy(values.get("translation", {}))}
        ttk.Combobox(frame, textvariable=row["bone"], values=tuple(self.bone_names), width=19).grid(row=0, column=0, sticky="ew")
        frame.columnconfigure(0, weight=1)
        # Keep angles from saved projects and Blender even without numeric fields.
        ttk.Button(frame, text="削除", command=lambda r=row: self.remove_adjustment(r)).grid(row=0, column=1, padx=(4, 0))
        for variable in (row["bone"], row["x"], row["y"], row["z"]):
            variable.trace_add("write", lambda *_: self.invalidate(current_only=False))
        self.adjustment_rows.append(row)
        self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
        return row

    def remove_adjustment(self, row):
        if row in self.adjustment_rows:
            self.adjustment_rows.remove(row)
            row["frame"].destroy()
            if not self.adjustment_rows:
                self.adjustment_form.pack_propagate(False)
                self.adjustment_form.configure(height=1)
            self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
            self.invalidate(False)

    def clear_adjustments(self):
        had_rows = bool(self.adjustment_rows)
        for row in self.adjustment_rows:
            row["frame"].destroy()
        self.adjustment_rows.clear()
        self.adjustment_form.pack_propagate(False)
        self.adjustment_form.configure(height=1)
        self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
        if had_rows:
            self.invalidate(False)

    def load_adjustments(self, rows):
        self.clear_adjustments()
        for values in rows:
            self.add_adjustment(values)

    def add_hidden_bone(self, bone=""):
        self.hidden_bone_form.pack_propagate(True)
        frame = ttk.Frame(self.hidden_bone_form)
        frame.pack(fill="x", pady=1)
        row = {"frame": frame, "bone": tk.StringVar(value=str(bone).strip())}
        ttk.Combobox(frame, textvariable=row["bone"], values=tuple(self.bone_names), width=35).pack(
            side="left", fill="x", expand=True)
        self.button(frame, "再表示", lambda r=row: self.remove_hidden_bone(r)).pack(side="left", padx=(5, 0))
        row["bone"].trace_add("write", lambda *_: self.invalidate(current_only=False))
        self.hidden_bone_rows.append(row)
        self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
        return row

    def remove_hidden_bone(self, row):
        if row in self.hidden_bone_rows:
            self.hidden_bone_rows.remove(row)
            row["frame"].destroy()
            if not self.hidden_bone_rows:
                self.hidden_bone_form.pack_propagate(False)
                self.hidden_bone_form.configure(height=1)
            self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
            self.invalidate(False)

    def clear_hidden_bones(self):
        had_rows = bool(self.hidden_bone_rows)
        for row in self.hidden_bone_rows:
            row["frame"].destroy()
        self.hidden_bone_rows.clear()
        self.hidden_bone_form.pack_propagate(False)
        self.hidden_bone_form.configure(height=1)
        self.adjustment_timers.schedule("scroll", self.update_adjustment_scroll)
        if had_rows:
            self.invalidate(False)

    def load_hidden_bones(self, bones):
        self.clear_hidden_bones()
        for bone in bones:
            self.add_hidden_bone(bone)

    def duplicate_adjustment_pair(self):
        source = next((row for row in reversed(self.adjustment_rows) if row["bone"].get().strip()), None)
        if not source:
            raise ValueError("複製元のボーン調整を追加してください。")
        name = source["bone"].get().strip()
        replacements = ((".L", ".R"), (".R", ".L"), ("_L", "_R"), ("_R", "_L"),
                        ("Left", "Right"), ("Right", "Left"), ("左", "右"), ("右", "左"))
        counterpart = ""
        for old, new in replacements:
            if old in name:
                candidate = name.replace(old, new)
                if candidate in self.bone_names:
                    counterpart = candidate
                    break
        if not counterpart:
            raise ValueError("一覧から左右の対応ボーンを見つけられませんでした。")
        self.add_adjustment({"bone": counterpart, **{axis: source[axis].get() for axis in ("x", "y", "z")},
                             "translation": copy.deepcopy(source["translation"])})
        self.invalidate(False)

    def import_legacy_preset(self):
        if not self.model_presets:
            messagebox.showinfo("旧プリセット", "取り込める旧プリセットがありません。", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("旧プリセットを読み込む")
        dialog.transient(self.root)
        box = ttk.Combobox(dialog, textvariable=self.preset_name,
                           values=tuple(sorted(self.model_presets)), state="readonly", width=38)
        box.pack(padx=16, pady=12)
        box.set(sorted(self.model_presets)[0])
        def apply():
            try:
                self.apply_preset()
            except (OSError, ValueError) as exc:
                messagebox.showerror("旧プリセット", str(exc), parent=dialog)
                return
            dialog.destroy()
        ttk.Button(dialog, text="読み込む", command=apply).pack(padx=16, pady=(0, 12))

    def apply_preset(self):
        name = self.preset_name.get().strip()
        preset = self.model_presets.get(name)
        if not preset:
            raise ValueError("適用するモデル別プリセットを選択してください。")
        model = Path(self.model.get())
        if not model.is_file() or fingerprint(model) != preset.get("model_sha256"):
            raise ValueError("現在のモデルとプリセットのモデル内容が一致しません。")
        self.project["pose"] = copy.deepcopy(preset.get("pose", POSE_DEFAULTS))
        self.project["pose_mode"] = preset.get("pose_mode", POSE_MODE_LEGACY)
        self.project["arm_control"] = normalized_arm_control(
            preset.get("arm_control"), legacy="arm_control" not in preset,
            legacy_hand_shape=preset.get("hand_shape", "open"))
        self.project["wrist_offsets"] = copy.deepcopy(preset.get("wrist_offsets", WRIST_OFFSET_DEFAULTS))
        self.project.pop("hand_shape", None)
        self.project["bone_map"] = copy.deepcopy(preset.get("bone_map", {}))
        self.project["bone_adjustments"] = copy.deepcopy(preset.get("bone_adjustments", []))
        self.project["bone_adjustment_mode"] = preset.get("bone_adjustment_mode", "legacy_local_matrix")
        self.project["hidden_bone_groups"] = copy.deepcopy(preset.get("hidden_bone_groups", []))
        self.project["appearance"] = copy.deepcopy(preset.get("appearance", APPEARANCE_DEFAULTS))
        for key, values in preset.get("placements", {}).items():
            config = {**TRANSFORM_DEFAULTS, **copy.deepcopy(values), "confirmed": False}
            if isinstance(config.get("arm_control"), dict):
                config["arm_control"] = normalized_arm_control(config["arm_control"])
            self.project["placements"][key] = config
        current = self.current
        self.apply_project()
        if current and current in self.records:
            selected = vehicle_choice(self.records[current])
            self.project["vehicle_selection"] = selected
            self.vehicle_value.set(selected["truck"])
            self.game_filter.set(selected["game"])
            self.choose_side()
        self.status.set("モデル別プリセットを適用しました。プレビューを更新してください: " + name)

    def inspect(self):
        self.gather()
        project = snapshot(self.project)
        def done(result):
            if self.model.get() != project["model"]:
                return
            was_clean = not self.project_has_changes()
            previous_mapping = dict(self.project["bone_map"])
            self.loading = True
            self.bone_names = list(result["bones"])
            for key, box in self.bone_boxes.items():
                box.configure(values=("", *result["bones"]))
                # Re-inspection on startup must preserve a saved manual mapping.
                saved_bone = self.bones[key].get()
                self.bones[key].set(saved_bone if saved_bone in result["bones"]
                                    else result["mapping"].get(key, ""))
            for row in self.adjustment_rows:
                for child in row["frame"].winfo_children():
                    if isinstance(child, ttk.Combobox):
                        child.configure(values=tuple(self.bone_names))
            for row in self.hidden_bone_rows:
                for child in row["frame"].winfo_children():
                    if isinstance(child, ttk.Combobox):
                        child.configure(values=tuple(self.bone_names))
            self.loading = False
            self.model_report = result
            self.gather()
            if previous_mapping != self.project["bone_map"]:
                self.invalidate(False)
            summary = f"推定高さ: {result['height_m'] * 100:.1f} cm\n"
            summary += "未対応の主要骨: " + ("、".join(BONES[k] for k in result["missing_bones"]) or "なし")
            summary += f"\n不足テクスチャ: {len(result['missing_images'])}件"
            self.analysis_label.configure(text=summary)
            for image in result["missing_images"]:
                self.log(image)
            if self.model_issues():
                self.status.set("モデルに不足があります。詳細設定の「骨の対応」を確認してください。")
            else:
                self.status.set("モデル確認完了。次に車種を" +
                                ("選択してください。" if self.records else "読み込んでください。"))
            self.update_workflow()
            if was_clean:
                self.mark_project_clean()
        self.start("モデル確認", lambda r: blender_job(self.settings, r, {"action": "inspect", "project": project}), done)

    def preflight(self):
        if not self.runner:
            self.start("環境確認", lambda r: blender_job(self.settings, r, {"action": "preflight"}),
                       lambda result: self.log(json.dumps(result["versions"], ensure_ascii=False, indent=2)))

    def preview(self, confirm=False):
        if not self.current or self.current not in self.records:
            raise ValueError("プレビューする車種と助手席側を選択してください。")
        issues = self.model_issues() + self.environment_issues(for_build=False)
        if issues:
            raise ValueError("\n".join("・" + issue for issue in issues))
        self.gather()
        project = snapshot(self.project)
        key = self.current
        record = self.records[key]
        signature = review_signature(project, record)
        project["arm_control"] = arm_control_for(project, record)
        preview_id = uuid.uuid4().hex
        settings = dict(self.settings)
        def operation(runner):
            vehicle = prepare_vehicle(record, settings, runner)
            result = blender_job(settings, runner, {"action": "preview", "project": project, "vehicle": vehicle,
                                                  "transform": placement(project, record),
                                                  "preview_id": preview_id,
                                                  "review_signature": signature,
                                                  "vehicle_key": key,
                                                  "ack_path": str(self.preview_ack),
                                                  "dirty_path": str(self.preview_dirty),
                                                  "arm_result": str(self.arm_result_path)})
            return result
        def done(result):
            self.pending_preview_cleanup = getattr(self, "pending_preview_cleanup", [])
            self.pending_preview_cleanup.extend(
                Path(item["blend"]).parent for item in self.previews.values() if item.get("blend"))
            self.previews[key] = {"signature": signature, "preview_id": preview_id, **result}
            self.active_preview_id = preview_id
            self.gather()
            current_signature = review_signature(self.project, record)
            confirmed_now = confirm and current_signature == signature
            if confirmed_now:
                config = placement(self.project, record)
                config["confirmed"] = True
                config["review_signature"] = signature
                config.pop("legacy_direct_review", None)
                if self.current and placement_key(self.records[self.current]) == placement_key(record):
                    self.confirmed.set(True)
                    self.review_text.set("確認状態: プレビュー確認済み")
            if self.current == key:
                image = tk.PhotoImage(file=result["image"]).subsample(3)
                side = "left" if record.rhd else "right"
                self.preview_images[side] = image
                self.preview_labels[side].configure(image=image, text="")
            self.open_preview(result["blend"])
            for name in result.get("missing_adjustments", []):
                self.log("補助ボーンが見つからないためスキップ: " + name)
            if confirmed_now:
                next_item = self.next_pending_vehicle_side()
                if next_item:
                    next_game, next_truck, next_side, _ = next_item
                    next_label = "左助手席" if next_side == "left" else "右助手席"
                    self.status.set(
                        f"Blenderの確認を保存しました。左下のボタンで次の {next_truck} / {next_label} へ進めます。")
                else:
                    self.status.set("すべての車種・助手席側をBlenderで確認しました。MODを出力できます。")
            elif current_signature != signature:
                self.status.set("プレビュー中に設定が変わりました。現在の設定で再度更新してください。")
            else:
                self.status.set("Blenderで表示しました。確認後にBlenderの「アプリへ反映」を押してください。")
            self.update_workflow()
        self.start("着座プレビュー", operation, done)

    def open_preview(self, blend):
        atomic_json(self.preview_command, {"blend": str(Path(blend).resolve()), "settings": self.settings})
        if self.viewer and self.viewer.poll() is None:
            return
        env = blender_environment(self.session_dir / "viewer")
        env["BLENDER_USER_SCRIPTS"] = str(Path(self.settings["addons"]).resolve().parent)
        self.viewer_stream = (self.session_dir / "viewer.log").open("w", encoding="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.viewer = external_popen([self.settings["blender"], "--factory-startup", "--disable-autoexec",
                                       "--python", str(SCRIPT_DIR / "preview_viewer.py"), "--", str(self.preview_command)],
                                      env=env, stdout=self.viewer_stream, stderr=subprocess.STDOUT, creationflags=flags)

    def confirm(self):
        if not self.current:
            self.confirmed.set(False)
            return
        self.gather()
        record = self.records.get(self.current, self.current)
        signature = review_signature(self.project, record)
        preview = self.previews.get(self.current, {})
        if self.confirmed.get() and preview.get("signature") != signature:
            self.confirmed.set(False)
            placement(self.project, record)["confirmed"] = False
            messagebox.showinfo("プレビュー更新が必要です", "現在のモデル・姿勢・位置でプレビューを更新してください。", parent=self.root)
            return
        config = placement(self.project, record)
        config["confirmed"] = self.confirmed.get()
        config["review_signature"] = signature

    def build(self):
        self.gather()
        issues = self.workflow_issues(for_build=True)
        if issues:
            raise ValueError("MOD出力に必要な操作が残っています:\n" +
                             "\n".join("・" + issue for issue in issues))
        project = snapshot(self.project)
        records = list(self.records.values())
        settings = dict(self.settings)
        def operation(runner):
            report = build_project(project, records, settings, runner)
            try:
                folder = publish_build(runner.folder, settings["output"], report,
                                       check_cancel=runner.check_cancel)
            except Exception as exc:
                report["state"] = "cancelled" if isinstance(exc, InterruptedError) else "failed"
                report["error"] = str(exc)
                try:
                    atomic_json(runner.folder / "build_report.json", report)
                except OSError as log_error:
                    runner.log(f"出力結果の記録を保存できません: {log_error}")
                raise
            return folder, report
        def done(result):
            folder, report = result
            self.last_folder = folder
            self.log(json.dumps(report["games"], ensure_ascii=False, indent=2)[:2000])
            self.status.set("MOD出力完了 (ゲーム内未検証): " + str(folder))
            messagebox.showinfo("MODを出力しました", "ゲーム用変換とZIP検証が完了しました。\n\n" +
                                "\n".join(v["zip"] for v in report["games"].values()) +
                                "\n\nゲーム内の表示確認状況はbuild_report.jsonに記録しています。", parent=self.root)
            try:
                # Show the ZIP and its report immediately after the completion
                # message is dismissed, without changing the selected folder.
                os.startfile(folder)
            except (OSError, AttributeError) as exc:
                self.log("出力先フォルダを開けません: " + str(exc))
        self.start("MOD出力", operation, done)

    def new(self):
        if not self.runner:
            self.project = new_project()
            self.project_path = None
            self.apply_project(clean=True)

    def apply_project(self, *, clean=False):
        # 開き直し/新規で前のプロジェクトの予約を引き継がない。
        self.root_timers.cancel("inspect")
        self.loading = True
        self.current = None
        self.model_report = None
        self.bone_names = []
        for box in self.bone_boxes.values():
            box.configure(values=("",))
        self.vehicle_title.set("車種を選択してください")
        self.preview_images.clear()
        for label in self.preview_labels.values():
            label.configure(image="", text="車種と助手席側を選ぶとプレビューできます。")
        self.name.set(self.project["name"])
        self.model.set(self.project["model"])
        self.vpd.set(self.project.get("vpd", ""))
        for key, variable in self.pose.items():
            variable.set(str(self.project["pose"].get(key, POSE_DEFAULTS[key])))
        for key, variable in self.wrist_offsets.items():
            variable.set(str(self.project.get("wrist_offsets", {}).get(key, WRIST_OFFSET_DEFAULTS[key])))
        self.update_arm_controls_ui()
        for key, variable in self.appearance.items():
            variable.set(str(self.project.get("appearance", {}).get(key, APPEARANCE_DEFAULTS[key])))
        for key, variable in self.bones.items():
            variable.set(self.project["bone_map"].get(key, ""))
        self.load_adjustments(self.project.get("bone_adjustments", []))
        self.load_hidden_bones(self.project.get("hidden_bone_groups", []))
        self.reset_transform()
        self.confirmed.set(False)
        self.review_text.set("確認状態: 未確認（プレビュー更新が必要）")
        self.previews.clear()
        self.loading = False
        selections = self.project.get("selected_vehicles", [])
        selection = selections[0] if selections else self.project.get("vehicle_selection", {})
        if selection.get("game") in {"ETS2", "ATS"}:
            self.vehicle_value.set(selection.get("truck", ""))
            self.game_filter.set(selection["game"])
        self.refresh_vehicle_choices()
        if self.selected_vehicle_records():
            self.choose_side()
        self.update_workflow()
        if Path(self.model.get()).is_file():
            self.root_timers.schedule("inspect", self.inspect, 50)

        migration_warning = self.project.pop("_migration_warning", "")
        if migration_warning:
            self.log(migration_warning)
            self.status.set(migration_warning)
        if clean:
            self.mark_project_clean()

    def open_project(self):
        if self.runner:
            return
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("プロジェクト", "*.json")])
        if path:
            try:
                self.project = load_project(path)
                self.project_path = None
                self.apply_project(clean=True)
            except (OSError, ValueError) as exc:
                messagebox.showerror("プロジェクトを開けません", str(exc), parent=self.root)

    def save_project(self, save_as=False, *, discard_unapplied=False):
        if self.runner:
            return False
        try:
            self.read_arm_result()
            if (self.pending_arm_result is not None or self.pending_arm_refresh or
                    getattr(self, "pending_apply_request", None)):
                messagebox.showwarning("Blenderの反映中です",
                                       "正式なプレビューが終わってからセーブしてください。", parent=self.root)
                return False
            if not discard_unapplied and self.viewer_has_unapplied_changes():
                messagebox.showwarning("Blenderの編集が未反映です",
                                       "Blenderで「アプリへ反映」を押してからセーブしてください。", parent=self.root)
                return False
            self.gather()
            validate_project(self.project)
            chosen = None
            if save_as:
                chosen = filedialog.asksaveasfilename(parent=self.root, defaultextension=".json",
                                                       initialfile="passenger_project.json", filetypes=[("プロジェクト", "*.json")])
                if not chosen:
                    return False
                if Path(chosen).exists():
                    messagebox.showwarning("別名を指定してください", "同名のファイルがあります。別の名前を指定してください。", parent=self.root)
                    return False
            path = save_local_project(self.project)
            self.project_path = path
            if chosen:
                copy_new(path, Path(chosen))
            self.saved_snapshot = copy.deepcopy(self.project)
            self.status.set("保存しました: " + str(path))
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror("保存できません", str(exc), parent=self.root)
            return False

    def viewer_has_unapplied_changes(self):
        if not self.preview_dirty.is_file():
            return False
        try:
            data = json.loads(self.preview_dirty.read_text(encoding="utf-8"))
            return bool(data.get("dirty")) and data.get("preview_id") in {
                preview.get("preview_id") for preview in self.previews.values()}
        except (OSError, ValueError):
            return False

    def pick_output(self):
        if not self.runner:
            selected = filedialog.askdirectory(parent=self.root, initialdir=self.settings["output"])
            if selected:
                self.settings["output"] = selected
                save_settings(self.settings)

    def settings_dialog(self):
        if self.runner:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("外部ツール・ゲームの場所")
        dialog.transient(self.root)
        frame = ttk.Frame(dialog, padding=15)
        frame.pack(fill="both", expand=True)
        fields = (("blender", "Blender 3.6 実行ファイル", True), ("addons", "専用アドオンのaddonsフォルダ", False),
                  ("conversion_tools", "Conversion Tools", False), ("converter_pix", "ConverterPIX 実行ファイル", True),
                  ("ets2_defs", "ETS2 展開済みdef", False), ("ats_defs", "ATS 展開済みdef", False),
                  ("ets2_game", "ETS2 インストール先", False), ("ats_game", "ATS インストール先", False),
                  ("output", "MOD出力先", False))
        variables = {}
        for row, (key, label, is_file) in enumerate(fields):
            variable = tk.StringVar(value=self.settings.get(key, ""))
            variables[key] = variable
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=5)
            ttk.Entry(frame, textvariable=variable, width=65).grid(row=row, column=1, padx=8)
            def pick(v=variable, file=is_file):
                value = filedialog.askopenfilename(parent=dialog, filetypes=[("実行ファイル", "*.exe")]) if file else filedialog.askdirectory(parent=dialog)
                if value:
                    v.set(value)
            ttk.Button(frame, text="選択…", command=pick).grid(row=row, column=2)
        source_row = len(fields)
        ttk.Label(frame, text="車両MODソース").grid(row=source_row, column=0, sticky="w", pady=5)
        ttk.Label(frame, text=f"{len(self.settings.get('vehicle_mod_sources', []))}件を登録中", style="Hint.TLabel").grid(
            row=source_row, column=1, sticky="w", padx=8)
        ttk.Button(frame, text="設定…", command=self.vehicle_mod_sources_dialog).grid(row=source_row, column=2)
        ttk.Label(frame, text="作業データはアプリ内のworkに保存されます。").grid(row=source_row + 1, column=0, columnspan=3, pady=8)
        def save():
            self.settings.update({k: v.get() for k, v in variables.items()})
            save_settings(self.settings)
            dialog.destroy()
            self.update_workflow()
        ttk.Button(frame, text="保存", command=save).grid(row=source_row + 2, column=2, sticky="e")

    def vehicle_mod_sources_dialog(self):
        if self.runner:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("車両MODソース")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("880x500")
        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="上にあるソースほど優先されます。元のフォルダや .scs は読み取り専用で、展開キャッシュは作業フォルダに保存します。",
                  style="Hint.TLabel", wraplength=820).pack(anchor="w", pady=(0, 8))
        columns = ("game", "label", "path", "enabled")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        for key, title, width in (("game", "ゲーム", 80), ("label", "表示名", 160),
                                  ("path", "フォルダ / .scs", 470), ("enabled", "使用", 70)):
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="center" if key in {"game", "enabled"} else "w")
        tree.pack(fill="both", expand=True)
        sources = copy.deepcopy(self.settings.get("vehicle_mod_sources", []))

        def redraw(select_index=None):
            tree.delete(*tree.get_children())
            for index, item in enumerate(sources):
                tree.insert("", "end", iid=str(index), values=(item["game"], item["label"], item["path"],
                                                               "使用" if item.get("enabled", True) else "停止"))
            if select_index is not None and 0 <= select_index < len(sources):
                tree.selection_set(str(select_index))
                tree.focus(str(select_index))

        def selected_index():
            focus = tree.focus()
            if not focus:
                raise ValueError("一覧から車両MODソースを選んでください。")
            return int(focus)

        def add_source(kind):
            game_dialog = tk.Toplevel(dialog)
            game_dialog.title("対象ゲーム")
            game_dialog.transient(dialog)
            game_dialog.grab_set()
            value = tk.StringVar(value="ETS2")
            ttk.Label(game_dialog, text="このMODの対象ゲームを選んでください。", padding=12).pack(anchor="w")
            chooser = ttk.Combobox(game_dialog, values=("ETS2", "ATS"), textvariable=value, state="readonly", width=12)
            chooser.pack(padx=12, pady=(0, 10), anchor="w")
            def choose():
                game_dialog.destroy()
                path = (filedialog.askopenfilename(parent=dialog, title="車両MOD (.scs)", filetypes=[("SCS MOD", "*.scs")])
                        if kind == "archive" else filedialog.askdirectory(parent=dialog, title="車両MODフォルダ"))
                if not path:
                    return
                source = Path(path)
                sources.append({"id": "mod_" + uuid.uuid4().hex[:12], "game": value.get(), "path": str(source),
                                "label": source.stem, "enabled": True})
                redraw(len(sources) - 1)
            ttk.Button(game_dialog, text="選択…", command=choose).pack(padx=12, pady=(0, 12), anchor="e")

        def remove():
            index = selected_index()
            sources.pop(index)
            redraw(min(index, len(sources) - 1))

        def move(delta):
            index = selected_index()
            target = index + delta
            if 0 <= target < len(sources):
                sources[index], sources[target] = sources[target], sources[index]
                redraw(target)

        def toggle():
            index = selected_index()
            sources[index]["enabled"] = not sources[index].get("enabled", True)
            redraw(index)

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(9, 0))
        self.button(controls, "フォルダを追加…", lambda: add_source("folder")).pack(side="left")
        self.button(controls, ".scsを追加…", lambda: add_source("archive")).pack(side="left", padx=5)
        self.button(controls, "上へ", lambda: move(-1)).pack(side="left", padx=(15, 3))
        self.button(controls, "下へ", lambda: move(1)).pack(side="left", padx=3)
        self.button(controls, "使用を切替", toggle).pack(side="left", padx=5)
        self.button(controls, "削除", remove).pack(side="left", padx=3)
        ttk.Button(controls, text="キャンセル", command=dialog.destroy).pack(side="right")
        def save():
            self.settings["vehicle_mod_sources"] = sources
            save_settings(self.settings)
            dialog.destroy()
            self.status.set("車両MODソースを保存しました。車種を再読込して反映してください。")
        ttk.Button(controls, text="保存", command=save).pack(side="right", padx=6)
        redraw()

    def open_folder(self):
        destination = self.last_folder if Path(self.last_folder).is_dir() else self.work_dir
        destination.mkdir(parents=True, exist_ok=True)
        os.startfile(destination)

    def open_manual(self):
        os.startfile(RESOURCE_DIR / "docs/manual.html")

    def setup(self):
        if self.runner:
            self.root_timers.schedule("setup", self.setup, 300)
            return
        if self.setup_window and self.setup_window.window.winfo_exists():
            self.setup_window.window.lift()
            return
        from passenger.setup_ui import SetupWizard
        self.setup_window = SetupWizard(self)

    def storage_dialog(self):
        if self.runner or (self.viewer and self.viewer.poll() is None):
            messagebox.showinfo("保存容量", "処理とBlenderプレビューを閉じてから操作してください。", parent=self.root)
            return
        def done(sizes):
            window = tk.Toplevel(self.root)
            window.title("保存容量とキャッシュ")
            frame = ttk.Frame(window, padding=18)
            frame.pack(fill="both", expand=True)
            names = {"runtime": "必要ツール", "work/game_defs": "現行の車種データ",
                     "work": "その他の作業データ", "projects": "保存プロジェクト",
                     "backups": "直前のバックアップ", "logs": "診断ログ", "outputs": "完成MOD"}
            for key, size in sizes.items():
                ttk.Label(frame, text=f"{names[key]}: {size / 1024**2:.1f} MiB").pack(anchor="w", pady=3)
            ttk.Label(frame, text="車種キャッシュを削除すると次回読込時に再準備します。\n保存プロジェクトと完成MODは保持します。").pack(anchor="w", pady=12)
            def clear():
                if messagebox.askokcancel("キャッシュを削除", "ツール内の現行車種データを削除しますか？", parent=window):
                    try:
                        clear_game_cache()
                        self.records = {}
                        self.update_workflow()
                        self.status.set("車種キャッシュを削除しました。車種を再読込してください。")
                        window.destroy()
                    except OSError as exc:
                        messagebox.showerror("削除できません", str(exc), parent=window)
            ttk.Button(frame, text="車種キャッシュを削除", command=clear).pack(anchor="w", pady=8)
        self.start("保存容量の確認", lambda r: storage_sizes(), done)

    def diagnostics_dialog(self):
        window = tk.Toplevel(self.root)
        window.title("バージョン・診断情報（添付前に確認）")
        window.geometry("740x490")
        frame = ttk.Frame(window, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="下の内容を確認・編集して保存できます。自動送信はしません。").pack(anchor="w")
        text = tk.Text(frame, wrap="word", font=("Yu Gothic UI", 10))
        text.pack(fill="both", expand=True, pady=10)
        report = {"application": "Passenger MOD Builder", "version": __version__,
                  "frozen": bool(getattr(sys, "frozen", False)), "python": sys.version.split()[0],
                  "platform": sys.platform, "setup_complete": bool(self.settings.get("setup_complete")),
                  "games_selected": [g for g in ("ETS2", "ATS") if self.settings.get(g.lower() + "_game")],
                  "catalog_specs": len(self.records), "in_game_verified": False,
                  "note": "ここに発生した操作と赤字のメッセージを記入してください。"}
        text.insert("1.0", json.dumps(report, ensure_ascii=False, indent=2))
        def save():
            path = filedialog.asksaveasfilename(parent=window, initialdir=APP_DIR / "outputs",
                                               initialfile="diagnostics.txt", defaultextension=".txt")
            if path:
                if Path(path).exists():
                    messagebox.showerror("別の名前を指定", "同名ファイルは上書きしません。別の名前を指定してください。", parent=window)
                    return
                with Path(path).open("x", encoding="utf-8") as output:
                    output.write(text.get("1.0", "end-1c"))
        ttk.Button(frame, text="確認した診断情報を保存…", command=save).pack(side="left")
        ttk.Button(frame, text="閉じる", command=window.destroy).pack(side="right")

    def close(self):
        self.root_timers.cancel("close")
        self.read_arm_result()
        if getattr(self, "pending_apply_request", None):
            self.status.set("Blenderの反映結果を受け取ってから終了します…")
            self.root_timers.schedule("close", self.close, 300)
            return
        if self.runner:
            self.runner.cancel.set()
            self.status.set("処理を中止してから終了します…")
            self.root_timers.schedule("close", self.close, 300)
            return
        if self.pending_arm_result is not None or self.pending_arm_refresh:
            self.status.set("Blenderの反映結果を受け取ってから終了します…")
            self.root_timers.schedule("close", self.close, 300)
            return
        if not self.closing:
            discard_unapplied = self.viewer_has_unapplied_changes()
            if discard_unapplied and not messagebox.askokcancel(
                    "Blenderの編集が未反映です",
                    "Blenderでアプリへ反映していない編集があります。破棄して終了しますか？", parent=self.root):
                return
            if self.project_has_changes():
                answer = messagebox.askyesnocancel("保存して終了", "変更をセーブして終了しますか？", parent=self.root)
                if answer is None:
                    return
                # 破棄承認後もdirtyマーカーを消さず、キャンセル/保存失敗時に保護する。
                if answer and not self.save_project(discard_unapplied=discard_unapplied):
                    return
            try:
                save_settings(self.settings)
            except (OSError, ValueError) as exc:
                messagebox.showerror("設定を保存できません", str(exc), parent=self.root)
                return
            self.closing = True
        if self.viewer and self.viewer.poll() is None:
            self.viewer.terminate()
            try:
                self.viewer.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.viewer.kill()
                self.viewer.wait(timeout=5)
        if self.viewer_stream:
            self.viewer_stream.close()
        try:
            shutil.rmtree(self.session_dir)
        except OSError as exc:
            self.log(f"作業フォルダを削除できません: {exc}")
        downloads = owned_path(APP_DIR / "work/setup_downloads")
        if downloads.is_dir():
            try:
                shutil.rmtree(downloads)
            except OSError as exc:
                self.log(f"導入用の一時データを削除できません: {exc}")
        self.root_timers.close()
        self.adjustment_timers.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="Passenger MOD Builder — ETS2 / ATS")
    parser.add_argument("--scan", action="store_true", help="実defの車種一覧を標準出力へ出力")
    parser.add_argument("--check-environment", action="store_true")
    parser.add_argument("--project", type=Path, help="保存済みプロジェクトを開く")
    parser.add_argument("--verify-build", action="store_true", help="配布版の資材・Tkを確認しworkに結果を保存")
    parser.add_argument("--verify-tools", action="store_true", help="配布確認時にBlenderの起動も確認")
    args = parser.parse_args()
    settings, _ = load_settings()
    if args.verify_build:
        check_location()
        folder = APP_DIR / "work/build_verification"
        folder.mkdir(parents=True, exist_ok=True)
        window = tk.Tk()
        window.withdraw()
        window.update()
        window.destroy()
        report = {"version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
                  "app_dir": str(APP_DIR), "resource_dir": str(RESOURCE_DIR), "script_dir": str(SCRIPT_DIR),
                  "tk": tk.TkVersion,
                  "scripts_present": all((SCRIPT_DIR / p).is_file() for p in
                                         ("blender_pipeline.py", "blender_export.py", "preview_viewer.py")),
                  "manual_present": (RESOURCE_DIR / "docs/manual.html").is_file(),
                  "sample_present": (RESOURCE_DIR / "examples/simple_passenger.pmx").is_file()}
        if args.verify_tools:
            report["tools"] = blender_job(settings, Runner(folder), {"action": "preflight"})
        atomic_json(folder / "result.json", report)
        return
    if args.scan:
        folder = unique_folder(APP_DIR / "work", "diagnostic_scan")
        try:
            data = []
            for game in ("ETS2", "ATS"):
                definitions = definitions_for(game, settings, Runner(folder, print))
                if definitions is None:
                    continue
                records, errors = scan_game(game, definitions, print,
                                            source_cache=folder / "mod_sources")
                data.extend(r.to_dict() for r in records)
            print(json.dumps(data, ensure_ascii=False, indent=2))
        finally:
            shutil.rmtree(folder)
        return
    if args.check_environment:
        folder = unique_folder(APP_DIR / "work", "environment")
        try:
            print(json.dumps(blender_job(settings, Runner(folder, print),
                                         {"action": "preflight"}), ensure_ascii=False, indent=2))
        finally:
            shutil.rmtree(folder)
        return
    root = tk.Tk()
    root.withdraw()
    try:
        check_location()
    except OSError as exc:
        messagebox.showerror("配置先を変更してください", str(exc), parent=root)
        root.destroy()
        return
    root.deiconify()
    app = App(root)
    if args.project:
        app.project = load_project(args.project)
        app.project_path = args.project
        app.apply_project(clean=True)
    root.mainloop()


if __name__ == "__main__":
    main()
