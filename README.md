# my-claude-statusline

A status line for Claude Code in a single Python file.
Standard library only, no `jq`, same output on macOS, Linux and Windows.

```
🤖 Opus · high | 📂 ~/project | Context: 42% | 5h: 18% (21:16) | Week: 71% (Wed 14:06) | Fable: 85%
2 agents:
  · Refactor the parser (sonnet · medium, 6 min)
  · Explore (<1 min)
```

**Line 1:** model · effort, current folder, context window used, 5-hour limit used (reset time), weekly limit
used (reset day and time) and, when your plan has one, the model-specific weekly limit.
Percentages are colored from green (0%) through yellow (50%) to red (100%).

**Line 2 and below:** subagents running in this session with their name, model, effort and run time, plus
`codex exec` jobs (experimental, see below). A foreground agent shows its type until it finishes, because
Claude Code only reports its name at the end.

## Install

1. Copy `statusline.py` to `~/.claude/statusline.py` (any path works; adjust the commands below).
2. Add this to `~/.claude/settings.json` (merge with what is already there):

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 ~/.claude/statusline.py",
    "refreshInterval": 30
  },
  "hooks": {
    "SubagentStart": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/statusline.py hook", "timeout": 5}]}],
    "SubagentStop": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/statusline.py hook", "timeout": 5}]}],
    "PostToolUse": [{"matcher": "Agent|Task", "hooks": [{"type": "command", "command": "python3 ~/.claude/statusline.py hook", "timeout": 5}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/statusline.py hook", "timeout": 5}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": "python3 ~/.claude/statusline.py hook", "timeout": 2}]}]
  }
}
```

The hooks are only needed for the agent lines; without them you get line 1 only. `refreshInterval` keeps the
agent run times moving while Claude waits for background agents. On Windows use the full path to Python and
to the script, for example `"C:/path/to/python.exe" "C:/path/to/statusline.py"`.

3. Start a new Claude Code session.

## Options

| Environment variable | Effect |
| --- | --- |
| `CLAUDE_STATUSLINE_LANG=tr` | Turkish labels (`Bağlam`, `Hafta`, `2 ajan`, `6 dk`). Default is English. |
| `NO_COLOR=1` | No colors or other escape codes. |

## Model-specific weekly limit

Claude Code does not pass this number to status lines. Every 5 minutes the script starts
`claude -p /usage` in the background (hooks disabled, no session saved) and caches the result. This reads
Claude Code's own usage report; it does not call a model. The status line never waits for it, and a cache
older than an hour is not shown. Nothing is started if `claude` is not on `PATH`.

## Codex jobs (experimental)

If `codex` is on `PATH`, running `codex exec` processes are listed with the agents (via `ps` on macOS/Linux,
the Win32 API on Windows). The job name comes from an output file named `-o codex-<name>.md`; otherwise it is
shown as `Codex`. Without `codex` on `PATH` no process list is read.

## What it touches

- **Programs it runs** (argument lists, no shell, with timeouts): `ps` (only when `codex` is on `PATH`; the
  current user's processes only) and, every 5 minutes, a detached copy of itself (`statusline.py usage`) that
  runs `claude -p /usage`. `claude` is looked up only in absolute `PATH` entries, never in the current folder.
- **Network:** the script itself makes no network requests. `claude -p /usage` is Claude Code's own command; it
  contacts Anthropic to fetch your usage numbers (it does not call a model).
- **Files:** the script writes only to `~/.claude/statusline/` (folder `0700`, files `0600`): one small JSON file
  per session with running agents, and the usage cache. Files of ended sessions are removed; leftovers are
  removed after a day. Files Claude Code itself writes are outside this script's control.
- **Reads** the status line JSON from stdin, the subagent transcripts Claude Code points to (only the last
  8 MB, to find the agent's effort) and `~/.codex/config.toml` (default Codex effort).
- All outside text (folder, model and agent names, process command lines, usage report) is stripped of control
  characters, escape sequences and bidirectional overrides and length-limited before it is printed.
- Broken input never shows a traceback; you get a plain line with `-` for missing values.

## Tests

```
python3 -m unittest -v
```

## Türkçe özet

Claude Code için tek dosyalık, yalnız Python standart kitaplığıyla çalışan durum satırı. İlk satırda model ve
efor, klasör, bağlam yüzdesi, 5 saatlik ve haftalık kullanım (sıfırlanma zamanıyla) ve varsa modele özel haftalık
kullanım; altında çalışan alt ajanlar ve (deneysel) `codex exec` işleri görünür. Kurulum için yukarıdaki
`settings.json` örneğini kullanın; Türkçe metin için `CLAUDE_STATUSLINE_LANG=tr`, renksiz çıktı için
`NO_COLOR=1`. Betik yalnız `~/.claude/statusline/` klasörüne yazar ve kendisi ağa çıkmaz; kullanım sayıları için çalıştırdığı `claude -p /usage` ise Claude Code'un kendi komutudur ve Anthropic'e bağlanır. `claude` yalnız mutlak `PATH` girdilerinde aranır, `ps` yalnız geçerli kullanıcının işlemlerini listeler.
