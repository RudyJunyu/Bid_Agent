<h1 align="center">Bid Agent · 招投标智能工作台</h1>

Bid Agent 面向招投标文档的整理、解析与辅助编写，将项目、招标原件、修订版本和解析任务集中到浏览器工作台。上传后由后台处理，刷新页面或重启容器后，仍可查看原件、任务历史和已保存的解析结果。

在文档工作台之外，项目保留了条款抽取、知识库、证据检索、目录及章节草稿工具。模板默认使用硅基流动上的 `DeepSeek V4.1 Flash`（`deepseek-ai/DeepSeek-V4.1-Flash`）；填入自己的 API 密钥后可做智能分析，旧分析页仍可改选 DeepSeek 官方接口。扫描件可再配置自己的 MinerU 令牌。

> **当前版本：0.3.0。** 文档与后台解析、B07 要求清单及投标闭环骨架已落地。支持 SQLite／PostgreSQL，具备 Alembic、离线迁库和备份恢复路径；生产切流须按 [B08 手册](docs/implementation/b08-postgres.md) 验收。完整标书协同与独立 PDF Worker 仍属后续。

AI 与协作者请先读根目录 [AGENTS.md](AGENTS.md)（结构、约定、验证与安全边界）；文档总入口见 [文档导航](docs/文档导航.md)。

## 项目结构

下面列出当前主要目录与入口；未展示本地忽略的依赖、`storage` 运行时数据与 IDE 配置。更细的职责、调用链与修改约定见 [AGENTS.md](AGENTS.md)。

```text
Bid_Agent/
├── frontend/
│   ├── web/                    # 浏览器静态页：工作台 + 原分析工具
│   │   ├── workspace.html/.js  # 默认首页：项目、原件、要求、闸门、审查、导出
│   │   ├── index.html/app.js   # 旧分析／知识库／标书工具
│   │   └── api.js              # 同源 /api 客户端
│   └── desktop/                # 可选 Electron 外壳
├── backend/bid_agent/
│   ├── main.py                 # FastAPI 入口与数据库初始化
│   ├── worker.py               # 数据库轮询 Worker 与后台任务进程守护
│   ├── api/routes/             # auth／workspace／requirements／stages／bids／reviews…
│   ├── repositories/           # 项目、知识、权限、版本、任务、闸门、标书与合规
│   ├── schemas/                # 输入模型与 ParsedDocument
│   ├── services/               # 解析、要求抽取、目录、审查、导出
│   ├── compliance/             # 可插拔合规检查（规则优先）
│   ├── parsing/                # PDF／DOCX／其他解析器及策略
│   ├── analysis/               # 规则、Prompt 与专项抽取
│   ├── rag/                    # 关键词与可选向量检索
│   ├── generation/             # 目录及章节草稿生成
│   ├── review/                 # 旧内容辅助审查
│   ├── infrastructure/         # 原件存储、数据库、LLM、DOCX 导出
│   ├── core/                   # 环境配置、身份与会话
│   └── agents/                 # Plan-and-Solve 示例（未接入主链路）
├── deploy/                     # Dockerfile 与 Nginx 配置
├── requirements/               # 基础／完整依赖与锁文件
├── scripts/                    # 启动、备份、索引维护与离线评测验收（eval_quality_metrics.py、run_three_sample_acceptance.py、acceptance_report.py）
├── tests/                      # pytest 回归与旧路由契约
├── docs/                       # 方案、架构、实施、部署、验证、样例招标文件
├── archives/                   # 历史迁移包（非开发基线）
├── storage/                    # 本地／Compose 数据挂载点（gitignore）
├── compose.yaml                # web／api／worker（默认 SQLite）
├── compose.postgres.yaml       # PostgreSQL overlay：postgres + migrate
├── AGENTS.md                   # AI／协作者仓库指南
├── pyproject.toml
└── .env.example
```

## 功能特性

### 项目与原件管理

