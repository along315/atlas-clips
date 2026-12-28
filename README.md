# 直播切片

在浏览器选择本地原片，提取音轨、标注候选区间，再在本机裁切并下载 ZIP。只有明确选择投递的片段才发送到素材库。

[查看实机操作视频 · 22.4 秒](docs/media/walkthrough.mp4)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![直播切片的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。使用能读取此私有仓库的 GitHub 账号。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-clips.git
cd atlas-clips
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8619/health
```

打开 [本机工作台](http://127.0.0.1:8619/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

选择有授权的本地视频，可带字幕。新建任务后查看分窗和候选片段，编辑导出稿、预览并下载。投递前分别检查视频范围与可回流的文字。

[业务模型配置](docs/TEXT_MODEL.md) · [合成媒体](docs/samples/README.md)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 打开合成回放的分析结果，在候选列表选择一段，点击「播放选段」，对照原片和波形。
2. 在「编辑本地导出稿」保留原始起点，取该候选的前 4 秒，应用修改后选择「生成成片」。
3. 在浏览器内预览裁切结果，下载 ZIP，核对清单、MP4 文件头、时间范围和成片时长。

原始任务和候选保留不变，不执行素材入库或转写回流。录制展示的是已分析样本的本地裁切。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![直播切片的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | FFmpeg.wasm、WORKERFS、Web Worker、FFmpeg、SSE、ZIP |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["本地挂载与音轨提取"] --> B["持久任务、分段和高光去重"] --> C["本机裁切、压缩包与选段投递"]
    B --> D["本店业务记录与审计"]
```

有转写或字幕时可选择 CLI、AppKey 或 DeepSeek 做内容分析。语音转写使用独立配置。没有文字依据时只做声音能量选段，不生成虚构台词。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

六小时合成音频实验覆盖服务端分窗、落库和时间定位。浏览器仍受本机内存和编解码器限制。实际大体积视频的峰值内存、真实 ASR 准确率和网络节省量需分别测量。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-clips/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[对话数据工坊](https://github.com/along315/atlas-conversations) · [多模态素材库](https://github.com/along315/atlas-assets)
- 实现参考　[whisper](https://github.com/openai/whisper)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
