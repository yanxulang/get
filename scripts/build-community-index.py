#!/usr/bin/env python3
"""Zero-server GitHub-as-Server community package indexer for get.yanxu.dev.

Combines the verified official 24-package catalog with public GitHub repositories
tagged with the `yanxu-package` topic that contain a valid root `言序.toml`
(format 2) manifest. Emits deterministic `community-index.json` (schema v1).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_API_BASE = "https://api.github.com"
GITHUB_RAW_BASE = "https://raw.githubusercontent.com"
OFFICIAL_ORG = "yanxulang"
TOPIC_NAME = "yanxu-package"
SEMVER_TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")


def _headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "yanxu-get-community-indexer/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_json(url: str, token: str | None, timeout: int = 20) -> Any:
    req = urllib.request.Request(url, headers=_headers(token))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_text(url: str, token: str | None, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers=_headers(token))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


BARE_SECTION_RE = re.compile(r"^(\s*\[+)([^\]\"'\s]+)(\]+\s*(?:#.*)?)$")
BARE_KEY_RE = re.compile(r"^(\s*)([^=\s\"'\[\]#][^=\[\]#]*?)(\s*=\s*.*)$")


def _quote_dotted_key(raw: str) -> str:
    parts = [part.strip() for part in raw.split(".")]
    quoted = []
    for part in parts:
        if part.isascii() and re.fullmatch(r"[A-Za-z0-9_-]+", part):
            quoted.append(part)
        else:
            escaped = part.replace("\\", "\\\\").replace('"', '\\"')
            quoted.append(f'"{escaped}"')
    return ".".join(quoted)


def _normalize_yanxu_toml(manifest_text: str) -> str:
    """Quote UTF-8 bare table/key names used by 言序.toml so Python 3.12 tomllib parses them."""
    out_lines: list[str] = []
    for line in manifest_text.splitlines():
        sec = BARE_SECTION_RE.match(line)
        if sec:
            out_lines.append(f"{sec.group(1)}{_quote_dotted_key(sec.group(2))}{sec.group(3)}")
            continue
        kv = BARE_KEY_RE.match(line)
        if kv:
            key_raw = kv.group(2).strip()
            if not key_raw.isascii():
                out_lines.append(f"{kv.group(1)}{_quote_dotted_key(key_raw)}{kv.group(3)}")
                continue
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def parse_manifest(manifest_text: str) -> dict[str, Any] | None:
    """Parse and validate a root 言序.toml manifest (format 2)."""
    try:
        data = tomllib.loads(_normalize_yanxu_toml(manifest_text))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    pkg = data.get("包") or data.get("package")
    if not isinstance(pkg, dict):
        return None
    fmt = pkg.get("格式", pkg.get("format"))
    if fmt != 2:
        return None
    name = str(pkg.get("名称", pkg.get("name", ""))).strip()
    version = str(pkg.get("版本", pkg.get("version", ""))).strip()
    license_id = str(pkg.get("许可", pkg.get("license", ""))).strip()
    entry = str(pkg.get("入口", pkg.get("entry", ""))).strip()
    min_yanxu = str(pkg.get("言序", pkg.get("yanxu", ">=1.0.0"))).strip()
    description = str(pkg.get("说明", pkg.get("description", ""))).strip()
    if not name or not version or not license_id or not entry:
        return None

    perms = data.get("权限") or data.get("permissions") or {}
    if not isinstance(perms, dict):
        perms = {}
    native_ext = bool(perms.get("原生扩展", perms.get("native_extension", False)))
    gui = bool(perms.get("图形界面", perms.get("gui", False)))
    process = bool(perms.get("进程", perms.get("process", False)))
    files = perms.get("文件", perms.get("file", []))
    network = perms.get("网络", perms.get("network", []))
    if not isinstance(files, list):
        files = []
    if not isinstance(network, list):
        network = []

    return {
        "name": name,
        "version": version,
        "license": license_id,
        "entry": entry,
        "yanxu": min_yanxu,
        "description": description,
        "native": native_ext,
        "permissions": {
            "files": [str(x) for x in files],
            "network": [str(x) for x in network],
            "process": process,
            "native_extension": native_ext,
            "gui": gui,
        },
    }


def _semver_key(tag: str) -> tuple[int, int, int, int] | None:
    m = SEMVER_TAG_RE.match(tag.strip())
    if not m:
        return None
    is_prerelease = 0 if "-" in tag else 1
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), is_prerelease)


def resolve_latest_release_or_tag(
    full_name: str,
    token: str | None,
    releases_override: list[dict[str, Any]] | None = None,
    tags_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Find latest valid SemVer release (preferring .yxp asset) or tag."""
    releases = releases_override
    if releases is None:
        try:
            releases = fetch_json(
                f"{GITHUB_API_BASE}/repos/{full_name}/releases?per_page=20",
                token,
            )
        except Exception:
            releases = []

    best_release: tuple[tuple[int, int, int, int], dict[str, Any]] | None = None
    for rel in releases or []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name", "")).strip()
        key = _semver_key(tag)
        if key is None:
            continue
        if best_release is None or key > best_release[0]:
            best_release = (key, rel)

    if best_release is not None:
        rel = best_release[1]
        tag = str(rel.get("tag_name", "")).strip()
        yxp_url = ""
        yxp_sha_url = ""
        for asset in rel.get("assets", []) or []:
            aname = str(asset.get("name", ""))
            dl = str(asset.get("browser_download_url", ""))
            if aname.endswith(".yxp") or aname.endswith("-package.tar.gz"):
                yxp_url = dl
            elif aname.endswith(".yxp.sha256") or aname.endswith("-package.sha256"):
                yxp_sha_url = dl
        return {
            "latest_tag": tag,
            "latest_version": tag.lstrip("v"),
            "release_url": str(rel.get("html_url", f"https://github.com/{full_name}/releases/tag/{tag}")),
            "archive_url": yxp_url,
            "checksum_url": yxp_sha_url,
        }

    tags = tags_override
    if tags is None:
        try:
            tags = fetch_json(
                f"{GITHUB_API_BASE}/repos/{full_name}/tags?per_page=20",
                token,
            )
        except Exception:
            tags = []

    best_tag: tuple[tuple[int, int, int, int], dict[str, Any]] | None = None
    for item in tags or []:
        tname = str(item.get("name", "")).strip()
        key = _semver_key(tname)
        if key is None:
            continue
        if best_tag is None or key > best_tag[0]:
            best_tag = (key, item)

    if best_tag is not None:
        tname = str(best_tag[1].get("name", "")).strip()
        commit_sha = str((best_tag[1].get("commit") or {}).get("sha", ""))
        return {
            "latest_tag": tname,
            "latest_version": tname.lstrip("v"),
            "commit": commit_sha,
            "release_url": f"https://github.com/{full_name}/releases/tag/{tname}",
            "archive_url": "",
            "checksum_url": "",
        }

    return {
        "latest_tag": "",
        "latest_version": "",
        "release_url": f"https://github.com/{full_name}",
        "archive_url": "",
        "checksum_url": "",
    }


