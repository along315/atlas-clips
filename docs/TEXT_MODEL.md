# 用哪种方式选段

新任务先判断有没有时间轴文本。有字幕时直接按字幕对齐，无字幕时才读取 `CLIPS_ASR`。音轨提取和最终 MP4 裁切都在浏览器进行。文字模型只接收已过滤的时间轴分批资料，不能识别原片声音，也不操作成片投递。

| 新建任务的输入 | 任务详情中的来源 | 选段依据 |
| --- | --- | --- |
| 没有字幕，`CLIPS_ASR=local`（默认） | `local / local` | 按实际声音能量分窗，空转写不能回流。无需安装文字模型或填写密钥 |
| 导入 SRT 或 WebVTT | `subtitles / cli`、`subtitles / appkey` 或 `subtitles / local` | 使用已有时间码，优先级高于 Groq，跳过云端语音识别 |
| 没有字幕，显式启用 `CLIPS_ASR=groq` | `groq` 和选定的分析模式 | 将分段 MP3 提交给已授权语音服务，再分析所得文本。缺少 `GROQ_API_KEY`、无可用语句或请求失败会标记任务失败 |

`GET /api/jobs` 顶层字段描述服务配置，各任务的 `asr_mode` 与 `analysis_mode` 记录实际来源。合成种子固定使用字幕及本地规则，想验证模型接入需要在「新建任务」中选择「使用合成示例」并重新提交。

## 配置与核验

把配置写入仅部署账户可读的 `runtime.env`，或在本机启动前导出为进程环境变量。独立工作进程与 Web 应用需要使用相同配置。修改后重启相应进程。

| 目标 | 配置 |
| --- | --- |
| 本机模型 | 默认 `CLIPS_ANALYSIS=shared`、`ATLAS_LLM_MODE=cli`、`ATLAS_LLM_MODEL=qwen2.5:3b`。确保工作进程能运行 `ollama` 并通过 `OLLAMA_HOST` 访问已装好该模型的服务 |
| 兼容接口 | 保持 `shared`，设 `ATLAS_LLM_MODE=appkey`、`ATLAS_LLM_BASE_URL`（获准的 HTTPS 接口，含 `/v1`）、`ATLAS_LLM_MODEL`。将 `ATLAS_LLM_APPKEY` 从密钥管理工具注入运行进程 |
| 纯本地规则 | 保持 `shared`，设 `ATLAS_LLM_MODE=offline`、`CLIPS_ASR=local`。带字幕时按语句、模板关键词、能量和时长评分，无字幕时只分析声音能量 |
| 独立覆盖 | `CLIPS_ANALYSIS=local` 固定规则分析。`CLIPS_ANALYSIS=deepseek` 显式直连 DeepSeek，须提供 `DEEPSEEK_API_KEY`。语音开关与文本开关彼此独立 |

每个共享模型批次的调用预算为 90 秒。返回值须包含 `clips`，每段须有绝对起止秒、标题、文案、建议及 0 到 100 的整数分数。越界、结构错误、来源不符和超时都会显示为失败，成功的批次可从检查点恢复。恢复前请核对原供应商配置和可能产生的费用。模型失败不会改用本地规则生成成功结果。

1. 使用合成示例并保留字幕。核对详情中显示的字幕、分析来源、候选时间范围与播放位置。
2. 再次选择同一示例并移除字幕，保持语音识别关闭。核对「无语义转写」、本地分析和声音片段，确认没有生成虚构转写。
3. 在隔离环境运行 `python -m pytest -q tests/test_domain_jobs.py tests/test_domain_timeline.py`。这些测试覆盖模式分配、协议、异常和重试。模拟响应不能证明实际云端服务的效果或可用性。
