from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

from .state import APP_DIR, atomic_json
from .paths import SCRIPT_DIR
from .external import external_popen


class JobError(RuntimeError):
    pass


class Runner:
    """All child processes belong to this job; cancellation never targets existing apps."""
    CANCEL_GRACE_SECONDS = 3.0
    TERMINATE_TIMEOUT_SECONDS = 5.0

    def __init__(self, folder, log=lambda _: None):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.cancel = threading.Event()
        self.cancel_file = self.folder / "cancel.request"
        try:
            self.cancel_file.unlink()
        except FileNotFoundError:
            pass

    def signal_cancel(self):
        """Notify a cooperative child before the parent enforces termination."""
        try:
            self.cancel_file.touch(exist_ok=True)
        except OSError as exc:
            self.log(f"停止通知ファイルを作成できません: {exc}")

    def check_cancel(self):
        if self.cancel.is_set():
            self.signal_cancel()
            raise InterruptedError("処理を中止しました。作業データとログを保存しました。")

    def run(self, args, cwd=None, env=None, timeout=1800):
        self.check_cancel()
        args = [str(a) for a in args]
        self.log("実行: " + Path(args[0]).name)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        # Fail before starting a child if a full disk cannot record its command.
        with (self.folder / "process.log").open("a", encoding="utf-8") as logfile:
            logfile.write("\n" + subprocess.list2cmdline(args) + "\n")
            logfile.flush()
        environment = dict(env or os.environ)
        temporary = self.folder / "tmp"
        temporary.mkdir(parents=True, exist_ok=True)
        for key in ("TMP", "TEMP", "TMPDIR"):
            environment[key] = str(temporary)
        process = external_popen(args, cwd=cwd, env=environment, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   creationflags=flags)
        messages = queue.Queue()

        def read_output():
            for raw in iter(process.stdout.readline, b""):
                messages.put(raw.decode("utf-8", errors="replace").rstrip())
            messages.put(None)

        threading.Thread(target=read_output, daemon=True).start()
        start, finished = time.monotonic(), False
        output = []
        try:
            with (self.folder / "process.log").open("a", encoding="utf-8") as logfile:
                while not finished or process.poll() is None:
                    if self.cancel.is_set():
                        self.signal_cancel()
                        # Blender checks this marker during large mesh loops.
                        # Give cooperative workers a short chance to write their
                        # result before falling back to process-tree termination.
                        deadline = time.monotonic() + self.CANCEL_GRACE_SECONDS
                        while process.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.05)
                        raise InterruptedError("処理を中止しました。作業データとログを保存しました。")
                    if time.monotonic() - start > timeout:
                        raise JobError("外部処理が制限時間を超えました。")
                    try:
                        message = messages.get(timeout=0.15)
                    except queue.Empty:
                        continue
                    if message is None:
                        finished = True
                        continue
                    logfile.write(message + "\n")
                    logfile.flush()
                    output.append(message)
                    if len(output) > 4000:
                        output.pop(0)
                    if "Using imported shader on material" not in message and any(x in message.lower() for x in ("[passenger]", "error", "warning", "failed")):
                        self.log(message[-700:])
                self.check_cancel()
                if process.returncode:
                    raise JobError(f"{Path(args[0]).name} が失敗しました ({process.returncode})。\n" + "\n".join(output[-12:]))
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    try:
                        killer = external_popen(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                                  creationflags=flags, stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.DEVNULL)
                    except OSError as exc:
                        self.log(f"プロセスツリーの終了を開始できません。親プロセスを終了します: {exc}")
                    else:
                        try:
                            killer.wait(timeout=self.TERMINATE_TIMEOUT_SECONDS)
                        except subprocess.TimeoutExpired:
                            try:
                                killer.kill()
                                killer.wait(timeout=1)
                            except (OSError, subprocess.TimeoutExpired):
                                pass
                    if process.poll() is None:
                        try:
                            process.kill()
                        except OSError:
                            if process.poll() is None:
                                raise
                else:
                    try:
                        process.kill()
                    except OSError:
                        if process.poll() is None:
                            raise
                try:
                    process.wait(timeout=self.TERMINATE_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError:
                        if process.poll() is None:
                            raise
                    process.wait(timeout=self.TERMINATE_TIMEOUT_SECONDS)
            process.stdout.close()
        return "\n".join(output)


def blender_environment(folder):
    env = os.environ.copy()
    config = Path(folder) / "blender_config"
    config.mkdir(parents=True, exist_ok=True)
    env["BLENDER_USER_CONFIG"] = str(config)
    temporary = Path(folder) / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    for key in ("TMP", "TEMP", "TMPDIR"):
        env[key] = str(temporary)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PASSENGER_APP_DIR"] = str(APP_DIR)
    env["BLENDER_USER_DATAFILES"] = str(config / "datafiles")
    return env


def blender_job(settings, runner, request):
    executable = Path(settings.get("blender", ""))
    if not executable.is_file():
        raise JobError("Blender実行ファイルがありません。設定メニューで指定してください。")
    request = {**request, "settings": settings, "result": str(runner.folder / "result.json"),
               "cancel_file": str(runner.cancel_file)}
    config = runner.folder / "request.json"
    atomic_json(config, request)
    result = Path(request["result"])
    if result.exists():
        result.unlink()
    environment = blender_environment(runner.folder)
    environment["BLENDER_USER_SCRIPTS"] = str(Path(settings["addons"]).resolve().parent)
    try:
        runner.run([executable, "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
                    "--python", SCRIPT_DIR / "blender_pipeline.py", "--", config],
                   env=environment)
    except JobError as exc:
        if runner.cancel.is_set():
            raise InterruptedError("処理を中止しました。作業データとログを保存しました。") from exc
        if result.is_file():
            data = json.loads(result.read_text(encoding="utf-8"))
            if not data.get("ok"):
                raise JobError(data.get("error", str(exc))) from exc
        raise
    if not result.is_file():
        raise JobError("Blenderの結果ファイルがありません。ログを確認してください。")
    data = json.loads(result.read_text(encoding="utf-8"))
    if not data.get("ok"):
        raise JobError(data.get("error", "Blender処理が完了しませんでした。"))
    return data


def discover_steam_games():
    roots = [Path("C:/Program Files (x86)/Steam")]
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                roots.insert(0, Path(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            pass
    libraries = set(roots)
    for root in roots:
        file = root / "steamapps/libraryfolders.vdf"
        if file.is_file():
            for value in re.findall(r'"path"\s+"([^"]+)"', file.read_text(encoding="utf-8", errors="replace")):
                libraries.add(Path(value.replace("\\\\", "\\")))
    result = {}
    for key, name in (("ets2_game", "Euro Truck Simulator 2"), ("ats_game", "American Truck Simulator")):
        for root in libraries:
            candidate = root / "steamapps/common" / name
            if (candidate / "base.scs").is_file():
                result[key] = str(candidate)
                break
    return result
