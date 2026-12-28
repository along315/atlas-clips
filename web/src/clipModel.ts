/** 后端接收的三种分析策略，键值同时用于任务筛选和导入。 */
export const templates = { live: "直播", interview: "访谈 / 面试", lecture: "讲座" };
export const states = { queued: "排队中", running: "分析中", completed: "已完成", failed: "失败" };
export const voices = { local: "音量分析", compatible: "兼容语音服务", whisper: "本地 Whisper", subtitles: "导入字幕", groq: "Groq Whisper" };
export const analyses = { local: "本地规则分析", deepseek: "DeepSeek", cli: "本地大模型", appkey: "模型 API" };
export const roles: Record<string, string> = { admin: "管理员", operator: "运营", reviewer: "审核员" };

/** 原始时间轴以秒计，切片编号用于入库幂等和选中追踪。 */
export interface Clip {
  id: string;
  start: number;
  end: number;
  title: string;
  score: number;
  copy: string;
  suggestion: string;
  evidence?: string;
  asset_id: string | null;
}

/** 一条持久化进度记录，id 用来续传和去重。 */
export interface JobEvent {
  id: number;
  job_id: string;
  status: keyof typeof states;
  stage: string;
  progress: number;
  message: string;
  created_at: string;
}

/** 浏览器实测数据。浏览器不支持的测项留空。 */
export interface Metrics {
  peak_memory_bytes?: number;
  audio_ms?: number;
  analysis_ms?: number;
  total_ms?: number;
  audio_windows?: number;
  analysis_batches?: number;
  resumed_batches?: number;
  extract_ms?: number;
  cut_ms?: number;
  zip_ms?: number;
  upload_ms?: number;
}

/** 列表只返回任务摘要，访问媒体和时间轴之前须再请求详情。 */
export interface Summary {
  id: string;
  title: string;
  product_id: string;
  template: keyof typeof templates;
  status: keyof typeof states;
  stage: string;
  progress: number;
  error: string | null;
  created_at: string;
  duration: number;
  original_bytes: number;
  audio_bytes: number;
  saved_percent: number;
  asr_mode: keyof typeof voices;
  analysis_mode: keyof typeof analyses;
  sample: boolean;
  attempts: number;
  feedback_id: string | null;
  feedback_status: "manual" | "pending" | "sending" | "sent" | "failed";
  feedback_attempts: number;
  feedback_error: string | null;
  clip_count: number;
  metrics: Metrics;
}

/** 本店任务和新任务的默认适配器。 */
export interface Jobs {
  items: Summary[];
  asr_mode: Exclude<keyof typeof voices, "subtitles">;
  asr_ready: boolean;
  asr_note: string;
  auto_feedback: boolean;
  sample_available: boolean;
  production: boolean;
  analysis_mode: keyof typeof analyses;
}

/** 详情中的波形为服务端归一化实测振幅，转写和候选沿用同一绝对时间轴。 */
export interface Job extends Summary {
  provenance?: { asr_model: string; analysis_model: string; asr_mode: string; analysis_mode: string; language?: string; demo?: boolean };
  clips: Clip[];
  transcript: { start: number; end: number; text: string }[];
  waveform: number[];
  events: JobEvent[];
  delivery_errors?: Record<string, string>;
}

/** 判断详情 Job 是否存在可追溯的商品与语义来源。返回布尔值，未知来源按不可投递处理，无异常。 */
export function deliverable(job: Job): boolean {
  // 旧任务和演示音轨仅允许在本地查看，回流和入库的确认步骤还要重新检查最新详情。
  return !job.sample && job.provenance?.demo !== true && Boolean(job.product_id?.trim())
    && Boolean(job.provenance?.asr_model && job.provenance?.analysis_model)
    && job.provenance?.asr_mode === job.asr_mode && job.asr_mode !== "local";
}

/** 判断 Summary 的异步回流是否处于服务端执行期，返回布尔值，无异常。 */
export function sending(item: Summary): boolean {
  return item.feedback_status === "pending" || item.feedback_status === "sending";
}

/** 依据 Summary 的回执、来源与处理状态返回中文进展字符串，空转写不会误标为待发送，无异常。 */
export function feedbackLabel(item: Summary): string {
  if (item.sample) return "合成示例";
  if (item.asr_mode === "local") return "无转写";
  if (item.feedback_id) return "已回流";
  if (item.status !== "completed") return "未完成";
  return ({ manual: "待人工确认", pending: "等待回流", sending: "回流中", sent: "已回流", failed: "回流失败" })[item.feedback_status] ?? "未确认";
}

/** 将秒数 number 格式化为时码，precise 为是否展示毫秒的布尔值。返回字符串，无异常。 */
export function timecode(seconds: number, precise = false): string {
  const total = Math.max(0, Math.round(seconds * 1000));
  const hours = Math.floor(total / 3600000);
  const minutes = Math.floor(total / 60000) % 60;
  const remainder = Math.floor(total / 1000) % 60;
  const prefix = hours ? String(hours).padStart(2, "0") + ":" : "";
  const suffix = precise ? "." + String(total % 1000).padStart(3, "0") : "";
  return prefix + String(minutes).padStart(2, "0") + ":" + String(remainder).padStart(2, "0") + suffix;
}

/** 将字节数 number 换算为二进制容量字符串，未知值返回未测量，无异常。 */
export function capacity(bytes?: number): string {
  if (bytes == null) return "未测量";
  if (bytes < 1024) return bytes + " B";
  const unit = Math.min(3, Math.floor(Math.log2(bytes) / 10));
  return (bytes / 1024 ** unit).toFixed(2) + [" B", " KiB", " MiB", " GiB"][unit];
}

/** 把 UTC 字符串转换为本地日期时间文本，非法时间返回破折号，无异常。 */
export function timestamp(utc: string): string {
  const date = new Date(/Z|[+-]\d\d:\d\d$/.test(utc) ? utc : utc + "Z");
  return Number.isNaN(+date) ? "—" : date.toLocaleString("zh-CN", { hour12: false });
}

/** 从 unknown 异常提取面向用户的字符串，无法识别时退到统一文案，无异常。 */
export function problem(error: unknown): string {
  if (error instanceof DOMException && error.name === "AbortError") return "操作已取消。";
  if (error instanceof DOMException && error.name === "TimeoutError") return "操作超时，请检查网络并重试。";
  return error instanceof Error && error.message ? error.message : "处理失败，请检查文件格式和浏览器可用内存。";
}

/** 判断给定 Summary 任务是否还需订阅进度，返回布尔值，无异常。 */
export function inProgress(job: Summary): boolean {
  return job.status === "queued" || job.status === "running";
}
