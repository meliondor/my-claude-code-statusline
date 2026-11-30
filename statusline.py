#!/usr/bin/env python3
"""Claude Code status line.

Line 1: model · effort | 📂 folder | context % | 5-hour % (reset) | weekly % (reset) | model-specific weekly %
Line 2+: running subagents (name, model, effort, duration) and running `codex exec` jobs.

Standard library only; the same output on macOS, Linux and Windows.

Modes:
  statusline.py         print the status line (Claude Code sends the session JSON on stdin)
  statusline.py hook    hook handler: keeps the per-session subagent state file
  statusline.py usage   refresh the model-specific weekly limit cache (started in the background)

The status line input carries no subagent information, so the same script also runs as a hook.
Hook events as observed in Claude Code 2.1:
  SubagentStart  agent_id, agent_type; no name or model.
  PostToolUse    (Agent) tool_response.agentId + tool_input.description + resolvedModel. A background agent
                 sends it at launch (status async_launched), a foreground agent when it finishes.
  SubagentStop   agent_id; for a foreground agent it arrives before PostToolUse.
  Stop           background_tasks: background jobs still running (id, description); a record missing from
                 the list has finished. An agent resumed with SendMessage gets its name from here.
  SessionEnd     the state file is deleted.
A foreground agent's name is unknown until it finishes, so its type is shown instead.

Everything the script writes lives in ~/.claude/statusline/. The script itself makes no network requests.
"""
import json
import math
import ntpath
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime

STALE = 12 * 3600           # a "running" record older than this missed its stop event; hidden and dropped
KEEP_FINISHED = 600         # finished records are kept this long so a late PostToolUse cannot revive them
FILE_TTL = 86400            # state files of sessions that never sent SessionEnd are deleted after this
NAME_LIMIT = 40             # max characters of one agent name
AGENT_LINES = 6             # max agent lines; the rest become "+N more"
USAGE_REFRESH = 5 * 60      # the model-specific limit is refreshed in the background this often
USAGE_TTL = 60 * 60         # an older cache entry is not shown (refreshing is not working)
USAGE_TIMEOUT = 60          # max seconds for `claude -p /usage`
TRANSCRIPT_SCAN = 8 << 20   # max bytes read from the end of a subagent transcript when looking for its effort