- **按项目归档**：集中管理招标文件、澄清文件和附件，支持关联原文档。
- **保留历史版本**：修订稿产生新版本；同一文档重复上传相同内容时复用已有版本。
- **下载原始文件**：保留上传时的原始字节，使用 SHA-256 校验内容一致性。
- **支持多种格式**：原件存储支持 PDF、DOCX、PNG、JPEG、WEBP 和 HTML，默认单文件上限为 50 MiB。旧 `.doc` 文件需先转换为 `.docx`。

### 文档解析与后台任务

- **本地 PDF／DOCX 解析**：原生 PDF 文本和 DOCX 可在基础镜像中解析，无需模型密钥。
- **可选解析能力**：支持接入 MinerU；full 镜像提供本地 OCR、Docling 等依赖，具体能力取决于配置及模型准备情况。
- **统一解析结果**：保存正文、章节、来源版本、质量信息和统一 `ParsedDocument` 结构，支持下载 Markdown。
- **任务可恢复**：支持幂等提交、进度查询、事件历史、失败重试、取消，以及 Worker 失联后的重新处理。
- **页面与任务解耦**：关闭或刷新页面不会取消后台解析；返回项目后可以继续查看状态和结果。

### 智能分析与标书辅助

| 能力           | 当前用途                                       | 使用入口                       |
| -------------- | ---------------------------------------------- | ------------------------------ |
| 招标要点抽取   | 项目概览、资格、废标、商务、技术与评分要求分析 | 原分析工具；智能分析需配置 LLM |
| 知识库管理     | 知识条目创建、编辑、导入、导出                 | 原知识库工具                   |
| 证据检索       | 关键词检索，可选 Chroma 向量检索与重排         | 原检索工具；向量能力需额外配置 |
| 要求清单（B07） | 六类要求、证据定位、人工确认；可选 LLM 精抽     | 文档工作台                     |
| 阶段闸门／目录 | 要求→目录→审查→导出；评分对齐目录与覆盖率       | 文档工作台                     |
| 合规审查／DOCX | 规则优先检查包；通过闸门后提交后台 Word 导出任务 | 文档工作台                     |
| 目录与章节草稿 | 生成目录及章节初稿，辅助后续编辑               | 原标书工具                     |
| 内容辅助审查   | 规则检查、原文对照和模型辅助分析               | 原审查工具                     |

管理员可以从工作台的成功解析结果进入原工具核对正文。交接会保留工作台项目、文档版本和解析任务身份；旧业务表作为最新分析的兼容展示模型，不替代工作台的版本化要求与证据数据。生成内容仍需要人工核对。

### PostgreSQL 部署与迁库

设置 `DATABASE_URL` 后，新旧业务、任务与认证统一使用 PostgreSQL；连接异常不会回退 SQLite。通过 `compose.yaml` 加 `compose.postgres.yaml` 部署，迁移使用独立 owner，应用使用受限账号。已有 SQLite 数据先停写冷备，再试导入／逐表校验和正式导入；备份包含 PostgreSQL dump 与对象目录。具体配置、命令和回滚边界见 [切流手册](docs/implementation/b08-postgres.md)。默认启动方式仍为 SQLite。

### 登录与项目权限

- **本机模式**：默认只绑定 `127.0.0.1`，以单用户管理员模式使用。
- **账号模式**：开启认证后，通过用户名和密码登录，使用服务端会话和 CSRF 校验。
- **项目角色**：支持 owner、editor、viewer，控制原件、任务和结果的访问与修改。
- **旧入口保护**：认证启用后，原分析、知识库与检索接口仅管理员可用。

## 界面预览

以下为本项目真实 Docker 服务中的页面截图，使用合成演示招标文件。新安装时项目列表为空，创建项目并上传原件后即可看到对应文档与任务。

### 文档工作台

左侧切换项目，右侧保存原件、选择解析方式、查看历史版本与任务状态。

