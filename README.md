# my-claude-code-statusline

A status line for Claude Code (the CLI, the desktop app's Code tab and the IDE extensions) in a single Python
file. It does not work in the Claude chat app, which has no status line.
Standard library only, no `jq`. Tested on macOS and Windows; Linux support is experimental (untested).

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

### What you need

| | Needed? | Notes |
| --- | --- | --- |
| **Claude Code** | Yes | Already installed and signed in. If not, follow the official guide: https://code.claude.com/docs/en/setup |
| **Python 3.9 or later** | Yes | The status line is a Python script. Each guide below shows how to check for Python and how to install it. |
| **Git** | No | You download one file; no cloning. (On Windows, Claude Code works with or without Git for Windows.) |
| **Anything else** | No | No `jq`, no `pip install`, no extra packages. An internet connection is needed once, to download the file. |

You also need a terminal (a window where you type commands). Each guide says how to open it.

Pick the guide for your system below; each takes about five minutes. You will:

1. check that Python 3.9 or later is installed,
2. download `statusline.py` into your `.claude` folder,
3. add the status line to Claude Code's `settings.json`,
4. restart Claude Code.

**If `settings.json` already has content:** do not paste a second pair of outer `{ }`. Add the `"statusLine"` and
`"hooks"` entries inside the existing outer braces, with a comma after the entry before them. If the file already
has a `"hooks"` section, add these events inside it (if an event such as `"Stop"` already exists, add the new
`{"hooks": [...]}` item to its list). The last step of each guide checks that the file is still valid.

The `"hooks"` part is only needed for the agent lines; without it you get line 1 only.

### Windows

On Windows `python3` is often only a Microsoft Store shortcut, so these steps use `py`, the Python launcher that
comes with Python from python.org or winget. The commands work whether Claude Code runs them through Git Bash or
PowerShell.

1. Open **PowerShell** (Start menu, type `PowerShell`, press Enter).
2. Check Python:

   ```powershell
   py -3 --version
   ```

   If it prints `Python 3.9` or later, go on. If it fails, install Python with
   `winget install Python.Python.3.13` (or the installer from python.org with its default options), close and
   reopen PowerShell and run the check again.
3. Download the script:

   ```powershell
   New-Item -ItemType Directory -Force "$HOME\.claude" | Out-Null
   Invoke-WebRequest "https://raw.githubusercontent.com/meliondor/my-claude-code-statusline/main/statusline.py" -OutFile "$HOME\.claude\statusline.py"
   ```

4. Print your settings block. It fills in the full path to the script for you:

   ```powershell
   $sl = "$HOME\.claude\statusline.py".Replace('\', '/')
   $run = "py -3 `"$sl`""
   $hook = @{ type = 'command'; command = "$run hook"; timeout = 5 }
   @{
     statusLine = @{ type = 'command'; command = $run; refreshInterval = 30 }
     hooks = @{
       SubagentStart = @(@{ hooks = @($hook) })
       SubagentStop  = @(@{ hooks = @($hook) })
       PostToolUse   = @(@{ matcher = 'Agent|Task'; hooks = @($hook) })
       Stop          = @(@{ hooks = @($hook) })
       SessionEnd    = @(@{ hooks = @(@{ type = 'command'; command = "$run hook"; timeout = 2 }) })
     }
   } | ConvertTo-Json -Depth 6
   ```

5. Open the settings file in Notepad (if it asks to create the file, choose **Yes**):

   ```powershell
   notepad "$HOME\.claude\settings.json"
   ```

   Copy the block that step 4 printed (from the first `{` to the last `}`) into the file, save and close Notepad.
6. Check the file (it prints the settings back, or an error with a line number if something is off):

   ```powershell
   py -3 -m json.tool "$HOME\.claude\settings.json"
   ```

7. Close Claude Code and start it again. The status line appears under the input box.

If you run Claude Code inside WSL, follow the Linux guide inside your WSL terminal instead (experimental, see
below).

### macOS

1. Open **Terminal** (press Cmd+Space, type `Terminal`, press Enter).
2. Check Python:

   ```sh
   python3 --version
   ```

   If macOS asks to install the "command line developer tools", click **Install**, wait until it finishes and
   run the check again. Any version from 3.9 on works.
3. Download the script:

   ```sh
   mkdir -p ~/.claude
   curl -fsSL "https://raw.githubusercontent.com/meliondor/my-claude-code-statusline/main/statusline.py" -o ~/.claude/statusline.py
   ```

4. Open the settings file in TextEdit:

   ```sh
   touch ~/.claude/settings.json
   open -e ~/.claude/settings.json
   ```

   Paste this block and save. Type nothing by hand in TextEdit: it may turn `"` into curly quotes, which breaks
   the file.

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

5. Check the file (it prints the settings back, or an error with a line number if something is off):

   ```sh
   python3 -m json.tool ~/.claude/settings.json
   ```

6. Close Claude Code and start it again. The status line appears under the input box.

### Linux (experimental)

Not tested on Linux yet. The script uses the same code paths as on macOS, so it is expected to work; please
open an issue if it does not. The settings block is the same as on macOS; only installing Python and editing
the file differ.

1. Open a terminal.
2. Check Python:

   ```sh
   python3 --version
   ```

   If it is missing, install it: `sudo apt install python3` (Ubuntu, Debian) or `sudo dnf install python3`
   (Fedora). Any version from 3.9 on works.
3. Download the script:

   ```sh
   mkdir -p ~/.claude
   curl -fsSL "https://raw.githubusercontent.com/meliondor/my-claude-code-statusline/main/statusline.py" -o ~/.claude/statusline.py
   ```

   If `curl` is missing, use `wget -O ~/.claude/statusline.py "https://raw.githubusercontent.com/meliondor/my-claude-code-statusline/main/statusline.py"`.
4. Open the settings file:

   ```sh
   nano ~/.claude/settings.json
   ```

   Paste the block from the macOS guide (step 4) with Ctrl+Shift+V, save with Ctrl+O and Enter, exit with
   Ctrl+X.
5. Check the file:

   ```sh
   python3 -m json.tool ~/.claude/settings.json
   ```

6. Close Claude Code and start it again. The status line appears under the input box.

### Updating

Run the download step of your guide again. Your settings stay as they are.

## Options

| Environment variable | Effect |
| --- | --- |
| `CLAUDE_STATUSLINE_LANG=tr` | Turkish labels (`Bağlam`, `Hafta`, `2 ajan`, `6 dk`). Default is English. |
| `NO_COLOR=1` | No colors or other escape codes. |

To turn one on, add an `"env"` entry to the same `settings.json` (next to `"statusLine"`, with a comma between
them) and restart Claude Code:

```json
"env": {
  "CLAUDE_STATUSLINE_LANG": "tr"
}
```

## Uninstall

Remove the `"statusLine"` entry and the `statusline.py` hook entries from `settings.json`, then delete
`statusline.py` and the `statusline` folder from your `.claude` folder. Restart Claude Code.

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

Claude Code (terminal, masaüstü uygulamasının Code sekmesi ve IDE eklentileri) için tek dosyalık, yalnız Python
standart kitaplığıyla çalışan durum satırı; Claude sohbet uygulamasında çalışmaz. macOS ve Windows'ta
denendi; Linux desteği deneyseldir (henüz denenmedi). İlk satırda model ve efor, klasör, bağlam yüzdesi, 5 saatlik ve haftalık kullanım
(sıfırlanma zamanıyla) ve planınızda varsa modele özel haftalık kullanım; altında çalışan alt ajanlar ve
(deneysel) `codex exec` işleri görünür.

**Modele özel haftalık limit (ör. Fable):** bazı planlarda bir modelin haftalık toplamdan ayrı, kendine ait bir
haftalık sınırı vardır. Claude Code bu sayıyı durum satırına vermez; betik 5 dakikada bir arka planda
`claude -p /usage` çalıştırıp Claude Code'un kendi kullanım raporundan okur (model çağrısı yapmaz) ve satırın
sonunda `Fable: 85%` gibi gösterir. Durum satırı bunu beklemez; bir saatten eski sonuç gösterilmez.

**Gerekenler:** Claude Code (kurulu ve oturum açık) ve Python 3.9 ya da üstü. Git gerekmez, başka paket de
gerekmez; yalnız dosyayı bir kez indirmek için internet. **Kurulum:** "Install" bölümünde Windows, macOS ve (deneysel) Linux için ayrı, adım adım rehber var (yaklaşık beş
dakika): Python'u denetle, `statusline.py`'yi `.claude` klasörüne indir, `settings.json`'a bloğu ekle, Claude
Code'u yeniden başlat. Windows'ta komutlar Python başlatıcısı `py` ile çalışır (orada `python3` çoğu zaman
yalnız Microsoft Store kısayoludur); rehberdeki PowerShell komutu betiğin tam yolunu kendisi doldurur ve ayar
Claude Code komutu Git Bash'le de PowerShell'le de çalıştırsa çalışır. Türkçe metin için `settings.json`'a `"env": {"CLAUDE_STATUSLINE_LANG": "tr"}` ekleyin (renksiz çıktı için `"NO_COLOR": "1"`). Betik yalnız `~/.claude/statusline/` klasörüne yazar ve kendisi ağa çıkmaz; kullanım sayıları için çalıştırdığı `claude -p /usage` ise Claude Code'un kendi komutudur ve Anthropic'e bağlanır. `claude` yalnız mutlak `PATH` girdilerinde aranır, `ps` yalnız geçerli kullanıcının işlemlerini listeler.
