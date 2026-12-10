"""Register the GPT-6.2 Codex choices on an existing TALK server."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

from scripts.portable_bootstrap import (
    CODEX_CONNECTION_REF,
    CODEX_PROVIDER_ID,
    CODEX_RUNNER_ID,
    CODEX_UPGRADE_MODELS,
)


class RegistrationError(Exception):
    """An actionable registration failure that is safe to print."""


def register(client: httpx.Client, runner_id: str) -> dict[str, str]:
    identity = client.get("/api/members/me")
    identity.raise_for_status()
    if identity.json().get("kind") != "human":
        raise RegistrationError("需要 TALK 人类操作员凭据")

    runners = client.get("/api/runners")
    runners.raise_for_status()
    runner = next((row for row in runners.json() if row["runner_id"] == runner_id), None)
    if runner is None or runner["runtime"] != "codex" or runner["adapter_status"] == "retired":
        raise RegistrationError("请选择已登记且未退役的 Codex 运行器")

    path = f"/api/runners/{quote(runner_id, safe='')}/model-choices"
    response = client.get(path, params={"include_retired": "true"})
    response.raise_for_status()
    rows = response.json()
    targets = {}
    for model_id, display_name in CODEX_UPGRADE_MODELS:
        dimensions = {
            "model_source": "builtin",
            "provider_id": CODEX_PROVIDER_ID,
            "connection_ref": CODEX_CONNECTION_REF,
            "model_id": model_id,
            "model_alias": model_id,
        }
        existing = next((row for row in rows if all(row.get(key) == value for key, value in dimensions.items())), None)
        if existing is not None and existing.get("retired_at") is not None:
            raise RegistrationError(f"{model_id} 的模型选项已下架，请在模型目录中核对")
        targets[model_id] = (existing, {**dimensions, "model_display_name": display_name})

    choices = {}
    for model_id, (existing, payload) in targets.items():
        if existing is None:
            response = client.post(path, json=payload)
            response.raise_for_status()
            existing = response.json()
            if existing.get("retired_at") is not None:
                raise RegistrationError(f"{model_id} 的模型选项已下架，请在模型目录中核对")
        choices[model_id] = existing["choice_id"]
    return choices


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--operator-key-file", required=True, type=Path)
    parser.add_argument("--runner-id", default=CODEX_RUNNER_ID)
    args = parser.parse_args()
    try:
        key = args.operator_key_file.read_text(encoding="utf-8").strip()
        if not key:
            raise RegistrationError("操作员 Key 文件为空")
        with httpx.Client(base_url=args.api_base, headers={"X-API-Key": key}, trust_env=False, timeout=30) as client:
            choices = register(client, args.runner_id)
    except RegistrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        print(f"TALK 模型登记失败（HTTP {exc.response.status_code}）", file=sys.stderr)
        return 1
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, KeyError, TypeError, AttributeError):
        print("TALK 模型登记失败，请核对服务地址、操作员 Key 文件及 API 响应。", file=sys.stderr)
        return 1
    print(json.dumps(choices, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
