from contextlib import contextmanager, redirect_stdout
import errno
from io import StringIO
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import dit_tools
from dit_card_clear import build_card_clear, clear_summary, confirm_card_path, terminal_path
from dit_fs import directory_identity, record_digest, save_json
from test_photo_selection import XMP_START


PROMPT = b'Type the exact card mount root'
RUN_CLI = '''
import sys
from pathlib import Path
import dit_card_clear
import dit_tools
from dit_fs import directory_identity

root = Path(sys.argv.pop(1))
dit_card_clear.card_volume = lambda path: {
    'root_identity': directory_identity(root), 'device_node': '/dev/test-card', 'volume_uuid': 'fake-card-id'
}
dit_tools.main()
'''


@unittest.skipUnless(os.name == 'posix', 'Card clear uses a POSIX interactive terminal')
class CardConfirmationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='dit-tty-card-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.card = self.root / 'card with spaces'
        self.media = self.card / 'DCIM/A.JPG'
        self.media.parent.mkdir(parents=True)
        self.media.write_bytes(b'fixture')
        self.xmp = self.media.with_suffix('.xmp')
        self.xmp.write_text(XMP_START + '<r:Description dm:pick="-1"/></r:RDF>', encoding='utf-8')
        baseline = dit_tools.snapshot(self.card)
        volume = {'root_identity': directory_identity(self.card), 'device_node': '/dev/test-card', 'volume_uuid': 'fake-card-id'}
        with patch('dit_card_clear.card_volume', return_value=volume):
            self.plan = build_card_clear(self.card, baseline, None, None, dit_tools.snapshot, dit_tools.read_csv)
        self.plan_path = self.root / 'clear.json'
        self.report = self.root / 'report.jsonl'
        save_json(self.plan_path, self.plan)
        self.command = [sys.executable, '-c', RUN_CLI, str(self.card), 'card-clear-apply', '--plan', str(self.plan_path),
                        '--confirm', record_digest(self.plan), '--report', str(self.report)]
        self.environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': str(Path(dit_tools.__file__).parent)}

    @contextmanager
    def terminal(self, *, queued=None, redirect=None):
        import pty

        pid, master = pty.fork()
        if not pid:
            if redirect is not None:
                with open(os.devnull, 'r+b') as stream:
                    os.dup2(stream.fileno(), redirect)
            if queued is not None:
                os.kill(os.getpid(), signal.SIGSTOP)
            os.execve(self.command[0], self.command, self.environment)
        try:
            if queued is not None:
                self.assertTrue(os.WIFSTOPPED(os.waitpid(pid, os.WUNTRACED)[1]))
                os.write(master, queued)
                os.kill(pid, signal.SIGCONT)
            yield pid, master
        finally:
            os.close(master)
            try:
                if not os.waitpid(pid, os.WNOHANG)[0]:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
            except ChildProcessError:
                pass  # The test already collected the exit status.

    def read_terminal(self, master, until=None):
        result = bytearray()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if not select.select([master], [], [], 0.1)[0]:
                continue
            try:
                data = os.read(master, 8192)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            if not data:
                if until is not None:
                    self.fail(f'Interactive prompt missing: {result!r}')
                return bytes(result)
            result.extend(data)
            if until is not None and until in result:
                return bytes(result)
        self.fail(f'Terminal did not finish: {result!r}')

    def verify_exit(self, pid, master, code):
        output = self.read_terminal(master)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), code, output)
        return output

    def test_script_argument_alone_and_each_redirect_are_refused(self):
        result = subprocess.run(self.command, stdin=subprocess.DEVNULL, capture_output=True, env=self.environment)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b'without pipes or redirection', result.stderr)
        for stream in (0, 1, 2):
            with self.subTest(stream=stream), self.terminal(redirect=stream) as (pid, master):
                self.verify_exit(pid, master, 1)
        self.assertTrue(self.xmp.exists() and self.media.exists())
        self.assertFalse(self.report.exists())

    def test_exact_path_and_fresh_input_are_required_even_for_rejected_only(self):
        expected = os.fsencode(self.card) + b'\n'
        for answer in (os.fsencode(self.card) + b' \n', b'\n', b'\x03'):
            with self.subTest(answer=answer), self.terminal(queued=expected) as (pid, master):
                text = self.read_terminal(master, PROMPT)
                for part in (b'fake-card-id', os.fsencode(self.media.parent), b'2 files', b'backup check waived'):
                    self.assertIn(part, text)
                os.write(master, answer)
                self.verify_exit(pid, master, 1)
            self.assertTrue(self.xmp.exists() and self.media.exists())
            self.assertFalse(self.report.exists())
        with self.terminal() as (pid, master):
            self.read_terminal(master, PROMPT)
            os.write(master, expected)
            self.verify_exit(pid, master, 0)
        self.assertFalse(self.xmp.exists() or self.media.exists())
        self.assertTrue(self.report.exists())

    def test_plan_and_source_changes_while_awaiting_confirmation_require_new_review(self):
        accepted = os.fsencode(self.card) + b'\n'
        for target in (self.plan_path, self.media):
            original = target.read_bytes()
            with self.subTest(target=target), self.terminal() as (pid, master):
                self.read_terminal(master, PROMPT)
                target.write_bytes(original.replace(b'fixture', b'changed') if target == self.media else b'{}')
                os.write(master, accepted)
                self.assertIn(b'changed during confirmation', self.verify_exit(pid, master, 1))
            self.assertTrue(self.xmp.exists() and self.media.exists())
            self.assertFalse(self.report.exists())
            if target == self.plan_path:
                target.write_bytes(original)  # The previously accepted path does not skip the next prompt.

    def test_unsafe_path_cannot_be_printed_for_confirmation(self):
        for value in ('/Volumes/test\nwrong', '/Volumes/test\x1b[2J', '/Volumes/test\u202e'):
            with self.assertRaisesRegex(ValueError, 'cannot be safely confirmed'):
                terminal_path(value)

    def test_prompt_names_each_recorded_nfs_export_once(self):
        import termios

        mount = {'source': 'nas.example.test:/archive', 'point': '/Volumes/NFS archive'}
        proofs = {name: {'path': f'{mount["point"]}/{name}', 'rebound_nfs_mount': mount}
                  for name in ('a.jpg', 'b.jpg')}
        plan = {**self.plan, 'archive_proofs': proofs}
        self.assertEqual(clear_summary(plan)['rebound_nfs_mounts'], [mount])
        output = StringIO()
        with (patch('dit_card_clear.require_foreground_terminal'),
              patch('termios.tcgetattr', return_value=[0, 0, 0, termios.ICANON]),
              patch('termios.tcflush'), patch('dit_card_clear.os.read', return_value=os.fsencode(self.card) + b'\n'),
              redirect_stdout(output)):
            confirm_card_path(plan, 0)
        line = f'  {terminal_path(mount["source"])} at {terminal_path(mount["point"])}'
        self.assertEqual(output.getvalue().splitlines().count(line), 1)

        unsafe = {**mount, 'source': 'nas.example.test:/bad\nexport'}
        proofs['b.jpg']['rebound_nfs_mount'] = unsafe
        with self.assertRaisesRegex(ValueError, 'cannot be safely confirmed'):
            confirm_card_path(plan, 0)

    def test_disconnect_while_waiting_leaves_originals_and_requires_a_fresh_prompt(self):
        with self.terminal() as (_, master):
            self.read_terminal(master, PROMPT)
        self.assertTrue(self.media.exists() and self.xmp.exists())
        self.assertFalse(self.report.exists())
        with self.terminal() as (pid, master):
            self.read_terminal(master, PROMPT)
            os.write(master, b'\n')
            self.verify_exit(pid, master, 1)
