# npm.release

本仓库仅负责发布 Pubinfo 的 npm 包。目前发布 `@pubinfo/ui`；UI 源代码、开发和构建仍在私有的 `pubinfo-ai-labs/ui` 仓库。本仓库不保存 UI 源代码，不读取私有仓库，也不保存 npm Token。

## 发布流程

1. `ui` 仓库发布 `v<version>` 版本，通过检查并构建 npm 包。
2. 私有仓库中的发布流程使用 GitHub App 创建本仓库的 `ui-v<version>` Release，并上传 `pubinfo-ui-<version>.tgz` 和 `pubinfo-ui-<version>.tgz.sha256`。GitHub App 只安装在本仓库，授予 `Contents: write`（及默认的 Metadata: read）。私钥保存在 `ui` 的 Actions Secret `NPM_RELEASE_APP_PRIVATE_KEY` 中，Client ID 保存在 `NPM_RELEASE_APP_CLIENT_ID` 变量中。
3. Release 发布事件自动触发 `publish.yml`。工作流校验标签、SHA256、包名、版本和清单，再使用 GitHub Actions OIDC 将压缩包直接发布到 npm。稳定版使用 `latest`，预发布版使用 `next`；相同版本、相同产物的重复执行会跳过，已存在但产物不同则失败。流程不安装包的依赖、不执行包内脚本。

`<version>` 须为规范 SemVer，如 `0.2.0`、`0.2.0-rc.1`；不使用 `+build`（npm 发布时不保留该元数据）。GitHub Release 的预发布状态须与 SemVer 一致，压缩包和校验文件必须是唯二的附件。校验文件采用 `sha256sum` 格式，即 64 位十六进制 SHA256、两个空格、压缩包文件名和换行。

压缩包的 `package/package.json` 必须包含：

```json
{
  "name": "@pubinfo/ui",
  "version": "0.2.0",
  "repository": {
    "type": "git",
    "url": "git+https://github.com/pubinfo-ai-labs/npm.release.git"
  },
  "publishConfig": { "access": "public" }
}
```

公开仓库的 npm provenance 证明此发布工作流及上传的包，不表示私有 UI 源码已公开或可由外部重新构建。Release 附件和 Actions 日志均公开，应只上传原本计划发布到 npm 的内容。

## 一次性配置

### GitHub

- 本仓库须为公开仓库，默认分支为 `main`，保护 `main` 的推送和工作流变更，不允许发布 App 绕过分支保护。仅授权发布人员或 App 创建 `ui-v*` 标签，建议启用不可变 Release。
- 在 Settings → Environments 创建 `npm-publish`，将部署分支及标签限制为 `main` 和 `ui-v*`。如需全自动发布，不配置必须人工批准的规则。发布流程使用 GitHub-hosted runner，不需要私有 runner。

### npm

在 [`@pubinfo/ui` 包页面](https://www.npmjs.com/package/@pubinfo/ui) → Settings → Trusted Publisher 中配置：

| 字段 | 值 |
| --- | --- |
| Publisher | GitHub Actions |
| Label（可选） | Pubinfo npm release |
| Organization or user | `pubinfo-ai-labs` |
| Repository | `npm.release` |
| Workflow filename | `publish.yml` |
| Environment name | `npm-publish` |
| Allow npm publish | 勾选 |
| Allow npm dist-tag | 不勾选 |

新建连接必须在 **2 天内完成首次成功发布**，否则连接过期，须删除后重新创建。应在下一个实际版本已准备好时配置；创建连接或仅执行校验不算成功发布。首次 OIDC 发布成功后，可在 npm 的 Publishing access 中要求 2FA 并禁止 bypass 2FA 的 Token，撤销不再需要的旧 npm 发布 Token。

官方文档：[npm Trusted Publishing](https://docs.npmjs.com/trusted-publishers/)。

## 重试和验证

如果 npm 发布失败，在 Actions → Publish @pubinfo/ui to npm → Run workflow 中选择 `main` 并填写已经发布的 `ui-v<version>` 标签。`dry_run` 默认开启，只下载并验证产物，查询当前 npm 版本，不申请 OIDC 发布凭据；关闭后才尝试发布。已发布的同一产物不会重复提交，也不会改变 dist-tag。不要用不同产物复用同一版本。

本地校验不访问 npm 或创建 GitHub Release：

```sh
python3 -B -m unittest discover -s tests -v
actionlint .github/workflows/publish.yml
```
