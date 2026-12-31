import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import verify_release as verify


class VerifyReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.version = '1.2.3'
        self.filename = verify.package_filename(self.version)
        self.manifest = {
            'name': '@pubinfo/ui',
            'version': self.version,
            'repository': {'type': 'git', 'url': verify.REPOSITORY_URL},
            'publishConfig': {'access': 'public'},
        }

    def write_package(self, manifest=None, *, extra=(), include_manifest=True, files=None):
        package = self.directory / self.filename
        with tarfile.open(package, 'w:gz') as archive:
            def add(name, data):
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type = tarfile.SYMTYPE
                    info.linkname = 'remoteEntry.js'
                    archive.addfile(info)
                    return
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            if include_manifest:
                add('package/package.json', json.dumps(manifest if manifest is not None else self.manifest).encode())
            if files is None:
                files = {'package/index.js': b'export {}'}
            for name, data in files.items():
                add(name, data)
            for name, data in extra:
                add(name, data)
        data = package.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        (self.directory / f'{self.filename}.sha256').write_text(f'{sha256}  {self.filename}\n')
        return sha256, 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode()

    def test_version(self):
        for version in ('0.1.0', '1.2.3-rc.1', '1.2.3-beta.0', '1.2.3-01a'):
            with self.subTest(version=version):
                self.assertEqual(verify.release_target('ui-v' + version), ('ui', version))
        for tag in ('memory-v1.2.3', 'other-remote-v1.2.3', 'ui-remote-v1.2.3', 'MCP-remote-v1.2.3',
                    'knowledge-remote-v1.2.3\nenvironment=npm-publish', 'skills-remote-v1.2.3-00',
                    'v1.2.3', 'ui-v01.2.3', 'ui-v1.02.3', 'ui-v1.2.3-01', 'ui-v1.2.3-beta..1',
                    'ui-v1.2.3-', 'ui-v1.2.3+build', 'ui-v1.2.3/extra', 'ui-v9007199254740992.0.0'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                verify.release_target(tag)

    def test_release_metadata(self):
        release = {'tagName': 'ui-v1.2.3', 'isDraft': False, 'isPrerelease': False,
                   'assets': [{'name': self.filename}, {'name': self.filename + '.sha256'}]}
        self.assertEqual(verify.validate_release(release, 'ui-v1.2.3'), self.version)
        for override in ({'isDraft': True}, {'isPrerelease': True}, {'tagName': 'ui-v1.2.4'}, {'assets': []}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                verify.validate_release({**release, **override}, 'ui-v1.2.3')
        version = '1.2.3-rc.1'
        filename = verify.package_filename(version)
        prerelease = {**release, 'tagName': 'ui-v' + version, 'isPrerelease': True,
                      'assets': [{'name': filename}, {'name': filename + '.sha256'}]}
        self.assertEqual(verify.validate_release(prerelease, 'ui-v' + version), version)

    def test_valid_package(self):
        expected = self.write_package()
        self.assertEqual(verify.verify_package(self.directory, self.version), expected)

    def test_checksum_mismatch(self):
        self.write_package()
        (self.directory / f'{self.filename}.sha256').write_text(f'{"0" * 64}  {self.filename}\n')
        with self.assertRaisesRegex(ValueError, 'SHA256'):
            verify.verify_package(self.directory, self.version)

    def test_wrong_manifest(self):
        for override in ({'name': '@pubinfo/other'}, {'version': '1.2.4'}, {'repository': 'https://example.org'},
                         {'publishConfig': {'access': 'restricted'}}, {'private': True}, {'private': 0},
                         {'tag': 'next'}, {'publishConfig': {'access': 'public', 'registry': 'https://example.org'}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.write_package({**self.manifest, **override})
                verify.verify_package(self.directory, self.version)

    def test_invalid_archive(self):
        for extra in ([('package/package.json', b'{}')], [('package/./package.json', b'{}')], [('other.txt', b'x')]):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.write_package(extra=extra)
                verify.verify_package(self.directory, self.version)
        self.write_package(include_manifest=False)
        with self.assertRaises(ValueError):
            verify.verify_package(self.directory, self.version)

    def page(self, module='knowledge'):
        slug = f'{module}-remote'
        self.filename = f'pubinfo-{slug}-{self.version}.tgz'
        manifest = {
            **self.manifest, 'name': f'@pubinfo/{slug}', 'version': self.version,
            'files': ['dist'], 'exports': {'./mf-manifest.json': './dist/mf-manifest.json'},
        }
        page = {
            'name': module,
            'metaData': {'remoteEntry': {'name': 'remoteEntry.js', 'path': 'assets/'}},
            'exposes': [{'name': 'module', 'assets': {'css': {'sync': ['assets/main.css']}}}],
            'shared': [{'assets': {'js': {'async': ['assets/chunk.js']}}}],
        }
        files = {
            'package/README.md': b'readme',
            'package/dist/THIRD-PARTY-NOTICE.txt': b'notice',
            'package/dist/emoji/LICENSE': b'license',
            'package/dist/mf-manifest.json': json.dumps(page).encode(),
            'package/dist/assets/remoteEntry.js': b'export {}',
            'package/dist/assets/main.css': b'body {}',
            'package/dist/assets/chunk.js': b'export {}',
        }
        return manifest, files

    def test_page_package_metadata(self):
        manifest, files = self.page()
        for override in ({'name': '@pubinfo/ui'}, {'name': '@pubinfo/mcp-remote'}, {'version': '2.0.0'},
                         {'scripts': {'postinstall': 'true'}}, {'dependencies': {'other': '1.0.0'}},
                         {'files': ['src']}, {'exports': {'./mf-manifest.json': './other.json'}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.write_package({**manifest, **override}, files=files)
                verify.verify_package(self.directory, self.version, 'knowledge-remote')

    def test_page_content(self):
        manifest, files = self.page()
        for name in ('src/index.js', 'dist/main.ts', 'dist/.env', 'dist/config.local.json',
                     'dist/node_modules/main.js', 'dist/src/file.js', 'dist/index.js.map',
                     'dist/mf-stats.json', 'dist/package.json', 'dist/../file.js', 'dist/link.js'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                data = None if name == 'dist/link.js' else b'file'
                self.write_package(manifest, files=files, extra=[('package/' + name, data)])
                verify.verify_package(self.directory, self.version, 'knowledge-remote')
        for name in ('mf-manifest.json', 'THIRD-PARTY-NOTICE.txt', 'assets/remoteEntry.js',
                     'assets/main.css', 'assets/chunk.js'):
            with self.subTest(missing=name), self.assertRaises(ValueError):
                self.write_package(manifest, files={k: v for k, v in files.items() if k != 'package/dist/' + name})
                verify.verify_package(self.directory, self.version, 'knowledge-remote')
        with self.assertRaises(ValueError):
            self.write_package(manifest, files={**files, 'package/dist/assets/chunk.js': b''})
            verify.verify_package(self.directory, self.version, 'knowledge-remote')

    def test_page_manifest(self):
        manifest, files = self.page()
        key = 'package/dist/mf-manifest.json'
        page = json.loads(files[key])
        for override in ({'name': 'workflow'}, {'exposes': []}, {'metaData': {}},
                         {'metaData': {'remoteEntry': {'name': '/assets/remoteEntry.js'}}},
                         {'shared': [{'assets': {'js': {'sync': ['../README.md']}}}]},
                         {'shared': [{'assets': {'js': {'async': 'assets/main.css'}}}]}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                files[key] = json.dumps({**page, **override}).encode()
                self.write_package(manifest, files=files)
                verify.verify_package(self.directory, self.version, 'knowledge-remote')
        with self.assertRaisesRegex(ValueError, '重复'):
            self.write_package(manifest, files={**files, key: b'{"name":"other","name":"knowledge"}'})
            verify.verify_package(self.directory, self.version, 'knowledge-remote')

    def test_release_outputs(self):
        def download(command, check):
            self.assertTrue(check)
            dest = Path(command[command.index('--dir') + 1])
            for name in (self.filename, self.filename + '.sha256'):
                self.assertIn(name, command)
                shutil.copyfile(self.directory / name, dest / name)

        for module in ('ui', 'knowledge', 'memory', 'skills', 'mcp', 'workflow'):
            with self.subTest(module=module):
                if module == 'ui':
                    slug = module
                    sha256, integrity = self.write_package()
                else:
                    self.version = '1.2.3-rc.1' if module == 'workflow' else '1.2.3'
                    slug = module + '-remote'
                    manifest, files = self.page(module)
                    sha256, integrity = self.write_package(manifest, files=files)
                tag = f'{slug}-v{self.version}'
                release = {'tagName': tag, 'isDraft': False, 'isPrerelease': '-' in self.version,
                           'assets': [{'name': self.filename}, {'name': self.filename + '.sha256'}]}
                existing = {'name': '@pubinfo/' + slug, 'version': self.version, 'dist': {'integrity': integrity}}
                output = self.directory / f'{slug}.txt'
                with (patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}),
                      patch.object(verify.subprocess, 'check_output', return_value=json.dumps(release).encode()),
                      patch.object(verify.subprocess, 'run', side_effect=download),
                      patch.object(verify, 'urlopen', return_value=io.BytesIO(json.dumps(existing).encode())) as request):
                    verify.verify_release(tag, self.directory / slug)
                self.assertEqual(request.call_args.args[0].full_url,
                                 f'https://registry.npmjs.org/%40pubinfo%2F{slug}/{self.version}')
                self.assertEqual(dict(line.split('=', 1) for line in output.read_text().splitlines()), {
                    'filename': self.filename, 'sha256': sha256, 'already_published': 'true',
                    'environment': 'npm-publish' if slug == 'ui' else 'npm-pages',
                    'npm_tag': 'next' if module == 'workflow' else 'latest',
                })

    def test_registry_duplicate(self):
        _, integrity = self.write_package()
        manifest = {'name': '@pubinfo/ui', 'version': self.version, 'dist': {'integrity': integrity}}
        with patch.object(verify, 'urlopen', return_value=io.BytesIO(json.dumps(manifest).encode())) as request:
            self.assertTrue(verify.already_published(self.version, integrity))
            self.assertEqual(request.call_args.args[0].full_url, 'https://registry.npmjs.org/%40pubinfo%2Fui/1.2.3')
        with patch.object(verify, 'urlopen', return_value=io.BytesIO(json.dumps(manifest).encode())):
            with self.assertRaises(ValueError):
                verify.already_published(self.version, 'different-integrity')
        with patch.object(verify, 'urlopen', side_effect=HTTPError('test', 404, '', None, None)):
            self.assertFalse(verify.already_published(self.version, integrity))
        with patch.object(verify, 'urlopen', side_effect=HTTPError('test', 503, '', None, None)):
            with self.assertRaises(HTTPError):
                verify.already_published(self.version, integrity)


if __name__ == '__main__':
    unittest.main()
