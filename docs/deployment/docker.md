# Docker 部署与运维手册

0.3.0 默认使用 web、api、worker 三服务与 SQLite，后台任务由数据库任务表驱动，不依赖消息中间件。PostgreSQL 部署额外加载 `compose.postgres.yaml`，增加 postgres 和一次性 migrate，采用独立 schema owner 与受限应用账号。原件和可选 Chroma 仍在本地共享卷，仍按单主机部署；不能直接跨主机扩容。配置、离线切流和恢复步骤以 [B08 手册](../implementation/b08-postgres.md) 为准。

## 1. 环境与镜像

- Windows：Docker Desktop，启用 WSL2 与 Linux containers。
- Linux：Docker Engine + Docker Compose 插件。
- Compose 版本至少 2.24，使用了可选 `env_file`。
- 默认基础镜像按本次要求改用 DaoCloud：
  - `m.daocloud.io/docker.io/library/python:3.12-slim`
  - `m.daocloud.io/docker.io/library/nginx@sha256:4a73073bd557c65b759505da037898b61f1be6cbcc3c2c3aeac22d2a470c1752`
- 初次构建需要访问镜像站和 PyPI；完整版本地模型首次使用还要访问模型仓库。
- 基础版建议从 4 GB 内存起验证；完整 OCR／向量依赖建议 16 GB 以上并预留较多磁盘，实际用量以样本测试为准。

先检查：

```bash
docker version
docker compose version
docker info
```

镜像站 `/v2/` 返回 401 和 Bearer challenge 是正常的 registry 认证流程，不表示镜像无法使用。下载慢时查看具体层进度，避免反复启动多个相同构建。

## 2. 初始化配置与启动

在仓库根目录操作。

Windows PowerShell：

```powershell
Copy-Item .env.example .env
docker compose config --quiet
docker compose --progress plain build
docker compose up -d --wait --wait-timeout 180
```

Linux／macOS：

```bash
cp .env.example .env
docker compose config --quiet
docker compose --progress plain build
docker compose up -d --wait --wait-timeout 180
```

不要覆盖已有 `.env`；已有配置仅补新增字段。Windows 可直接执行 `scripts/start.ps1` 或 `run.bat`，脚本只在文件不存在时复制模板。Linux 可执行 `sh scripts/start.sh`。

访问：

- 页面：`http://127.0.0.1:8080`
- API 存活：`http://127.0.0.1:8080/api/health`
- 数据库就绪：`http://127.0.0.1:8080/api/ready`
- 接口文档：`http://127.0.0.1:8080/api/docs`
- OpenAPI：`http://127.0.0.1:8080/api/openapi.json`

Nginx 自身 `/healthz` 只证明网页服务存活；检查后端必须使用 `/api/ready`。探针不调用付费模型，API Key 留空不会导致容器无法启动。

## 3. 配置项

### 本机模式与团队登录

默认 `BID_AUTH_ENABLED=false`，只绑定回环地址，为本机单用户管理员模式。团队部署设置以下字段后重新创建容器；首次启动创建管理员，后续修改环境密码不会重置现有账号：

```dotenv
BID_AUTH_ENABLED=true
BID_ADMIN_USERNAME=admin
BID_ADMIN_PASSWORD=REPLACE_WITH_A_UNIQUE_PASSWORD
# 浏览器访问 HTTPS 时设置 true；本机 HTTP 测试保持 false。
BID_COOKIE_SECURE=false
```