![文档工作台：项目、原件上传、历史版本与解析任务](docs/images/workspace-overview.png)

### 解析结果

按章节核对解析正文，查看来源版本、提示信息和统一结构，并下载 Markdown 或进入原工具继续分析。

![解析结果：章节正文、来源版本与 Markdown 下载](docs/images/workspace-result.png)

### 要求清单

查看六类要求、证据定位与人工确认；可选 LLM 精抽在任务中心跟踪进度。

![要求清单：六类筛选、证据定位与人工确认](docs/images/workspace-requirements.png)

## 技术架构

### 系统架构

```mermaid
flowchart LR
    User[浏览器 / 可选 Electron] --> Web[Nginx · web]
    Web -->|/api| API[FastAPI · api]
    API -->|原件保存 / 下载| Files[(原件持久卷)]
    API -->|项目 / 版本 / 任务| DB[(SQLite 或 PostgreSQL)]
    DB -->|认领待执行任务 · 续租| Worker[worker · 数据库轮询]
    Worker -->|读取原件| Files
    Worker --> Parse[本地解析 / 可选 MinerU]
    Worker -->|状态 / 事件 / 结果| DB
    API --> Legacy[原分析 / 知识库 / 标书工具]
    Legacy --> AI[可选 LLM / 向量检索]
```

默认 `docker compose` 包含 **web、api、worker 三个服务**，数据库是 SQLite，只有 web 发布宿主机端口。浏览器通过同源 `/api` 访问后端，API 与 Worker 共用应用镜像及业务数据卷。

加上 `compose.postgres.yaml` 后，额外启动本机容器里的 PostgreSQL 和一次性迁移。数据库不映射到宿主机端口。连接串里的主机名 `postgres` 是 Compose 服务名，不是另一台云数据库。

任务状态就是队列本身：Worker 直接按数据库状态认领待执行任务，没有消息中间件。任务写入与状态更新在同一事务提交，Worker 掉线靠租约过期重新排队，因此不需要外部队列；任务结果也不依赖浏览器长连接。

### 核心技术栈

| 层级        | 技术                                      | 职责                                     |
| ----------- | ----------------------------------------- | ---------------------------------------- |
| Web 界面    | HTML、CSS、JavaScript                     | 文档工作台、解析结果与原分析界面         |
| 后端 API    | Python、FastAPI、Pydantic                 | 请求校验、登录、项目权限和业务接口       |
| 数据访问    | Repository、SQLite WAL 或 PostgreSQL      | 项目、知识、版本、任务、事件和 outbox    |
| 任务系统    | 数据库轮询 Worker、租约与心跳              | 任务认领、进程隔离、硬超时与失联恢复     |
| 原件存储    | LocalObjectStore、SHA-256                 | 持久化原件、内容寻址和下载校验           |
| 文档处理    | pdfplumber、PyMuPDF、docx2python          | 本地 PDF／DOCX 解析与结构转换            |
| 智能能力    | OpenAI 兼容接口、可选 MinerU              | 条款分析、草稿生成和文档解析             |
| 可选本地 AI | Docling、OCR、Chroma、Embedding／Reranker | full 镜像中的扩展能力                    |
| 部署        | Docker Compose、Nginx、DaoCloud 镜像      | 三服务运行、同源代理、健康检查与日志轮转 |
| 桌面外壳    | Electron                                  | 打开同一网页，不单独启动 Python 后端     |

默认 API 单进程，Worker 同一时间只跑一个解析进程。PostgreSQL 已可在单机 Compose 中运行；S3 对象存储后端与本地缓存并发已实现但未做真实桶联调，多主机扩容尚未验收，详见[架构说明](docs/architecture/overview.md)。

## 快速开始

### 环境要求

