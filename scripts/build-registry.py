#!/usr/bin/env python3
"""Deterministic builder and SHA-256 verifier for the get.yanxu.dev read-only package registry."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

REGISTRY_BASE_URL = "https://get.yanxu.dev/packages/v1"
CATEGORY_LABELS = {
    "web": "Web 与网络",
    "data": "数据与存储",
    "desktop": "桌面界面",
    "core-libs": "基础与工程库",
}


def run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_repo_at_commit(repo: str, tag: str, commit: str, local_repos_dir: Path | None, cache_dir: Path) -> Path:
    if local_repos_dir is not None:
        candidate = local_repos_dir / repo
        if candidate.is_dir():
            check = run(["git", "-C", str(candidate), "rev-parse", "-q", "--verify", f"{commit}^{{commit}}"], check=False)
            if check.returncode == 0:
                return candidate
    cloned = cache_dir / repo
    if not cloned.exists():
        run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                tag,
                f"https://github.com/yanxulang/{repo}.git",
                str(cloned),
            ]
        )
    resolved = run(["git", "-C", str(cloned), "rev-list", "-n", "1", "HEAD"]).stdout.strip()
    if resolved != commit:
        raise RuntimeError(f"{repo}@{tag}: expected commit {commit}, got {resolved}")
    return cloned


def stage_commit_tree(repo: str, repo_dir: Path, commit: str, stage: Path) -> None:
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    archive_proc = subprocess.Popen(
        ["git", "-C", str(repo_dir), "archive", "--format=tar", commit],
        stdout=subprocess.PIPE,
    )
    assert archive_proc.stdout is not None
    extract_proc = subprocess.Popen(["tar", "-xf", "-", "-C", str(stage)], stdin=archive_proc.stdout)
    archive_proc.stdout.close()
    rc_extract = extract_proc.wait()
    rc_archive = archive_proc.wait()
    if rc_archive != 0 or rc_extract != 0:
        raise RuntimeError(f"git archive failed for {repo}@{commit} (archive={rc_archive}, extract={rc_extract})")

    for dev_dir in (".github", "site", "benchmarks", "integration"):
        target = stage / dev_dir
        if target.exists():
            shutil.rmtree(target)

    for nested in list(stage.rglob("言序.toml")) + list(stage.rglob("言序.lock")):
        if nested.parent != stage:
            nested.unlink()

    root_lock = stage / "言序.lock"
    if root_lock.exists():
        root_lock.unlink()

    manifest_text = (stage / "言序.toml").read_text(encoding="utf-8")
    native_dir = stage / "native"
    if native_dir.exists() and '"native/' not in manifest_text:
        shutil.rmtree(native_dir)

    if repo == "yanxu-yanmai" and native_dir.exists():
        for child in list(native_dir.iterdir()):
            if child.name != "aarch64-apple-darwin":
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()

    for dotfile in (".gitignore", ".gitattributes"):
        dot_path = stage / dotfile
        if dot_path.exists():
            dot_path.unlink()


def verify_archive_structure(archive_path: Path, repo: str) -> None:
    with tarfile.open(archive_path, "r:gz") as tf:
        names = tf.getnames()
        if "package/言序.toml" not in names:
            raise RuntimeError(f"{repo}: missing package/言序.toml in archive")
        tomls = [n for n in names if n == "言序.toml" or n.endswith("/言序.toml")]
        if tomls != ["package/言序.toml"]:
            raise RuntimeError(f"{repo}: archive must contain exactly one root manifest, got {tomls}")
        bad = [
            n
            for n in names
            if n in (".", "./")
            or "/.yanxu/" in n
            or (n.endswith("/言序.lock") and n != "package/言序.lock")
        ]
        if bad:
            raise RuntimeError(f"{repo}: unexpected entries in archive: {bad}")


def pack_with_yanxu(yanxu_bin: Path, stage: Path, out_file: Path) -> dict:
    payload = json.dumps(
        {
            "operation": "pack",
            "path": str(stage),
            "output": str(out_file),
            "offline": False,
        },
        ensure_ascii=False,
    )
    res = run([str(yanxu_bin), "包", "协议", payload])
    data = json.loads(res.stdout)
    if not data.get("ok"):
        raise RuntimeError(f"yanxu pack failed for {stage}: {data}")
    return data["result"]


def verify_external_package(index_path: Path, pkg_name: str, expected_latest: str, tmp_dir: Path) -> None:
    index = json.loads(index_path.read_text(encoding="utf-8"))
    versions = index.get("versions", [])
    if not any(v.get("version") == expected_latest for v in versions):
        raise RuntimeError(f"{pkg_name}: expected version {expected_latest} missing in {index_path}")
    for item in versions:
        ver = item["version"]
        url = item["url"]
        expected_sha = item["checksum"]
        target = tmp_dir / f"{pkg_name}-{ver}.tar.gz"
        urllib.request.urlretrieve(url, target)
        actual_sha = sha256_file(target)
        target.unlink()
        if actual_sha.lower() != expected_sha.lower():
            raise RuntimeError(f"{pkg_name}@{ver}: checksum mismatch expected={expected_sha} actual={actual_sha}")


def verify_local_resolve_smoke(yanxu_bin: Path, packages_dir: Path, sample_names: list[str], tmp_dir: Path) -> None:
    """Verify yanxu can resolve and validate unpacked registry archives for both ASCII and Chinese names."""
    local_reg = tmp_dir / "smoke-registry"
    local_reg.mkdir(parents=True, exist_ok=True)
    for name in sample_names:
        idx = json.loads((packages_dir / "v1" / name / "index.json").read_text(encoding="utf-8"))
        latest = idx["versions"][-1]
        ver = latest["version"]
        archive_name = latest["url"].rsplit("/", 1)[-1]
        archive_src = packages_dir / "v1" / "archives" / archive_name
        pkg_dir = local_reg / name
        pkg_dir.mkdir(parents=True, exist_ok=True)
        stage_extract = tmp_dir / f"extract-{archive_name}"
        if stage_extract.exists():
            shutil.rmtree(stage_extract)
        stage_extract.mkdir(parents=True)
        with tarfile.open(archive_src, "r:gz") as tf:
            tf.extractall(stage_extract, filter="data")
        shutil.move(str(stage_extract / "package"), str(pkg_dir / ver))
        (pkg_dir / "index.json").write_text(
            json.dumps(
                {
                    "versions": [
                        {
                            "version": ver,
                            "url": ver,
                            "checksum": latest["checksum"],
                            "yanked": False,
                            "vulnerabilities": [],
                        }
                    ]
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    consumer = tmp_dir / "smoke-consumer"
    (consumer / "src").mkdir(parents=True)
    (consumer / "言序.toml").write_text(
        "[包]\n格式 = 2\n名称 = \"registry-smoke\"\n版本 = \"0.1.0\"\n言序 = \">=1.2.1\"\n入口 = \"src/主.yx\"\n\n"
        "[依赖]\n\n[权限]\n文件 = []\n网络 = []\n",
        encoding="utf-8",
    )
    (consumer / "src" / "主.yx").write_text("印（「ok」）；\n", encoding="utf-8")
    for idx_i, name in enumerate(sample_names):
        edit_req = json.dumps(
            {
                "operation": "edit",
                "path": str(consumer),
                "alias": f"dep_{idx_i}",
                "package": name,
                "source": "registry",
                "source_value": f"file://{local_reg}",
                "version": "^1.0",
                "development": False,
            },
            ensure_ascii=False,
        )
        edit_res = run([str(yanxu_bin), "包", "协议", edit_req])
        edit_data = json.loads(edit_res.stdout)
        if not edit_data.get("ok"):
            raise RuntimeError(f"Smoke edit failed for {name}: {edit_data}")
    req = json.dumps({"operation": "resolve", "path": str(consumer), "offline": False}, ensure_ascii=False)
    res = run([str(yanxu_bin), "包", "协议", req])
    data = json.loads(res.stdout)
    if not data.get("ok"):
        raise RuntimeError(f"Smoke resolve failed: {data}")
    print(f"Smoke resolve OK for {sample_names} ({len(data['result']['packages'])} locked packages)")


def render_packages_html(catalog: dict, community_index: dict | None = None) -> str:
    official_packages = catalog["packages"]
    community_packages = [
        p for p in (community_index or {}).get("packages", []) if p.get("tier") == "community"
    ]
    counts = {"all": len(official_packages) + len(community_packages), "community": len(community_packages)}
    for p in official_packages:
        counts[p["category"]] = counts.get(p["category"], 0) + 1

    cards_html = []
    for p in official_packages:
        name_esc = html.escape(p["name"])
        repo_esc = html.escape(f"yanxulang/{p['repo']}")
        desc_esc = html.escape(p["description"])
        ver_esc = html.escape(p["version"])
        lic_esc = html.escape(p["license"])
        min_yx = html.escape(p["minimum_yanxu"] or ">=1.1.12")
        cat = p["category"]
        cat_label = html.escape(CATEGORY_LABELS.get(cat, cat))
        native_badge = '<span class="badge badge-native">含原生扩展</span>' if p["native"] else '<span class="badge">纯言序</span>'
        cmd_esc = html.escape(p["install_command"])
        idx_url = html.escape(p["index_url"])
        repo_url = html.escape(p["repository_url"])
        docs_url = html.escape(p["docs_url"])
        search_blob = html.escape(f"{p['name']} {p['repo']} yanxulang/{p['repo']} {p['description']} {cat_label} 官方".lower())
        cards_html.append(
            f"""      <article class="pkg-card" data-category="{html.escape(cat)}" data-tier="official" data-search="{search_blob}">
        <div class="pkg-top">
          <div>
            <h3>{name_esc}</h3>
            <p class="pkg-repo">{repo_esc}</p>
          </div>
          <span class="pkg-ver">v{ver_esc}</span>
        </div>
        <p class="pkg-desc">{desc_esc}</p>
        <div class="pkg-badges">
          <span class="badge badge-official">官方认证</span>
          <span class="badge badge-cat">{cat_label}</span>
          {native_badge}
          <span class="badge">{lic_esc}</span>
          <span class="badge">言序 {min_yx}</span>
        </div>
        <div class="pkg-cmd">
          <code>{cmd_esc}</code>
          <button type="button" class="copy-btn" data-copy="{cmd_esc}" aria-label="复制安装命令">复制</button>
        </div>
        <div class="pkg-links">
          <a href="{docs_url}">文档 ↗</a>
          <a href="{repo_url}">仓库 ↗</a>
          <a href="{idx_url}">index.json</a>
        </div>
      </article>"""
        )

    for p in community_packages:
        name_esc = html.escape(str(p.get("name", p.get("repo", ""))))
        full_esc = html.escape(str(p.get("full_name", "")))
        desc_esc = html.escape(str(p.get("description", "")))
        ver_esc = html.escape(str(p.get("version", "0.0.0")))
        lic_esc = html.escape(str(p.get("license", "")))
        min_yx = html.escape(str(p.get("yanxu", ">=1.0.0")))
        native_badge = '<span class="badge badge-native">含原生扩展</span>' if p.get("native") else '<span class="badge">纯言序</span>'
        stars = int(p.get("stars") or 0)
        cmd_esc = html.escape(str(p.get("install_command", f"yanbao add {p.get('full_name', '')}")))
        repo_url = html.escape(str(p.get("repository_url", "")))
        docs_url = html.escape(str(p.get("docs_url") or p.get("repository_url", "")))
        search_blob = html.escape(
            f"{p.get('name', '')} {p.get('repo', '')} {p.get('full_name', '')} {p.get('description', '')} 社区".lower()
        )
        cards_html.append(
            f"""      <article class="pkg-card" data-category="community" data-tier="community" data-search="{search_blob}">
        <div class="pkg-top">
          <div>
            <h3>{name_esc}</h3>
            <p class="pkg-repo">{full_esc}</p>
          </div>
          <span class="pkg-ver">v{ver_esc}</span>
        </div>
        <p class="pkg-desc">{desc_esc}</p>
        <div class="pkg-badges">
          <span class="badge">社区生态 · ★ {stars}</span>
          {native_badge}
          <span class="badge">{lic_esc}</span>
          <span class="badge">言序 {min_yx}</span>
        </div>
        <div class="pkg-cmd">
          <code>{cmd_esc}</code>
          <button type="button" class="copy-btn" data-copy="{cmd_esc}" aria-label="复制安装命令">复制</button>
        </div>
        <div class="pkg-links">
          <a href="{docs_url}">主页 ↗</a>
          <a href="{repo_url}">GitHub ↗</a>
        </div>
      </article>"""
        )

    packages = official_packages

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>言序官方只读包注册表 · get.yanxu.dev</title>
  <meta name="description" content="言序官方只读包注册表（v1）：全部 {len(packages)} 个官方生态库的确定性归档与 SHA-256 校验索引。" />
  <style>
    :root {{
      color-scheme: light dark;
      --paper: #f7f4ed;
      --surface: #fdfbf7;
      --surface-alt: #f0ebe0;
      --ink: #1a1917;
      --muted: #5d5b54;
      --line: rgba(26, 25, 23, 0.12);
      --accent: #a9362a;
      --accent-soft: rgba(169, 54, 42, 0.1);
      --mono: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
      --serif: "Songti SC", "STSong", "Noto Serif CJK SC", Georgia, serif;
      --sans: Inter, -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --paper: #141513;
        --surface: #1b1d19;
        --surface-alt: #232620;
        --ink: #f1eee7;
        --muted: #a6a59d;
        --line: rgba(241, 238, 231, 0.13);
        --accent: #e06a5c;
        --accent-soft: rgba(224, 106, 92, 0.14);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: radial-gradient(circle at 88% 0%, var(--accent-soft), transparent 32rem), var(--paper);
      color: var(--ink);
      font-family: var(--sans);
      line-height: 1.6;
      -webkit-font-smoothing: antialiased;
    }}
    .wrap {{ width: min(calc(100% - 2.5rem), 72rem); margin: 0 auto; }}
    header {{ padding: 2.5rem 0 2rem; border-bottom: 1px solid var(--line); }}
    .eyebrow {{ font-size: 0.78rem; letter-spacing: 0.14em; text-transform: uppercase; color: var(--accent); font-weight: 700; margin: 0 0 0.6rem; }}
    h1 {{ font-family: var(--serif); font-size: clamp(2rem, 4vw, 3rem); line-height: 1.15; margin: 0 0 0.85rem; letter-spacing: -0.02em; }}
    .lede {{ color: var(--muted); max-width: 48rem; margin: 0 0 1.4rem; font-size: 1.02rem; }}
    .top-links {{ display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; }}
    .top-links a {{
      display: inline-flex; align-items: center; gap: 0.35rem;
      padding: 0.45rem 0.9rem; border-radius: 999px; border: 1px solid var(--line);
      background: var(--surface); color: var(--ink); text-decoration: none; font-size: 0.86rem; font-weight: 600;
    }}
    .top-links a.primary {{ background: var(--accent); color: #fff; border-color: transparent; }}
    .controls {{
      display: flex; flex-wrap: wrap; gap: 0.75rem; align-items: center; justify-content: space-between;
      margin: 1.75rem 0 1.25rem;
    }}
    .filters {{ display: flex; flex-wrap: wrap; gap: 0.45rem; }}
    .filter-btn {{
      padding: 0.42rem 0.85rem; border-radius: 999px; border: 1px solid var(--line);
      background: var(--surface); color: var(--muted); font: inherit; font-size: 0.84rem; font-weight: 600; cursor: pointer;
    }}
    .filter-btn.is-active {{ background: var(--ink); color: var(--paper); border-color: var(--ink); }}
    #search {{
      min-width: 16rem; flex: 1 1 16rem; max-width: 24rem;
      padding: 0.55rem 0.9rem; border-radius: 0.65rem; border: 1px solid var(--line);
      background: var(--surface); color: var(--ink); font: inherit; font-size: 0.9rem;
    }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(20rem, 1fr)); gap: 1rem; padding-bottom: 3.5rem; }}
    .pkg-card {{
      display: flex; flex-direction: column; gap: 0.75rem;
      padding: 1.15rem 1.2rem; border-radius: 0.9rem; border: 1px solid var(--line);
      background: var(--surface);
      transition: transform 150ms ease, border-color 150ms ease;
    }}
    .pkg-card:hover {{ transform: translateY(-2px); border-color: color-mix(in srgb, var(--accent) 45%, var(--line)); }}
    .pkg-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 0.75rem; }}
    .pkg-top h3 {{ margin: 0; font-family: var(--serif); font-size: 1.25rem; line-height: 1.2; }}
    .pkg-repo {{ margin: 0.15rem 0 0; font-family: var(--mono); font-size: 0.76rem; color: var(--muted); }}
    .pkg-ver {{
      font-family: var(--mono); font-size: 0.78rem; font-weight: 700;
      padding: 0.18rem 0.5rem; border-radius: 0.4rem; background: var(--accent-soft); color: var(--accent);
    }}
    .pkg-desc {{ margin: 0; color: var(--muted); font-size: 0.9rem; flex: 1; }}
    .pkg-badges {{ display: flex; flex-wrap: wrap; gap: 0.35rem; }}
    .badge {{
      font-size: 0.72rem; padding: 0.14rem 0.48rem; border-radius: 0.35rem;
      background: var(--surface-alt); color: var(--muted); font-weight: 600;
    }}
    .badge-native {{ background: var(--accent-soft); color: var(--accent); }}
    .pkg-cmd {{
      display: flex; align-items: center; gap: 0.5rem;
      padding: 0.45rem 0.6rem; border-radius: 0.55rem; background: var(--surface-alt); border: 1px solid var(--line);
    }}
    .pkg-cmd code {{
      flex: 1; overflow-x: auto; white-space: nowrap; font-family: var(--mono); font-size: 0.76rem;
    }}
    .copy-btn {{
      flex: none; border: 1px solid var(--line); background: var(--surface); color: var(--ink);
      border-radius: 0.4rem; padding: 0.22rem 0.55rem; font-size: 0.74rem; font-weight: 600; cursor: pointer;
    }}
    .pkg-links {{ display: flex; gap: 0.9rem; font-size: 0.82rem; font-weight: 600; }}
    .pkg-links a {{ color: var(--accent); text-decoration: none; }}
    .pkg-links a:hover {{ text-decoration: underline; }}
    footer {{ border-top: 1px solid var(--line); padding: 1.5rem 0 2.5rem; color: var(--muted); font-size: 0.85rem; }}
    .hidden {{ display: none !important; }}
  </style>
</head>
<body>
  <header>
    <div class="wrap">
      <p class="eyebrow">Yanxu Official Read-Only Registry · v1</p>
      <h1>言序官方包注册表</h1>
      <p class="lede">
        收录全部 {len(packages)} 个官方生态库的确定性归档与 SHA-256 校验索引。所有制品均由官方 <code>yanxu 1.2.1</code> 在 GitHub Actions 从不可变提交哈希可复现构建，并在部署前逐一校验摘要。
      </p>
      <div class="top-links">
        <a class="primary" href="https://docs.yanxu.dev/tooling/package-manager/">言包使用指南 ↗</a>
        <a href="v1/catalog.json">catalog.json</a>
        <a href="v1/community-index.json">community-index.json</a>
        <a href="https://yanxu.dev/">返回官网 ↗</a>
        <a href="https://github.com/yanxulang/get">索引仓库 ↗</a>
      </div>
    </div>
  </header>
  <main class="wrap">
    <div class="controls">
      <div class="filters" role="group" aria-label="分类筛选">
        <button type="button" class="filter-btn is-active" data-cat="all">全部 ({counts["all"]})</button>
        <button type="button" class="filter-btn" data-cat="web">Web 与网络 ({counts.get("web", 0)})</button>
        <button type="button" class="filter-btn" data-cat="data">数据与存储 ({counts.get("data", 0)})</button>
        <button type="button" class="filter-btn" data-cat="desktop">桌面界面 ({counts.get("desktop", 0)})</button>
        <button type="button" class="filter-btn" data-cat="core-libs">基础与工程库 ({counts.get("core-libs", 0)})</button>
        <button type="button" class="filter-btn" data-cat="community">社区生态 ({counts.get("community", 0)})</button>
      </div>
      <input id="search" type="search" placeholder="搜索包名、owner/repo 或用途…" aria-label="搜索言序包" />
    </div>
    <section class="grid" id="pkg-grid">
{chr(10).join(cards_html)}
    </section>
  </main>
  <footer>
    <div class="wrap">
      官方只读注册表：<code>{REGISTRY_BASE_URL}</code> · 社区包直接托管于 GitHub（为仓库添加 <code>yanxu-package</code> topic 与根目录格式 2 <code>言序.toml</code> 即自动收录），使用 <code>yanbao add &lt;owner&gt;/yanxu-&lt;包名&gt;</code> 安装。
    </div>
  </footer>
  <script>
    const buttons = document.querySelectorAll('.filter-btn');
    const search = document.getElementById('search');
    const cards = document.querySelectorAll('.pkg-card');
    let activeCat = 'all';
    function update() {{
      const q = search.value.trim().toLowerCase();
      cards.forEach((card) => {{
        const catOk = activeCat === 'all' || card.dataset.category === activeCat;
        const textOk = !q || card.dataset.search.includes(q);
        card.classList.toggle('hidden', !(catOk && textOk));
      }});
    }}
    buttons.forEach((btn) => btn.addEventListener('click', () => {{
      buttons.forEach((b) => b.classList.remove('is-active'));
      btn.classList.add('is-active');
      activeCat = btn.dataset.cat;
      update();
    }}));
    search.addEventListener('input', update);
    document.querySelectorAll('.copy-btn').forEach((btn) => btn.addEventListener('click', async () => {{
      try {{
        await navigator.clipboard.writeText(btn.dataset.copy);
        btn.textContent = '已复制';
        setTimeout(() => btn.textContent = '复制', 1500);
      }} catch {{}}
    }}));
  </script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and verify get.yanxu.dev official package registry")
    parser.add_argument("--yanxu-bin", required=True, type=Path, help="Path to pinned official yanxu binary")
    parser.add_argument("--root", default=Path(__file__).resolve().parent.parent, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path, help="Public output directory (e.g. public)")
    parser.add_argument("--local-repos-dir", type=Path, default=None, help="Optional directory containing local clones")
    parser.add_argument("--community-index", type=Path, default=None, help="Optional path to community-index.json")
    parser.add_argument("--skip-external-download", action="store_true", help="Skip downloading external URLs (local fast test)")
    args = parser.parse_args()

    sources_path = args.root / "registry" / "sources.json"
    registry_v1 = args.root / "registry" / "v1"
    sources = json.loads(sources_path.read_text(encoding="utf-8"))

    packages_out = args.out_dir / "packages"
    v1_out = packages_out / "v1"
    archives_out = v1_out / "archives"
    if packages_out.exists():
        shutil.rmtree(packages_out)
    shutil.copytree(registry_v1, v1_out)
    archives_out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="yanxu-registry-build-") as td:
        tmp = Path(td)
        clone_cache = tmp / "clones"
        clone_cache.mkdir()
        stage_base = tmp / "stage"
        stage_base.mkdir()

        for pkg in sources["packages"]:
            name = pkg["name"]
            mode = pkg["mode"]
            index_path = registry_v1 / name / "index.json"
            if not index_path.is_file():
                raise RuntimeError(f"Missing index.json for {name}: {index_path}")
            index_data = json.loads(index_path.read_text(encoding="utf-8"))

            if mode == "external":
                if not args.skip_external_download:
                    verify_external_package(index_path, name, pkg["version"], tmp)
                    print(f"OK  external  {name:18s} v{pkg['version']}")
                else:
                    print(f"CHK external  {name:18s} v{pkg['version']} (download skipped)")
                continue

            if mode != "git-pack":
                raise RuntimeError(f"Unsupported package mode: {mode}")

            repo = pkg["repo"]
            tag = pkg["tag"]
            commit = pkg["commit"]
            version = pkg["version"]
            expected_sha = pkg["checksum"]
            asset_name = f"{repo}-{version}-package.tar.gz"
            expected_url = f"{REGISTRY_BASE_URL}/archives/{asset_name}"

            matched = [v for v in index_data.get("versions", []) if v.get("version") == version]
            if len(matched) != 1:
                raise RuntimeError(f"{name}: expected 1 entry for {version} in {index_path}")
            if matched[0]["checksum"].lower() != expected_sha.lower():
                raise RuntimeError(f"{name}: index.json checksum != sources.json checksum")
            if matched[0]["url"] != expected_url:
                raise RuntimeError(f"{name}: index.json url {matched[0]['url']} != {expected_url}")

            repo_dir = ensure_repo_at_commit(repo, tag, commit, args.local_repos_dir, clone_cache)
            stage_dir = stage_base / repo
            stage_commit_tree(repo, repo_dir, commit, stage_dir)

            out_archive = archives_out / asset_name
            pack_with_yanxu(args.yanxu_bin, stage_dir, out_archive)
            verify_archive_structure(out_archive, repo)
            actual_sha = sha256_file(out_archive)
            if actual_sha.lower() != expected_sha.lower():
                raise RuntimeError(
                    f"{name}@{version} ({repo}): deterministic checksum mismatch!\n"
                    f"  expected: {expected_sha}\n"
                    f"  actual:   {actual_sha}"
                )
            (archives_out / f"{repo}-{version}-package.sha256").write_text(
                f"{actual_sha}  {asset_name}\n",
                encoding="utf-8",
            )
            size_kb = out_archive.stat().st_size / 1024
            print(f"OK  git-pack  {name:18s} ({repo:17s} v{version}) {size_kb:8.1f} KB  sha={actual_sha[:12]}")

        # Verify catalog.json matches sources.json
        catalog = json.loads((registry_v1 / "catalog.json").read_text(encoding="utf-8"))
        if catalog.get("package_count") != len(sources["packages"]) or len(catalog.get("packages", [])) != len(sources["packages"]):
            raise RuntimeError("catalog.json package_count mismatch")
        catalog_by_name = {item["name"]: item for item in catalog["packages"]}
        for pkg in sources["packages"]:
            item = catalog_by_name.get(pkg["name"])
            if item is None:
                raise RuntimeError(f"catalog.json missing package {pkg['name']}")
            if item["version"] != pkg["version"] or item["checksum"].lower() != pkg["checksum"].lower():
                raise RuntimeError(f"catalog.json mismatch for {pkg['name']}")

        # Smoke test real yanxu resolution on ASCII + Chinese packages (including native package)
        verify_local_resolve_smoke(args.yanxu_bin, packages_out, ["yanxu-http", "言据", "言验"], tmp)

        community_index = None
        if args.community_index is not None and args.community_index.is_file():
            community_index = json.loads(args.community_index.read_text(encoding="utf-8"))

        # Render human-readable registry browse page
        (packages_out / "index.html").write_text(
            render_packages_html(catalog, community_index),
            encoding="utf-8",
        )
        community_n = (community_index or {}).get("community_count", 0)
        print(
            f"\nRegistry ready at {packages_out} "
            f"({len(sources['packages'])} official + {community_n} community packages verified)"
        )


if __name__ == "__main__":
    main()
