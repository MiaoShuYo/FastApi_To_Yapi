#!/usr/bin/env python3
import argparse
import importlib
import json
import os
import sys
from urllib.parse import urlparse
from typing import Any, Dict, Optional, List

import httpx


def load_config_from_file(config_path: str) -> Dict[str, Any]:

    if not os.path.exists(config_path):
        return {}
    with open(config_path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            raise SystemExit(f"配置文件解析失败: {config_path}")


def resolve_openapi_from_app(app_path: str, server_url: Optional[str]) -> Dict[str, Any]:

    if ":" not in app_path:
        raise SystemExit("--app 必须为 module.submodule:app 形式，例如 myproj.main:app")
    module_name, var_name = app_path.split(":", 1)
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise SystemExit(f"无法导入模块 {module_name}: {exc}")
    if not hasattr(module, var_name):
        raise SystemExit(f"模块 {module_name} 不存在变量 {var_name}")
    app = getattr(module, var_name)
    if not hasattr(app, "openapi"):
        raise SystemExit("提供的 app 实例没有 openapi() 方法")
    schema: Dict[str, Any] = app.openapi()
    if server_url:
        schema.setdefault("servers", [{"url": server_url}])
    return schema


def resolve_openapi_from_url(url: str) -> Dict[str, Any]:

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:
        raise SystemExit(f"获取 OpenAPI 失败: {exc}")


def resolve_openapi_from_file(path: str) -> Dict[str, Any]:

    if not os.path.exists(path):
        raise SystemExit(f"OpenAPI 文件不存在: {path}")
    with open(path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"OpenAPI 文件 JSON 解析失败: {exc}")


def _normalize_yapi_base(yapi_url: str) -> str:

    # 仅保留 scheme://netloc
    parsed = urlparse(yapi_url)
    if not parsed.scheme or not parsed.netloc:
        # 若传入类似 http://yapi.example.com/project 则依然能解析
        raise SystemExit("--yapi-url 必须为完整地址，例如 http://yapi.example.com")
    base = f"{parsed.scheme}://{parsed.netloc}"
    return base.rstrip("/")


def post_to_yapi(
    yapi_url: str,
    token: str,
    project_id: Optional[int],
    openapi: Dict[str, Any],
    import_type: str,
    merge_mode: str,
) -> None:

    # 规整 base，避免将 /project 等页面路径拼进接口
    base = _normalize_yapi_base(yapi_url)
    endpoints = [
        (f"{base}/api/open/import_data?token={token}", ["openapi", "swagger", "json"]),
        (f"{base}/api/open/import_swagger?token={token}", ["swagger", "json", "openapi"]),
    ]
    base_payload: Dict[str, Any] = {
        "json": json.dumps(openapi, ensure_ascii=False),
        "merge": merge_mode,
    }
    if project_id is not None:
        base_payload["project_id"] = project_id

    last_error: Optional[Exception] = None
    data: Dict[str, Any] = {}
    tried: list[str] = []
    with httpx.Client(timeout=60.0) as client:
        for ep, type_candidates in endpoints:
            # 优先使用用户传入的 import_type
            ordered_types = [import_type] + [t for t in type_candidates if t != import_type]
            for t in ordered_types:
                payload = {**base_payload, "type": t}
                tried.append(f"{ep} type={t}")
                try:
                    resp = client.post(ep, data=payload)
                    resp.raise_for_status()
                    try:
                        data = resp.json()
                    except ValueError:
                        body = resp.text
                        raise SystemExit(f"YApi 返回非 JSON: HTTP {resp.status_code}, body={body[:1000]}")
                except Exception as exc:
                    last_error = exc
                    continue
                # 解析业务返回
                errcode = data.get("errcode")
                errmsg = data.get("errmsg")
                if errcode == 0:
                    print(f"同步成功: endpoint={ep} type={t} msg={errmsg or 'success'}")
                    if "data" in data:
                        try:
                            print("响应数据:", json.dumps(data["data"], ensure_ascii=False))
                        except Exception:
                            # 兜底打印原始片段
                            print("响应数据:", str(data.get("data"))[:1000])
                    return
                # 40022: 不存在的导入方式 -> 尝试下一个 type/endpoint
                if errcode == 40022:
                    continue
                # 其他错误直接报出
                detail = json.dumps(data, ensure_ascii=False) if isinstance(data, dict) else str(data)
                raise SystemExit(f"YApi 返回错误: errcode={errcode}, errmsg={errmsg}, resp={detail[:1000]}")
        if last_error is not None:
            detail = " | ".join(tried)
            raise SystemExit(f"推送到 YApi 失败: {last_error}. 尝试过: {detail}")


def _resolve_json_pointer(root: Dict[str, Any], pointer: str) -> Optional[Dict[str, Any]]:

    if not pointer.startswith("#/"):
        return None
    parts = [p for p in pointer[2:].split("/") if p]
    cur: Any = root
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur if isinstance(cur, dict) else None


def _deref(schema: Dict[str, Any], root: Dict[str, Any]) -> Dict[str, Any]:

    cur = schema
    seen = 0
    while isinstance(cur, dict) and "$ref" in cur and isinstance(cur["$ref"], str) and seen < 8:
        target = _resolve_json_pointer(root, cur["$ref"]) or {}
        cur = target
        seen += 1
    return cur if isinstance(cur, dict) else schema


def _get_schema_properties(schema: Dict[str, Any], root: Dict[str, Any]) -> Optional[Dict[str, Any]]:

    if not isinstance(schema, dict):
        return None
    schema = _deref(schema, root)
    # 直达 properties
    props = schema.get("properties")
    if isinstance(props, dict):
        return props
    # allOf 场景，优先第一个能找到 properties 的分支
    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            sub_props = _get_schema_properties(sub, root)
            if sub_props:
                return sub_props
    # 兼容 oneOf/anyOf
    if isinstance(schema.get("oneOf"), list):
        for sub in schema["oneOf"]:
            sub_props = _get_schema_properties(sub, root)
            if sub_props:
                return sub_props
    if isinstance(schema.get("anyOf"), list):
        for sub in schema["anyOf"]:
            sub_props = _get_schema_properties(sub, root)
            if sub_props:
                return sub_props
    return None


def _unwrap_schema(schema: Dict[str, Any], field_path: str, root: Dict[str, Any]) -> Optional[Dict[str, Any]]:

    parts = [p for p in field_path.split(".") if p]
    cur: Optional[Dict[str, Any]] = schema
    for name in parts:
        if cur is None:
            return None
        cur = _deref(cur, root)
        props = _get_schema_properties(cur, root)
        if not props or name not in props:
            return None
        cur = props[name]
        # 如果当前层是联合类型（anyOf/oneOf），优先挑选非 null 的分支
        pick = _choose_non_null_union(cur, root)
        if pick is not None:
            cur = pick
        # 若是 $ref 包装，直接返回该子 schema，继续下一轮
    return cur


def _status_matches(code: str, expect: str) -> bool:

    if expect == "2xx":
        # 允许 default 作为通配
        return (len(code) == 3 and code.startswith("2")) or code == "default"
    return code == expect


def _apply_unwrap_response(openapi: Dict[str, Any], field_path: str, status: str) -> None:

    paths = openapi.get("paths")
    if not isinstance(paths, dict):
        return
    methods = ["get", "post", "put", "delete", "patch", "options", "head"]
    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for m in methods:
            op = path_item.get(m)
            if not isinstance(op, dict):
                continue
            responses = op.get("responses")
            if not isinstance(responses, dict):
                continue
            for code, resp in responses.items():
                if not isinstance(resp, dict) or not _status_matches(code, status):
                    continue
                content = resp.get("content")
                if not isinstance(content, dict):
                    continue
                # 选择最可能的 JSON 响应类型
                keys: List[str] = list(content.keys())
                prefer = [
                    "application/json",
                    "application/json; charset=utf-8",
                    "application/json;charset=utf-8",
                    "application/*+json",
                    "application/problem+json",
                    "text/json",
                    "*/*",
                ]
                chosen_key = None
                lower_map = {k.lower(): k for k in keys}
                for pk in prefer:
                    k = lower_map.get(pk.lower())
                    if k:
                        chosen_key = k
                        break
                if chosen_key is None:
                    # 回退：任取包含 json 的类型
                    for k in keys:
                        if "json" in k.lower():
                            chosen_key = k
                            break
                if chosen_key is None:
                    continue
                media = content.get(chosen_key)
                if not isinstance(media, dict):
                    continue
                schema = media.get("schema")
                if not isinstance(schema, dict):
                    continue
                unwrapped = _unwrap_schema(schema, field_path, openapi)
                if not unwrapped:
                    continue
                fixed = _ensure_valid_schema(unwrapped, openapi)
                if not fixed:
                    # 若无法确定有效 schema，跳过以避免清空返回
                    continue
                # 优先仅替换对象中的指定字段，保留 data 同级字段（如 status_code、message）
                replaced = _replace_field_schema_in_object(schema, field_path, fixed, openapi)
                if replaced is not None:
                    media["schema"] = replaced
                else:
                    # 回退：整体替换（不推荐，但保证可用）
                    media["schema"] = fixed


def _choose_non_null_union(schema: Dict[str, Any], root: Dict[str, Any]) -> Optional[Dict[str, Any]]:

    s = _deref(schema, root)
    if not isinstance(s, dict):
        return None
    for key in ("anyOf", "oneOf"):
        arr = s.get(key)
        if isinstance(arr, list) and arr:
            for item in arr:
                item = _deref(item, root)
                # 跳过显式 null 类型
                if isinstance(item, dict) and item.get("type") == "null":
                    continue
                # 首个非 null 的分支即为目标
                return item if isinstance(item, dict) else None
    return None


def _ensure_valid_schema(schema: Dict[str, Any], root: Dict[str, Any]) -> Optional[Dict[str, Any]]:

    s = _deref(schema, root)
    if not isinstance(s, dict):
        return None
    if "$ref" in schema and isinstance(schema["$ref"], str):
        # 直接返回 $ref 形式，YApi 可识别
        return {"$ref": schema["$ref"]}
    # 若已具备 type 则认为有效
    if isinstance(s.get("type"), str):
        return s
    # 尝试根据结构补全 type
    if isinstance(s.get("properties"), dict):
        s = {**s, "type": "object"}
        return s
    if isinstance(s.get("items"), dict):
        s = {**s, "type": "array"}
        if "items" in s and isinstance(s["items"], dict) and "type" not in s["items"] and "$ref" not in s["items"]:
            # 补全 items 的 type，尽力而为
            item = s["items"]
            if isinstance(item.get("properties"), dict):
                item["type"] = "object"
            elif isinstance(item.get("items"), dict):
                item["type"] = "array"
        return s
    # 无法确定有效 schema
    return None


def _replace_field_schema_in_object(schema: Dict[str, Any], field_path: str, new_field_schema: Dict[str, Any], root: Dict[str, Any]) -> Optional[Dict[str, Any]]:

    # 复制并在对象结构内替换某个点路径字段的 schema，无法定位则返回 None
    def clone(d: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return json.loads(json.dumps(d))
        except Exception:
            return dict(d)

    parts = [p for p in field_path.split(".") if p]
    if not parts:
        return None
    cloned = clone(schema)
    cur = cloned
    for i, name in enumerate(parts):
        cur = _deref(cur, root)
        if not isinstance(cur, dict):
            return None
        # 确保对象外形
        props = cur.get("properties")
        if not isinstance(props, dict):
            # 若没有 properties，但字段路径继续，无法安全替换
            return None
        if name not in props:
            return None
        if i == len(parts) - 1:
            props[name] = new_field_schema
            # 确保当前为对象类型
            if "type" not in cur:
                cur["type"] = "object"
            return cloned
        # 继续向下
        nxt = props.get(name)
        if not isinstance(nxt, dict):
            return None
        cur = nxt
    return None


def build_arg_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(
        description="将 FastAPI 的 OpenAPI/Swagger 自动导入到 YApi"
    )
    parser.add_argument(
        "--config",
        default=".yapi-sync.json",
        help="配置文件路径（可覆盖 CLI 参数）",
    )
    source = parser.add_mutually_exclusive_group(required=False)
    source.add_argument(
        "--app",
        help="FastAPI app 路径，格式 module.submodule:app，如 myproj.main:app",
    )
    source.add_argument(
        "--openapi-url",
        help="运行中服务的 OpenAPI JSON 地址，例如 http://127.0.0.1:8000/openapi.json",
    )
    source.add_argument(
        "--openapi-json",
        help="本地 OpenAPI JSON 文件路径",
    )
    parser.add_argument(
        "--server-url",
        help="为生成的 OpenAPI 注入 servers[0].url（仅在 --app 模式下有用）",
    )
    parser.add_argument("--yapi-url", help="YApi 服务地址，例如 https://yapi.company.com")
    parser.add_argument("--token", help="YApi 项目 token，使用开放导入 token")
    parser.add_argument(
        "--project-id",
        type=int,
        help="YApi 项目 ID（某些部署需要，若导入失败请尝试提供）",
    )
    parser.add_argument(
        "--import-type",
        default="openapi",
        choices=["openapi", "swagger", "json"],
        help="导入类型，默认 openapi（与 YApi 版本兼容）",
    )
    parser.add_argument(
        "--merge",
        default="merge",
        help="合并策略，常见: merge/normal/cover 等，实际以服务端实现为准",
    )
    parser.add_argument(
        "--unwrap-response-field",
        help="在导入前将 2xx 返回体 schema 解包为指定字段（支持点路径，如 data.records）",
    )
    parser.add_argument(
        "--unwrap-status",
        default="2xx",
        help="需要解包的状态码，默认为 2xx（也可指定具体码，如 200）",
    )
    return parser


def main() -> None:

    parser = build_arg_parser()
    args = parser.parse_args()

    cfg = load_config_from_file(args.config)

    # CLI 覆盖配置文件
    yapi_url = args.yapi_url or cfg.get("yapi_url")
    token = args.token or cfg.get("token")
    project_id = args.project_id if args.project_id is not None else cfg.get("project_id")
    import_type = args.import_type or cfg.get("import_type", "openapi")
    merge_mode = args.merge or cfg.get("merge", "merge")
    server_url = args.server_url or cfg.get("server_url")
    unwrap_field = args.unwrap_response_field or cfg.get("unwrap_response_field")
    unwrap_status = args.unwrap_status or cfg.get("unwrap_status", "2xx")

    if not yapi_url or not token:
        raise SystemExit("必须提供 --yapi-url 与 --token，或在配置文件中设置")

    # 解析 OpenAPI 来源
    openapi: Optional[Dict[str, Any]] = None
    if args.openapi_json:
        openapi = resolve_openapi_from_file(args.openapi_json)
    elif args.openapi_url:
        openapi = resolve_openapi_from_url(args.openapi_url)
    elif args.app or cfg.get("app"):
        app_path = args.app or cfg.get("app")
        openapi = resolve_openapi_from_app(app_path, server_url)
    else:
        raise SystemExit("请提供 --app / --openapi-url / --openapi-json 之一")

    # 可选：对返回体 schema 做“解包”，让 YApi 直接展示某字段的真实结构
    if unwrap_field:
        _apply_unwrap_response(openapi, unwrap_field, unwrap_status)

    post_to_yapi(
        yapi_url=yapi_url,
        token=token,
        project_id=project_id,
        openapi=openapi,
        import_type=import_type,
        merge_mode=merge_mode,
    )


if __name__ == "__main__":
    main()