| 项目     | 要求                                                   |
| -------- | ------------------------------------------------------ |
| 容器环境 | Docker Engine，或启用 Linux 容器模式的 Docker Desktop  |
| Compose  | Docker Compose 2.24 或更新版本                         |
| 网络     | 首次构建可访问 DaoCloud 镜像站和 Python 包源           |
| 使用方式 | 浏览器访问；仅运行 Docker 无需宿主机 Python 或 Node.js |

基础版可先从 4 GB 内存环境验证；本地 OCR、向量模型等完整能力需要更多资源，配置建议见[部署手册](docs/deployment/docker.md)。

### 方式一：脚本启动（推荐）

先获取项目并进入目录：

```bash
git clone https://github.com/RudyJunyu/Bid_Agent.git
cd Bid_Agent
```

Windows PowerShell：

```powershell
powershell -File scripts/start.ps1
```

也可以双击根目录的 `run.bat`。Linux／macOS：

```bash
sh scripts/start.sh
```

脚本会在 `.env` 不存在时复制配置模板，构建镜像并等待三个服务健康。Windows 已有镜像时可用 `powershell -File scripts/start.ps1 -NoBuild`。

### 方式二：手动 Docker 部署

Linux／macOS：

```bash
cp .env.example .env
docker compose up -d --build --wait --wait-timeout 180
```

Windows PowerShell：

```powershell
Copy-Item .env.example .env
docker compose up -d --build --wait --wait-timeout 180
```

已有 `.env` 时保留现有配置，仅补充所需字段。默认镜像来自 **DaoCloud**：Python 3.12 slim 与固定摘要的 Nginx 1.31.3。

| 入口             | 默认地址                         |
| ---------------- | -------------------------------- |
| 文档工作台       | http://127.0.0.1:8080/           |
| 原分析与标书工具 | http://127.0.0.1:8080/index.html |
| API 文档         | http://127.0.0.1:8080/api/docs   |
| API 就绪检查     | http://127.0.0.1:8080/api/ready  |

端口由 `.env` 的 `BID_HTTP_PORT` 控制，模板默认是 8080。上面的脚本启动使用 SQLite。没有旧业务库、希望直接用 PostgreSQL 时，按下一节配置后再启动。

### 启动成功后的终端

下面是本机实际启动成功后的输出节选，省略了镜像、命令和动态时间列。启动脚本只有在健康检查通过后才会打印 `READY`。

```text
SERVICE       STATUS                    PORTS
api           Up ... (healthy)          8000/tcp
web           Up ... (healthy)          127.0.0.1:8080->8080/tcp
worker        Up ... (healthy)          8000/tcp

============================================================
  BID AGENT | READY
  web / api / worker: healthy
  Workspace : http://127.0.0.1:8080/
  API docs  : http://127.0.0.1:8080/api/docs
  Next: Create project -> Upload original -> View parse result
  Logs: docker compose logs -f --tail 100 api worker
============================================================
```

### 完成第一次解析

1. 在左侧输入项目名称，点击“创建项目”。
2. 选择 PDF 或 DOCX 原件。有文字层的 PDF 在「自动」下默认走本地 pdfplumber；扫描件／无可用文本层才会推荐 MinerU（需配置 token）。
3. 点击“保存原件并解析”，在任务列表查看状态。此时可以刷新或离开页面。
4. 完成后点击“查看结果”，核对章节正文；使用“下载原件”或“下载 Markdown”保存文件。
5. 上传修订稿时，在“保存到”中选择原文档，系统新增 v2 并保留 v1。澄清和附件可设置类型及关联文档。
6. 管理员需要继续分析时，点击“进入原工具核对”。

### 全新安装 PostgreSQL

不需要在操作系统里单独安装 PostgreSQL。Docker 会拉取数据库镜像，并在项目网络里用服务名 `postgres` 启动。没有旧数据时也不做迁库。

`.env` 被 Git 忽略，不会出现在 GitHub 上。每个克隆仓库的人复制模板后，填写自己的密钥和密码，数据也在自己的机器上。

Windows PowerShell：

```powershell
Copy-Item .env.example .env
```

