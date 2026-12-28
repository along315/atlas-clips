# 直播切片后端工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

本仓独立复现验收清单 P09-01 至 P09-06，对应清单注明的第 8 页。未使用原直播、硬件基线或运营记录。实验仅用仓内合成素材与人工合成音轨。浏览器保留原片，服务端负责校验分析音频、持久化后台任务、生成可核验的时间轴和分别投递经人工选用的媒体与文本。

## 运行与选择模式

Python 3.12 的依赖由仓内 `requirements.txt` 固定。`requirements-domain.txt` 固定本机语音识别用的 pywhispercpp 和 NumPy。系统需要 PATH 可找到带 libmp3lame 的 FFmpeg 和 FFprobe，运行测试还需 libx264。镜像已经包含媒体工具。按[运维手册](OPERATIONS.md)初始化数据库和账号。干净的隔离环境中可执行以下命令，数据库 URL 和口令由环境注入。

```bash
python -m pip install -r requirements-dev.txt
python -m app.bootstrap --seed
python -m uvicorn app.main:app --host 127.0.0.1 --port 8619
```

`seed` 将 A 店 140 秒合成讲解与 28 条字幕、B 店原片 25–60 秒的中立演示与 7 条复位字幕分别入队。B 店不会收到 A 店的指南数量。种子使用同一条队列和本地分析算法，初始化后需等待工作进程领取。演示原片下载固定指向仓内授权文件，B 店只做合成素材的关键帧封装。用户上传的视频没有服务端代切入口。

| 配置 | 默认值与作用 |
| --- | --- |
| `DATABASE_URL` | 生产指定 PostgreSQL 连接串，使用 SQLAlchemy psycopg 驱动。自动化用例强制指向独立临时 SQLite。 |
| `CLIPS_WORKER` | 缺省为 1，在 FastAPI 生命周期内启动一个工作线程。设为 0 可拆分工作进程，另在相同配置和数据库下运行 `python -m app.clip_worker`。 |
| `CLIPS_ASR` | `local` 仅提取声音能量。`groq` 需要 `GROQ_API_KEY`，`GROQ_MODEL` 默认 `whisper-large-v3-turbo`。提供 SRT 或 WebVTT 时优先使用字幕并显示 `subtitles`。 |
| `CLIPS_ANALYSIS` | 默认 `shared` 经 `app.llm` 读取 `ATLAS_LLM_MODE`，可选 `cli`（默认）、`appkey`、`offline`。显式 `local` 采用本地规则，`deepseek` 需要 `DEEPSEEK_API_KEY` 和可选的 `DEEPSEEK_MODEL`（默认 `deepseek-flash`）。无字幕且未启用语音识别时只按声音能量选段。详见[选段模型与时间轴来源](TEXT_MODEL.md)。 |
| `ATLAS_PEERS_JSON` | 共用 `peer` 按服务名与店铺绑定接收地址和服务密钥。`atlas-assets` 接收选用成片，`atlas-conversations` 接收转写。缺少配置时明确返回 503，不建立成功凭证。 |

默认路径不向外发送模型请求。切换识别或分析供应商应先取得素材和服务授权，按店铺核对运行环境。语音识别需要上传实际分段音频，分析模型只接收经清洗的时间轴资料。严禁把真实声音、聊天或凭据写入样本及版本库。启用云端前应另做数据合规与供应商计费检查。模型单批发起一次请求，连接超时为 5 秒，读写超时为 90 秒。对于结果不确定的中断，人工核对后再恢复，计费接口不能承诺恰好一次。

## 可核对的业务调用链

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant A as FastAPI
    participant D as PostgreSQL
    participant W as 分析进程
    participant U as 受权下游
    B->>A: MP3 和元数据，可带纯文本字幕
    A->>D: 一次事务写任务、音轨块、事件与审计
    A-->>B: 任务编号和首条快照
    W->>D: 跳锁领取、续租、逐窗保存检查点
    B->>A: SSE 携带已读事件号
    A->>D: 只取该店该任务的后续事件
    A-->>B: 状态、序号、进度
    W->>D: 复核租约，写入终态并删除音轨块
    B->>A: 回读候选、字幕及波形
    B->>B: 裁切、预览、导出 ZIP
    B->>A: 明确选用的独立成片或转写回流
    A->>D: 领取独立投递凭证
    A->>U: P08 成片或 P02 待审文本
    U-->>A: 固定来源对应的回执
    A->>D: 核对店铺和投递令牌，保存回执
