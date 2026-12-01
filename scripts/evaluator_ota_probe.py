"""Verify the real frozen Windows evaluator through an offline OTA cycle."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile


def verify_evaluator_ota(bundle, archive, manifest, sums, work):
    from ota_core import API, REPOSITORY, GitHubSource
    from runtime import MomoRuntime

    version = manifest['version']
    payloads = {'evaluator-windows-manifest.json': json.dumps(manifest).encode(),
                'EVALUATOR-WINDOWS-SHA256SUMS': sums.encode(), archive.name: archive}
    assets = []
    for index, (name, payload) in enumerate(payloads.items(), 1):
        data = payload.read_bytes() if isinstance(payload, Path) else payload
        assets.append(dict(id=index, name=name, size=len(data), state='uploaded',
            url=API+'/releases/assets/'+str(index), digest='sha256:'+hashlib.sha256(data).hexdigest()))
    release = dict(tag_name='evaluator-v'+version, draft=False, prerelease=False, assets=assets,
        html_url='https://github.com/'+REPOSITORY+'/releases/tag/evaluator-v'+version)

    class OfflineRelease(GitHubSource):
        def latest(self):
            return release

        def open(self, url, binary=False):
            payload = payloads[next(row['name'] for row in assets if row['url'] == url)]
            return payload.open('rb') if isinstance(payload, Path) else io.BytesIO(payload)

    with tempfile.TemporaryDirectory(prefix='evaluator-ota-') as temporary:
        root = Path(temporary)
        data = root/'管理员资料'
        preserved = {data/'evaluation/ota-fixture-config.json': b'{"employee":"fixture"}',
                     data/'evaluation/journals/ota-fixture.md': '已有进展与日志'.encode('utf-8')}
        for path, content in preserved.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        runtime = MomoRuntime(data/'tasks.json', auto_tick=False, profile='work').start()
        service = runtime.update_service
        try:
            # Simulate an older base version; stage the actual newly built ZIP.
            service.current = '0.0.0'
            service.source = OfflineRelease()
            runtime.updates.check()
            service.worker.join(120)
            assert not service.worker.is_alive(), 'OTA preparation timed out'
            if service.state['status'] != 'ready':
                # This isolated probe uses only the fixed local fixture release.
                # Publish its updater diagnostic, never captured application logs.
                print('::error title=Windows evaluator OTA::'+service.state['message'], flush=True)
                raise AssertionError('OTA preparation failed')
            assert service.state['ready']['app_id'] == 'com.sevenova.OrbitEvaluator'
            assert not (data/'updates/current-version').exists()
        except Exception:
            runtime.close(apply_update=False)
            raise
        runtime.close()
        updates = data/'updates'
        assert (updates/'current-version').read_text().strip() == version
        overlay = updates/'releases'/version
        env = dict(os.environ, LOCALAPPDATA=str(root/'local'), APPDATA=str(root/'roaming'),
                   USERPROFILE=str(root), HOME=str(root), PYINSTALLER_RESET_ENVIRONMENT='1')
        for key in ('ORBIT_SKIP_OTA', 'ORBIT_OTA_HEALTH_FILE', 'QT_QPA_PLATFORM', 'CODEX_HOME'):
            env.pop(key, None)
        version_file = bundle/'VERSION'
        original_version = version_file.read_bytes()
        base_binary = bundle/'orbit-evaluator-bin.exe'
        held = bundle/'orbit-evaluator-bin.held'

        def launch(label):
            screenshot = work/(label+'.png')
            subprocess.run([str(bundle/'orbit-evaluator.exe'), '--data-dir', str(data),
                '--screenshot', str(screenshot)], cwd=root, env=env, timeout=90, check=True)
            assert screenshot.is_file() and screenshot.stat().st_size > 1000
            assert all(path.read_bytes() == content for path, content in preserved.items())

        try:
            version_file.write_text('0.0.0\n', encoding='utf-8')
            # A missing base binary proves the bootstrap selected the staged app.
            base_binary.rename(held)
            try:
                launch('ota-updated-launcher')
            finally:
                held.rename(base_binary)
            assert (updates/'current-version').read_text().strip() == version
            # Simulate a later corrupted update. The fallback binary's actual
            # version must differ, or its healthy start correctly clears the
            # same-version failure marker used by this isolated test harness.
            version_file.write_bytes(original_version)
            parts = version.split('.')
            failed_version = '.'.join(parts[:2]+[str(int(parts[2])+1)])
            failed_overlay = overlay.with_name(failed_version)
            overlay.rename(failed_overlay)
            stamp = json.loads((failed_overlay/'ota-install.json').read_text())
            stamp['version'] = failed_version
            (failed_overlay/'ota-install.json').write_text(json.dumps(stamp))
            (updates/'current-version').write_text(failed_version)
            # Exercise the real Windows CreateProcess failure and fallback app.
            (failed_overlay/'orbit-evaluator-bin.exe').write_bytes(b'invalid executable fixture')
            launch('ota-rollback-launcher')
            assert not (updates/'current-version').exists()
            assert (updates/'failed-version').read_text().strip() == failed_version
            assert not list(updates.glob('launch-health.*'))
        finally:
            version_file.write_bytes(original_version)