Linux／macOS：

```bash
cp .env.example .env
```

然后至少改这些项。三组密码使用不同的随机字母数字串；密码里若有保留字符，写入 URL 前要编码：

```dotenv
POSTGRES_USER=bid_owner
POSTGRES_DB=bid_agent
POSTGRES_PASSWORD=自己的数据库管理密码

BID_MIGRATION_DATABASE_URL=postgresql+psycopg://bid_owner:自己的数据库管理密码@postgres:5432/bid_agent
DATABASE_URL=postgresql+psycopg://bid_app:自己的数据库应用密码@postgres:5432/bid_agent

BID_AUTH_ENABLED=true
BID_ADMIN_USERNAME=admin
BID_ADMIN_PASSWORD=自己的网页登录密码
BID_COOKIE_SECURE=false
```

`LLM_API_KEY` 填自己的硅基流动密钥。`MINERU_API_TOKEN` 只在使用远程解析时填写。向量、重排和搜索保持模板里的关闭状态即可。

```powershell
docker compose -f compose.yaml -f compose.postgres.yaml up -d --build --wait --wait-timeout 180
```

打开 http://127.0.0.1:8080/ 。`/api/ready` 应返回 `database=postgresql`。迁移容器成功后退出码为 0，不需要一直保持运行。此后查看状态、日志和备份时，命令都要带上同样的两个 `-f` 文件。已有 SQLite 业务数据不能用空库代替，按 [切流手册](docs/implementation/b08-postgres.md) 停写后再导入。

## 配置说明

配置模板位于 [.env.example](.env.example)。修改后按当前部署方式重新创建容器，SQLite 用 `docker compose up -d --force-recreate --wait --wait-timeout 180`，PostgreSQL 再加 `-f compose.postgres.yaml`。只执行 `restart` 不会读入新的环境变量。

### 常用环境变量

| 变量                                                | 默认值                   | 说明                                                |
| --------------------------------------------------- | ------------------------ | --------------------------------------------------- |
| `BID_BIND_HOST`                                   | `127.0.0.1`            | 网页监听地址                                        |
| `BID_HTTP_PORT`                                   | `8080`                 | 网页和同源 API 的访问端口                           |
| `BID_IMAGE_TARGET`                                | `runtime`              | `runtime` 基础版；`full` 安装本地 AI 相关依赖   |
| `BID_MAX_UPLOAD_MB`                               | `50`                   | 单文件大小限制，单位 MiB；调整时同步修改 Nginx 上限 |
| `BID_AUTH_ENABLED`                                | `false`                | 是否启用账号登录和项目角色权限                      |
| `BID_ADMIN_USERNAME`                              | 空                       | 首次启用认证时创建的管理员用户名                    |
| `BID_ADMIN_PASSWORD`                              | 空                       | 首次管理员密码，长度 12–256 字符                   |
| `BID_COOKIE_SECURE`                               | `false`                | 浏览器使用 HTTPS 时设置为 `true`                  |
| `LLM_MODEL_ID`                                    | `deepseek-ai/DeepSeek-V4.1-Flash` | 硅基流动上的 DeepSeek V4.1 Flash          |
| `LLM_BASE_URL`                                    | `https://api.siliconflow.cn/v1` | 硅基流动的 OpenAI 兼容接口地址               |
| `LLM_API_KEY`                                     | 空                       | 自己的模型密钥；留在本机 `.env`，不提交             |
| `MINERU_API_TOKEN`                                | 空                       | 自己的远程 MinerU 令牌；不用远程解析可留空          |
| `BID_VECTOR_STORE_ENABLED`                        | `false`                | 是否启用向量检索能力                                |
| `RERANKER_ENABLED`                                | `false`                | 是否启用本地重排模型                                |

镜像地址通过 `PYTHON_IMAGE`、`NGINX_IMAGE` 覆盖。全部参数、模型缓存及迁移方式见 [Docker 部署手册](docs/deployment/docker.md)。