def search_github_community_repos(
    token: str | None,
    max_pages: int = 3,
    mock_data: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if mock_data is not None:
        return list(mock_data.get("repositories", []))

    repos: list[dict[str, Any]] = []
    seen: set[str] = set()
    query = urllib.parse.quote(f"topic:{TOPIC_NAME} archived:false fork:false")
    for page in range(1, max_pages + 1):
        url = f"{GITHUB_API_BASE}/search/repositories?q={query}&sort=stars&order=desc&per_page=100&page={page}"
        try:
            payload = fetch_json(url, token)
        except urllib.error.HTTPError as err:
            print(f"WARN github search page {page} failed (HTTP {err.code}): {err.reason}", file=sys.stderr)
            break
        except Exception as err:
            print(f"WARN github search page {page} failed: {err}", file=sys.stderr)
            break
        items = payload.get("items") or []
        if not items:
            break
        for repo in items:
            full_name = str(repo.get("full_name", "")).strip()
            if not full_name or full_name.lower() in seen:
                continue
            seen.add(full_name.lower())
            repos.append(repo)
        if len(items) < 100:
            break
    return repos


def build_community_index(
    catalog: dict[str, Any],
    token: str | None,
    mock_data: dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    official_repos: set[str] = set()

    for pkg in catalog.get("packages", []):
        repo_name = str(pkg["repo"])
        full_name = f"{OFFICIAL_ORG}/{repo_name}"
        official_repos.add(full_name.lower())
        entries.append(
            {
                "tier": "official",
                "name": pkg["name"],
                "repo": repo_name,
                "full_name": full_name,
                "owner": OFFICIAL_ORG,
                "version": pkg["version"],
                "category": pkg.get("category", "core-libs"),
                "description": pkg.get("description", ""),
                "license": pkg.get("license", "MIT"),
                "yanxu": pkg.get("yanxu", ">=1.1.12"),
                "native": bool(pkg.get("native", False)),
                "stars": None,
                "topics": [TOPIC_NAME, "yanxu-official"],
                "install_command": pkg.get("install_command", f"yanbao add {pkg['name']} --official"),
                "github_install_command": f"yanbao add {repo_name}",
                "repository_url": pkg.get("repository_url", f"https://github.com/{full_name}"),
                "docs_url": pkg.get("docs_url", ""),
                "index_url": pkg.get("index_url", ""),
                "archive_url": "",
                "checksum": pkg.get("checksum", ""),
                "permissions": {
                    "files": [],
                    "network": [],
                    "process": False,
                    "native_extension": bool(pkg.get("native", False)),
                    "gui": pkg.get("category") == "desktop",
                },
            }
        )

    mock_manifests = (mock_data or {}).get("manifests", {})
    mock_releases = (mock_data or {}).get("releases", {})
    mock_tags = (mock_data or {}).get("tags", {})

    raw_repos = search_github_community_repos(token, mock_data=mock_data)
    community_count = 0
    for repo in raw_repos:
        full_name = str(repo.get("full_name", "")).strip()
        if not full_name or full_name.lower() in official_repos:
            continue
        if repo.get("archived") or repo.get("disabled") or repo.get("private"):
            continue
        default_branch = str(repo.get("default_branch", "main")).strip() or "main"

        manifest_text: str | None = None
        if mock_data is not None:
            manifest_text = mock_manifests.get(full_name)
        else:
            raw_url = f"{GITHUB_RAW_BASE}/{full_name}/{urllib.parse.quote(default_branch)}/{urllib.parse.quote('言序.toml')}"
            try:
                manifest_text = fetch_text(raw_url, token)
            except Exception:
                manifest_text = None

        if not manifest_text:
            continue
        parsed = parse_manifest(manifest_text)
        if parsed is None:
            continue

        rel_info = resolve_latest_release_or_tag(
            full_name,
            token,
            releases_override=mock_releases.get(full_name) if mock_data is not None else None,
            tags_override=mock_tags.get(full_name) if mock_data is not None else None,
        )
        effective_version = rel_info["latest_version"] or parsed["version"]
        owner = full_name.split("/", 1)[0]
        repo_short = full_name.split("/", 1)[1]
        description = parsed["description"] or str(repo.get("description") or "").strip()
        topics = [str(t) for t in (repo.get("topics") or [])]

        entries.append(
            {
                "tier": "community",
                "name": parsed["name"],
                "repo": repo_short,
                "full_name": full_name,
                "owner": owner,
                "version": effective_version,
                "category": "community",
                "description": description or f"社区言序包 {full_name}",
                "license": parsed["license"],
                "yanxu": parsed["yanxu"],
                "native": parsed["native"],
                "stars": int(repo.get("stargazers_count", 0) or 0),
                "updated_at": str(repo.get("pushed_at") or repo.get("updated_at") or ""),
                "topics": topics,
                "install_command": f"yanbao add {full_name}",
                "github_install_command": f"yanbao add {full_name}",
                "repository_url": str(repo.get("html_url") or f"https://github.com/{full_name}"),
                "docs_url": str(repo.get("homepage") or ""),
                "index_url": "",
                "archive_url": rel_info.get("archive_url", ""),
                "checksum_url": rel_info.get("checksum_url", ""),
                "latest_tag": rel_info.get("latest_tag", ""),
                "permissions": parsed["permissions"],
            }
        )
        community_count += 1

    # Deterministic ordering: official packages in catalog order, then community by stars desc + full_name asc.
    official_entries = [e for e in entries if e["tier"] == "official"]
    community_entries = sorted(
        [e for e in entries if e["tier"] == "community"],
        key=lambda e: (-(e.get("stars") or 0), e["full_name"].lower()),
    )
    ordered = official_entries + community_entries

    timestamp = generated_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema_version": 1,
        "generated_at": timestamp,
        "topic": TOPIC_NAME,
        "official_count": len(official_entries),
        "community_count": community_count,
        "total_count": len(ordered),
        "packages": ordered,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build get.yanxu.dev official + GitHub community package index")
    parser.add_argument("--catalog", required=True, type=Path, help="Path to official v1/catalog.json")
    parser.add_argument("--out", required=True, type=Path, help="Output path for community-index.json")
    parser.add_argument("--mock-github-json", type=Path, default=None, help="Offline mock JSON for deterministic testing")
    parser.add_argument("--skip-github", action="store_true", help="Only include official catalog without calling GitHub API")
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None
    mock_data: dict[str, Any] | None = None
    if args.mock_github_json is not None:
        mock_data = json.loads(args.mock_github_json.read_text(encoding="utf-8"))
    elif args.skip_github:
        mock_data = {"repositories": []}

    index = build_community_index(catalog, token=token, mock_data=mock_data)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"Community index ready at {args.out}: "
        f"{index['official_count']} official + {index['community_count']} community = {index['total_count']} total"
    )


if __name__ == "__main__":
    main()
