# 言序安装入口与官方只读包注册表

此仓库通过 GitHub Pages 发布言序、言包的短安装地址以及官方只读包注册表（`v1`）：

- `https://get.yanxu.dev`：言序 macOS / Linux 安装器
- `https://get.yanxu.dev/windows`：言序 Windows PowerShell 安装器
- `https://get.yanxu.dev/yanbao`：言包 macOS / Linux 安装器
- `https://get.yanxu.dev/yanbao/windows`：言包 Windows PowerShell 安装器
- `https://get.yanxu.dev/packages/`：官方只读包注册表浏览页（24 个官方生态库）
- `https://get.yanxu.dev/packages/v1/catalog.json`：官方 24 库机器可读目录
- `https://get.yanxu.dev/packages/v1/<包名>/index.json`：逐包版本与 SHA-256 校验索引

## 确定性构建与安全校验

1. `registry/sources.json` 将全部 24 个官方库固定到不可变 40 位 Git 提交哈希或正式 Release 资产与 64 位 SHA-256 摘要。
2. GitHub Actions（`.github/workflows/pages.yml`）在每次 PR 校验、合并部署与每日定时刷新时，都会下载经过 SHA-256 校验的官方 `yanxu 1.2.1`，调用 `scripts/build-registry.py` 从固定提交逐字节复现每个包的确定性归档，并核对全部 24 份摘要以及执行 `yanxu` 真实解析冒烟；任意 1 字节偏差均会直接中止部署。
3. 使用言包 `0.8.0` 及以上版本时，可直接从官方只读注册表安装：

```sh
yanbao add yanxu-web --official --version "^1.1"
yanbao add 言验 --official --version "^1.1"
```
