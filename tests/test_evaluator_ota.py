"""Administrator channel isolation, persistence, UI and bootstrap failures."""
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

import ota_core
from ota_core import API, REPOSITORY, GitHubSource
from typedefine.TypeDefine import APP_VERSION

APP_ID = 'com.sevenova.OrbitEvaluator'
SLUG = 'orbit-evaluator'
parts = APP_VERSION.split('.')
FUTURE = '.'.join(parts[:2]+[str(int(parts[2])+1)])


@contextmanager
def evaluator_channel():
    with ExitStack() as stack:
        for module in ('ota_core', 'services.UpdateService', 'windows_launcher', 'update_channel'):
            stack.enter_context(patch(module+'.EVALUATOR', True))
            stack.enter_context(patch(module+'.APP_ID', APP_ID))
        for module in ('ota_core', 'windows_launcher', 'update_channel'):
            stack.enter_context(patch(module+'.SLUG', SLUG))
        stack.enter_context(patch('windows_launcher.DATA_NAME', 'OrbitEvaluator'))
        stack.enter_context(patch('ota_core.platform.system', return_value='Windows'))
        stack.enter_context(patch('ota_core.platform.machine', return_value='AMD64'))
        yield


def fixture(version=FUTURE):
    name = f'{SLUG}-{version}-windows-x86_64.zip'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for binary in (SLUG+'.exe', SLUG+'-bin.exe'):
            archive.writestr(SLUG+'/'+binary, b'offline fixture')
    payload = buffer.getvalue()
    sha = hashlib.sha256(payload).hexdigest()
    manifest = dict(app_id=APP_ID, product='evaluator', version=version, platform='windows-x86_64',
        minimum_windows='10', artifacts=[dict(file=name, bytes=len(payload), sha256=sha)])
    files = {name: payload, 'evaluator-windows-manifest.json': json.dumps(manifest).encode(),
             'EVALUATOR-WINDOWS-SHA256SUMS': (sha+'  '+name+'\n').encode()}
    assets = [dict(id=index, name=name, size=len(data), digest='sha256:'+hashlib.sha256(data).hexdigest(),
        state='uploaded', url=API+'/releases/assets/'+str(index)) for index, (name, data) in enumerate(files.items(), 1)]
    release = dict(tag_name='evaluator-v'+version, draft=False, prerelease=False, assets=assets,
        html_url='https://github.com/'+REPOSITORY+'/releases/tag/evaluator-v'+version)

    class Source(GitHubSource):
        def latest(self): return release
        def open(self, url, binary=False):
            return io.BytesIO(files[next(row['name'] for row in assets if row['url']==url)])
    return release, Source(), files, manifest


