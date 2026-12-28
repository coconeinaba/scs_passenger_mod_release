"""Tkの予約を所有ウィジェット単位で管理する。"""
from __future__ import annotations

class OwnedAfter:
    def __init__(self, owner):
        self.owner = owner
        self.pending = {}
        self.closed = False
        owner.bind("<Destroy>", self._destroyed, add="+")

    def _destroyed(self, event):
        # 子のDestroyイベントがToplevelへ伝わっても所有者自身だけを対象にする。
        if event.widget is self.owner:
            self.close()

    def schedule(self, key, callback, delay=None):
        if self.closed:
            return
        # 同じ処理の多重予約を防止し、他の予約には触らない。
        self.cancel(key)
        def invoke():
            self.pending.pop(key, None)
            if not self.closed:
                callback()
        self.pending[key] = (self.owner.after_idle(invoke) if delay is None
                             else self.owner.after(delay, invoke))

    def cancel(self, key):
        timer = self.pending.pop(key, None)
        if timer is not None:
            self.owner.after_cancel(timer)

    def close(self):
        self.closed = True
        for key in tuple(self.pending):
            self.cancel(key)
