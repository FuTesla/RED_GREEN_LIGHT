"""
Claude Code 状态红绿灯 — State Manager 架构

架构:
  Claude Code Hooks → hook_event.py → cc_events.jsonl
                                         ↓
                                   State Manager (事件排序/多Session/状态机)
                                         ↓
                                   cc_traffic_light_state (最终颜色)
                                         ↓
                                   红绿灯显示 (只负责渲染)

状态机转换规则 (per session):
  UserPromptSubmit          → YELLOW  (处理中)
  PreToolUse(permission)    → RED     (等待用户确认)
  PostToolUse               → YELLOW  (工具执行)
  Stop                      → GREEN   (空闲)

特性:
  - 事件排序 (按时间戳 + 批处理)
  - 多 Session 隔离 & 聚合
  - 红灯安全锁 (Stop 不可覆盖 RED)
  - 防抖 (升级立即/降级延迟) + 最小显示时间
"""

import os
import sys
import json
import time
import tkinter as tk

# ── 配置 ──────────────────────────────────────────────
POLL_INTERVAL_MS = 300            # 事件文件轮询间隔 (ms)
WINDOW_SIZE = 44                  # 灯球区域宽高 (像素)
LIGHT_RADIUS = 16                 # 灯球半径
LIGHT_SPACING = 4                 # 灯球间距
LIGHT_COUNT = 3                   # 红 / 黄 / 绿
CORNER_RADIUS = 10                # 外壳圆角半径
SHELL_PADDING = 6                 # 外壳内边距

DEBOUNCE_MS = 0.5                 # 降级防抖 (秒)
MIN_DISPLAY_SEC = 1.0             # 最小显示时间 (秒)
EVENT_BATCH_WINDOW = 0.2          # 事件批处理窗口 (秒)

EVENT_FILE = os.path.join(os.path.expanduser("~"), ".claude", "cc_events.jsonl")
STATE_FILE = os.path.join(os.path.expanduser("~"), ".claude", "cc_traffic_light_state")

COLORS = {
    "red":    {"on": "#ff2020", "off": "#4a1010"},
    "yellow": {"on": "#ffcc00", "off": "#4a3a00"},
    "green":  {"on": "#20ff20", "off": "#0a3a0a"},
}
BG_COLOR = "#1a1a1a"
SHELL_COLOR = "#2a2a2a"

EVENT_PRIORITY = {"red": 40, "yellow": 30, "green": 10}


# ── State Manager ─────────────────────────────────────

