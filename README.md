# RED_GREEN_LIGHT 🚦

Claude Code desktop traffic light indicator

A desktop traffic light indicator for **Claude Code** that shows the real-time status of your Claude sessions.

### How It Works

| Light | Status |
|-------|--------|
| 🔴 Red | Waiting for user permission (PreToolUse approval) |
| 🟡 Yellow | Processing (UserPromptSubmit / Tool executing) |
| 🟢 Green | Idle / Ready for next prompt |

### Architecture

```
Claude Code Hooks → hook_event.py → cc_events.jsonl
                                        ↓
                                  State Manager
                                        ↓
                                  Traffic Light Display
```

### Features

- **State Machine** with per-session isolation & aggregation
- **Red Light Safety Lock** — Stop events cannot override RED
- **Debounce** — instant upgrade, delayed downgrade + minimum display time
- **Event Batching** with configurable time window
- **Draggable** borderless always-on-top window

### Quick Start

```bash
# Windows
start.bat

# Or run directly
python traffic_light.py
```

### Hook Setup

Add hooks in `~/.claude/settings.json` to fire events from Claude Code:

```json
{
  "hooks": {
    "UserPromptSubmit": [{"command": "pythonw hook_event.py UserPromptSubmit"}],
    "PreToolUse": [{"command": "pythonw hook_event.py PreToolUse"}],
    "PostToolUse": [{"command": "pythonw hook_event.py PostToolUse"}],
    "Stop": [{"command": "pythonw hook_event.py Stop"}]
  }
}
```

### Requirements

- Python 3.x (with tkinter support)