```

- `app/domain.py` 管理读写授权、上传、SSE、恢复和两个独立投递入口。admin 和 operator 可读写，reviewer 只读。所有业务查询按已验证身份的店铺过滤。拒绝跨店时记录资源摘要，返回 404。普通审计不写媒体、原话、密钥或供应商响应。
- `app/clip_store.py` 定义 `clip_jobs`、`clip_audio`、`clip_events`、`clip_checkpoints`、`clip_deliveries`。通过共用 Base 加入初始建表流程。首次启动可用 `ATLAS_BOOTSTRAP_SCHEMA=1` 创建缺失表。已存在的表需另行评估 DDL 迁移，启动流程不能修改历史字段或执行回滚。任务状态、事件序号和检查点同事务写入。
- `app/clip_worker.py` 的调度器只跨店读取待领取标识，业务加载与最终更新复核店铺、任务、运行态、随机令牌和未过期的租约。PostgreSQL 使用 `FOR UPDATE SKIP LOCKED`，最终更新仍保留条件，SQLite 测试同步覆盖竞争写入。租期 100 秒，独立心跳每 20 秒续期，每个窗口或批次前再次复核。各节点必须同步系统时钟。关闭后不再领取，非正常退出只允许过期任务重新进入。成功清理源音频和检查点，失败保留，重试只处理缺失的窗口和批次。
- `app/clip_media.py` 校验实际 MPEG-2 Layer III 帧、流数、码率和采样率，拒绝额外轨道与尾随非音频数据。每个音频块至多 1 MiB，落库和任务创建同事务；读取时顺序重建并核对 SHA-256。该设计避免多进程依赖共享本地目录，代价是大音轨对数据库日志和备份有写放大。
- `app/clip_delivery.py` 将网络调用与数据库锁分离。投递前固定目标内容摘要和 120 秒租约，完成后按令牌复核。下游已写入但本地未取得回执时，重试重用来源键。P08 的键由任务、候选和版本组成，P02 的键由任务、转写版本和分组号组成。下游需要据此去重。转写每组按整句最多 1800 字，任一批失败后保留前批回执，全部完成后才写任务 `feedback_id`。
- `app/clip_providers.py` 映射 Groq 的 multipart 请求、DeepSeek 的 JSON 输出及共享模型的单次结构化调用。响应需通过时间范围、分数、必填字段及来源校验。供应商异常均显式失败，未返回文字不会生成伪转写。版本切换时建议排空旧队列，避免同一任务使用不同模型版本。

## HTTP 入口与限制

| 方法和路径 | 输入与输出 |
| --- | --- |
| `GET /api/sample`、`GET /api/sample/subtitles` | 按店铺返回授权 MP4 或 `{subtitles}`。 |
| `POST /api/jobs` | multipart 只允许 `audio` 一个文件，必填 `title`、`template`、`original_bytes`，可选 `product_id`、`request_id` 和 `subtitles`。同店同请求号和相同有效载荷重放返回原任务，内容冲突 409。 |
| `GET /api/jobs`、`GET /api/jobs/{id}` | 列表支持 `offset` 和 `limit`，最多 100 条。详情增加 `events`、`transcript`、`clips`、`waveform` 和 `delivery_errors`。时间轴为秒，时间戳为 UTC，评分与进度范围 0–100。 |
| `GET /api/jobs/{id}/events` | 标准 SSE 的 `id` 与单任务事件序号一致。取 `after` 与 `Last-Event-ID` 较大值，逐条推送后续快照。终态断开，连接最长 55 秒，等待期间不占用数据库连接或线程，逐批复核身份，客户端回读详情并按需续订。 |
| `POST /api/jobs/{id}/retry` | 仅允许仍有源音轨的失败任务恢复，条件包含店铺、状态与事件版本。重复点击返回 409。 |
| `POST /api/jobs/{id}/metrics` | 允许上报 `extract_ms`、`upload_ms`、`cut_ms`、`zip_ms`、`peak_memory_bytes` 中已测项，峰值取较大者。`audio_ms`、`analysis_ms`、`total_ms` 和批次数为独立的最近一次后端运行测量。 |
| `POST /api/jobs/{id}/clips/{clip_id}/publish` | 一个名为 `file` 的 MP4，校验候选归属、音视频轨及起始差，时长须与选段相差不超过 0.7 秒，音视频起点差不超过 0.25 秒，轨道时长差不超过 0.5 秒。禁止整片。服务器没有用户原片，不能独立证明上传画面来自哪个绝对时刻。 |
| `POST /api/jobs/{id}/feedback` | 不接收外部文本。只取当前完成任务的转写。返回首个 `id`、所有 `ids` 和 `duplicate`，无语义文字时返回 409。 |

单次音轨限制 205 MiB、1 秒至 7 小时、16 kHz 单声道恒定 64 kbps，字幕最多 1 MB、两万条，成片最多 64 MiB。要求 Content-Length，代理应限制请求体和读取超时，并对 SSE 关闭缓冲。每个 API 进程只允许一个媒体上传，繁忙返回 429，临时盘不足返回 507。Linux 复用 multipart 临时文件的描述符，仅将该描述符传给 FFprobe；没有 procfs 时使用单独临时路径。按每个进程一份上传、每个工作线程一份待解码音轨和其他运行开销规划磁盘。无 procfs 时需再留一份上传副本。多个容器进程共享临时卷时应按总并行量扩容。成功任务的转写、事件及回执和失败任务的音频目前需要运营按存储制度留存或清理，没有自动过期和跨仓撤销通知。

## 时间轴与取舍

1. `windows` 以 16,000 个采样点为 1 秒，每 1,500 秒一个核心区，两侧各补至多 5 秒。第二段实际起点为 1,495 秒。`restore` 将上游段内时间加实际起点。`stitch` 仅跨窗口合并文本相同或包含且覆盖较短句 45% 以上的识别段，优先保留较完整文本。字幕按绝对句首归属核心窗口，跨界句不再二次平移。模型改写同一句或改变分句结构时仍可能需要人工检查。
2. `batches` 按序列化后的资料估计约 6,000 Token，预留每侧约 450 Token 放相邻完整语句。估算把非 ASCII 字符按一字、ASCII 约三字符计一 Token，未声称与供应商实际分词一致。单条语句超过剩余上下文预算时不强行拆句。直播侧重演示，访谈保留问答，讲座突出定义与步骤。离线无字幕时按声音能量选段并禁止回流。
3. `select_clips` 对半开区间使用毫秒整数交叉相乘，分母为两段中较短者。重叠率严格大于 30% 时淘汰低分者。29% 和 30% 都保留，31% 淘汰一段。先按分数降序，再按起点、终点、标题、文案和建议升序稳定裁决，零长度丢弃，最多 120 段，最终按时间返回。
4. 相同原片不同请求标识代表两次独立分析。`saved_percent` 按一次净音轨字节计算，等于 `100 × (1 − audio_bytes / original_bytes)`。原片大小由浏览器报告。`clips.upload` 审计另记整个 multipart 的 body_bytes 和是否重放，`clips.selected.upload` 单独记录成片接收字节。请求头、TLS 开销和浏览器下载示例不进入该比例。

## 实现依据与许可

- 阅读了 OpenAI Whisper 的 [transcribe.py 第 257 行及第 329–330 行](https://github.com/openai/whisper/blob/main/whisper/transcribe.py#L257-L330) 和 [MIT 许可](https://github.com/openai/whisper/blob/main/LICENSE)。原实现从当前特征帧游标、跳距和采样率算出时间偏移，再叠加解码的局部时间。这里按实际 PCM 窗口的首个采样点换算，用独立语音适配器与字幕对齐复用同一绝对时间轴。未复制其推理循环、代码或模型权重。
- [Groq 语音接口](https://console.groq.com/docs/speech-to-text) 的分段时间需要 verbose_json 和时间粒度参数。[DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/) 要求显式结构与样例，仍可能产生空内容。本仓对空白、无效 JSON、越界和未知字段做本地拒绝。两个 API 的文档作为协议依据，未复制供应商 SDK 或示例代码，调用权限和费用由服务账户约定。
- [PostgreSQL SELECT 锁定子句](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE) 用于解释多消费者队列的跳锁语义。媒体调用参考 [FFmpeg](https://ffmpeg.org/ffmpeg.html) 和 [FFprobe](https://ffmpeg.org/ffprobe.html) 文档。FFmpeg 为独立运行时程序，二进制再分发前按[实际构建的 LGPL/GPL 适用条件](https://ffmpeg.org/legal.html)单独核对。

## 验证记录与复跑

2026-12-28，Python 3.12.16、SQLAlchemy 2.1.10、SQLite 隔离文件、FFmpeg 9.0.2、Intel Core i3-10100，测试与其他工作负荷共享主机。以下命令从本仓根执行，不需要预置云密钥。

```bash
pytest -q tests/test_domain_jobs.py tests/test_domain_timeline.py tests/test_acceptance.py tests/test_access.py
CLIPS_LONG_TEST=1 pytest -q -s tests/test_domain_experiments.py
```

第一组最初 38 项通过，第二组 2 项通过。SSE 改为异步等待并复核身份后，开启长测重跑两组合计 40 项通过，耗时 115.43 秒。补充的共享模型用例单独记录在文末。第二组的纯音频实验显式打开长测开关，建议至少保留 1 GiB 临时空间。默认执行 `pytest -q tests/test_domain*.py` 时这项会按条件跳过。pytest-asyncio 给出了默认 fixture 作用域的弃用提示。未调用付费接口，供应商语义结果和跨仓回执由测试替身提供。

| 清单 | 输入、入口和已取得的证据 | 待验证范围 |
| --- | --- | --- |
| P09-01 | `test_upload_whitelist_and_roles` 用 FFmpeg 生成正确音轨、双声道、44.1 kHz、32 kbps、尾帧损坏、视频伪装及多文件，只有正确数据可入队。`test_short_sample_upload_accounting` 核对浏览器契约的 multipart 计量。 | 本角色使用原生 FFmpeg 和 TestClient。WORKERFS、浏览器网络与内存由前端单独验证。 |
| P09-02 | `test_kill_claiming_process` 真实终止领取子进程，确认未到期不可领取，测试中将租约改为过期后恢复成功。`test_claim_concurrency_and_fencing` 四线程竞争只有一个胜者，旧令牌不能提交。`test_seed_two_shops_events_and_audio_cleanup` 两个独立游标得到相同终态并核对成功后音轨清理。 | 未对生产 PostgreSQL、多机时钟偏差、真实网络断连和高并发 SSE 做负载验证。 |
| P09-03 | `test_two_windows_recover_only_failed_one` 构造约 1,560 秒可解码 MP3，窗口起点记录为 0、1,495、1,495 秒，第二窗失败后只重试该窗。合成识别结果里 1,499.500 秒的句子只出现一次，1,548 秒尾句保留。`test_windows_stitch_and_six_hour_math` 独立核对局部时间换算，给定时间偏差为 0 毫秒。 | 句子由测试适配器给出。未测真实 Groq 识别、语音漏字和实际转写漂移。 |
| P09-04 | `test_strict_interval_and_ties`、`test_token_budgets_and_templates`、`test_providers_real_http_mapping` 验证阈值、同分、预算、模板、真实 HTTP 字段与响应格式。`test_recover_multi_batch_analysis_and_feedback` 第二批失败重试不重复第一批。 | 未实测 DeepSeek、共享 CLI 和 AppKey 模型，未核对实际供应商 Token 与成本。 |
| P09-05 | `test_real_clip_and_transcript_delivery` 生成真实 5 秒 H.264/AAC 成片，验证整片拒绝、权限、缺配置、重传、两个回执和待审请求。`test_concurrent_feedback_one_request` 验证并发回流单一请求。 | P02 和 P08 由替身接收，真实服务的去重、审核后召回、撤回、浏览器 ZIP 解压播放及音画主观质量由联调单独验收。 |
| P09-06 | `test_six_hours_real_audio` 生成 21,600 秒实际 MP3，逐段解码和落库，核对头、中、尾及其余 597 个声音标记。`test_upload_backpressure_and_disk_recovery` 模拟临时空间不足及恢复。 | 六小时原视频、2.5 GB 大文件、浏览器峰值内存及设备资源上限未由后端实验覆盖。 |

### 实验原始读数

短样本 `docs/samples/guide.mp4` 为 5,172,324 字节，时长 140 秒。原生 FFmpeg 输出 1,120,755 字节的 MP3，FFprobe 读取 140.076 秒，包含编码填充。净音轨相对原片减少 78.332%。同一请求提交两次，各次实际 multipart 请求体均为 1,123,413 字节，第二次复用首个任务。该数值是 TestClient 生成的请求体，不能外推为浏览器真实链路总流量。

六小时组重复编码帧构成 172,800,000 字节音轨，每 36 秒设置一个独立声音标记。15 个窗口覆盖 21,600 个一秒能量桶，600 个标记全数通过，未发生窗口错位。末轮头、中、尾有效桶的均方根均为 2,616.464。三次独立执行记录如下，使用相同输入和代码路径，期间机器负载有变化。检查点恢复另由 26 分钟故障实验验证。

| 次数 | 任务与音轨入库毫秒 | 音频阶段毫秒 | 候选阶段毫秒 | 后端分析总毫秒 | 失败标记 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 656 | 10,131 | 35 | 10,167 | 0 / 600 |
| 2 | 1,334 | 55,324 | 122 | 55,447 | 0 / 600 |
| 3 | 1,701 | 32,896 | 47 | 32,943 | 0 / 600 |

各阶段分别取整，总时间可能相差 1 毫秒。该测试直接入队，未通过浏览器上传，未测语音模型、网络、视频播放和内存上限。音轨由测试临时生成并随隔离目录销毁，使用第二条命令可重放并打印原始 JSON。

### 浏览器与共享模型的补充证据

前端独立验收记录使用 Chrome 159.0.8154.112 和 Playwright。其本地合成原片为 5,172,324 字节，WORKERFS 提音得到 1,120,941 字节，服务端 `clips.upload` 审计记录表单体积 1,123,887 字节，未重传。另一轮批量下载的 ZIP 校验通过，两个区间分别为 [0,30) 与 [60,90)，FFprobe 检查两条成片的 H.264 与 AAC 均从 0 秒起播且各长 30 秒。前端同事按隔离浏览器渲染进程的 Linux PSS 合计采样 44 次，最高 203,990 KiB。此项是进程内存观测，页面专用内存 API 缺少运行条件，页面仍显示未测量。这些读数来自前端协作验收，与上方原生 FFmpeg 的短样本实验独立，未由后端重复录制。

共享适配器落地后另外执行 `pytest -q tests/test_domain_timeline.py -k shared_runtime`，1 项通过。`test_shared_runtime_validates_request_and_response` 只替换共享模块的网络发送边界，实际执行请求校验、模型名映射、单选 JSON 解包和候选校验，断言历史金额与邮箱没有进入该请求。未请求在线模型。

最后按默认命令 `pytest -q tests/test_domain*.py` 复跑，29 项通过，1 项条件跳过，耗时 32.53 秒。该跳过项是上文已单独开启并实测的六小时实验。

## 浏览器转码组件的分发

本仓以 [依赖锁文件](../web/package-lock.json) 固定 `@ffmpeg/core` 0.12.10，该组件的包元数据标注 GPL-2.0-or-later。仓库未提交编译后的 WASM 和前端产物。部署静态文件或对外提供构建镜像前，核对实际构建的编解码器、版权声明、许可证和对应源代码的交付安排。相关组件权利以各自许可证为准。