class StateManager:

    def __init__(self):
        self._lock = __import__('threading').Lock()
        self._session_states = {}
        self._overall_state = "green"
        self._pending_state = None
        self._pending_since = 0.0
        self._last_display_change = 0.0
        self._last_event_offset = 0
        self._event_buffer = []
        self._buffer_deadline = 0.0

    def _event_to_color(self, event: dict) -> str | None:
        etype = event.get("event", "")
        if etype == "UserPromptSubmit":
            return "yellow"
        elif etype == "PreToolUse":
            perm = event.get("permission_mode", "")
            if perm in ("bypass", "auto", "always") or event.get("needs_approval") is False:
                return "yellow"
            return "red"
        elif etype == "PostToolUse":
            return "yellow"
        elif etype == "Stop":
            return "green"
        return None

    def _read_new_events(self) -> list:
        events = []
        try:
            if not os.path.exists(EVENT_FILE):
                return events
            with open(EVENT_FILE, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
            new_lines = lines[self._last_event_offset:]
            self._last_event_offset = len(lines)
            for line in new_lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        except OSError:
            pass
        return events

    def _process_events(self, events: list):
        now = time.time()
        for event in events:
            sid = event.get("session", "__default__") or "__default__"
            target = self._event_to_color(event)
            if target is None:
                continue
            etype = event.get("event", "")
            ts = event.get("ts", now)

            with self._lock:
                if sid not in self._session_states:
                    self._session_states[sid] = {
                        "state": target, "last_event_ts": ts,
                        "red_locked": (etype == "PreToolUse" and target == "red"),
                    }
                else:
                    sess = self._session_states[sid]
                    # 红灯安全锁: 只有 PostToolUse / UserPromptSubmit 能解锁
                    if sess.get("red_locked") and etype not in ("PostToolUse", "UserPromptSubmit"):
                        sess["last_event_ts"] = max(sess["last_event_ts"], ts)
                        continue
                    sess["state"] = target
                    sess["last_event_ts"] = max(sess["last_event_ts"], ts)
                    if etype == "PreToolUse" and target == "red":
                        sess["red_locked"] = True
                    elif etype in ("PostToolUse", "UserPromptSubmit"):
                        sess["red_locked"] = False

    def _aggregate_state(self) -> str:
        with self._lock:
            if not self._session_states:
                return "green"
            best, best_p = "green", 0
            for sess in self._session_states.values():
                c = sess["state"]
                p = EVENT_PRIORITY.get(c, 0)
                if p > best_p:
                    best_p, best = p, c
            return best

    def tick(self) -> str | None:
        now = time.time()
        new_events = self._read_new_events()
        if new_events:
            self._event_buffer.extend(new_events)
            if self._buffer_deadline == 0.0:
                self._buffer_deadline = now + EVENT_BATCH_WINDOW

        if self._event_buffer and now >= self._buffer_deadline:
            self._event_buffer.sort(key=lambda e: e.get("ts", 0))
            self._process_events(self._event_buffer)
            self._event_buffer.clear()
            self._buffer_deadline = 0.0

        raw = self._aggregate_state()
        if raw == self._overall_state:
            self._pending_state = None
            return None

        cur_p = EVENT_PRIORITY.get(self._overall_state, 0)
        raw_p = EVENT_PRIORITY.get(raw, 0)

        # 升级 → 立即生效
        if raw_p > cur_p:
            if now - self._last_display_change >= MIN_DISPLAY_SEC:
                self._overall_state = raw
                self._pending_state = None
                self._last_display_change = now
                return raw
            else:
                self._pending_state = raw
                return None

        # 降级 → 防抖确认
        if self._pending_state != raw:
            self._pending_state = raw
            self._pending_since = now
            return None
        if now - self._pending_since >= DEBOUNCE_MS:
            if now - self._last_display_change >= MIN_DISPLAY_SEC:
                self._overall_state = raw
                self._pending_state = None
                self._last_display_change = now
                return raw
        return None

    def get_current_state(self) -> str:
        return self._overall_state

    def write_state_file(self):
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                f.write(self._overall_state)
        except OSError:
            pass


# ── 红绿灯 Canvas (圆角矩形外壳) ──────────────────────

class TrafficLight(tk.Canvas):

    def __init__(self, parent, **kwargs):
        w = WINDOW_SIZE
        h = w * LIGHT_COUNT + LIGHT_SPACING * (LIGHT_COUNT + 1)
        pad = SHELL_PADDING
        self._w, self._h, self._pad = w, h, pad

        super().__init__(parent, width=w + 2 * pad, height=h + 2 * pad,
                         bg=BG_COLOR, highlightthickness=0, **kwargs)

        # 圆角矩形外壳
        self._draw_rounded_bg(pad, pad, w + pad, h + pad, CORNER_RADIUS)

        # 三个灯球
        self.light_ids = {}
        for i, key in enumerate(["red", "yellow", "green"]):
            cy = pad + LIGHT_SPACING + LIGHT_RADIUS + i * (w + LIGHT_SPACING)
            cx = pad + w // 2
            oid = self.create_oval(
                cx - LIGHT_RADIUS, cy - LIGHT_RADIUS,
                cx + LIGHT_RADIUS, cy + LIGHT_RADIUS,
                fill=COLORS[key]["off"], outline="", tags=key
            )
            self.light_ids[key] = oid
        self._current = None

    def _draw_rounded_bg(self, x1, y1, x2, y2, r):
        """四角弧线 + 十字矩形 = 圆角矩形外壳"""
        c = SHELL_COLOR
        self.create_arc(x1, y1, x1 + 2 * r, y1 + 2 * r,
                        start=90, extent=90, fill=c, outline="", style="pieslice")
        self.create_arc(x2 - 2 * r, y1, x2, y1 + 2 * r,
                        start=0, extent=90, fill=c, outline="", style="pieslice")
        self.create_arc(x1, y2 - 2 * r, x1 + 2 * r, y2,
                        start=180, extent=90, fill=c, outline="", style="pieslice")
        self.create_arc(x2 - 2 * r, y2 - 2 * r, x2, y2,
                        start=270, extent=90, fill=c, outline="", style="pieslice")
        self.create_rectangle(x1 + r, y1, x2 - r, y2, fill=c, outline="")
        self.create_rectangle(x1, y1 + r, x2, y2 - r, fill=c, outline="")

    def set_light(self, color: str):
        if color == self._current:
            return
        self._current = color
        for key, oid in self.light_ids.items():
            self.itemconfig(oid, fill=COLORS[key]["on"] if key == color else COLORS[key]["off"])


# ── 主窗口 ────────────────────────────────────────────

class TrafficLightWindow:

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Claude Status")
        self.root.configure(bg=BG_COLOR)
        self.root.attributes("-topmost", True)
        self.root.overrideredirect(True)

        # 位置: 屏幕右侧靠边, 垂直居中
        w = WINDOW_SIZE + 2 * SHELL_PADDING
        h = WINDOW_SIZE * LIGHT_COUNT + LIGHT_SPACING * (LIGHT_COUNT + 1) + 2 * SHELL_PADDING
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{sw - w - 10}+{(sh - h) // 2}")

        self.light = TrafficLight(self.root)
        self.light.pack()

        # 右键菜单
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="退出 (Exit)", command=self.quit)
        self.root.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

        # 左键拖拽
        self._dx = self._dy = 0
        self.root.bind("<Button-1>", lambda e: setattr(self, '_dx', e.x) or setattr(self, '_dy', e.y))
        self.root.bind("<B1-Motion>", self._on_drag)

        # State Manager
        self.manager = StateManager()
        self._current_color = self.manager.get_current_state()
        self.light.set_light(self._current_color)
        self._green_delay_id = None

        self._running = True
        self.root.after(POLL_INTERVAL_MS, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)

    def _on_drag(self, event):
        x = self.root.winfo_x() + event.x - self._dx
        y = self.root.winfo_y() + event.y - self._dy
        self.root.geometry(f"+{x}+{y}")

    def quit(self):
        self._running = False
        self.root.destroy()
        sys.exit(0)

    def _poll(self):
        if not self._running:
            return
        new_state = self.manager.tick()
        if new_state is not None and new_state != self._current_color:
            self._current_color = new_state
            self.light.set_light(new_state)
            self.manager.write_state_file()
        self.root.after(POLL_INTERVAL_MS, self._poll)

    def run(self):
        self.root.mainloop()


# ── 入口 ──────────────────────────────────────────────

def main():
    TrafficLightWindow().run()


if __name__ == "__main__":
    main()
