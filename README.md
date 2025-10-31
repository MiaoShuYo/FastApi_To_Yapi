## FastAPI → YApi 同步工具

一个简单的 CLI 工具，将 FastAPI 的 OpenAPI (Swagger) 文档导入到 YApi。

### 安装依赖

```bash
pip install -r requirements.txt
```

### 使用方式

工具支持三种 OpenAPI 来源：

- 从正在运行的服务读取：`--openapi-url http://127.0.0.1:8000/openapi.json`
- 从本地文件读取：`--openapi-json ./openapi.json`
- 直接导入 FastAPI 应用并生成：`--app myproj.main:app`

最简示例（从运行中的服务导入）：

```bash
python sync_to_yapi.py \
  --yapi-url https://yapi.company.com \
  --token <your_yapi_token> \
  --openapi-url http://127.0.0.1:8000/openapi.json
```

从 FastAPI 应用生成 OpenAPI 并导入（无需启动服务）：

```bash
python sync_to_yapi.py \
  --yapi-url https://yapi.company.com \
  --token <your_yapi_token> \
  --app myproj.main:app \
  --server-url https://api.company.com  # 可选: 注入 servers[0].url
```

### 常用参数

- `--yapi-url`：YApi 服务基地址，例如 `https://yapi.company.com`
- `--token`：项目的开放导入 token
- `--project-id`：某些部署需要显式提供项目 ID
- `--merge`：合并策略（默认 `merge`，可按你们服务端实际支持调整）
- `--import-type`：导入类型（`openapi`/`swagger`/`json`；默认 `openapi`）
- `--config`：配置文件路径（默认 `.yapi-sync.json`）

### 配置文件（可选）

在仓库根目录创建 `.yapi-sync.json`：

```json
{
  "yapi_url": "https://yapi.company.com",
  "token": "<your_yapi_token>",
  "project_id": 123,
  "app": "myproj.main:app",
  "import_type": "openapi",
  "merge": "merge",
  "server_url": "https://api.company.com"
}
```

命令行参数优先级高于配置文件。

### YApi 说明

本工具调用 `POST /api/open/import_data?token=...` 将 OpenAPI 内容导入 YApi。不同版本/部署的 YApi 对 `type`、`merge` 值可能略有差异，若导入失败，请尝试：

- 将 `--import-type` 在 `openapi` 与 `swagger` 间切换
- 调整 `--merge` 为 `normal`、`cover` 等你们服务端支持的值
- 提供 `--project-id`

### 故障排查

- 确认 token 为项目开放导入 token
- 确认 YApi 地址与网络连通性
- 查看命令行输出的 `YApi 返回错误: errcode=..., errmsg=...`


