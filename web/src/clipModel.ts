/** 后端接收的三种分析策略，键值同时用于任务筛选和导入。 */
export const templates = { live: "直播", interview: "访谈", lecture: "讲座" };
export const states = { queued: "排队中", running: "分析中", completed: "已完成", failed: "失败" };
export const voices = { local: "音量分析", subtitles: "导入字幕", groq: "Groq Whisper" };
export const analyses = { local: "本地分析", deepseek: "DeepSeek", cli: "本地大模型", appkey: "模型 API" };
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
  clip_count: number;
  metrics: Metrics;
}

/** 本店任务和新任务的默认适配器。 */
export interface Jobs {
  items: Summary[];
  asr_mode: "local" | "groq";
  analysis_mode: keyof typeof analyses;
}

/** 详情中的波形为服务端归一化实测振幅，转写和候选沿用同一绝对时间轴。 */
export interface Job extends Summary {
  clips: Clip[];
  transcript: { start: number; end: number; text: string }[];
  waveform: number[];
  events: JobEvent[];
  delivery_errors?: Record<string, string>;
}

/** 本页生命周期内与原片关联的文件，跨任务绝不凭标题匹配。 */
export interface Source {
  jobId: string;
  file: File;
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
