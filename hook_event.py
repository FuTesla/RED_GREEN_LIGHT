"""
Claude Code Hook → Event File Bridge

被 settings.json 钩子调用, 将生命周期事件写入 JSONL 事件文件。
从 stdin 读取钩子 JSON payload, 获取完整上下文 (工具名, 权限信息等)。

用法 (在 settings.json hooks 中):
  pythonw hook_event.py
  (通过 stdin 接收钩子 JSON, 通过 sys.argv[1] 接收事件类型兜底)
"""

import sys
import json
import os
import time

EVENT_FILE = os.path.join(os.path.expanduser("~"), ".claude", "cc_events.jsonl")


def main():
    event_type = sys.argv[1] if len(sys.argv) > 1 else "Unknown"
    tool_name = sys.argv[2] if len(sys.argv) > 2 else None

    # ── 从 stdin 读取钩子 payload ──
    hook_data = {}
    try:
        stdin_text = sys.stdin.read(1024 * 16)  # 最多读 16KB
        if stdin_text.strip():
            hook_data = json.loads(stdin_text)
    except (json.JSONDecodeError, OSError):
        pass

    # ── 提取上下文 ──
    session_id = hook_data.get("session_id", os.environ.get("CLAUDE_CODE_SESSION_ID", ""))

    # 工具名: 优先从 payload 取, 其次从命令行参数取
    resolved_tool = hook_data.get("tool_name", tool_name)

    # 权限信息: 从 payload 中探测
    # Claude Code 钩子 payload 可能包含 permission_mode 或类似字段
    permission_mode = hook_data.get("permission_mode", "")
    needs_approval = hook_data.get("needs_approval", None)

    # 如果无法从 payload 判断权限, 尝试从 tool_input 推断
    tool_input = hook_data.get("tool_input", {})

    event = {
        "event": event_type,
        "ts": time.time(),
        "session": session_id,
    }

    if resolved_tool:
        event["tool"] = resolved_tool

    # 权限相关字段
    if permission_mode:
        event["permission_mode"] = permission_mode
    if needs_approval is not None:
        event["needs_approval"] = needs_approval

    # 对于 PreToolUse: 如果 payload 没有明确的权限字段,
    # 默认认为 default 模式下需要审批 (保守策略)
    if event_type == "PreToolUse" and "permission_mode" not in event and "needs_approval" not in event:
        # 检查 tool_input 中是否有权限相关标记
        event["permission_mode"] = "default"  # 保守默认

    try:
        os.makedirs(os.path.dirname(EVENT_FILE), exist_ok=True)
        with open(EVENT_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    main()
