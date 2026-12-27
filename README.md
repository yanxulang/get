# 言序安装入口与官方只读包注册表

此仓库通过 GitHub Pages 发布言序、言包的短安装地址以及官方只读包注册表（`v1`）：

- `https://get.yanxu.dev`：言序 macOS / Linux 安装器
- `https://get.yanxu.dev/windows`：言序 Windows PowerShell 安装器
- `https://get.yanxu.dev/yanbao`：言包 macOS / Linux 安装器
- `https://get.yanxu.dev/yanbao/windows`：言包 Windows PowerShell 安装器
- `https://get.yanxu.dev/packages/`：官方 24 库 + GitHub 社区生态包浏览页
- `https://get.yanxu.dev/packages/v1/catalog.json`：官方 24 库机器可读目录
- `https://get.yanxu.dev/packages/v1/community-index.json`：官方 24 库 + 全网带 `yanxu-package` topic 合规 GitHub 社区包聚合索引（每 6 小时自动刷新）
- `https://get.yanxu.dev/packages/v1/<包名>/index.json`：官方库逐包版本与 SHA-256 校验索引

## 确定性构建与安全校验

1. `registry/sources.json` 将全部 24 个官方库固定到不可变 40 位 Git 提交哈希或正式 Release 资产与 64 位 SHA-256 摘要。
2. GitHub Actions（`.github/workflows/pages.yml`）在每次 PR 校验、合并部署与每 6 小时定时刷新时，都会下载经过 SHA-256 校验的官方 `yanxu 1.2.1`，调用 `scripts/build-registry.py` 从固定提交逐字节复现每个官方包的确定性归档，并核对全部 24 份摘要以及执行 `yanxu` 真实解析冒烟；同时运行 `scripts/build-community-index.py` 自动扫描全网带 `yanxu-package` topic 的公开仓库，校验根目录格式 2 `言序.toml` 后输出 `community-index.json`。
3. 社区开发者无需自建服务器或提交人工审批，只要在公开 GitHub 仓库中添加 `yanxu-package` topic 与合法根目录 `言序.toml`，即可被自动收录并供所有用户直接使用：

```sh
yanbao add yanxu-web --official --version "^1.1"
yanbao add 言验 --official --version "^1.1"
yanbao add owner/yanxu-example
```
