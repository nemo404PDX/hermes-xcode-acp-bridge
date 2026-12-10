"""End-to-end tests with fake Xcode and Hermes; no network or Xcode needed."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'hermes-acp-bridge'
SESSION = 'session-from-fake-hermes'
SENSITIVE = 'private-prompt-marker—not-a-real-secret'


def rpc(**fields):
    return {'jsonrpc': '2.0', **fields}


def packet(**fields):
    return json.dumps(rpc(**fields), ensure_ascii=False, separators=(', ', ' : ')).encode() + b'\n'


def permission(request_id):
    return packet(id=request_id, method='session/request_permission', params={
        'sessionId': SESSION,
        'toolCall': {'toolCallId': 'fixture-edit', 'kind': 'edit', 'title': 'Synthetic edit'},
        'options': [{'optionId': 'allow', 'name': 'Allow', 'kind': 'allow_once'},
                    {'optionId': 'deny', 'name': 'Deny', 'kind': 'reject_once'}],
    })


def decision(request_id, choice):
    return packet(id=request_id, result={'outcome': {'outcome': 'selected', 'optionId': choice}})


def fake_hermes():
    assert sys.argv[2] == 'acp'
    assert 'PYTHONPATH' not in os.environ
    source, output = sys.stdin.buffer, sys.stdout.buffer
    assert os.isatty(source.fileno()) and os.isatty(output.fileno())
    initialize = json.loads(source.readline())
    case = sys.argv[3] if len(sys.argv) > 3 else 'explicit'
    init_result = {'protocolVersion': 1}
    if case == 'linger':
        init_result['_meta'] = {'fixturePid': os.getpid()}
    output.write(packet(id=initialize['id'], result=init_result))
    output.flush()
    if case == 'linger':
        while True:
            time.sleep(1)
    if case == 'smoke':
        return
    mode = {'load': 'session/load', 'resume_unconfirmed': 'session/resume'}.get(case, 'session/new')
    request = json.loads(source.readline())
    assert request['method'] == mode
    result = {'_meta': {'hermes': {'acpSessionId': SESSION}}} if mode == 'session/load' else {'sessionId': SESSION}
    if case == 'resume_unconfirmed':
        result = {}
    output.write(packet(id=request['id'], result=result))
    output.flush()
    if case == 'ambiguous':
        request = json.loads(source.readline())
        output.write(packet(id=request['id'], result={'sessionId': 'second-session'}))
        output.flush()
    if case == 'resume_unknown':
        request = json.loads(source.readline())
        assert request['method'] == 'session/resume'
        output.write(packet(id=request['id'], result={}))
        output.flush()
    prompt = json.loads(source.readline())
    if case in ('ambiguous', 'resume_unconfirmed', 'resume_unknown'):
        expected_sid = None
    else:
        expected_sid = 'explicit-session' if case == 'explicit' else SESSION
    output.write(packet(method='session/update', params={
        'sessionId': SESSION, 'update': {'sessionUpdate': 'agent_message_chunk',
        'content': {'type': 'text', 'text': 'fixture ready'}},
    }))
    output.flush()
    expected_text = SENSITIVE + ' example.txt' + ('x' * 16000 if case == 'explicit' else '')
    if (prompt['params'].get('sessionId') != expected_sid or
        prompt['params']['prompt'] != [{'type': 'text', 'text': expected_text}]):
        output.write(packet(id=prompt['id'], error={'code': -32000, 'message': 'Prompt was changed or misrouted'}))
        output.flush()
        return
    if case != 'explicit':
        output.write(packet(id=prompt['id'], result={'stopReason': 'end_turn'}))
        output.flush()
        return
    request_id = int(sys.argv[4]) if len(sys.argv) > 4 else 99
    choice = sys.argv[5] if len(sys.argv) > 5 else 'allow'
    output.write(permission(request_id))
    output.flush()
    # Do not send a client decision until Hermes says it received no early answer.
    early = select.select([source], [], [], 0.05)[0]
    output.write(packet(method='session/update', params={
        'sessionId': SESSION, '_meta': {'earlyReply': bool(early)}, 'update': {
            'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'waiting'},
        },
    }))
    output.flush()
    actual = source.readline()
    result = {'stopReason': 'end_turn'}
    if actual != decision(request_id, choice):
        output.write(packet(id=prompt['id'], error={'code': -32000, 'message': 'Decision bytes changed'}))
    else:
        output.write(packet(id=prompt['id'], result=result))
    output.flush()


class Client:
    def __init__(self, home, case='explicit', rid=99, choice='allow', debug=False, override=False):
        self.home = Path(home)
        bin_dir = self.home / '.local' / 'bin'
        bin_dir.mkdir(parents=True)
        launcher = self.home / 'alternate hermes' if override else bin_dir / 'hermes'
        launcher.write_text('#!/bin/sh\nexec "$TEST_PYTHON" "$TEST_FIXTURE" fake "$@"\n')
        launcher.chmod(0o755)
        env = {'HOME': str(self.home), 'PATH': os.defpath, 'TEST_PYTHON': sys.executable,
               'TEST_FIXTURE': str(Path(__file__).resolve()), 'PYTHONPATH': '/fictional/stale-path'}
        if debug:
            env['HERMES_ACP_BRIDGE_DEBUG'] = '1'
        if override:
            env['HERMES_ACP_HERMES'] = str(launcher)
        command = [str(BRIDGE), case, str(rid), choice]
        self.proc = subprocess.Popen(command, cwd=home, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     start_new_session=True, bufsize=0)
        assert self.proc.stdin is not None and self.proc.stdout is not None and self.proc.stderr is not None
        self.stdin, self.stdout, self.errors = self.proc.stdin, self.proc.stdout, self.proc.stderr
        self.pending = b''

    def send(self, raw):
        pending = memoryview(raw)
        while pending:
            pending = pending[os.write(self.stdin.fileno(), pending):]

    def receive(self):
        deadline = time.monotonic() + 4
        while b'\n' not in self.pending:
            if not select.select([self.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError('Timed out waiting for bridge stdout')
            data = os.read(self.stdout.fileno(), 8192)
            if not data:
                raise AssertionError('Bridge stdout closed before the expected frame')
            self.pending += data
        line, self.pending = self.pending.split(b'\n', 1)
        return line + b'\n'

    def close(self):
        self.stdin.close()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait(timeout=2)
        self.stderr = self.errors.read()
        self.stdout.close()
        self.errors.close()


class BridgeTest(unittest.TestCase):
    def run_case(self, case, rid=99, choice='allow', debug=False, override=False):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / 'example.txt').write_text('not meant to be read or inlined')
            client = Client(home, case, rid, choice, debug, override)
            try:
                init = packet(id=1, method='initialize', params={'protocolVersion': 1})
                new_session = packet(id=2, method='session/new', params={'cwd': home, 'mcpServers': []})
                client.send(init + new_session if case == 'fallback' else init)
                self.assertEqual(json.loads(client.receive())['result']['protocolVersion'], 1)
                if case != 'smoke':
                    if case == 'load':
                        client.send(packet(id=2, method='session/load', params={'sessionId': SESSION, 'cwd': home, 'mcpServers': []}))
                    elif case == 'resume_unconfirmed':
                        client.send(packet(id=2, method='session/resume', params={'sessionId': 'unknown-session', 'cwd': home, 'mcpServers': []}))
                    elif case != 'fallback':
                        client.send(new_session)
                    self.assertEqual(json.loads(client.receive())['id'], 2)
                    if case == 'ambiguous':
                        client.send(packet(id=3, method='session/new', params={'cwd': home, 'mcpServers': []}))
                        self.assertEqual(json.loads(client.receive())['id'], 3)
                    if case == 'resume_unknown':
                        client.send(packet(id=3, method='session/resume', params={'sessionId': SESSION, 'cwd': home, 'mcpServers': []}))
                        self.assertEqual(json.loads(client.receive())['id'], 3)
                    text = SENSITIVE + ' example.txt' + ('x' * 16000 if case == 'explicit' else '')
                    params = {'prompt': [{'type': 'text', 'text': text}]}
                    if case == 'explicit':
                        params['sessionId'] = 'explicit-session'
                    client.send(packet(id=41, method='session/prompt', params=params))
                    self.assertEqual(json.loads(client.receive())['method'], 'session/update')
                    if case == 'explicit':
                        self.assertEqual(client.receive(), permission(rid))
                        self.assertFalse(json.loads(client.receive())['params']['_meta']['earlyReply'])
                        client.send(decision(rid, choice))
                    self.assertEqual(json.loads(client.receive()), rpc(id=41, result={'stopReason': 'end_turn'}))
            finally:
                client.close()
            self.assertEqual(client.proc.returncode, 0, client.stderr)
            if debug:
                self.assertIn(b'session/prompt', client.stderr)
                self.assertNotIn(SENSITIVE.encode(), client.stderr)
                self.assertNotIn(SESSION.encode(), client.stderr)
                self.assertNotIn(b'fixture-edit', client.stderr)
            else:
                self.assertEqual(client.stderr, b'')

    def test_permission_roundtrips_are_unchanged(self):
        for rid in (99, 41):
            for choice in ('allow', 'deny'):
                with self.subTest(request_id=rid, choice=choice):
                    self.run_case('explicit', rid, choice)

    def test_inference_uses_only_a_single_confirmed_session(self):
        for case in ('fallback', 'load', 'ambiguous'):
            with self.subTest(case=case):
                self.run_case(case)

    def test_missing_id_is_not_inferred_after_unconfirmed_resume(self):
        for case in ('resume_unconfirmed', 'resume_unknown'):
            with self.subTest(case=case):
                self.run_case(case)

    def test_sigterm_reaps_agent_even_when_it_does_not_read_pty(self):
        with tempfile.TemporaryDirectory() as home:
            client = Client(home, 'linger')
            try:
                client.send(packet(id=1, method='initialize', params={'protocolVersion': 1}))
                child_pid = json.loads(client.receive())['result']['_meta']['fixturePid']
                client.proc.terminate()
                client.proc.wait(timeout=3)
                with self.assertRaises(ProcessLookupError, msg='Hermes survived bridge SIGTERM'):
                    os.kill(child_pid, 0)
            finally:
                try:
                    os.killpg(client.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                client.close()

    def test_opt_in_debug_is_metadata_only(self):
        self.run_case('explicit', debug=True)

    def test_custom_launcher_with_spaces_and_forwarded_args(self):
        self.run_case('smoke', override=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'fake':
        fake_hermes()
    else:
        unittest.main()
