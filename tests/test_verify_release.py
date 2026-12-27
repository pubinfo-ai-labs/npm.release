import base64
import hashlib
import io
from itertools import product
import json
from pathlib import Path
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
            'name': verify.PACKAGE_NAME,
            'version': self.version,
            'repository': {'type': 'git', 'url': verify.REPOSITORY_URL},
            'publishConfig': {'access': 'public'},
        }

    def write_package(self, manifest=None, *, extra=(), include_manifest=True):
        package = self.directory / self.filename
        with tarfile.open(package, 'w:gz') as archive:
            def add(name, data):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            if include_manifest:
                add('package/package.json', json.dumps(manifest if manifest is not None else self.manifest).encode())
            add('package/index.js', b'export {}')
            for name, data in extra:
                add(name, data)
        data = package.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        (self.directory / f'{self.filename}.sha256').write_text(f'{sha256}  {self.filename}\n')
        return sha256, 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode()

    def test_version(self):
        for version in ('0.1.0', '1.2.3-rc.1', '1.2.3-beta.0', '1.2.3-01a'):
            with self.subTest(version=version):
                self.assertEqual(verify.release_version('ui-v' + version), version)
        for tag in ('v1.2.3', 'ui-v01.2.3', 'ui-v1.02.3', 'ui-v1.2.3-01', 'ui-v1.2.3-beta..1',
                    'ui-v1.2.3-', 'ui-v1.2.3+build', 'ui-v1.2.3/extra', 'ui-v9007199254740992.0.0'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                verify.release_version(tag)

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

    def test_version_numbers_and_prerelease_identifiers(self):
        for index, number in product(range(3), ('0', '9', '9007199254740991', '00', '09', '9007199254740992')):
            parts = ['1', '2', '3']
            parts[index] = number
            version = '.'.join(parts)
            with self.subTest(version=version):
                if number in ('0', '9', '9007199254740991'):
                    self.assertEqual(verify.release_version('ui-v' + version), version)
                else:
                    with self.assertRaises(ValueError):
                        verify.release_version('ui-v' + version)
        for prefix, suffix in product(('', 'alpha.'), ('0', '1', '01a', 'rc-1', '00', '01', '1+build')):
            version = f'1.2.3-{prefix}{suffix}'
            with self.subTest(version=version):
                if suffix in ('00', '01', '1+build'):
                    with self.assertRaises(ValueError):
                        verify.release_version('ui-v' + version)
                else:
                    self.assertEqual(verify.release_version('ui-v' + version), version)

    def test_only_the_matching_attachment_pair_is_accepted_in_either_order(self):
        for version, prerelease in [('1.2.3', False), ('1.2.3-rc.0', True)]:
            tag = 'ui-v' + version
            package = f'pubinfo-ui-{version}.tgz'
            checksum = package + '.sha256'
            choices = [package, checksum, 'pubinfo-ui-1.2.4.tgz', 'other.tgz']
            for size in range(4):
                for names in product(choices, repeat=size):
                    for draft, flag in product((False, True, 0), (False, True, 0, 1)):
                        release = {'tagName': tag, 'isDraft': draft, 'isPrerelease': flag,
                                   'assets': [{'name': name} for name in names]}
                        pair = names in ((package, checksum), (checksum, package))
                        with self.subTest(version=version, draft=draft, flag=flag, names=names):
                            if pair and draft is False and flag is prerelease:
                                self.assertEqual(verify.validate_release(release, tag), version)
                            else:
                                with self.assertRaises(ValueError):
                                    verify.validate_release(release, tag)

    def test_only_matching_packages_produce_release_outputs(self):
        # 模拟 GitHub 下载和 npm 查询，使用真实临时压缩包，失败时不写入后续发布参数。
        versions = [('1.2.3', 'latest'), ('1.2.3-rc.0', 'next')]
        base = self.directory
        variants = product(versions, (False, True), ('@pubinfo/ui', '@pubinfo/other'), (True, False))
        for index, ((version, channel), published, name, same_version) in enumerate(variants):
            tag = 'ui-v' + version
            self.directory = base / str(index)
            self.filename = f'pubinfo-ui-{version}.tgz'
            output = base / f'outputs-{index}'
            assets = [{'name': self.filename + suffix} for suffix in ('.sha256', '')]
            release = {'tagName': tag, 'isDraft': False, 'isPrerelease': channel == 'next', 'assets': assets}
            manifest = {**self.manifest, 'name': name, 'version': version if same_version else '1.2.4'}
            expected = []

            def download(command, *, check):
                self.assertTrue(check)
                self.assertEqual(Path(command[command.index('--dir') + 1]), self.directory)
                expected.extend(self.write_package(manifest))

            with (
                self.subTest(version=version, published=published, manifest=manifest),
                patch.dict(verify.os.environ, GITHUB_OUTPUT=str(output)),
                patch.object(verify.subprocess, 'check_output', return_value=json.dumps(release).encode()),
                patch.object(verify.subprocess, 'run', side_effect=download),
                patch.object(verify, 'already_published', return_value=published) as registry,
                patch('sys.stdout', new_callable=io.StringIO),
            ):
                if name != '@pubinfo/ui' or not same_version:
                    with self.assertRaises(ValueError):
                        verify.verify_release(tag, self.directory)
                    registry.assert_not_called()
                    self.assertFalse(output.exists())
                    continue
                verify.verify_release(tag, self.directory)
                digest, integrity = expected
                registry.assert_called_once_with(version, integrity)
                self.assertEqual(output.read_text().splitlines(), [
                    f'filename={self.filename}', f'sha256={digest}', f'npm_tag={channel}',
                    f'already_published={str(published).lower()}',
                ])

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

    def test_registry_duplicate(self):
        _, integrity = self.write_package()
        manifest = {'name': verify.PACKAGE_NAME, 'version': self.version, 'dist': {'integrity': integrity}}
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
