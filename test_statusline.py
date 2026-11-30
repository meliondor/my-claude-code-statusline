"""Tests for statusline.py. Run: python3 -m unittest"""
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / 'statusline.py'
sys.path.insert(0, str(HERE))
import statusline  # noqa: E402

MAC = sys.platform == 'darwin'
REAL_CODEX_EFFORT = statusline.codex_default_effort
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def rgb(code):
    return tuple(int(x) for x in re.fullmatch(r'\x1b\[38;2;(\d+);(\d+);(\d+)m', code).groups())


class TempHome(unittest.TestCase):
    """Every test runs in its own temporary HOME so the real ~/.claude is never touched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if k not in ('NO_COLOR', 'CLAUDE_STATUSLINE_LANG')}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), COLUMNS='200',
                        PYTHONDONTWRITEBYTECODE='1')
        # A real `codex exec` running on this machine must not change the results: no codex on PATH.
        self.env['PATH'] = os.path.dirname(sys.executable)
        self.state = self.home / '.claude' / 'statusline'
        patch = unittest.mock.patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)

    def run_script(self, data, *args, raw=None, **env):
        result = subprocess.run([sys.executable, str(SCRIPT), *args],
                                input=raw if raw is not None else json.dumps(data).encode(),
                                capture_output=True, env={**self.env, **env}, timeout=20)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        return result.stdout.decode('utf-8')


class ColorTests(unittest.TestCase):
    def test_end_points(self):
        self.assertEqual(rgb(statusline.color(0)), (0, 200, 80))
        self.assertEqual(rgb(statusline.color(50)), (230, 200, 0))
        self.assertEqual(rgb(statusline.color(100)), (230, 40, 40))

    def test_clamped(self):
        self.assertEqual(statusline.color(130), statusline.color(100))
        self.assertEqual(statusline.color(-20), statusline.color(0))

    def test_monotonic(self):
        before = rgb(statusline.color(0))
        for p in range(1, 101):
            now = rgb(statusline.color(p))
            self.assertGreaterEqual(now[0], before[0])
            self.assertLessEqual(now[1], before[1])
            before = now

    def test_pct_missing_bad_and_no_color(self):
        for value in (None, 'abc', float('nan'), float('inf'), [1]):
            self.assertEqual(statusline.pct(value), '-')
        with unittest.mock.patch.dict(os.environ, {'NO_COLOR': '1'}):
            self.assertEqual(statusline.pct(42), '42%')


class StatusLineTests(TempHome):
    SAMPLE = {'session_id': 'session-123', 'model': {'id': 'claude-opus-4', 'display_name': 'Opus'},
              'effort': {'level': 'high'}, 'workspace': {'current_dir': '/home/user/project'},
              'context_window': {'used_percentage': 12},
              'rate_limits': {'five_hour': {'used_percentage': 34, 'resets_at': 1794680213},
                              'seven_day': {'used_percentage': 56.5}}}

    def test_sample_line(self):
        out = ANSI.sub('', self.run_script(self.SAMPLE))
        self.assertRegex(out, r'^🤖 Opus · high \| 📂 /home/user/project \| Context: 12% \| 5h: 34% \(\d\d:\d\d\) \| Week: 56%$')

    def test_home_is_shortened_only_on_a_path_boundary(self):
        with unittest.mock.patch.object(statusline.os.path, 'expanduser', return_value='/home/user'):
            self.assertEqual(statusline.shorten_home('/home/user/project'), '~/project')
            self.assertEqual(statusline.shorten_home('/home/user'), '~')
            self.assertEqual(statusline.shorten_home('/home/username/x'), '/home/username/x')

    def test_turkish_labels(self):
        out = ANSI.sub('', self.run_script({**self.SAMPLE, 'rate_limits': {'seven_day': {'resets_at': 1794680213}}},
                                           CLAUDE_STATUSLINE_LANG='tr'))
        self.assertIn('| Bağlam: 12% | 5s: - | Hafta: - (', out)
        self.assertRegex(out, r'\((Pzt|Sal|Çar|Per|Cum|Cmt|Paz) \d\d:\d\d\)$')

    def test_percentages_and_missing_fields(self):
        for p in (0, 10, 50, 90, 100, 130):
            out = self.run_script({'context_window': {'used_percentage': p},
                                   'rate_limits': {'five_hour': {'used_percentage': p}, 'seven_day': {'used_percentage': p}}})
            self.assertEqual(out.count('\x1b[38;2;'), 3)
        empty = self.run_script({})
        if MAC:  # on macOS dim mode is switched off before the folder icon; no other code
            self.assertIn('\x1b[22m📂', empty)
            empty = empty.replace('\x1b[22m📂', '📂')
        self.assertIn('📂', empty)
        self.assertNotIn('\x1b', empty)

    def test_no_color(self):
        out = self.run_script(self.SAMPLE, NO_COLOR='1')
        self.assertNotIn('\x1b', out)
        self.assertIn('Context: 12%', out)

    def test_unwritable_home_still_prints(self):
        (self.home / '.claude').write_text('a file, not a folder', encoding='utf-8')
        self.assertIn('Week:', self.run_script({'session_id': 'session-123'}))

    def test_bad_input_never_crashes(self):
        for raw in (b'', b'{bad', b'[1]', b'"text"', b'\xff\xfe', b'[' * 100000, b'{"a":' * 50000):
            out = self.run_script(None, raw=raw)
            self.assertTrue(out.startswith('🤖 - · - |'), out[:80])
        weird = {'model': ['x'], 'effort': 'high', 'workspace': {'current_dir': 5}, 'cwd': {'a': 1},
                 'context_window': {'used_percentage': 'NaN'},
                 'rate_limits': {'five_hour': [], 'seven_day': {'used_percentage': 1e400, 'resets_at': 1e300}},
                 'session_id': {'x': 1}}
        self.assertIn('Week: -', ANSI.sub('', self.run_script(weird)))

    def test_writes_nothing_without_agents(self):
        self.run_script(self.SAMPLE)
        self.assertFalse(self.state.exists())


class SanitizeTests(TempHome):
    def test_clean_drops_controls_and_bidi(self):
        dirty = 'a\x1b]0;title\x07b\x1b[31mc\x9b\x7f\u202ed\u2066e\u200ff\nline\tg'
        self.assertEqual(statusline.clean(dirty), 'a]0;titleb[31mcdefline' + 'g')
        self.assertEqual(statusline.clean('x' * 100, 10), 'x' * 9 + '…')
        self.assertEqual(statusline.clean('/a/very/long/path', 8, tail=True), '…ng/path')
        self.assertEqual(statusline.clean(None), '')

    def test_clean_drops_invisible_characters(self):
        dirty = 'a\u200bb\u200cc\u200dd\u2060e\ufefff\u00adg\U000e0041h\U000e007fi'
        self.assertEqual(statusline.clean(dirty), 'abcdefghi')

    def test_hostile_folder_and_model_names(self):
        data = {'workspace': {'current_dir': '/home/user/\x1b]0;pwned\x07evil\u202e'},
                'model': {'display_name': 'Op\x1b[2Jus'}, 'effort': {'level': '\x9bhigh'}}
        out = self.run_script(data, NO_COLOR='1')
        self.assertNotIn('\x1b', out)
        self.assertNotIn('\x07', out)
        self.assertNotIn('\u202e', out)
        self.assertIn('🤖 Op[2Jus · high | 📂 /home/user/]0;pwnedevil |', out)

    def test_hostile_agent_name_and_usage_name(self):
        self.state.mkdir(parents=True)
        bad = {'agents': {'a1': {'running': True, 'started': time.time(), 'name': 'x\x1b]52;c;ZXZpbA==\x07y',
                                 'model': 'op\x1bus'}}}
        (self.state / 'agents-session-123.json').write_text(json.dumps(bad), encoding='utf-8')
        (self.state / 'usage.json').write_text(json.dumps(
            {'written': time.time(), 'limits': [{'name': 'Fa\x1b[5mble', 'percent': 3}]}), encoding='utf-8')
        out = self.run_script({'session_id': 'session-123'}, NO_COLOR='1')
        self.assertNotIn('\x1b', out)
        self.assertIn('| Fa[5mble: 3%', out)
        self.assertIn('1 agent: x]52;c;ZXZpbA==y (opus, <1 min)', out)

    def test_safe_ids(self):
        self.assertEqual(statusline.safe_id('../../etc/passwd'), 'etcpasswd')
        self.assertEqual(statusline.safe_id('session-123_A'), 'session-123_A')
        for bad in ('../..', '/', '', None, 5, {'a': 1}):
            self.assertEqual(statusline.safe_id(bad), '')
            self.assertIsNone(statusline.agent_file(bad))
        path = statusline.agent_file('..\\..\\x/../y')
        self.assertEqual(os.path.dirname(path), statusline.state_dir())
        self.assertEqual(os.path.basename(path), 'agents-xy.json')

    def test_hook_with_traversal_ids_stays_in_state_folder(self):
        for sid in ('../../escape', '/tmp/escape', '..', '\\..\\escape'):
            self.run_script({'session_id': sid, 'hook_event_name': 'SubagentStart', 'agent_id': '../a1',
                             'agent_type': 'Explore', 'transcript_path': '/home/user/t.jsonl'}, 'hook')
        written = sorted(p.relative_to(self.home).as_posix() for p in self.home.rglob('*') if p.is_file())
        self.assertEqual(written, ['.claude/statusline/agents-escape.json', '.claude/statusline/agents-tmpescape.json'])
        state = json.loads((self.state / 'agents-escape.json').read_text(encoding='utf-8'))
        self.assertEqual(state['agents']['../a1']['transcript'],
                         os.path.join('/home/user', 'escape', 'subagents', 'agent-a1.jsonl'))

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_state_folder_is_private(self):
        self.run_script({'session_id': 'session-123', 'hook_event_name': 'SubagentStart', 'agent_id': 'a1',
                         'agent_type': 'Explore'}, 'hook')
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / 'agents-session-123.json').stat().st_mode), 0o600)


# Hook inputs as observed in a real session; ids are made up.
def start(agent_id, kind='general-purpose'):
    return {'session_id': 'session-123', 'hook_event_name': 'SubagentStart', 'agent_id': agent_id, 'agent_type': kind}


def tool_done(agent_id, name, status='async_launched', model='haiku'):
    return {'session_id': 'session-123', 'hook_event_name': 'PostToolUse', 'tool_name': 'Agent',
            'tool_input': {'description': name, 'subagent_type': 'general-purpose', 'model': model},
            'tool_response': {'status': status, 'agentId': agent_id, 'resolvedModel': f'claude-{model}-5-5'},
            'tool_use_id': 'toolu_x'}


def stopped(agent_id, still=()):
    return {'session_id': 'session-123', 'hook_event_name': 'SubagentStop', 'agent_id': agent_id,
            'agent_type': 'general-purpose', 'background_tasks': [{'id': s, 'type': 'subagent'} for s in still]}


def turn_end(still=()):
    return {'session_id': 'session-123', 'hook_event_name': 'Stop',
            'background_tasks': [{'id': s, 'type': 'subagent', 'status': 'running'} for s in still]}


def running(state):
    return sorted(k for k, v in state['agents'].items() if v.get('running'))


class AgentEventTests(unittest.TestCase):
    def apply(self, state, *events, now=1000):
        for event in events:
            statusline.agent_event(state, event, now)
        return state

    def test_background_in_either_order(self):
        # Hooks run in parallel: PostToolUse may be handled before or after SubagentStart.
        for order in ((start('a1'), tool_done('a1', 'Try one')), (tool_done('a1', 'Try one'), start('a1'))):
            state = self.apply({}, *order)
            self.assertEqual({k: v for k, v in state['agents']['a1'].items() if k != 'transcript'},
                             {'running': True, 'started': 1000, 'type': 'general-purpose', 'name': 'Try one',
                              'model': 'haiku'})

    def test_foreground_ends(self):
        state = self.apply({}, start('a1'))
        self.assertEqual(running(state), ['a1'])
        self.assertNotIn('name', state['agents']['a1'])  # unknown until it finishes
        # Observed order: SubagentStop, then PostToolUse (completed); the late result does not restart it.
        self.apply(state, stopped('a1'), tool_done('a1', 'Foreground', 'completed'))
        self.assertEqual(running(state), [])

    def test_late_launch_result_does_not_revive(self):
        state = self.apply({}, start('a1'), stopped('a1', ['a1']), tool_done('a1', 'Short'))
        self.assertEqual(running(state), [])

    def test_turn_end_finishes_agents_not_in_list(self):
        state = self.apply({}, start('a1'), tool_done('a1', 'Long'), start('a2'), tool_done('a2', 'Lost'))
        self.apply(state, turn_end(['a1']))
        self.assertEqual(running(state), ['a1'])
        self.apply(state, {**turn_end([]), 'agent_id': 'a1'})  # a Stop from inside a subagent does not count
        self.assertEqual(running(state), ['a1'])
        self.apply(state, {'session_id': 'session-123', 'hook_event_name': 'Stop'})  # no list: untouched
        self.assertEqual(running(state), ['a1'])

    def test_resumed_agent_restarts_and_keeps_name(self):
        state = self.apply({}, start('a1'), tool_done('a1', 'Plan'), stopped('a1'))
        statusline.agent_event(state, start('a1'), 2000)
        self.assertEqual((state['agents']['a1']['name'], state['agents']['a1']['started']), ('Plan', 2000))
        self.assertTrue(state['agents']['a1']['running'])

    def test_resumed_agent_name_from_task_list(self):
        state = self.apply({}, start('a1'))
        task = [{'id': 'a1', 'type': 'subagent', 'status': 'running', 'description': 'Status line'}]
        self.apply(state, {**stopped('a2'), 'background_tasks': task})
        self.assertEqual(state['agents']['a1']['name'], 'Status line')
        self.assertEqual(running(state), ['a1'])
        state = self.apply({}, start('a1'), tool_done('a1', 'Real name'), {**turn_end(), 'background_tasks': task})
        self.assertEqual(state['agents']['a1']['name'], 'Real name')  # a known name is kept

    def test_unrelated_and_malformed_events(self):
        self.assertFalse(statusline.agent_event({}, start('a1', kind=''), 1))  # internal agent
        self.assertFalse(statusline.agent_event({}, stopped('none'), 1))
        self.assertFalse(statusline.agent_event({}, {'hook_event_name': 'PostToolUse', 'tool_response': 'text'}, 1))
        self.assertFalse(statusline.agent_event({}, turn_end(), 1))
        self.assertFalse(statusline.agent_event({}, {**start('a1'), 'agent_id': ['x']}, 1))
        self.assertFalse(statusline.agent_event({}, {'hook_event_name': 'Stop', 'background_tasks': [{'id': []}]}, 1))

    def test_prune(self):
        state = {'agents': {'old': {'running': True, 'started': 0},
                            'new': {'running': True, 'started': statusline.STALE - 5},
                            'done': {'running': False, 'finished': statusline.STALE - statusline.KEEP_FINISHED - 1},
                            'just_done': {'running': False, 'finished': statusline.STALE - 5}}}
        statusline.prune_agents(state, statusline.STALE + 1)
        self.assertEqual(sorted(state['agents']), ['just_done', 'new'])


class AgentLinesTests(unittest.TestCase):
    def state(self, *agents):
        return {'agents': {f'a{i}': {'running': True, 'started': s, 'name': n, 'model': m}
                           for i, (n, m, s) in enumerate(agents)}}

    def test_sample(self):
        state = self.state(('Fix the parser tests', 'opus', 0), ('Write the plan', 'opus', 30))
        state['agents']['done'] = {'running': False, 'name': 'Finished'}
        self.assertEqual(statusline.agent_lines(state, 6 * 60 + 40, 200),
                         '2 agents:\n  · Fix the parser tests (opus, 6 min)\n  · Write the plan (opus, 6 min)')

    def test_effort_looked_up_only_for_shown_agents(self):
        state = self.state(*[(f'Agent {i}', 'opus', i) for i in range(statusline.AGENT_LINES + 5)])
        with unittest.mock.patch('statusline.agent_effort', return_value='high') as effort:
            out = statusline.agent_lines(state, 100, 200)
        self.assertLessEqual(effort.call_count, statusline.AGENT_LINES)
        self.assertIn('+6 more', out.replace('  · ', ''))

    def test_turkish(self):
        state = self.state(('Bir', 'opus', 0), ('İki', 'opus', 30))
        with unittest.mock.patch.dict(os.environ, {'CLAUDE_STATUSLINE_LANG': 'tr'}):
            self.assertEqual(statusline.agent_lines(state, 400, 200), '2 ajan:\n  · Bir (opus, 6 dk)\n  · İki (opus, 6 dk)')
            self.assertEqual(statusline.duration(3 * 3600 + 5 * 60), '3 sa 5 dk')
            self.assertEqual(statusline.duration(5), '<1 dk')

    def test_empty(self):
        self.assertEqual(statusline.agent_lines({}, 0, 100), '')
        self.assertEqual(statusline.agent_lines(self.state(('Old', 'opus', 0)), statusline.STALE + 1, 100), '')

    def test_no_name_no_model(self):
        state = {'agents': {'a': {'running': True, 'started': 0, 'type': 'Explore'}}}
        self.assertEqual(statusline.agent_lines(state, 30, 100), '1 agent: Explore (<1 min)')
        self.assertEqual(statusline.duration(3 * 3600 + 5 * 60), '3 h 5 min')

    def test_narrow_terminal_trims_names(self):
        state = self.state(('A very long agent name here', 'sonnet', 0), ('Another long agent name', 'opus', 1))
        lines = statusline.agent_lines(state, 120, 30).split('\n')
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertLessEqual(len(line), 30, line)
        self.assertEqual(lines[1], '  · A very lo… (sonnet, 2 min)')

    def test_over_limit_more(self):
        state = self.state(*[(f'Task {i}', 'sonnet', i) for i in range(8)])
        lines = statusline.agent_lines(state, 120, 100).split('\n')
        self.assertEqual(len(lines), statusline.AGENT_LINES + 1)
        self.assertEqual(lines[0], '8 agents:')
        self.assertEqual(lines[1], '  · Task 0 (sonnet, 2 min)')
        self.assertEqual(lines[-1], '  · +3 more')
        full = statusline.agent_lines(self.state(*[(f'T{i}', 'o', i) for i in range(6)]), 120, 100)
        self.assertEqual(len(full.split('\n')), 7)
        self.assertNotIn('more', full)

    def test_long_name_trimmed(self):
        line = statusline.agent_lines(self.state(('x' * 100, 'opus', 0)), 60, 200)
        self.assertIn('x' * (statusline.NAME_LIMIT - 1) + '… (opus, 1 min)', line)

    def test_codex_jobs_come_last(self):
        codex = {'name': 'Codex', 'model': 'terra', 'started': 0, 'running': True}
        self.assertEqual(statusline.agent_lines({}, 180, 100, extra=[codex]), '1 agent: Codex (terra, 3 min)')
        state = {'agents': {'a': {'running': True, 'started': 100, 'name': 'Explore', 'model': 'opus'}}}
        self.assertEqual(statusline.agent_lines(state, 180, 100, extra=[codex]),
                         '2 agents:\n  · Explore (opus, 1 min)\n  · Codex (terra, 3 min)')


class EffortTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'agent.jsonl'

    def test_effort_from_transcript(self):
        state = {'agents': {'a': {'running': True, 'started': 0, 'name': 'Try', 'model': 'opus',
                                  'transcript': str(self.path)}}}
        for effort in ('medium', 'xhigh', 'max'):
            self.path.write_text(json.dumps({'effort': effort}) + '\n', encoding='utf-8')
            self.assertEqual(statusline.agent_lines(state, 120, 200), f'1 agent: Try (opus · {effort}, 2 min)')

    def test_requested_effort_when_missing(self):
        record = {'transcript': str(self.path), 'effort_requested': 'high'}
        self.assertEqual(statusline.agent_effort(record), 'high')
        self.path.write_text('{"effort":{"description":"x"}}\n{}\n', encoding='utf-8')
        self.assertEqual(statusline.agent_effort(record), 'high')
        del record['effort_requested']
        self.assertIsNone(statusline.agent_effort(record))
        self.assertIsNone(statusline.agent_effort({'transcript': os.path.dirname(str(self.path))}))  # a folder

    def test_chunk_boundary_and_file_start(self):
        self.path.write_text('{"effort":"high","p":"' + 'y' * 70000 + '"}\n{}\n', encoding='utf-8')
        self.assertEqual(statusline.agent_effort({'transcript': str(self.path)}), 'high')
        self.path.write_text('{"effort":"low"}\n' + '{"a":1}\n' * 30000, encoding='utf-8')
        self.assertEqual(statusline.agent_effort({'transcript': str(self.path)}), 'low')

    def test_scan_is_bounded(self):
        with unittest.mock.patch.object(statusline, 'TRANSCRIPT_SCAN', 1000):
            self.path.write_text('{"effort":"low"}\n' + '{"a":1}\n' * 500, encoding='utf-8')
            self.assertIsNone(statusline.agent_effort({'transcript': str(self.path)}))
            self.path.write_text('{"effort":"low"}\n' + '{"a":1}\n' * 50, encoding='utf-8')
            self.assertEqual(statusline.agent_effort({'transcript': str(self.path)}), 'low')

    def test_transcript_path_and_requested_effort(self):
        state = {}
        event = {**start('a1'), 'transcript_path': os.path.join('main', 'session.jsonl')}
        statusline.agent_event(state, event, 0)
        path = os.path.join('main', 'session-123', 'subagents', 'agent-a1.jsonl')
        self.assertEqual(state['agents']['a1']['transcript'], path)
        event = tool_done('a2', 'Try')
        event['transcript_path'] = os.path.join('main', 'session.jsonl')
        event['tool_input']['effort'] = 'HIGH'
        statusline.agent_event(state, event, 0)
        self.assertEqual(state['agents']['a2']['effort_requested'], 'high')
        self.assertEqual(state['agents']['a2']['transcript'], path.replace('a1', 'a2'))


class CodexTests(unittest.TestCase):
    MAIN = '/opt/codex/bin/codex exec --skip-git-repo-check -m gpt-6.1-terra -s workspace-write -C /tmp/x -o /tmp/y -'
    EXE = r'C:\Program Files\codex\bin\codex.exe'

    def setUp(self):
        # The machine's ~/.codex/config.toml must not change results.
        patch = unittest.mock.patch.object(statusline, 'codex_default_effort', return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_wrapper_shell_does_not_count(self):
        out = f' 101 03:50 {self.MAIN}\n 100 03:51 /bin/zsh -c cd /tmp && {self.MAIN}\n'
        self.assertEqual(statusline.codex_jobs(out, 1000),
                         [{'name': 'Codex', 'model': 'terra', 'started': 1000 - 230, 'running': True}])

    def test_other_processes(self):
        self.assertIsNone(statusline.codex_jobs(' 1 00:10 /usr/local/bin/codex exec -', 100)[0]['model'])
        self.assertEqual(statusline.codex_jobs(' 1 00:10 codex --model gpt-6-luna exec -', 100)[0]['model'], 'luna')
        self.assertEqual(statusline.codex_jobs(' 1 00:10 /x/codex app-server', 100), [])
        self.assertEqual(statusline.codex_jobs(' 1 00:10 grep codex exec', 100), [])

    def test_job_name_from_output_file(self):
        name = lambda o: statusline.codex_jobs(f' 1 00:10 codex exec -m gpt-6-luna {o} -', 100)[0]['name']
        self.assertEqual(name('-o /tmp/x/codex-Review.md'), 'Review')
        self.assertEqual(name('--output-last-message /tmp/x/codex-Review.md'), 'Review')
        self.assertEqual(name('-o /tmp/x/codex-Review_task_6-7.md'), 'Review task 6-7')
        self.assertEqual(name('-o /tmp/x/codex-1794734331.md'), 'Codex')
        self.assertEqual(name('-o /tmp/x/codex-.md'), 'Codex')
        self.assertEqual(name('-o /tmp/x/result.md'), 'Codex')
        self.assertEqual(name(''), 'Codex')

    def test_etime_formats(self):
        line = lambda e: f' 1 {e} codex exec -m gpt-6-luna -'
        self.assertEqual(statusline.codex_jobs(line('1:02:03'), 10000)[0]['started'], 10000 - 3723)
        self.assertEqual(statusline.codex_jobs(line('2-01:02:03'), 200000)[0]['started'], 200000 - (86400 * 2 + 3723))

    def test_bad_input(self):
        self.assertEqual(statusline.codex_jobs(' 1 xx:yy codex exec -', 100), [])
        self.assertEqual(statusline.codex_jobs('', 100), [])
        self.assertEqual(statusline.codex_jobs(None, 100), [])
        self.assertEqual(statusline.codex_jobs('broken\n\n 1', 100), [])

    def test_effort(self):
        for option, value, expected in [('-c', 'model_reasoning_effort="high"', 'high'),
                                         ('--config', 'model_reasoning_effort=low', 'low')]:
            self.assertEqual(statusline._codex_job(['codex', 'exec', option, value], 0, 0)['effort'], expected)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.toml'
            path.write_text('model_reasoning_effort = "medium"\n[x]\nmodel_reasoning_effort = "low"\n', encoding='utf-8')
            self.assertEqual(REAL_CODEX_EFFORT(path), 'medium')

    def test_windows_processes(self):
        argv = [self.EXE, 'exec', '-m', 'gpt-6-terra', '-o', r'C:\Temp\out dir\codex-Windows_test.md', '-']
        processes = [
            (0, [self.EXE, 'app-server', '--analytics-default-enabled']),
            (0, [r'C:\Program Files\nodejs\node.exe', r'C:\npm\codex\bin\codex.js', 'exec', '-']),
            (0, [r'C:\X\codex-helper.exe', 'exec', '-']),
            (770, argv),
        ]
        self.assertEqual(statusline.codex_jobs_windows(processes, 1000),
                         [{'name': 'Windows test', 'model': 'terra', 'started': 770, 'running': True}])
        self.assertEqual(len(statusline.codex_jobs_windows([(0, [r'C:\X\CODEX.EXE', 'exec', '-'])], 10)), 1)
        for bad in (None, [], [(0, [])], [('x', [self.EXE, 'exec', '-'])], 5):
            self.assertEqual(statusline.codex_jobs_windows(bad, 10), [])

    def test_ps_lists_only_current_user(self):
        result = subprocess.CompletedProcess([], 0, stdout='1 00:01 x')
        # os.getuid does not exist on Windows: a fixed uid tests the POSIX path on every platform.
        with unittest.mock.patch('statusline.os.name', 'posix'), \
                unittest.mock.patch('statusline.os.getuid', return_value=501, create=True), \
                unittest.mock.patch('statusline.subprocess.run', return_value=result) as run:
            self.assertEqual(statusline.read_ps(), '1 00:01 x')
        self.assertEqual(run.call_args[0][0], ['ps', '-U', '501', '-o', 'pid=,etime=,args='])
        self.assertEqual(run.call_args[1]['timeout'], 1)

    def test_readers_fail_quietly(self):
        with unittest.mock.patch('statusline.subprocess.run', side_effect=OSError):
            self.assertEqual(statusline.read_ps(), '')
        with unittest.mock.patch('statusline.os.name', 'nt'):
            self.assertEqual(statusline.read_ps(), '')
        with unittest.mock.patch('statusline.os.name', 'posix'):
            self.assertEqual(statusline.read_processes_windows(), [])

    def test_no_scan_without_codex(self):
        with unittest.mock.patch('statusline.shutil.which', return_value=None), \
                unittest.mock.patch('statusline.read_ps', side_effect=AssertionError('ps must not run')), \
                unittest.mock.patch('statusline.read_processes_windows', side_effect=AssertionError('no scan')):
            self.assertEqual(statusline.running_codex(100), [])

    def test_scan_by_os(self):
        with unittest.mock.patch('statusline.shutil.which', return_value='/usr/bin/codex'):
            with unittest.mock.patch('statusline.os.name', 'nt'), \
                    unittest.mock.patch('statusline.read_processes_windows', return_value=[(40, [self.EXE, 'exec'])]), \
                    unittest.mock.patch('statusline.read_ps', side_effect=AssertionError('ps must not run')):
                self.assertEqual(statusline.running_codex(100)[0]['started'], 40)
            with unittest.mock.patch('statusline.os.name', 'posix'), \
                    unittest.mock.patch('statusline.read_ps', return_value=' 1 00:10 codex exec -m gpt-6-luna -'):
                self.assertEqual(statusline.running_codex(100)[0]['model'], 'luna')


class UsageTests(TempHome):
    REPORT = {'rate_limits': {'limits': [
        {'kind': 'session', 'percent': 15, 'scope': None},
        {'kind': 'weekly_all', 'percent': 59, 'scope': None},
        {'kind': 'weekly_scoped', 'percent': 85, 'resets_at': '2026-01-05T05:00:00+00:00',
         'scope': {'model': {'display_name': 'Fable'}, 'surface': None}},
        {'kind': 'weekly_scoped', 'percent': 3, 'scope': {'model': None, 'surface': {'display_name': 'Other'}}}]}}

    def test_scoped_limits(self):
        self.assertEqual(statusline.scoped_limits(self.REPORT),
                         [{'name': 'Fable', 'percent': 85, 'resets_at': '2026-01-05T05:00:00+00:00'}])
        self.assertEqual(statusline.scoped_limits({}), [])
        self.assertEqual(statusline.scoped_limits({'rate_limits': {'limits': [1, 'x', None]}}), [])

    def test_cache_shown_while_fresh(self):
        self.assertNotIn('Fable', self.run_script({}))  # no cache: no field
        self.assertFalse(self.state.exists())  # a HOME without settings.json starts no refresh
        self.state.mkdir(parents=True)
        cache = self.state / 'usage.json'
        cache.write_text(json.dumps({'written': time.time(), 'limits': statusline.scoped_limits(self.REPORT)}))
        out = ANSI.sub('', self.run_script({'rate_limits': {'seven_day': {'used_percentage': 59}}}))
        self.assertTrue(out.endswith('Week: 59% | Fable: 85%'), out)
        cache.write_text(json.dumps({'written': time.time() - 2 * statusline.USAGE_TTL,
                                     'limits': statusline.scoped_limits(self.REPORT)}))
        self.assertNotIn('Fable', self.run_script({}))  # stale cache is hidden

    def test_refresh_is_throttled_and_detached(self):
        (self.home / '.claude').mkdir()
        (self.home / '.claude' / 'settings.json').write_text('{}')
        with unittest.mock.patch('statusline.subprocess.Popen') as popen:
            statusline.usage_limits(1000.0)
            statusline.usage_limits(1001.0)  # within USAGE_REFRESH of the attempt: no second process
        self.assertEqual(popen.call_count, 1)
        args, kwargs = popen.call_args
        self.assertEqual(args[0][1:], [str(SCRIPT), 'usage'])
        self.assertNotIn('shell', kwargs)
        self.assertEqual(kwargs['cwd'], str(self.state))
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE((self.state / 'usage.json.attempt').stat().st_mode), 0o600)

    def test_claude_lookup_ignores_relative_and_empty_path_entries(self):
        fake = self.home / 'rel'
        fake.mkdir()
        claude = fake / 'claude'
        claude.write_text('#!/bin/sh\n')
        claude.chmod(0o755)
        absolute = str(self.home / 'bin')
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.home)
        for path in (os.pathsep.join(['rel', '', absolute]), os.pathsep.join(['', 'rel'])):
            with unittest.mock.patch.dict(os.environ, {'PATH': path}), \
                    unittest.mock.patch('statusline.subprocess.run', side_effect=AssertionError('must not run')) as run:
                statusline.refresh_usage()
            self.assertFalse(run.called)
        with unittest.mock.patch.dict(os.environ, {'PATH': os.pathsep.join(['rel', '', absolute])}), \
                unittest.mock.patch('statusline.shutil.which', return_value=None) as which:
            statusline.refresh_usage()
        self.assertEqual(which.call_args[1]['path'], absolute)

    def test_refresh_parses_stream_json(self):
        lines = '\n'.join(['not json', json.dumps([1]), json.dumps({'usage_report': self.REPORT})])
        result = subprocess.CompletedProcess([], 0, stdout=lines)
        with unittest.mock.patch('statusline.shutil.which', return_value='/usr/bin/claude'), \
                unittest.mock.patch('statusline.subprocess.run', return_value=result) as run:
            statusline.refresh_usage()
        command = run.call_args[0][0]
        # refresh_usage makes the path absolute (on Windows it gains a drive letter).
        self.assertEqual(command[:3], [os.path.abspath('/usr/bin/claude'), '-p', '/usage'])
        self.assertEqual(run.call_args[1]['timeout'], statusline.USAGE_TIMEOUT)
        cache = json.loads((self.state / 'usage.json').read_text())
        self.assertEqual(cache['limits'][0]['name'], 'Fable')

    def test_refresh_without_claude_does_nothing(self):
        with unittest.mock.patch('statusline.shutil.which', return_value=None), \
                unittest.mock.patch('statusline.subprocess.run', side_effect=AssertionError('must not run')):
            statusline.refresh_usage()
        self.assertFalse(self.state.exists())


class StateDirTests(TempHome):
    @unittest.skipIf(os.name == 'nt', 'POSIX modes')
    def test_state_dir_mode_is_tightened(self):
        self.state.mkdir(parents=True)
        self.state.chmod(0o755)
        statusline.ensure_state_dir()
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)


class HookTests(TempHome):
    """Hook mode (`statusline.py hook`) and the second line, end to end."""

    def setUp(self):
        super().setUp()
        self.file = self.state / 'agents-session-123.json'

    def test_end_to_end(self):
        self.assertEqual(self.run_script(turn_end(), 'hook'), '')
        self.assertFalse(self.state.exists())  # no file for a session without agents
        for event in (start('a1'), tool_done('a1', 'Try two'), start('a2', 'Explore')):
            self.assertEqual(self.run_script(event, 'hook'), '')
        lines = self.run_script({'session_id': 'session-123'}).split('\n')
        self.assertEqual(lines[1:], ['2 agents:', '  · Try two (haiku, <1 min)', '  · Explore (<1 min)'])
        self.assertEqual(self.run_script({'session_id': 'other'}).count('\n'), 0)  # other sessions do not see it
        self.run_script(stopped('a2', ['a1']), 'hook')
        self.assertTrue(self.run_script({'session_id': 'session-123'}).endswith('\n1 agent: Try two (haiku, <1 min)'))
        self.run_script({'session_id': 'session-123', 'hook_event_name': 'SessionEnd', 'reason': 'other'}, 'hook')
        self.assertFalse(self.file.exists())
        self.assertNotIn('\n', self.run_script({'session_id': 'session-123'}))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_bad_input_and_broken_file(self):
        for raw in (b'', b'{bad', b'[1]', b'{"session_id": "../../x"}', b'[' * 100000):
            self.assertEqual(self.run_script(None, 'hook', raw=raw), '')
        self.state.mkdir(parents=True)
        self.file.write_text('broken', encoding='utf-8')
        self.assertNotIn('\n', self.run_script({'session_id': 'session-123'}))
        self.run_script(start('a1'), 'hook')  # rebuilt over the broken file
        self.assertIn('1 agent: general-purpose', self.run_script({'session_id': 'session-123'}))

    def test_old_files_removed(self):
        self.state.mkdir(parents=True)
        old = self.state / 'agents-old.json'
        old.write_text('{}', encoding='utf-8')
        os.utime(old, (0, 0))
        self.run_script(start('a1'), 'hook')
        self.assertFalse(old.exists())
        self.assertTrue(self.file.exists())

    def test_parallel_hooks_lose_nothing(self):
        events = [e for i in range(10) for e in (start(f'a{i}'), tool_done(f'a{i}', f'Task {i}'))]
        threads = [threading.Thread(target=statusline.run_hook, args=(e,)) for e in events]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        state = json.loads(self.file.read_text(encoding='utf-8'))
        self.assertEqual(len(running(state)), 10)
        self.assertTrue(all(v.get('name') and v.get('type') for v in state['agents'].values()))
        self.assertEqual([p.name for p in self.state.iterdir()], ['agents-session-123.json'])


if __name__ == '__main__':
    unittest.main()
