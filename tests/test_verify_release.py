import base64
import hashlib
import io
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
