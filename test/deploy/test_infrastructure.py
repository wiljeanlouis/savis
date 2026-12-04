"""Exercise host provisioning against isolated paths and command doubles."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
BROWSER_UNITS = (
    'savis-xvfb.service',
    'savis-chrome.service',
    'savis-cdp-proxy.service',
    'savis-vnc.service',
)

DOUBLE = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import sys

command = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as log:
    print(command, *args, file=log)
if os.environ.get('FAIL') == command:
    sys.exit(1)
if command == 'systemctl' and args[0] == 'show':
    print('loaded')
if command == 'dpkg-query':
    print('installed')
if command == 'install':
    import shutil
    shutil.copyfile(args[-2], args[-1])
'''

VALIDATION_DOUBLE = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import sys

command = Path(sys.argv[0]).name
args = sys.argv[1:]
if command == 'systemctl' and args[0] == 'show':
    print('loaded')
if command == 'systemctl' and args[0] == 'is-enabled':
    print('enabled')
if command == 'ss':
    port = args[-1].split(':')[-1]
    address = '172.17.0.1' if port == '9223' else '127.0.0.1'
    if port == '5901' and os.environ.get('FAIL') == 'public-vnc':
        address = '0.0.0.0'
    print(f'LISTEN 0 32 {address}:{port} 0.0.0.0:*')
if command == 'curl':
    assert '--max-time' in args
    print('{"webSocketDebuggerUrl": "ws://localhost/devtools/browser/private"}')
if command == 'docker':
    if args[0] == 'network':
        print('172.17.0.1')
    elif args[0] == 'ps':
        print('test-worker')
    elif args[0] == 'exec':
        assert args[1:] == ['-i', '--', 'test-worker', 'python', '-']
        assert 'webSocketDebuggerUrl' in sys.stdin.read()
        sys.exit(os.environ.get('FAIL') == 'worker')
'''


class InfrastructureTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.browser = self.root / 'browser'
        shutil.copytree(ROOT / 'infra/browser', self.browser)
        self.target = self.root / 'etc/systemd/system'
        self.target.mkdir(parents=True)
        self.executables = self.root / 'bin'
        self.executables.mkdir()
        os_release = self.root / 'os-release'
        os_release.write_text('ID=debian\nVERSION_ID=13\n')
        self.profile = self.root / 'profile'
        self.profile.mkdir()
        password = self.root / 'vnc-password'
        password.write_text('test-fixture')
        (self.profile / 'session').write_text('test-fixture')
        script = self.browser / 'install.sh'
        script.write_text(script.read_text().replace('${EUID}', '${TEST_UID}')
                          .replace('/etc/os-release', str(os_release))
                          .replace('/etc/systemd/system', str(self.target))
                          .replace('/usr/bin/', str(self.executables) + '/')
                          .replace('/home/savis/.local/share/savis/maxi-cdp-profile', str(self.profile))
                          .replace('/home/savis/.vnc/savis-test.pass', str(password)))
        self.env = dict(os.environ, PATH=f'{self.executables}:{os.environ["PATH"]}',
                        CALLS=str(self.root / 'calls'), TEST_UID='0', FAIL='')
        # Use real cmp to check whether a second install writes files.
        for command in ('id', 'curl', 'docker', 'dpkg-query', 'install', 'runuser',
                        'ss', 'systemctl', 'systemd-analyze', 'Xvfb', 'xdpyinfo',
                        'google-chrome', 'socat', 'x11vnc'):
            self.write_double(command, DOUBLE)

    def write_double(self, command, content):
        path = self.executables / command
        path.write_text(content)
        path.chmod(0o755)

    def install_browser(self, **changes):
        return subprocess.run(['bash', str(self.browser / 'install.sh')],
                              env=dict(self.env, **changes), capture_output=True,
                              text=True, timeout=15)

    def test_preconditions_prevent_writes(self):
        for changes, diagnostic in [
            ({'TEST_UID': '1000'}, 'sudo'),
            ({'FAIL': 'id'}, 'account'),
            ({'FAIL': 'dpkg-query'}, 'package xvfb'),
            ({'FAIL': 'runuser'}, 'profile directory'),
            ({'FAIL': 'systemd-analyze'}, 'Unit verification failed'),
        ]:
            with self.subTest(changes=changes):
                result = self.install_browser(**changes)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertEqual(list(self.target.iterdir()), [])

    def test_install_is_idempotent_and_leaves_services_running(self):
        for _ in range(2):
            result = self.install_browser()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), sorted(BROWSER_UNITS))
        for unit in BROWSER_UNITS:
            self.assertEqual((self.target / unit).read_bytes(),
                             (self.browser / 'systemd' / unit).read_bytes())
        calls = Path(self.env['CALLS']).read_text().splitlines()
        self.assertEqual(sum(line.startswith('install ') for line in calls), 4)
        self.assertLess(next(i for i, line in enumerate(calls) if line.startswith('systemd-analyze verify ')),
                        next(i for i, line in enumerate(calls) if line.startswith('install ')))
        self.assertEqual([line for line in calls if line.startswith('systemctl ')], [
            'systemctl show --property=LoadState --value docker.service',
            'systemctl daemon-reload',
            'systemctl enable ' + ' '.join(BROWSER_UNITS),
        ] * 2)
        self.assertEqual((self.profile / 'session').read_text(), 'test-fixture')
        self.assertEqual((self.root / 'vnc-password').read_text(), 'test-fixture')

    def test_validator_checks_worker_and_rejects_external_vnc(self):
        script = self.browser / 'validate.sh'
        script.write_text(script.read_text().replace(
            '/home/savis/.local/share/savis/maxi-cdp-profile', str(self.profile)))
        for command in ('curl', 'docker', 'ss', 'systemctl', 'xdpyinfo'):
            self.write_double(command, VALIDATION_DOUBLE)
        for failure, expected in [('', 'Executor worker reached'),
                                  ('public-vnc', 'Unexpected TCP listener'),
                                  ('worker', 'Executor worker check failed')]:
            with self.subTest(failure=failure):
                result = subprocess.run(['bash', str(script)], env=dict(self.env, FAIL=failure),
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, int(bool(failure)), result.stderr)
                self.assertIn(expected, result.stdout + result.stderr)
                self.assertNotIn('devtools/browser/private', result.stdout + result.stderr)

    def test_release_paths_and_backup_contract(self):
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        self.assertIn('cp -R deploy infra "${package}/"', workflow)
        backup = ROOT / 'infra/backup/systemd'
        service = (backup / 'savis-postgres-backup.service').read_text()
        timer = (backup / 'savis-postgres-backup.timer').read_text()
        relative_script = 'deploy/scripts/backup-postgres-production.sh'
        self.assertIn('/home/savis/.local/share/savis/deploy/current/' + relative_script, service)
        for path in (relative_script, 'infra/backup/install.sh'):
            self.assertTrue(os.access(ROOT / path, os.X_OK), path)
        self.assertIn('OnCalendar=*-*-* 03:15:00', timer)
        self.assertIn('Unit=savis-postgres-backup.service', timer)
        for path in ('README.md', 'deploy/PRODUCTION_COMMANDS.md', 'savis-executor/README.md'):
            self.assertIn('infra/browser/README.md', (ROOT / path).read_text())
