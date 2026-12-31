#!/usr/bin/env python3
"""检查 UI 和独立页面包的 Release 及 npm 已发布版本，不执行包内代码。"""

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

REPOSITORY = 'pubinfo-ai-labs/npm.release'
PACKAGES = {'ui', 'knowledge-remote', 'memory-remote', 'skills-remote', 'mcp-remote', 'workflow-remote'}
PAGE_MANIFEST = 'package/dist/mf-manifest.json'
STATIC_FILE = re.compile(
    r'\.(?:html|m?js|css|json|wasm|avif|gif|ico|jpe?g|png|svg|webp|woff2?|ttf|otf|eot|mp[34]|webm|wav|ogg)$'
    r'|(?:^|[-.])(?:license|notice|readme)(?:\.(?:md|txt))?$', re.I)
PRIVATE_FILE = re.compile(r'(?:^|\.)(?:env|local|private|credentials|secrets?)\.(?:json|m?js)$', re.I)
REPOSITORY_URL = f'git+https://github.com/{REPOSITORY}.git'
REGISTRY = 'https://registry.npmjs.org'
# npm 不保留 SemVer 的 +build，因此只接收无构建元数据的规范版本。
VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?')


def validate_target(slug, version):
    if slug not in PACKAGES:
        raise ValueError('不支持此 Release 标签')
    match = VERSION.fullmatch(version) if len(version) <= 256 else None
    if not match or any(int(number) > 9007199254740991 for number in match.groups()[:3]):
        raise ValueError('Release 标签必须为 <包名>-v<version>，且采用 npm 支持的规范 SemVer')
    if match[4] and any(part.isdigit() and len(part) > 1 and part[0] == '0' for part in match[4].split('.')):
        raise ValueError('数字预发布标识不能有前导零')


def release_target(tag):
    slug, _, version = tag.partition('-v')
    validate_target(slug, version)
    return slug, version


def package_filename(version, slug='ui'):
    return f'pubinfo-{slug}-{version}.tgz'


def validate_release(release, tag):
    slug, version = release_target(tag)
    filename = package_filename(version, slug)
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


def check_page_path(parts, is_dir):
    if len(parts) == 2 and parts[1] in ('package.json', 'README.md') and not is_dir:
        return
    if parts[1] != 'dist' or any(
        part.startswith('.') or part.lower() in ('src', 'node_modules') or re.search(r'[:\x00-\x1f\x7f]', part)
        for part in parts[2:]
    ):
        raise ValueError('页面包仅允许静态文件、包清单和说明')
    name = parts[-1]
    if not is_dir and (not STATIC_FILE.search(name) or PRIVATE_FILE.search(name)
                       or name.lower() in ('package.json', 'mf-stats.json')):
        raise ValueError('页面包包含非静态文件或私有配置')


def validate_page(page, module, files):
    def require_file(name, directory=''):
        for part in (directory, name):
            if (not isinstance(part, str) or part.startswith('/') or '..' in part.split('/')
                    or re.search(r'[\\:%?#\s]', part)):
                raise ValueError('页面资源必须使用安全的相对路径')
        if not name or str(PurePosixPath('package/dist', directory, name)) not in files:
            raise ValueError('页面引用了缺失或为空的资源')

    if not isinstance(page, dict) or page.get('name') != module:
        raise ValueError('mf-manifest.json 的模块名与包名不符')
    require_file('THIRD-PARTY-NOTICE.txt')
    metadata = page.get('metaData')
    entry = metadata.get('remoteEntry') if isinstance(metadata, dict) else None
    if not isinstance(entry, dict):
        raise ValueError('mf-manifest.json 缺少入口')
    require_file(entry.get('name'), entry.get('path', ''))
    exposes, shared = page.get('exposes'), page.get('shared', [])
    if (not isinstance(exposes, list) or not isinstance(shared, list)
            or not all(isinstance(item, dict) for item in exposes + shared)
            or not any(item.get('name') == 'module' for item in exposes)):
        raise ValueError('mf-manifest.json 必须声明 module 并正确列出共享模块')
    for item in exposes + shared:
        assets = item.get('assets', {})
        if not isinstance(assets, dict) or not all(isinstance(group, dict) for group in assets.values()):
            raise ValueError('页面资源清单格式错误')
        for group in assets.values():
            for key in ('sync', 'async'):
                names = group.get(key, [])
                if not isinstance(names, list):
                    raise ValueError('页面资源列表格式错误')
                for name in names:
                    require_file(name)