### 模型与解析能力

**本地解析无需密钥。** 模板里的模型展示名是 `DeepSeek V4.1 Flash`，走硅基流动，接口 ID 是 `deepseek-ai/DeepSeek-V4.1-Flash`，地址是 `https://api.siliconflow.cn/v1`。智能分析把硅基流动密钥填进 `LLM_API_KEY`。旧分析页仍可改选 DeepSeek 官方；那时候要换官方密钥，并把地址改回 `https://api.deepseek.com`。

使用远程 MinerU 时配置自己的 `MINERU_API_TOKEN`。本地 OCR、Docling、Chroma 等能力需选择 full 镜像，按需启用配置并准备模型；仅切换镜像目标不会自动启用全部能力。要求精抽默认关闭深度思考。

### 团队账号与项目角色

```dotenv
BID_AUTH_ENABLED=true
BID_ADMIN_USERNAME=admin
BID_ADMIN_PASSWORD=replace-with-a-unique-password
```

首次启动会创建管理员。管理员已存在后，修改环境变量不会重置其密码。通过 HTTPS 提供团队访问时，同时设置 `BID_COOKIE_SECURE=true`。

| 角色   | 查看原件与结果 | 上传、解析、取消与重试 | 管理项目成员 | 原分析工具 |
| ------ | -------------- | ---------------------- | ------------ | ---------- |
| 管理员 | 全部项目       | 允许                   | 允许         | 允许       |
| owner  | 自己的项目     | 允许                   | 允许         | 不开放     |
| editor | 已授权项目     | 允许                   | 不允许       | 不开放     |
| viewer | 已授权项目     | 不允许                 | 不允许       | 不开放     |