class EvaluatorChannelTests(unittest.TestCase):
    def setUp(self):
        self.context = evaluator_channel()
        self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)

    def test_release_search_skips_employee_drafts_and_previews_across_pages(self):
        employee = dict(tag_name='v99.0.0', draft=False, prerelease=False)
        release = fixture()[0]
        source = GitHubSource()
        with patch.object(source, 'metadata', side_effect=[
                [employee]*10,
                [dict(release, draft=True), dict(release, prerelease=True),
                 dict(release, tag_name='evaluator-v0.1.0'), release]]) as metadata:
            self.assertEqual(source.latest(), release)
        self.assertTrue(metadata.call_args_list[1].args[0].endswith('page=2'))
        with patch.object(source, 'metadata', return_value=[employee]):
            with self.assertRaisesRegex(ValueError, '尚未找到管理员'): source.latest()

    def test_employee_channel_keeps_repository_latest(self):
        source = GitHubSource()
        with patch('ota_core.EVALUATOR', False), patch.object(source, 'metadata', return_value={}) as read:
            source.latest()
            read.assert_called_once_with(API+'/releases/latest')

    def test_only_manager_tags_packages_and_manifest_identity_are_accepted(self):
        release, _, files, manifest = fixture()
        version, assets = ota_core.release_assets(release)
        self.assertEqual(version, FUTURE)
        name = ota_core.package_names(version)[2]
        sums = files['EVALUATOR-WINDOWS-SHA256SUMS'].decode()
        ota_core.validate_manifest(manifest, sums, version, assets[name])
        for tag in ('v'+version, 'evaluator-v'+version+'-beta', '../'+version, 'evaluator-vv'+version):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                ota_core.release_assets(dict(release, tag_name=tag))
        for changed in ({'app_id':'com.sevenova.Orbit'}, {'product':'work'}, {'platform':'linux-x86_64'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                ota_core.validate_manifest(dict(manifest, **changed), sums, version, assets[name])

    def test_stage_checks_bytes_and_selftest_before_activation_and_is_repeatable(self):
        release, source, files, _ = fixture()
        with tempfile.TemporaryDirectory() as temporary, patch('ota_core.probe') as probe:
            root = Path(temporary)
            pointer = root/'current-version'
            pointer.write_text(APP_VERSION)
            ready = ota_core.stage_release(root, release, threading.Event(), lambda *_: None, source)
            self.assertEqual(ready['app_id'], APP_ID)
            self.assertEqual(pointer.read_text(), APP_VERSION)
            self.assertEqual(probe.call_args.args[0].name, SLUG+'-bin.exe')
            self.assertEqual(ota_core.stage_release(root, release, threading.Event(), lambda *_: None, source), ready)
            self.assertFalse(list(root.glob('.incoming-*')))
            files[ota_core.package_names(FUTURE)[2]] = b'corrupt package'
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                ota_core.stage_release(root, release, threading.Event(), lambda *_: None, source)
            self.assertEqual(pointer.read_text(), APP_VERSION)

    def test_failed_selftest_never_publishes_a_release_directory(self):
        release, source, _, _ = fixture()
        with tempfile.TemporaryDirectory() as temporary, patch('ota_core.probe', side_effect=ValueError('self-test')):
            with self.assertRaises(ValueError):
                ota_core.stage_release(Path(temporary), release, threading.Event(), lambda *_: None, source)
            self.assertFalse((Path(temporary)/'releases'/FUTURE).exists())

    def test_binary_selftest_must_identify_the_manager_product_and_version(self):
        report = dict(app_version=FUTURE, app_id=APP_ID, product='evaluator', model_called=False)
        for changes in ({}, {'app_id':'com.sevenova.Orbit'}, {'product':'work'}, {'app_version':None}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as temporary:
                def popen(command, **options):
                    text = 'EVALUATOR '+FUTURE if command[-1]=='--version' else json.dumps(dict(report, **changes))
                    options['stdout'].write(text.encode('utf-8'))
                    return Mock(returncode=0, poll=lambda:0)
                with patch('ota_core.subprocess.Popen', side_effect=popen):
                    if changes:
                        with self.assertRaisesRegex(ValueError, '自检结果'):
                            ota_core.probe(Path('fixture.exe'), FUTURE, Path(temporary), threading.Event())
                    else:
                        ota_core.probe(Path('fixture.exe'), FUTURE, Path(temporary), threading.Event())


class EvaluatorServiceTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(evaluator_channel())
        self.stack.enter_context(patch('update_channel.ota_supported', return_value=True))
        self.stack.enter_context(patch('ota_core.probe'))
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.start()
        self.addCleanup(lambda: self.runtime.close(apply_update=False))

    def start(self):
        from runtime import MomoRuntime
        self.runtime = MomoRuntime(self.root/'tasks.json', auto_tick=False, profile='work').start()
        self.service = self.runtime.update_service
        self.service.source = fixture()[1]

    def prepare(self):
        self.runtime.updates.check()
        self.service.worker.join(10)
        self.assertFalse(self.service.worker.is_alive())
        self.assertEqual(self.service.state['status'], 'ready')

    def test_activation_waits_for_full_exit_and_preserves_other_data(self):
        original = self.root/'evaluation/keep.json'
        original.parent.mkdir(exist_ok=True)
        original.write_bytes(b'{"existing":"fixture"}')
        self.prepare()
        pointer = self.service.folder/'current-version'
        self.assertFalse(pointer.exists())
        self.runtime.close()
        self.assertEqual(pointer.read_text().strip(), FUTURE)
        self.assertEqual(original.read_bytes(), b'{"existing":"fixture"}')

    def test_cancel_and_auto_preference_survive_reopen(self):
        self.prepare()
        self.runtime.updates.cancel()
        self.runtime.updates.configure(False)
        self.runtime.close()
        self.start()
        self.assertIsNone(self.service.state['ready'])
        self.assertFalse(self.service.state['enabled'])
        self.assertFalse((self.service.folder/'current-version').exists())

    def test_employee_cached_ready_cannot_be_restored_or_activated(self):
        self.prepare()
        self.runtime.close(apply_update=False)
        stamp = dict(self.service.state['ready'], app_id='com.sevenova.Orbit')
        (self.service.folder/'releases'/FUTURE/'ota-install.json').write_text(json.dumps(stamp))
        (self.service.folder/'state.json').write_text(json.dumps(dict(enabled=True, ready=stamp)))
        self.start()
        self.assertIsNone(self.service.state['ready'])
        self.service.state['ready'] = stamp
        with self.assertRaisesRegex(ValueError, '不属于管理员'): self.service.activate()
        self.assertFalse((self.service.folder/'current-version').exists())

    def test_failed_version_blocks_auto_retry_but_allows_manual_retry(self):
        self.service.folder.mkdir(exist_ok=True)
        (self.service.folder/'failed-version').write_text(FUTURE)
        self.service.begin(True)
        self.service.worker.join(10)
        self.assertEqual(self.service.state['status'], 'error')
        self.assertIsNone(self.service.state['ready'])
        self.prepare()

    def test_update_window_uses_existing_full_exit_handler(self):
        from test_ui import APP
        from PyQt5.QtWidgets import QWidget
        from update_ui import UpdateDialog
        self.prepare()
        owner = QWidget()
        owner.exit_application = Mock()
        dialog = UpdateDialog(owner, self.runtime.updates)
        try:
            dialog.show()
            APP.processEvents()
            self.assertTrue(dialog.apply.isVisible())
            self.assertIn(FUTURE, dialog.versions.text())
            dialog.apply.click()
            owner.exit_application.assert_called_once_with()
        finally:
            dialog.close()
            owner.close()
            dialog.deleteLater()
            owner.deleteLater()
            APP.processEvents()


class EvaluatorBootstrapTests(unittest.TestCase):
    def test_platform_scope(self):
        import update_channel
        with patch('update_channel.EVALUATOR', True):
            with patch.object(sys, 'platform', 'win32'): self.assertTrue(update_channel.ota_supported())
            with patch.object(sys, 'platform', 'linux'): self.assertFalse(update_channel.ota_supported())

    def test_bootstrap_identity_health_and_spawn_error_fallback(self):
        import windows_launcher
        for mode in ('success', 'failure', 'spawn-error', 'healthy-error', 'wrong-app', 'bad-stamp'):
            with self.subTest(mode=mode), evaluator_channel(), tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
                root = Path(temporary)
                base = root/'base'
                base.mkdir()
                (base/'VERSION').write_text(APP_VERSION)
                data = root/'管理员自定义数据'
                updates = data/'updates'
                overlay = updates/'releases'/FUTURE
                overlay.mkdir(parents=True)
                (overlay/(SLUG+'-bin.exe')).write_bytes(b'fixture')
                stamp = [] if mode=='bad-stamp' else dict(version=FUTURE, app_id='com.sevenova.Orbit' if mode=='wrong-app' else APP_ID)
                (overlay/'ota-install.json').write_text(json.dumps(stamp))
                pointer = updates/'current-version'
                pointer.write_text(FUTURE)
                calls = []
                def run(command, **options):
                    calls.append(command)
                    if len(calls)==1:
                        if mode=='spawn-error': raise OSError('invalid exe')
                        if mode=='healthy-error': Path(options['env']['ORBIT_OTA_HEALTH_FILE']).write_text(FUTURE)
                        if mode in ('failure', 'healthy-error'): return subprocess.CompletedProcess(command, 1)
                    elif mode in ('failure', 'spawn-error'):
                        self.assertNotIn('ORBIT_OTA_HEALTH_FILE', options['env'])
                    return subprocess.CompletedProcess(command, 0)
                stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(root/'local'), ORBIT_SKIP_OTA=''))
                stack.enter_context(patch.object(sys, 'executable', str(base/(SLUG+'.exe'))))
                stack.enter_context(patch.object(sys, 'argv', [SLUG+'.exe', '--data-dir', str(data)]))
                stack.enter_context(patch.object(subprocess, 'CREATE_NO_WINDOW', 0, create=True))
                stack.enter_context(patch('windows_launcher.subprocess.run', side_effect=run))
                result = windows_launcher._launch()
                self.assertEqual(result, int(mode=='healthy-error'))
                # Windows temp paths can use RUNNER~1 while the bootstrap resolves
                # the same directory to its full name. Compare canonical paths.
                expected = base if mode in ('wrong-app', 'bad-stamp') else overlay
                self.assertEqual(Path(calls[0][0]).parent.resolve(), expected.resolve())
                rollback = mode in ('failure', 'spawn-error')
                self.assertEqual(len(calls), 2 if rollback else 1)
                self.assertEqual(pointer.exists(), not rollback)
                if rollback:
                    self.assertEqual(Path(calls[1][0]).parent.resolve(), base.resolve())
                    self.assertEqual((updates/'failed-version').read_text().strip(), FUTURE)
                self.assertFalse(list(updates.glob('launch-health.*')))