def read_manifest(package_file, slug):
    manifests = {'package/package.json': None}
    if slug != 'ui':
        manifests[PAGE_MANIFEST] = None
    paths, files = set(), set()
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
            if slug != 'ui' and len(parts) > 1:
                check_page_path(parts, member.isdir())
            if not member.isdir() and member.size:
                files.add(name)
            if name in manifests:
                if member.isdir() or member.size > 1024 * 1024:
                    raise ValueError('清单必须为不超过 1 MiB 的普通文件')
                with archive.extractfile(member) as source:
                    manifests[name] = json.loads(source.read().decode('utf-8'), object_pairs_hook=unique_object)
    manifest = manifests['package/package.json']
    if not isinstance(manifest, dict):
        raise ValueError('压缩包必须包含唯一的 package/package.json')
    if slug != 'ui':
        validate_page(manifests[PAGE_MANIFEST], slug.removesuffix('-remote'), files)
    return manifest


def verify_package(directory, version, slug='ui'):
    validate_target(slug, version)
    filename = package_filename(version, slug)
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

    manifest = read_manifest(package_file, slug)
    expected = {
        'name': f'@pubinfo/{slug}',
        'version': version,
        'repository': {'type': 'git', 'url': REPOSITORY_URL},
        'publishConfig': {'access': 'public'},
    }
    if slug != 'ui':
        expected.update(files=['dist'], exports={'./mf-manifest.json': './dist/mf-manifest.json'})
        if manifest.keys() - expected.keys() - {'description'} or not isinstance(manifest.get('description', ''), str):
            raise ValueError('静态页面不允许脚本、依赖或其他额外字段')
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f'package.json 的 {key} 与发布协议不一致')
    if manifest.get('private', False) is not False or 'tag' in manifest:
        raise ValueError('包不能被标记为 private 或覆盖发布标签')
    integrity = 'sha512-' + base64.b64encode(sha512.digest()).decode('ascii')
    return digest, integrity


def already_published(version, integrity, slug='ui'):
    package_name = f'@pubinfo/{slug}'
    # 仅请求固定的公开 registry。只有 404 才表示版本不存在，其他错误一律停止。
    url = f'{REGISTRY}/{quote(package_name, safe="")}/{quote(version, safe="")}'
    try:
        with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=30) as response:
            manifest = json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    if (manifest.get('name') != package_name or manifest.get('version') != version
            or manifest.get('dist', {}).get('integrity') != integrity):
        raise ValueError('npm 中已存在此版本，但包的完整性校验不同；不会覆盖该版本')
    return True


def verify_release(tag, directory):
    slug, version = release_target(tag)
    filename = package_filename(version, slug)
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
    sha256, integrity = verify_package(directory, version, slug)
    published = already_published(version, integrity, slug)
    outputs = {
        'filename': filename,
        'environment': 'npm-publish' if slug == 'ui' else 'npm-pages',
        'sha256': sha256,
        'npm_tag': 'next' if '-' in version else 'latest',
        'already_published': str(published).lower(),
    }
    if output_file := os.environ.get('GITHUB_OUTPUT'):
        with open(output_file, 'a', encoding='utf-8') as output:
            for key, value in outputs.items():
                output.write(f'{key}={value}\n')
    print(f'@pubinfo/{slug}@{version} 校验通过；' + ('相同产物已发布，将跳过' if published else 'npm 尚无该版本'))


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