密码须为 12–256 字符。登录后会话有效 12 小时。新用户创建与项目成员分配见 [权限说明](../implementation/b01-b06.md#8-权限与接口)。成员仅能使用新工作台；旧分析／知识库接口限管理员。面向团队开放绑定地址前配置 HTTPS，生产账号生命周期／审计加固仍属后续工作。

### 环境变量


| 变量 | 默认／示例 | 含义 |
|---|---|---|
| `BID_BIND_HOST` | `127.0.0.1` | 仅本机访问；内网地址需结合访问控制配置 |
| `BID_HTTP_PORT` | `8080` | 唯一对外 HTTP 端口 |
| `BID_IMAGE_TARGET` | `runtime` | 基础镜像；`full` 包含本地 AI 依赖 |
| `BID_IMAGE_TAG` | `local` | 应用镜像标签，发布时改成明确版本 |
| `PYTHON_IMAGE` | DaoCloud Python 3.12 | 可替换为私有仓库／固定 digest |
| `NGINX_IMAGE` | DaoCloud Nginx 1.31.3（固定摘要） | 可替换为私有仓库／固定 digest |
| `BID_AUTH_ENABLED` | `false` | 团队访问设置 true |
| `BID_ADMIN_USERNAME`／`BID_ADMIN_PASSWORD` | 空 | 首次认证启动的管理员；已存在时不重置。`BID_AUTH_ENABLED=true`（含 PG overlay 强制开启）时密码必须为 12–256 字符强密码，缺失或弱密码 fail-closed 拒绝启动 |
| `BID_COOKIE_SECURE` | `false` | `compose.yaml` 与 `compose.postgres.yaml` 本地默认均为 `false`（适配本机 `127.0.0.1` HTTP）；正式 HTTPS 必须显式设为 `true`，否则登录 Cookie 不带 Secure |
| `LLM_API_KEY` | 空 | 各部署自己的模型密钥，不提交到仓库 |
| `LLM_MODEL_ID` | `deepseek-ai/DeepSeek-V4.1-Flash` | 模板默认硅基流动上的 DeepSeek V4.1 Flash |
| `LLM_BASE_URL` | `https://api.siliconflow.cn/v1` | 模板默认的硅基流动 OpenAI 兼容地址 |
| `LLM_TIMEOUT` | `180` | 模型超时秒数 |
| `LLM_MAX_CONCURRENCY` | `2` | 同步分析并发参数 |
| `LLM_STREAM_MAX_CONCURRENCY` | `4` | 流式模块并发参数 |
| `LLM_LOG_CONTENT` | `false` | 是否打印完整模型正文；含招标敏感内容，仅受控调试时临时开启 |
| `MINERU_API_TOKEN` | 空 | 远程 MinerU 解析凭据 |
| `BID_MAX_UPLOAD_MB` | `50` | 单个文件上限，单位 MiB |
| `BID_ALLOW_SERVER_PATHS` | `false` | 是否允许服务器文件路径／output_dir |
| `BID_CORS_ORIGINS` | 空 | 同源无需配置；跨域填完整 origin，逗号分隔 |
| `BID_VECTOR_STORE_ENABLED` | `false` | 是否建立／查询 Chroma 向量 |
| `RERANKER_ENABLED` | `false` | 是否使用本地重排模型 |
| `EMBEDDING_PROVIDER` | `sentence_transformers` | 本地向量或已有远程适配，见代码支持值 |
| `EMBEDDING_MODEL_ID` | `BAAI/bge-large-zh-v1.5` | 向量模型；变更模型时重建索引 |
| `RERANKER_MODEL_ID` | `BAAI/bge-reranker-v2-m3` | 重排模型 |
| `HF_ENDPOINT` | `https://hf-mirror.com` | 模型仓库镜像，与 Docker 镜像站不同 |

资格预筛、结构化输出、MinerU 分页参数继续保留于 `.env.example`。工作台「LLM 精抽」默认只提交 `use_llm`，后端按服务端 `LLM_BASE_URL`／`LLM_MODEL_ID` 推断模型（前端不再写死 `siliconflow`／展示名）；只有旧分析页手动选择模型时请求才携带厂商／模型，且校验模型与端点匹配，不改变其他请求的全局配置。模板默认走硅基流动上的 `deepseek-ai/DeepSeek-V4.1-Flash`。旧分析页仍可改选 DeepSeek 官方接口（`deepseek-flash`）。密钥、令牌和数据库密码都来自本机 `.env`，克隆仓库的人需要各自填写。

Compose 强制设置容器内 `BID_DB_PATH=/app/storage/data/bid_agent.db`、`CHROMA_PERSIST_DIR=/app/storage/chroma`、`HF_HOME=/app/.cache/huggingface`、`BID_ROOT_PATH=/api`。不要把宿主机 Windows 路径写入容器环境。

Nginx 请求体上限是 52 MiB，为默认 50 MiB 文件预留 multipart 开销。调整文件上限时同时修改 Nginx 的 `client_max_body_size` 和后端变量，并检查 `/tmp` 空间。

修改环境后执行 `docker compose up -d --force-recreate --wait`。单纯 `restart` 不会更新容器创建时的环境变量。

## 4. 基础版与完整版

| 能力 | runtime | full |
|---|---|---|
| 原生 PDF／DOCX 本地解析 | 支持 | 支持 |
| 远程 MinerU／LLM | 配置密钥后支持 | 配置密钥后支持 |
| 知识库、SQLite、FTS | 支持 | 支持 |
| 本地 OCR／Tesseract | 不含相关依赖 | 包含依赖；宿主机按 full.lock 安装后 RapidOCR 已验证，full 镜像内未实测 |
| Docling | 不含 | 包含，可能首次下载模型 |
| Chroma、本地 Embedding／Reranker | 不含 | 包含，需启用和下载模型 |

基础版没有本地向量模型时仍可使用关键词检索。使用本地 AI 的配置示例：

```dotenv
BID_IMAGE_TARGET=full
BID_VECTOR_STORE_ENABLED=true
RERANKER_ENABLED=true
```

然后：

```bash
docker compose build api
docker compose up -d --wait --wait-timeout 180
docker compose exec api python scripts/reindex.py
```

完整锁文件可能引入较大的 Torch／模型生态依赖；本次默认镜像不安装这些包。CPU／GPU 的专用镜像优化应单独验证，当前配置未指定 NVIDIA runtime 或 GPU 设备。不要把“full 依赖解析成功”当作本地模型推理已经验证。

旧二进制 `.doc` 的本地转换原先依赖 Windows Word COM，在 Linux 容器中不支持。请先保存为 `.docx`；本项目没有在镜像中隐式安装 Word 或 LibreOffice。

## 5. 持久化与原数据迁移

默认 Compose 项目名 `bid-agent`，对应：

| 卷 | 容器路径 | 内容 |
|---|---|---|
| `bid-agent_bid-data` | `/app/storage` | SQLite、objects 原件、可选 Chroma |
| `bid-agent_model-cache` | `/app/.cache` | 下载的模型缓存 |
| tmpfs | `/tmp` | 临时解析文件，容器重建后消失 |

容器以非 root 用户运行，API UID/GID 为 10001。初始化命名卷时 Docker 复制镜像目录权限；手动导入文件后需检查属主。

原 `.chroma` 已原样移动为宿主机 `storage/chroma`，并排除出新构建上下文。原 ZIP 移到 `archives/`。不会自动把这些内容导入 Docker，避免把过期索引误认成当前数据。

迁移步骤：

1. 停止旧程序，备份旧 `data/bid_agent.db` 及其可能存在的 `-wal`／`-shm`。确认数据库干净关闭，必要时用 SQLite backup API 生成一致性快照。
2. 记录 SHA-256、项目数量、知识库条目数量。没有旧 SQLite 时不能从 Chroma 文件恢复完整业务库。
3. 首次创建新容器和卷，然后停止业务服务。
4. 将旧数据库复制进新 API 数据目录；**只在目标卷为空或已完成备份时进行覆盖**。
5. 修复导入文件的 UID/GID，启动服务，核对数量与抽样内容。
6. 使用 full 版本重建向量；若复制旧 Chroma，先备份并验证版本兼容，旧索引可能由不同版本创建。

PowerShell 示例（源路径替换为已核对的备份）：

```powershell
docker compose up -d --wait
docker compose stop web worker api
docker compose cp .\backups\legacy\bid_agent.db api:/app/storage/data/bid_agent.db
docker compose run --rm --no-deps --user 0 api chown -R 10001:10001 /app/storage
docker compose up -d --wait
```

不要同时运行旧进程和新容器访问同一个 SQLite 文件。不要把未验证的 Chroma 历史 pickle／索引从不可信来源加载到服务。

## 6. 备份与恢复

本次提供 `scripts/backup_data.py`，需要宿主机 Python 3.11+，不需要安装第三方包：

```bash
python scripts/backup_data.py
# PostgreSQL 部署：
python scripts/backup_data.py -f compose.yaml -f compose.postgres.yaml
```

脚本识别当前项目运行中的 web／worker／api，停止所有业务写入，复制 `/app/storage`，生成 SHA-256 清单，并恢复此前运行的服务。默认输出 `backups/UTC时间/`。备份期间服务短暂不可用，必须在可接受窗口执行。

SQLite 备份包含数据库和原件 objects；PostgreSQL 备份还必须包含 `postgres.dump`，仅复制 storage 不足以恢复。两者都不包含 `.env` 和模型缓存。任务状态就在数据库里，随数据库一起备份。密钥另行保管；脚本失败时不能把不完整目录视作有效备份。`drill_recovery.py --expect-db` 按 manifest 的数据库类型检查 SQLite 文件或有哈希覆盖的 PostgreSQL custom dump。

恢复建议先使用一个**新 Compose 项目和新卷**演练，避免覆盖当前数据。PowerShell 示例：

```powershell
$env:BID_HTTP_PORT = '18080'
docker compose -p bid-agent-restore create
# 将下面目录替换成一次完成且校验过 manifest 的备份。
docker compose -p bid-agent-restore cp .\backups\20261102T080000Z\storage\. api:/app/storage/
docker compose -p bid-agent-restore run --rm --no-deps --user 0 --cap-add CHOWN --cap-add DAC_OVERRIDE api chown -R 10001:10001 /app/storage
docker compose -p bid-agent-restore up -d --wait
Invoke-RestMethod http://127.0.0.1:18080/api/ready
Remove-Item Env:BID_HTTP_PORT
```

恢复后检查数据库 `PRAGMA integrity_check`、项目／知识库数量、关键条款、向量检索、导出流程。模型缓存不恢复时向量功能可能重新下载模型。只有演练通过后才计划正式恢复切换。

`docker compose down` 删除容器和网络但保留卷；`docker compose down -v` 会删除卷，不能作为日常重启命令。

## 7. 升级与回滚

1. 运行备份并验证完整性。
2. 保存当前提交号、环境模板版本及镜像 ID／digest。
3. 在测试项目名／端口下构建并跑回归。
4. 设置明确的 `BID_IMAGE_TAG`，执行 build 和 up。
5. 检查 health、ready、项目列表、知识库和一份样本解析。
6. 回滚时使用上一镜像；涉及数据库结构变化则按迁移文档恢复对应备份。

SQLite schema 仍由 API 追加维护，当前 platform_migrations v16。PostgreSQL 使用显式 Alembic `b08_0008`，API 不执行 DDL；部署 overlay 在应用启动前完成 migrate。禁止对旧草稿／非空库直接 stamp。PostgreSQL 已接收新写入后不能直接切回旧 SQLite；回滚边界见 B08 手册。

## 8. 排错与验证

```bash
docker compose ps
docker compose logs --tail 100 api worker web
docker compose exec api python -c "from bid_agent.core.settings import DB_PATH; print(DB_PATH)"
docker compose exec web nginx -t
curl --fail http://127.0.0.1:8080/healthz
curl --fail http://127.0.0.1:8080/api/ready
python scripts/smoke_test.py --base-url http://127.0.0.1:8080
```

`scripts/smoke_test.py` 只发普通 HTTP 请求，不调用付费模型：固定检查静态入口、`/healthz`、`/api/health`、`/api/ready` 与 `/api/auth/status`。未开启认证时继续检查 `/api/projects`、`/api/knowledge/entries`、`/api/openapi.json`；开启认证时先断言未登录 `/api/projects` 返回 401／403。若提供账号密码（`--username`／`--password` 或环境变量 `BID_SMOKE_USERNAME`／`BID_SMOKE_PASSWORD`，回退 `BID_ADMIN_USERNAME`／`BID_ADMIN_PASSWORD`）则执行登录（解析 `bid_session` 与 `csrf_token`，兼容本机 HTTP 下 `Secure` Cookie）、`/api/auth/me`、`/api/projects`、`/api/knowledge/entries`（管理员 200，非管理员按设计验证 403）与退出登录；全程不打印密码、Cookie 或 token。未提供凭据时默认跳过登录后检查并以 0 退出，传 `--require-auth` 则判失败（退出码 1）。

| 现象 | 检查与处理 |
|---|---|
| Docker 引擎连接失败 | 启动 Docker Desktop，确认 Linux containers 与正确 context |
| 镜像层下载很慢 | 使用本次 DaoCloud 默认地址，检查 Docker 引擎的代理／网络；宿主机可访问不等于引擎可下载 |
| 端口被占用 | `.env` 修改 `BID_HTTP_PORT` 后重新创建 web |
| web 502 | 查看 API 状态和日志；确认两个服务同 Compose 网络，检查 `/ready` |
| 健康但模型调用失败 | health 不测密钥；核对模型 ID、URL、配额和供应商错误 |
| 容器里无法连接宿主模型 | Docker Desktop 使用 `host.docker.internal`，不要填容器自身的 `127.0.0.1` |
| 数据库只读／Permission denied | 检查命名卷权限和导入文件的 UID/GID 10001 |
| 上传 413 | 文件上限／Nginx 上限需一起检查 |
| 任务一直排队 | 检查 worker 是否 healthy；确认 `worker-heartbeat*`（默认形如 `worker-heartbeat-<pid>`，在 tmpfs `/tmp` 下，可用 `BID_WORKER_HEARTBEAT_PATH` 指定前缀）心跳文件在更新，再查看 worker 日志中的认领记录 |
| 任务解析阶段无变化 | 进度是阶段标记；本地解析／远程服务尚未结束时不会逐页更新。检查 Worker 日志 |
| 取消后仍在运行 | 当前解析调用结束后才终止；失联 Worker 等租约恢复 |
| 登录后写入 403 | 刷新页面获取 CSRF；核对项目角色、Cookie 与 HTTPS 的 Secure 设置 |
| 重建容器后数据看不到 | 检查 Compose 项目名是否改变、卷是否相同；宿主 storage 与命名卷不同 |
| full 找不到模型／离线失败 | 模型缓存是否下载，HF_ENDPOINT 是否可用，磁盘是否足够 |
| .doc 解析失败 | 先转换为 .docx，本地 Word COM 不支持 Linux |

本轮已有登录、项目权限、原件和解析恢复。生产发布前仍需账号生命周期、全业务审计、请求限流、真实扫描件／复杂表格评测、备份恢复及容量验收。当前回环地址默认适用于本机使用和受控测试。

## 9. 本地调试后台任务

优先使用 Compose，能同时验证 Linux Worker。宿主 Python 调试时，在 API／Worker 两个终端设置一致的 `BID_DB_PATH`、`BID_STORAGE_DIR` 和 `PYTHONPATH=backend`。API 先启动完成建表，然后运行：

```bash
python -m bid_agent.worker
```

Worker 在同一时间只运行一个后台任务进程，按 `kind` 执行解析、要求精抽或导出；硬超时后终止该进程并按可重试失败处理。仅启动 uvicorn 不会执行这些后台任务。
