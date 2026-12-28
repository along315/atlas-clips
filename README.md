# 直播切片

在浏览器选择本地原片，提取音轨、标注候选区间，再在本机裁切并下载 ZIP。只有明确选择投递的片段才发送到素材库。

[查看实机操作视频 · 32.8 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![直播切片的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-clips.git
cd atlas-clips
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8619/health
```

打开 [本机工作台](http://127.0.0.1:8619/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 用自有原片和字幕导出第一段视频

1. 运营或管理员在「切片工作台」点「新建任务」→「选择本地原片」。选一段有使用权、浏览器能播放的有声视频，例如 20 秒入园讲解。标题填“植物园入园演示”，商品编码填 `GARDEN-PASS`，分析模板选「直播」。
2. 在「配套字幕」选择对应的 SRT 或 VTT 文件，确保时间码落在原片内。例如第 2 到 15 秒讲解“植物园通行证如何激活？在植物园入口扫码激活。”。点「提取音轨并分析」，原片保留在本机，分析端会收到音轨与字幕。
3. 从「任务记录」打开这笔任务，核对字幕来源和分析方式。在「候选片段」点「播放选段」检查起止位置，再点「生成成片」→「下载 MP4」。多段可勾选后「批量裁切」并下载 ZIP。刷新页面后按提示重新关联同一原片。
4. 默认文字 CLI 分析带时间轴的文本。没有字幕时，需配置 `CLIPS_ASR` 为可用的 `whisper`、`compatible` 或 `groq` 及对应模型或服务。演练中的声音强度选段不产生语义转写。字幕须手动回流。正式语音识别若开启自动送审，需先配置同店 P02。成片入库另需 P08，直接下载可独立完成。

[业务模型配置](docs/TEXT_MODEL.md) · [合成媒体](docs/samples/README.md)

## 真实音轨识别与切片

正式模式禁用样片接口，使用原片及字幕或明确配置 ASR。可用 Whisper 在 CPU 上分窗识别，重叠词去重后还原原始时间。

长音轨的分窗验证不能证明浏览器承载超大视频。需用目标设备和获授权原片测内存、画面、声音和对齐。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![直播切片首次登录](docs/media/production.png)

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
| 专项依赖 | FFmpeg.wasm、WORKERFS、Web Worker、FFmpeg、pywhispercpp、SSE、ZIP |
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
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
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
