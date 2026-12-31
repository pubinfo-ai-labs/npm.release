# npm.release

本仓库用 GitHub Actions OIDC 向 npm 发布 UI 和五个独立页面包。构建在各自的源码仓库完成。本仓库只读取公开的 GitHub Release，不读取私有源码，也不保存 npm Token。

| npm 包 | GitHub Release 标签 | 发布环境 |
| --- | --- | --- |
| `@pubinfo/ui` | `ui-v<version>` | `npm-publish` |
| `@pubinfo/knowledge-remote` | `knowledge-remote-v<version>` | `npm-pages` |
| `@pubinfo/memory-remote` | `memory-remote-v<version>` | `npm-pages` |
| `@pubinfo/skills-remote` | `skills-remote-v<version>` | `npm-pages` |
| `@pubinfo/mcp-remote` | `mcp-remote-v<version>` | `npm-pages` |
| `@pubinfo/workflow-remote` | `workflow-remote-v<version>` | `npm-pages` |

## 发布

1. 在源码仓库测试、构建并检查包内容。UI 沿用已有的 `v<version>` 发布流程。页面按模块和版本分别交付，只有本次要发布的页面需要创建 Release。
2. 从本仓库的 `main` 创建对应标签的 Release，只附带一个 npm 压缩包和一个同名 SHA256 文件。发布后会自动触发 [publish.yml](.github/workflows/publish.yml)。Release 附件和日志都公开，只允许包含确认可公开发布的内容。
3. 校验任务使用 `main` 的脚本，核对标签、版本、附件、校验和、清单和 npm 已发布记录。相同版本与内容会跳过，版本相同但内容不同会失败。只有需要正式发布时，独立任务才会使用对应环境申请 OIDC 权限。任务按 ID 下载同一份包并复核 SHA256，不安装依赖或执行包内脚本。稳定版使用 `latest`，预发布版使用 `next`。

版本使用规范 SemVer，如 `1.2.3`、`1.2.3-rc.1`。不允许 `+build`。Release 预发布状态须与版本一致。举例，`knowledge-remote-v1.2.3` 的附件是 `pubinfo-knowledge-remote-1.2.3.tgz` 和 `pubinfo-knowledge-remote-1.2.3.tgz.sha256`。校验文件用 `sha256sum` 格式，包含 64 位十六进制 SHA256、两个空格、压缩包文件名和换行。

包内 `package/package.json` 的包名、版本必须与标签一致，并设置以下两项。

```json
{
  "repository": {
    "type": "git",
    "url": "git+https://github.com/pubinfo-ai-labs/npm.release.git"
  },
  "publishConfig": { "access": "public" }
}
```

页面包只接受上述字段、`name`、`version`、可选的 `description`、`files: ["dist"]` 及 `exports: {"./mf-manifest.json":"./dist/mf-manifest.json"}`。除包清单和可选的 README.md，文件都应在 `dist/`。必须提供 `THIRD-PARTY-NOTICE.txt`、与页面同名的 `mf-manifest.json` 模块、`module` 暴露项、入口和引用的静态资源。拒绝源码目录、链接、安装脚本、依赖、调试文件和私有配置。

npm provenance 证明发布工作流及实际上传的包。私有源码和构建过程仍由各源码仓库管理。

## 一次性配置

### GitHub

- 本仓库保持公开，保护默认分支 `main` 和工作流变更。仅授权发布人员或指定 GitHub App 创建对应标签，建议启用不可变 Release。
- 在 Settings → Environments 分别限制部署来源。两个环境都允许分支 `main` 用于手动重试。`npm-publish` 额外只允许标签 `ui-v*`。`npm-pages` 额外只允许 `knowledge-remote-v*`、`memory-remote-v*`、`skills-remote-v*`、`mcp-remote-v*`、`workflow-remote-v*`。
- 自动交付使用仅安装在本仓库、具有 Contents 写权限和默认 Metadata 读权限的 GitHub App，不允许绕过分支保护。在源仓库配置 `NPM_RELEASE_APP_CLIENT_ID` 变量和 `NPM_RELEASE_APP_PRIVATE_KEY` 密钥，只让交付任务使用。

### npm

在每个待发布包的 Settings → Trusted Publisher 中选择 GitHub Actions。Organization or user 填 `pubinfo-ai-labs`，Repository 填 `npm.release`，Workflow filename 填 `publish.yml`，Environment name 按上表填写。勾选 Allow npm publish，保留 Allow npm dist-tag 未选。

按 [npm Trusted Publishing 文档](https://docs.npmjs.com/trusted-publishers/)，新连接必须在 2 天内完成首次成功发布。请在包准备好后再建立连接。仅运行校验无法激活连接。首次发布后可按团队策略调整 Token 权限。

## 校验与重试

打开 Actions → Publish Pubinfo packages to npm → Run workflow，选择 `main` 并输入已发布的标签。默认开启 `dry_run`，只校验附件和 npm 已有记录，不申请 OIDC 权限。确认无误后关闭它才会尝试发布。同一产物不会重复提交，也不会改变 dist-tag。不要用其他产物复用同一版本。

本地执行以下检查不会创建 Release 或访问 npm。

```sh
python3 -B -m unittest discover -s tests -v
actionlint .github/workflows/*.yml
```