TEXT = {
    'en': {'context': 'Context', 'five_hour': '5h', 'week': 'Week', 'agent': 'agent',
           'one': '1 agent: ', 'many': '{n} agents:', 'more': '+{n} more',
           'under_min': '<1 min', 'min': '{m} min', 'hours': '{h} h {m} min',
           'days': ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')},
    'tr': {'context': 'Bağlam', 'five_hour': '5s', 'week': 'Hafta', 'agent': 'ajan',
           'one': '1 ajan: ', 'many': '{n} ajan:', 'more': '+{n} ajan daha',
           'under_min': '<1 dk', 'min': '{m} dk', 'hours': '{h} sa {m} dk',
           'days': ('Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt', 'Paz')},
}


def text(key):
    return TEXT.get(os.environ.get('CLAUDE_STATUSLINE_LANG', '').lower(), TEXT['en'])[key]


# C0 and C1 controls (ESC, BEL, newline...), DEL, bidi marks/overrides/isolates and line/paragraph separators.
_UNSAFE = re.compile('[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060\u2066-\u2069\ufeff\U000e0000-\U000e007f]')


def clean(value, limit=80, tail=False):
    """Outside text made safe for the terminal: control and bidi characters dropped, length capped.
    Only this script adds escape codes (colors)."""
    if value is None:
        return ''
    value = _UNSAFE.sub('', str(value))
    if len(value) > limit:
        value = '…' + value[-(limit - 1):] if tail else value[:limit - 1] + '…'
    return value


def get(data, *path):
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def color(percent):
    """24-bit foreground color by usage: 0% green, 50% yellow, 100% red (clamped to 0-100)."""
    ratio = min(max(float(percent), 0.0), 100.0)
    green, yellow, red = (0, 200, 80), (230, 200, 0), (230, 40, 40)
    if ratio <= 50:
        start, end, t = green, yellow, ratio / 50
    else:
        start, end, t = yellow, red, (ratio - 50) / 50
    r, g, b = (round(a + (z - a) * t) for a, z in zip(start, end))
    return f'\x1b[38;2;{r};{g};{b}m'


def folder_icon():
    """On macOS the status line is printed dimmed; dim mode is turned off before the icon."""
    if sys.platform != 'darwin' or os.environ.get('NO_COLOR'):
        return '📂'
    return '\x1b[22m📂'


def pct(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return '-'
    if not math.isfinite(number):
        return '-'
    label = f'{number:.0f}%'
    if os.environ.get('NO_COLOR'):
        return label
    return f'{color(number)}{label}\x1b[39m'


def reset_at(epoch, week=False):
    try:
        moment = datetime.fromtimestamp(int(float(epoch)))
    except (TypeError, ValueError, OSError, OverflowError):
        return ''
    if week:
        return f' ({text("days")[moment.weekday()]} {moment:%H:%M})'
    return f' ({moment:%H:%M})'


def shorten_home(path):
    home = os.path.expanduser('~').rstrip('/\\')
    n = len(home)
    if home and path[:n].lower() == home.lower() and path[n:n + 1] in ('', '/', '\\'):
        return '~' + path[n:]
    return path


# --- state files -----------------------------------------------------------------------------------------------

def state_dir():
    return os.path.join(os.path.expanduser('~'), '.claude', 'statusline')


def ensure_state_dir():
    path = state_dir()
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.name != 'nt':
        os.chmod(path, 0o700)  # makedirs leaves an existing folder as it was
    return path


def safe_id(value):
    """Only [A-Za-z0-9_-] survive, so an id can never leave the state folder."""
    return re.sub(r'[^A-Za-z0-9_-]', '', value)[:128] if isinstance(value, str) else ''


def agent_file(session_id):
    sid = safe_id(session_id)
    return os.path.join(state_dir(), f'agents-{sid}.json') if sid else None


def read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def write_json(path, data):
    # A temp file per write: if the lock times out and two writes overlap they cannot mix into broken JSON.
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with open(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        for _ in range(25):  # on Windows a reader or virus scanner holding the file makes replace fail briefly
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.02)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


class Lock:
    """Hooks run in parallel (SubagentStart and PostToolUse arrive together), so read-modify-write is locked.
    O_EXCL works on every OS; a lock older than 10 s was left by a crashed process and is broken."""

    def __init__(self, path, wait=2):
        self.wait = wait
        self.path = path + '.lock'
        self.held = False

    def __enter__(self):
        deadline = time.time() + self.wait
        while True:
            try:
                try:
                    os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                except PermissionError:
                    # Windows: while another process deletes the lock, opening it fails with EACCES; it is taken.
                    if os.name != 'nt':
                        raise
                    raise FileExistsError(self.path) from None
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > 10:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:  # no lock: write anyway (worst case one event is lost)
                    return self
                time.sleep(0.01)

    def __exit__(self, *exc):
        if self.held:
            try:
                os.remove(self.path)
            except OSError:
                pass


def remove_old_files(now):
    try:
        names = os.listdir(state_dir())
    except OSError:
        return
    for name in names:
        path = os.path.join(state_dir(), name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) > FILE_TTL:
                os.remove(path)
        except OSError:
            pass


# --- subagents (hook mode) -------------------------------------------------------------------------------------

def short_model(name):
    """claude-<family>-<version> → <family>; aliases stay as they are."""
    if not isinstance(name, str) or not name:
        return None
    match = re.match(r'claude-([a-z]+)', name)
    return match.group(1) if match else name


def transcript_of(event, agent_id):
    path, sid, aid = event.get('transcript_path'), safe_id(event.get('session_id')), safe_id(agent_id)
    if isinstance(path, str) and path and sid and aid:
        return os.path.join(os.path.dirname(path), sid, 'subagents', f'agent-{aid}.jsonl')
    return None


def _finish(record, now):
    record['running'] = False
    record.setdefault('finished', now)


def agent_event(state, event, now):
    """Applies one hook event to the state. Returns True only for events that start tracking an agent
    (without a state file, only those create one)."""
    agents = state.setdefault('agents', {})
    name = event.get('hook_event_name')
    if name == 'SubagentStart':
        agent_id, kind = event.get('agent_id'), event.get('agent_type')
        if not (isinstance(agent_id, str) and agent_id and kind):  # Claude Code's internal agents have no type
            return False
        record = agents.setdefault(agent_id, {})
        if not record.get('running'):  # an agent resumed with SendMessage starts again
            record.pop('finished', None)
            record.update(running=True, started=now)
        record['transcript'] = transcript_of(event, agent_id) or record.get('transcript')
        record['type'] = kind
        return True
    if name == 'PostToolUse':
        response = event.get('tool_response')
        agent_id = response.get('agentId') if isinstance(response, dict) else None
        if not (isinstance(agent_id, str) and agent_id):
            return False
        given = event.get('tool_input') if isinstance(event.get('tool_input'), dict) else {}
        record = agents.setdefault(agent_id, {})
        if isinstance(given.get('effort'), str) and given['effort'].strip():
            record['effort_requested'] = given['effort'].lower()
        if not record.get('transcript'):
            record['transcript'] = transcript_of(event, agent_id)
        record['name'] = given.get('description') or response.get('description') or record.get('name')
        record['model'] = short_model(response.get('resolvedModel') or given.get('model')) or record.get('model')
        record.setdefault('type', given.get('subagent_type'))
        if response.get('status') == 'async_launched':
            if 'running' not in record:  # arrived before SubagentStart
                record.update(running=True, started=now)
        else:  # finished in the foreground (or failed)
            _finish(record, now)
        return True
    if name not in ('SubagentStop', 'Stop'):
        return False
    tasks = event.get('background_tasks')
    tasks = [t for t in tasks if isinstance(t, dict)] if isinstance(tasks, list) else None
    # A record without a name takes the task description: a resumed agent gets no PostToolUse(Agent).
    for task in tasks or []:
        record = agents.get(task.get('id')) if isinstance(task.get('id'), str) else None
        if record is not None and not record.get('name') and task.get('description'):
            record['name'] = task['description']
    if name == 'SubagentStop':
        if isinstance(event.get('agent_id'), str) and event['agent_id'] in agents:
            _finish(agents[event['agent_id']], now)
    elif not event.get('agent_id') and tasks is not None:
        # When the main turn ends no foreground agent is left; background ones are in the list.
        still = {t.get('id') for t in tasks if isinstance(t.get('id'), str)}
        for agent_id, record in agents.items():
            if record.get('running') and agent_id not in still:
                _finish(record, now)
    return False


def agent_effort(record):
    """The real effort from the end of the agent's transcript, else the requested one (an agent started
    without an effort has its real effort only in its transcript)."""
    fallback = record.get('effort_requested')
    path = record.get('transcript')
    if not isinstance(path, str) or not os.path.isfile(path):  # regular files only (never a FIFO or device)
        return fallback
    step = 1 << 16
    try:
        with open(path, 'rb') as f:
            end = f.seek(0, os.SEEK_END)
            floor = max(0, end - TRANSCRIPT_SCAN)
            carry = b''
            while end > floor:
                start = max(floor, end - step)
                f.seek(start)
                lines = (f.read(end - start) + carry).split(b'\n')
                carry = lines.pop(0) if start else b''  # a partial first line joins the previous chunk
                for line in reversed(lines):
                    try:
                        entry = json.loads(line.decode('utf-8'))
                    except (ValueError, UnicodeDecodeError, RecursionError):
                        continue
                    effort = entry.get('effort') if isinstance(entry, dict) else None
                    if isinstance(effort, str) and effort.strip():
                        return effort.lower()
                end = start
    except OSError:
        pass
    return fallback


def prune_agents(state, now):
    state['agents'] = {k: v for k, v in state.get('agents', {}).items()
                       if isinstance(v, dict) and (
                           now - v.get('started', now) < STALE if v.get('running')
                           else now - v.get('finished', 0) < KEEP_FINISHED)}


def run_hook(event, now=None):
    """`statusline.py hook`: records the hook event in the session's state file. Never raises, prints nothing."""
    try:
        now = time.time() if now is None else now
        path = agent_file(event.get('session_id'))
        if not path:
            return
        if event.get('hook_event_name') == 'SessionEnd':
            for leftover in (path, path + '.lock'):
                try:
                    os.remove(leftover)
                except OSError:
                    pass
            remove_old_files(now)
            return
        if not os.path.exists(path) and not agent_event({}, event, now):
            return  # no file for sessions without agents (Stop arrives every turn)
        ensure_state_dir()
        with Lock(path):
            existed = os.path.exists(path)
            state = read_json(path)
            if not agent_event(state, event, now) and not existed:
                return
            prune_agents(state, now)
            write_json(path, state)
        if not existed:
            remove_old_files(now)
    except Exception:
        pass


def duration(seconds):
    minutes = int(max(seconds, 0) // 60)
    if minutes < 1:
        return text('under_min')
    if minutes < 60:
        return text('min').format(m=minutes)
    return text('hours').format(h=minutes // 60, m=minutes % 60)


# --- Codex jobs (experimental) ---------------------------------------------------------------------------------

def _etime(value):
    """ps etime (MM:SS, HH:MM:SS, D-HH:MM:SS) → seconds; None if it cannot be parsed."""
    days = 0
    if '-' in value:
        d, value = value.split('-', 1)
        days = int(d)
    parts = [int(x) for x in value.split(':')]
    if not 2 <= len(parts) <= 3 or min(parts) < 0:
        return None
    while len(parts) < 3:
        parts.insert(0, 0)
    return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _codex_name(words):
    """Job name from the `-o` file name (`codex-<name>.md`); otherwise `Codex`."""
    for i, w in enumerate(words[:-1]):
        if w in ('-o', '--output-last-message'):
            stem = os.path.splitext(os.path.basename(words[i + 1]))[0]
            name = stem[len('codex-'):].replace('_', ' ').strip() if stem.startswith('codex-') else ''
            return name if name and not name.isdigit() else 'Codex'
    return 'Codex'


_UNKNOWN = object()
_codex_effort_cache = _UNKNOWN


def codex_default_effort(path=None):
    """`model_reasoning_effort` from the top of ~/.codex/config.toml (cached per run)."""
    global _codex_effort_cache
    if path is None and _codex_effort_cache is not _UNKNOWN:
        return _codex_effort_cache
    result = None
    try:
        with open(path or os.path.join(os.path.expanduser('~'), '.codex', 'config.toml'), encoding='utf-8') as f:
            for line in f:
                if line.lstrip().startswith('['):
                    break
                match = re.match(r"^\s*model_reasoning_effort\s*=\s*(['\"])([^'\"]+)\1\s*(?:#.*)?$", line)
                if match:
                    result = match.group(2).lower()
                    break
    except (OSError, ValueError):
        pass
    if path is None:
        _codex_effort_cache = result
    return result


def _codex_job(words, seconds, now, windows=False):
    """A job record if the process argv is `codex exec`, else None. On Windows the program is `codex.exe`."""
    if seconds is None or not words:
        return None
    program = ntpath.basename(words[0]).lower() if windows else os.path.basename(words[0])
    if windows and program.endswith('.exe'):
        program = program[:-4]
    if program != 'codex' or 'exec' not in words[1:]:
        return None
    model = None
    for i, w in enumerate(words[:-1]):
        if w in ('-m', '--model'):
            model = words[i + 1].rsplit('-', 1)[-1] or None
            break
    effort = None
    for i, w in enumerate(words[:-1]):
        if w in ('-c', '--config'):
            match = re.match(r'^model_reasoning_effort\s*=\s*(.+)$', words[i + 1])
            if match:
                effort = match.group(1).strip().strip("\"'").lower() or None
    effort = effort or codex_default_effort()
    if windows:  # _codex_name uses os.path; forward slashes make it work (and testable) everywhere
        words = [w.replace('\\', '/') for w in words]
    job = {'name': _codex_name(words), 'model': model, 'started': now - seconds, 'running': True}
    if effort:
        job['effort'] = effort
    return job


def codex_jobs(ps_output, now):
    """Running `codex exec` jobs from `ps -axo pid=,etime=,args=` output."""
    jobs = []
    for line in str(ps_output or '').splitlines():
        try:
            fields = line.split(None, 2)
            if len(fields) < 3:
                continue
            job = _codex_job(fields[2].split(), _etime(fields[1]), now)
            if job:
                jobs.append(job)
        except (ValueError, IndexError):
            continue
    return jobs


def codex_jobs_windows(processes, now):
    """Running `codex exec` jobs from [(start time, argv)] (Windows; the desktop app's app-server and
    exec-server processes and the node wrapper do not count)."""
    jobs = []
    try:
        for process in processes or ():
            try:
                started, argv = process
                job = _codex_job(list(argv), now - started, now, windows=True)
                if job:
                    jobs.append(job)
            except (TypeError, ValueError, IndexError):
                continue
    except Exception:
        return []
    return jobs


def read_ps():
    """`ps` output of running processes; empty on Windows and on any error."""
    if os.name == 'nt':
        return ''  # (the Windows path, read_processes_windows, lists the processes of all sessions)
    try:
        return subprocess.run(['ps', '-U', str(os.getuid()), '-o', 'pid=,etime=,args='], capture_output=True,
                              text=True, errors='replace', timeout=1).stdout or ''
    except Exception:
        return ''


def read_processes_windows():
    """Running codex.exe processes on Windows: [(start time, argv)]; empty elsewhere and on any error.

    The Win32 API from inside the process takes ~10 ms; tasklist (~170 ms) gives no command line and
    PowerShell Get-CimInstance (~760 ms) is too slow for a status line."""
    if os.name != 'nt':
        return []
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL('kernel32')
        ntdll = ctypes.WinDLL('ntdll')
        shell32 = ctypes.WinDLL('shell32')

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                        ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
                        ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                        ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                        ('szExeFile', ctypes.c_wchar * 260)]

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [('Length', ctypes.c_ushort), ('MaximumLength', ctypes.c_ushort), ('Buffer', ctypes.c_void_p)]

        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
        k32.LocalFree.argtypes = (ctypes.c_void_p,)
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        ntdll.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                                    ctypes.POINTER(ctypes.c_ulong))
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
        shell32.CommandLineToArgvW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))

        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        pids = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            more = k32.Process32FirstW(snap, ctypes.byref(entry))
            while more:
                if entry.szExeFile.lower() == 'codex.exe':
                    pids.append(entry.th32ProcessID)
                more = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        processes = []
        for pid in pids:
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not k32.GetProcessTimes(h, *map(ctypes.byref, times)):
                    continue
                c = times[0]
                started = ((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600
                needed = ctypes.c_ulong(0)
                ntdll.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(needed))  # ProcessCommandLineInformation
                if not needed.value:
                    continue
                buffer = ctypes.create_string_buffer(needed.value)
                if ntdll.NtQueryInformationProcess(h, 60, buffer, needed, ctypes.byref(needed)) != 0:
                    continue
                us = UNICODE_STRING.from_buffer(buffer)
                if not us.Buffer:
                    continue
                n = ctypes.c_int(0)
                argv_p = shell32.CommandLineToArgvW(ctypes.wstring_at(us.Buffer, us.Length // 2), ctypes.byref(n))
                if not argv_p:
                    continue
                try:
                    processes.append((started, [argv_p[i] for i in range(n.value)]))
                finally:
                    k32.LocalFree(ctypes.cast(argv_p, ctypes.c_void_p))
            finally:
                k32.CloseHandle(h)
        return processes
    except Exception:
        return []


def running_codex(now):
    """Running `codex exec` jobs: ps on macOS/Linux, the Win32 API on Windows. No scan without Codex installed."""
    if not shutil.which('codex'):
        return []
    if os.name == 'nt':
        return codex_jobs_windows(read_processes_windows(), now)
    return codex_jobs(read_ps(), now)


# --- second line -----------------------------------------------------------------------------------------------

def agent_lines(state, now, width, extra=()):
    """Running agents, one per line (a single agent on one line); over the limit "+N more".
    Empty text without agents. `extra` records (Codex jobs) come last."""
    running = sorted((r for r in state.get('agents', {}).values()
                      if isinstance(r, dict) and r.get('running') and now - r.get('started', now) < STALE),
                     key=lambda r: r.get('started', now))
    running += sorted((r for r in extra if isinstance(r, dict)), key=lambda r: r.get('started', now))
    if not running:
        return ''
    parts = []
    # Only the agents that get a line need the (transcript) effort lookup, not those collapsed into "+N more".
    shown = running if len(running) <= AGENT_LINES else running[:AGENT_LINES - 1]
    for r in shown:
        name = ' '.join(clean(r.get('name') or r.get('type') or text('agent'), 500).split()) or text('agent')
        if len(name) > NAME_LIMIT:
            name = name[:NAME_LIMIT - 1] + '…'
        effort = r.get('effort') or agent_effort(r)
        model_part = ' · '.join(clean(x, 20) for x in (r.get('model'), effort) if x)
        info = ', '.join(x for x in (model_part, duration(now - r.get('started', now))) if x)
        parts.append((name, f' ({info})'))
    if len(parts) == 1:
        head = text('one')
        name, info = parts[0]
        full = name + info
        room = max(width - len(head), 1)
        return head + (full if len(full) <= room else full[:room - 1] + '…')
    rest = len(running) - len(parts)
    lines = [text('many').format(n=len(running))]
    for name, info in parts:
        head = '  · '
        room = width - len(head) - len(info)  # room left for the name
        if len(name) > room:
            name = name[:max(room - 1, 0)] + '…' if room > 1 else name[:1]
        lines.append(head + name + info)
    if rest:
        lines.append('  · ' + text('more').format(n=rest))
    return '\n'.join(lines)


# --- model-specific weekly limit -------------------------------------------------------------------------------

def usage_file():
    return os.path.join(state_dir(), 'usage.json')


def scoped_limits(report):
    """Model-specific weekly windows from the /usage report: [{'name', 'percent', 'resets_at'}]."""
    limits = []
    for entry in get(report, 'rate_limits', 'limits') or []:
        name = get(entry, 'scope', 'model', 'display_name')
        if isinstance(entry, dict) and entry.get('kind') == 'weekly_scoped' and name and entry.get('percent') is not None:
            limits.append({'name': str(name), 'percent': entry['percent'], 'resets_at': entry.get('resets_at')})
    return limits


def refresh_usage():
    """`statusline.py usage`: reads the model-specific limit from Claude Code's own /usage report into the cache.

    The status line input only has the 5-hour and weekly totals. `claude -p /usage` prints the report without
    calling a model (~4 s); hooks are disabled so the session hooks do not fire. Never raises."""
    try:
        # Absolute PATH entries only: an empty or relative entry would mean the current folder.
        path = os.pathsep.join(p for p in os.environ.get('PATH', '').split(os.pathsep) if p and os.path.isabs(p))
        os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'  # Windows: no current-folder lookup (own child process)
        claude = shutil.which('claude', path=path)
        if not claude:
            return
        claude = os.path.abspath(claude)
        output = subprocess.run([claude, '-p', '/usage', '--output-format', 'stream-json', '--verbose',
                                 '--settings', '{"disableAllHooks":true}', '--no-session-persistence'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=USAGE_TIMEOUT, cwd=ensure_state_dir(),
                                # without this flag Windows opens a visible console for claude
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        for line in output.splitlines():
            try:
                report = json.loads(line).get('usage_report')
            except (ValueError, AttributeError, RecursionError):
                continue
            if isinstance(report, dict) and get(report, 'rate_limits', 'limits') is not None:
                ensure_state_dir()
                write_json(usage_file(), {'written': time.time(), 'limits': scoped_limits(report)})
                return
    except Exception:
        pass


def usage_limits(now, refresh=True):
    """Cached model-specific limits; a stale cache is refreshed in the background (the status line never waits).
    Too old a cache is not shown."""
    path = usage_file()
    cache = read_json(path)
    age = now - cache['written'] if isinstance(cache.get('written'), (int, float)) else None
    # Refresh only where Claude Code is set up (settings.json exists); a bare HOME starts no process.
    installed = os.path.exists(os.path.join(os.path.expanduser('~'), '.claude', 'settings.json'))
    if refresh and installed and (age is None or age > USAGE_REFRESH):
        try:
            attempt = path + '.attempt'  # last attempt: a failing refresh is not retried on every redraw
            if not os.path.exists(attempt) or now - os.path.getmtime(attempt) > USAGE_REFRESH:
                ensure_state_dir()
                with open(os.open(attempt, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as f:
                    f.write(str(now))
                detach = ({'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                          if os.name == 'nt' else {'start_new_session': True})
                subprocess.Popen([sys.executable, os.path.abspath(__file__), 'usage'], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=state_dir(), **detach)
        except Exception:
            pass
    if age is None or age > USAGE_TTL:
        return []
    return [x for x in cache.get('limits') or [] if isinstance(x, dict) and x.get('name') and x.get('percent') is not None]


# --- main ------------------------------------------------------------------------------------------------------

def width():
    try:
        return max(int(os.environ.get('COLUMNS', '')), 20)
    except ValueError:
        return 100


def read_stdin():
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8', 'replace') or '{}')
    except (ValueError, RecursionError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def status_line(data):
    folder = get(data, 'workspace', 'current_dir') or data.get('cwd') or ''
    folder = shorten_home(folder) if isinstance(folder, str) else ''
    five, week = get(data, 'rate_limits', 'five_hour'), get(data, 'rate_limits', 'seven_day')
    line = (f"🤖 {clean(get(data, 'model', 'display_name'), 40) or '-'} · {clean(get(data, 'effort', 'level'), 20) or '-'}"
            f" | {folder_icon()} {clean(folder, 80, tail=True)}"
            f" | {text('context')}: {pct(get(data, 'context_window', 'used_percentage'))}"
            f" | {text('five_hour')}: {pct(get(five, 'used_percentage'))}{reset_at(get(five, 'resets_at'))}"
            f" | {text('week')}: {pct(get(week, 'used_percentage'))}{reset_at(get(week, 'resets_at'), week=True)}")
    try:
        for limit in usage_limits(time.time()):
            line += f" | {clean(limit['name'], 30)}: {pct(limit['percent'])}"
    except Exception:
        pass
    try:
        path = agent_file(data.get('session_id'))
        now = time.time()
        agents = agent_lines(read_json(path) if path else {}, now, width(), extra=running_codex(now))
    except Exception:
        agents = ''
    return line + ('\n' + agents if agents else '')


def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8', newline='\n')  # \n, not \r\n, on Windows too
    except Exception:
        pass
    args = sys.argv[1:]
    if args == ['hook']:
        run_hook(read_stdin())
        return
    if args == ['usage']:
        refresh_usage()
        return
    try:
        line = status_line(read_stdin())
    except Exception:
        line = '🤖 -'
    sys.stdout.write(line)
    sys.stdout.flush()


if __name__ == '__main__':
    main()
