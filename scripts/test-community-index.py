#!/usr/bin/env python3
"""Offline unit & regression tests for scripts/build-community-index.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "build-community-index.py"
spec = importlib.util.spec_from_file_location("build_community_index", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def main() -> None:
    catalog = json.loads((ROOT / "registry" / "v1" / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["package_count"] == 24

    mock_data = {
        "repositories": [
            # Duplicate of official repo -> must be skipped
            {
                "full_name": "yanxulang/yanxu-http",
                "default_branch": "main",
                "stargazers_count": 999,
                "topics": ["yanxu-package"],
                "html_url": "https://github.com/yanxulang/yanxu-http",
            },
            # Valid community repo with .yxp Release asset
            {
                "full_name": "alice/yanxu-redis",
                "default_branch": "main",
                "stargazers_count": 88,
                "description": "Redis 协议客户端",
                "topics": ["yanxu-package", "redis"],
                "pushed_at": "2026-12-27T01:00:00Z",
                "html_url": "https://github.com/alice/yanxu-redis",
                "homepage": "https://alice.example/yanxu-redis",
            },
            # Valid community repo with only SemVer tag (no Release)
            {
                "full_name": "bob/yanxu-qrcode",
                "default_branch": "main",
                "stargazers_count": 15,
                "topics": ["yanxu-package"],
                "pushed_at": "2026-12-26T12:00:00Z",
                "html_url": "https://github.com/bob/yanxu-qrcode",
            },
            # Spam repo without 言序.toml -> must be skipped
            {
                "full_name": "spam/yanxu-empty",
                "default_branch": "main",
                "stargazers_count": 500,
                "topics": ["yanxu-package"],
            },
            # Invalid format 1 manifest -> must be skipped
            {
                "full_name": "legacy/yanxu-old",
                "default_branch": "main",
                "stargazers_count": 30,
                "topics": ["yanxu-package"],
            },
            # Archived repo -> must be skipped
            {
                "full_name": "old/yanxu-archived",
                "default_branch": "main",
                "archived": True,
                "stargazers_count": 100,
                "topics": ["yanxu-package"],
            },
        ],
        "manifests": {
            "alice/yanxu-redis": """
[包]
格式 = 2
名称 = "yanxu-redis"
版本 = "1.2.0"
许可 = "MIT"
言序 = ">=1.5.0"
入口 = "src/主.yx"
说明 = "纯言序高速 Redis 异步客户端"

[权限]
网络 = ["127.0.0.1:6379"]
原生扩展 = false
""",
            "bob/yanxu-qrcode": """
[包]
格式 = 2
名称 = "yanxu-qrcode"
版本 = "0.4.0"
许可 = "Apache-2.0"
言序 = ">=1.3.0"
入口 = "src/主.yx"
说明 = "零依赖二维码编码器"
""",
            "legacy/yanxu-old": """
[包]
格式 = 1
名称 = "yanxu-old"
版本 = "0.1.0"
许可 = "MIT"
入口 = "src/主.yx"
""",
            "old/yanxu-archived": """
[包]
格式 = 2
名称 = "yanxu-archived"
版本 = "1.0.0"
许可 = "MIT"
入口 = "src/主.yx"
""",
        },
        "releases": {
            "alice/yanxu-redis": [
                {
                    "tag_name": "v1.2.1",
                    "draft": False,
                    "prerelease": False,
                    "html_url": "https://github.com/alice/yanxu-redis/releases/tag/v1.2.1",
                    "assets": [
                        {
                            "name": "yanxu-redis-1.2.1.yxp",
                            "browser_download_url": "https://github.com/alice/yanxu-redis/releases/download/v1.2.1/yanxu-redis-1.2.1.yxp",
                        },
                        {
                            "name": "yanxu-redis-1.2.1.yxp.sha256",
                            "browser_download_url": "https://github.com/alice/yanxu-redis/releases/download/v1.2.1/yanxu-redis-1.2.1.yxp.sha256",
                        },
                    ],
                },
                {
                    "tag_name": "v2.0.0-alpha.1",
                    "draft": False,
                    "prerelease": True,
                },
            ],
            "bob/yanxu-qrcode": [],
        },
        "tags": {
            "bob/yanxu-qrcode": [
                {"name": "v0.4.2", "commit": {"sha": "a" * 40}},
                {"name": "v0.3.9", "commit": {"sha": "b" * 40}},
            ]
        },
    }

    index = mod.build_community_index(
        catalog,
        token=None,
        mock_data=mock_data,
        generated_at="2026-12-27T04:00:00Z",
    )

    assert index["schema_version"] == 1
    assert index["official_count"] == 24
    assert index["community_count"] == 2
    assert index["total_count"] == 26
    assert len(index["packages"]) == 26

    community = [p for p in index["packages"] if p["tier"] == "community"]
    assert [p["full_name"] for p in community] == ["alice/yanxu-redis", "bob/yanxu-qrcode"]

    redis = community[0]
    assert redis["version"] == "1.2.1"
    assert redis["install_command"] == "yanbao add alice/yanxu-redis"
    assert redis["archive_url"].endswith("/yanxu-redis-1.2.1.yxp")
    assert redis["checksum_url"].endswith("/yanxu-redis-1.2.1.yxp.sha256")
    assert redis["permissions"]["network"] == ["127.0.0.1:6379"]
    assert redis["stars"] == 88

    qr = community[1]
    assert qr["version"] == "0.4.2"
    assert qr["latest_tag"] == "v0.4.2"
    assert qr["archive_url"] == ""
    assert qr["license"] == "Apache-2.0"

    print("community index unit tests passed (24 official + 2 community, 4 invalid/duplicate filtered)")


if __name__ == "__main__":
    main()