账号创建和成员分配操作见[权限与接口说明](docs/implementation/b01-b06.md#8-权限与接口)。当前尚无独立账号管理页面、密码找回和统一业务审计。

## 数据保存与日常运维

### 持久化数据

| 默认命名卷                | 保存内容                               |
| ------------------------- | -------------------------------------- |
| `bid-agent_bid-data`      | 原件 objects、可选 Chroma；SQLite 部署时还有数据库文件 |
| `bid-agent_postgres-data` | PostgreSQL 数据目录；只有加载 overlay 时存在           |
| `bid-agent_model-cache`   | 模型下载缓存                                           |

卷名前缀随 Compose 项目名变化。宿主机 `storage/` 用于本地开发，与 Docker 命名卷不是同一位置。

`docker compose down` 保留数据卷；**需要保留数据时不要执行 `docker compose down -v`**。

### 常用命令

```bash
# 查看服务状态。PostgreSQL 部署请在前面加上 -f compose.yaml -f compose.postgres.yaml
docker compose ps

# 跟踪业务日志
docker compose logs -f --tail 100 api worker

# 停止与再次启动
docker compose stop
docker compose up -d --wait --wait-timeout 180

# 检查反向代理配置
docker compose exec web nginx -t
```

宿主安装 Python 3.11+ 后，可以使用无需第三方包的冷备份脚本：

```bash
python scripts/backup_data.py
```

脚本短暂停止业务写入服务，备份数据库和原件、生成哈希清单，再恢复此前运行的服务。备份不包含 `.env` 和模型缓存；恢复及升级步骤见[部署手册](docs/deployment/docker.md#6-备份与恢复)。

## 本地开发

推荐使用与容器一致的 **Python 3.12**；项目声明支持 Python 3.11／3.12。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux / macOS: source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements/dev.in
python -m pip install --no-deps -e .
python -m pytest -q
ruff check backend tests scripts
```

推荐先使用 Compose 调试完整链路。宿主机分别运行 API 和 Worker 时，须配置一致的数据库与原件目录，并先完成 API 初始化；仅启动 uvicorn 不会执行解析、精抽或导出等后台任务。具体启动方式见[本地调试说明](docs/deployment/docker.md#9-本地调试后台任务)。

需要桌面窗口时，在服务已启动的前提下执行：

```bash
cd frontend/desktop
npm ci
npm start
```

Electron 默认连接 `http://127.0.0.1:8080`，使用其他端口时通过 `BID_WEB_URL` 指定工作台地址。

## 开发进度

第十轮正式投标门禁与验收可信度专项重构（2027-01-01，收口第九轮未闭合的变体绕过）：材料证明义务按 `explicit_proof`／`asset_hint`／`exempt` 三分离并与可改 `is_mandatory` 解耦；保护性要求驳回改为必填理由的普通驳回或申请人与独立审批人分离的双人流程（新增 `requirement_rejection_requests` 表，SQLite platform v16／PostgreSQL `b08_0008`，禁止自批，批准与要求变更同事务撤审批并重开 check，无凭据驳回不豁免）；量化校验改为指标对象、动作、包号、数值结构化绑定并修复简洁承诺与联合承诺误伤；验收汇总升级为 `acceptance-summary/v9`（构建与校验共用同一公式，人工指标与快照一致性、复核时间不早于快照），新增人工快照正式合并入口 `--merge-human-snapshot` 与 `--check --verify-db` 只读复核。实测 SQLite 全量 **667 passed、4 skipped**，一次性 PostgreSQL 17 全量 **671 passed、0 skipped**；三样例离线验收未关闭高风险 **15/36/34**，6 份正式导出全部 400 拦截、6 份草稿全部成功，工程门禁与验收一致性校验通过。**真实业务验收仍未通过**（本轮为离线规则成章、使用预设虚构夹具资产、未做真实人工签字与 Word 逐页验收，三样例仍待真实企业材料、真实模型首稿与人工复核）。详见[第十轮专项重构验收报告](docs/evaluation/2027-01-01-round10-gate-and-acceptance-refactor.md)、[投标闭环说明](docs/implementation/bid-pipeline.md)与[验证记录](docs/verification.md)。

| 阶段       | 内容                                              | 状态   |
| ---------- | ------------------------------------------------- | ------ |
| B01–B03   | Repository、授权原件存储、文档版本与澄清附件关系  | 已实现 |
| B04–B06   | 任务表、outbox、Worker、后台解析与统一结果结构    | 已实现 |
| 配套工作台 | 登录与项目角色、文档列表、任务进度、结果和下载    | 已实现 |
| B07       | 六类要求清单、证据定位与可选 LLM 精抽            | 草案已落地 |
| B08       | PostgreSQL 运行、Alembic、离线迁库与备份          | 已实现；生产切流未执行 |
| 闭环骨架  | 闸门、目录、章节版本恢复、批量章节生成、矩阵、资产附件解析与字段确认、检索、审查、DOCX | 骨架已落地 |
| B14–B16   | 正式排版与 PDF、生产恢复和容量验收                | 未签字 |

当前验证记录中，SQLite 全量 pytest 为 **237 passed、4 skipped**（2026-12-18，跳过项为需显式测试库的 PostgreSQL 集成测试）；PostgreSQL 全量在隔离 PostgreSQL 17 容器上为 **241 passed**（2026-12-18，对应 `b08_0006` 阶段，含迁移与离线迁库校验）。GitHub Actions 最近一次运行全绿（之后新增的回归仅在本地验证）。已完成隔离浏览器上传解析、要求审核、目录、审查审批和异步导出任务验收，真实 MinerU／LLM／OCR 基础联调、「解析→精抽→目录→成章→审查→导出」全链路验收，真实模型批量章节生成验收（隔离 SQLite＋真实 API／Worker，4 章成功、版本来源与幂等正确），企业资产 PDF 附件解析／字段确认／成章引用验收（隔离 SQLite＋真实 API／Worker，字段与附件证据均定位到 p.2），真实模型附件证据成章复跑（4 章 43.9 秒，资格章节原样保留附件证书编号并引用 p.2，过期证书未泄漏），资产解析工作台真实浏览器点击验收，以及纯图片扫描 PDF 的 MinerU VLM 字段抽取与页码定位验收（5 字段均定位到 p.2）；真实 LibreOffice PDF 转换、容器级 Worker 强杀恢复、生产容量／RTO、人工视觉签字及章节版本／批量生成的前端浏览器点击验收仍待验证。范围见[验证记录](docs/verification.md)。

当前解析结构以章节为主要粒度；未提供真实页码或坐标的解析器会保留空值并提示。企业资产附件解析复用该解析管线，按标签规则抽取 9 类证书／业绩字段，并利用块内页码标记把字段引用与证据块定位到真实物理页码（PDF 由 pdfplumber 或 MinerU 结果包 `content_list` 的 `page_idx` 提供页码标记；DOCX 通常无页码时保留空值；MinerU 未能锚定的页以 `<!-- page:unknown -->` 边界保留下游未知页码，不继承上一页）；人工确认字段会同步资产主数据并写入证据库，过期／停用资产块不参与检索与成章。扫描件 OCR 模式、复杂跨页表格与 LLM 抽取质量仍需业务样本评测；full 镜像的完整推理能力尚未实测验收（宿主机按 `requirements/full.lock` 安装依赖后已验证 RapidOCR 基础识别）。

## 常见问题

| 问题                              | 处理方式                                                                          |
| --------------------------------- | --------------------------------------------------------------------------------- |
| 没有模型密钥能用吗？              | 可以管理项目、原件和版本，并使用本地 PDF 文本／DOCX 解析；智能分析另需 LLM 配置。 |
| 页面能打开，任务一直排队？        | 检查 worker 是否 healthy、心跳文件是否在更新，再查看 worker 日志。                 |
| 8080 端口被占用？                 | 修改 `.env` 中的 `BID_HTTP_PORT`，重新创建服务，按终端给出的地址访问。        |
| 自动解析提示 MinerU 错误？        | 多为扫描件或缺文本层；配置 `MINERU_API_TOKEN`，或对有文字层 PDF 用本地解析／重试（0.3.0 后自动默认本地）。 |
| 点了取消为何仍在处理？            | 运行中的解析需等待当前调用结束再丢弃结果；取消不是立即杀死进程。                  |
| 重建容器后找不到数据？            | 检查 Compose 项目名及命名卷是否改变，确认没有删除数据卷。                         |
| 上传到 GitHub 后，别人会用我的密钥和数据库吗？ | 不会。`.env` 不入库。对方要填写自己的 API 密钥、MinerU 令牌和 PostgreSQL 密码，并在自己的电脑上启动数据库。 |
| 能直接导出正式 Word／PDF 标书吗？ | 工作台可导出 DOCX。正式排版模板和 PDF 转换尚未完成生产验收。原件和 Markdown 下载可用。 |

## 文档导航

完整索引见 [docs/文档导航.md](docs/文档导航.md)。

| 文档                                               | 内容                                   |
| -------------------------------------------------- | -------------------------------------- |
| [AGENTS.md](AGENTS.md)                             | AI／协作者约定、结构、验证与安全边界   |
| [完整项目实施方案](docs/project-completion-plan.md) | 最终业务目标、阶段依赖与验收要求       |
| [B01–B06 实施说明](docs/implementation/b01-b06.md) | 数据模型、状态机、接口、权限与实现边界 |
| [架构梳理](docs/architecture/overview.md)           | 模块职责、新旧业务链路及技术债         |
| [Docker 部署手册](docs/deployment/docker.md)        | 配置、登录、迁移、备份恢复与排错       |
| [验证记录](docs/verification.md)                    | 已执行检查、故障验证及尚未覆盖范围     |
| [解析样例](docs/samples/README.md)                  | 公开招标文件样例（供后续解析评测）     |
