#!/usr/bin/env python3
"""检查固定的 @pubinfo/ui Release 及 npm 已发布版本，不执行包内代码。"""

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPOSITORY = 'pubinfo-ai-labs/npm.release'
PACKAGE_NAME = '@pubinfo/ui'
REPOSITORY_URL = f'git+https://github.com/{REPOSITORY}.git'
REGISTRY = 'https://registry.npmjs.org'
# npm 不保留 SemVer 的 +build，因此只接收无构建元数据的规范版本。
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?')


def release_version(tag):
    version = tag.removeprefix('ui-v')
    match = VERSION.fullmatch(version) if tag.startswith('ui-v') and len(version) <= 256 else None
    if not match or any(int(number) > 9007199254740991 for number in match.groups()[:3]):
        raise ValueError('Release 标签必须为 ui-v<version>，且采用 npm 支持的规范 SemVer')
    if match[4] and any(part.isdigit() and len(part) > 1 and part[0] == '0' for part in match[4].split('.')):
        raise ValueError('数字预发布标识不能有前导零')
    return version


def package_filename(version):
    return f'pubinfo-ui-{version}.tgz'


def validate_release(release, tag):
    version = release_version(tag)
    filename = package_filename(version)
    if release.get('tagName') != tag or release.get('isDraft') is not False:
        raise ValueError('必须使用已发布的 Release，且标签完全匹配')
    if release.get('isPrerelease') is not ('-' in version):
        raise ValueError('Release 的预发布状态与版本不一致')
    names = sorted(asset['name'] for asset in release['assets'])
    if names != [filename, f'{filename}.sha256']:
        raise ValueError('Release 必须只包含对应版本的 tgz 和 sha256 两个附件')
    return version


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'JSON 中存在重复字段：{key!r}')
        result[key] = value
    return result


def read_manifest(package_file):
    manifest = None
    paths = set()
    # 只读 tar 流，不向文件系统解包，不跟随链接。
    with tarfile.open(package_file, 'r|gz') as archive:
        for member in archive:
            name = member.name.rstrip('/') if member.isdir() else member.name
            parts = name.split('/')
            if (parts[0] != 'package' or any(part in ('', '.', '..') for part in parts)
                    or '\\' in name or name in paths or (len(parts) == 1 and not member.isdir())):
                raise ValueError('压缩包包含不规范或重复的路径')
            if not (member.isdir() or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)):
                raise ValueError('压缩包只能包含普通文件和目录')
            paths.add(name)
            if name == 'package/package.json':
                if member.isdir() or member.size > 1024 * 1024:
                    raise ValueError('package.json 必须为不超过 1 MiB 的普通文件')
                with archive.extractfile(member) as source:
                    manifest = json.loads(source.read().decode('utf-8'), object_pairs_hook=unique_object)
    if not isinstance(manifest, dict):
        raise ValueError('压缩包必须包含唯一的 package/package.json')
    return manifest


def verify_package(directory, version):
    filename = package_filename(version)
    package_file = directory / filename
    checksum_file = directory / f'{filename}.sha256'
    if any(not path.is_file() or path.is_symlink() for path in (package_file, checksum_file)):
        raise ValueError('Release 附件缺失或不是普通文件')
    if checksum_file.stat().st_size != 64 + 2 + len(filename) + 1:
        raise ValueError('SHA256 文件格式错误')
    checksum = re.fullmatch(r'([a-fA-F0-9]{64})  ' + re.escape(filename) + r'\n', checksum_file.read_bytes().decode('ascii'))
    if not checksum:
        raise ValueError('SHA256 文件格式错误')
    sha256, sha512 = hashlib.sha256(), hashlib.sha512()
    with package_file.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            sha256.update(chunk)
            sha512.update(chunk)
    digest = sha256.hexdigest()
    if not hmac.compare_digest(checksum[1].lower(), digest):
        raise ValueError('tgz 文件的 SHA256 校验失败')

    manifest = read_manifest(package_file)
    expected = {
        'name': PACKAGE_NAME,
        'version': version,
        'repository': {'type': 'git', 'url': REPOSITORY_URL},
        'publishConfig': {'access': 'public'},
    }
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f'package.json 的 {key} 与发布协议不一致')
    if manifest.get('private', False) is not False or 'tag' in manifest:
        raise ValueError('包不能被标记为 private 或覆盖发布标签')
    integrity = 'sha512-' + base64.b64encode(sha512.digest()).decode('ascii')
    return digest, integrity


def already_published(version, integrity):
    # 仅请求固定的公开 registry。只有 404 才表示版本不存在，其他错误一律停止。
    url = f'{REGISTRY}/{quote(PACKAGE_NAME, safe="")}/{quote(version, safe="")}'
    try:
        with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=30) as response:
            manifest = json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    if (manifest.get('name') != PACKAGE_NAME or manifest.get('version') != version
            or manifest.get('dist', {}).get('integrity') != integrity):
        raise ValueError('npm 中已存在此版本，但包的完整性校验不同；不会覆盖该版本')
    return True


def verify_release(tag, directory):
    version = release_version(tag)
    filename = package_filename(version)
    release = json.loads(subprocess.check_output([
        'gh', 'release', 'view', tag, '--repo', REPOSITORY,
        '--json', 'tagName,isDraft,isPrerelease,assets',
    ]))
    validate_release(release, tag)
    directory.mkdir(parents=True, exist_ok=False)
    subprocess.run([
        'gh', 'release', 'download', tag, '--repo', REPOSITORY,
        '--dir', str(directory), '--pattern', filename, '--pattern', filename + '.sha256',
    ], check=True)
    sha256, integrity = verify_package(directory, version)
    published = already_published(version, integrity)
    outputs = {
        'filename': filename,
        'sha256': sha256,
        'npm_tag': 'next' if '-' in version else 'latest',
        'already_published': str(published).lower(),
    }
    if output_file := os.environ.get('GITHUB_OUTPUT'):
        with open(output_file, 'a', encoding='utf-8') as output:
            for key, value in outputs.items():
                output.write(f'{key}={value}\n')
    print(f'{PACKAGE_NAME}@{version} 校验通过；' + ('相同产物已发布，将跳过' if published else 'npm 尚无该版本'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('directory', type=Path, help='尚不存在的下载目录')
    args = parser.parse_args()
    try:
        verify_release(args.tag, args.directory)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f'发布校验失败：{error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
