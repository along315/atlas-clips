import { useEffect, useId, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode, type SyntheticEvent } from "react";
import { AudioLines, FileVideo2, Film, FolderOpen, LoaderCircle, ShieldCheck, X } from "lucide-react";
import { api } from "./api";
import { analyses, capacity, problem, templates, timecode, voices, type Job, type Jobs, type Metrics } from "./clipModel";
import { durationOf, extract } from "./clipMedia";

/** 原生对话框的标题、内容、关闭函数和进行中锁。 */
interface DialogProps {
  title: string;
  children: ReactNode;
  close: () => void;
  busy?: boolean;
}

/** 显示 DialogProps 指定的模态窗口。返回 JSX，未挂载时不打开，无额外异常。 */
export function Dialog({ title, children, close, busy }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();
  /** 用原生模态焦点约束，无参数，返回关闭清理函数，无异常。 */
  function display() {
    const dialog = ref.current;
    dialog?.showModal();
    /** 卸载前恢复原先焦点，无参数、返回值或异常。 */
    function hide(): void { dialog?.close(); }
    return hide;
  }
  useEffect(display, []);
  /** 接收对话框 React 取消事件，禁止处理中意外退出，无返回值或异常。 */
  function escape(event: SyntheticEvent<HTMLDialogElement>): void {
    event.preventDefault();
    if (!busy) close();
  }
  return <dialog className="modal clip-dialog" ref={ref} onCancel={escape} aria-labelledby={heading}>
    <header className="modal-head"><h2 id={heading}>{title}</h2>
      <button className="icon-btn" onClick={close} disabled={busy} aria-label="关闭"><X /></button>
    </header>
    {children}
  </dialog>;
}

/** 无参数创建用于管理单一操作的状态和取消方法，返回进度元素和控制函数对象，无异常。 */
export function useOperation() {
  const controller = useRef<AbortController | null>(null);
  const [stage, setStage] = useState("");
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  /** 以字符串阶段和可空的百分数更新界面，无返回值或异常。 */
  function report(message: string, value: number | null): void { setStage(message); setProgress(value); }
  /** 以字符串名称开始一次处理，返回 AbortSignal 取消信号，无异常。 */
  function begin(message: string): AbortSignal {
    setError("");
    report(message, null);
    controller.current = new AbortController();
    return controller.current.signal;
  }
  /** 释放本次操作引用，无参数、返回值或异常。 */
  function finish(): void { controller.current = null; report("", null); }
  /** 中止当前操作，无参数、返回值或异常。 */
  function cancel(): void { controller.current?.abort(); }
  /** 订阅卸载时的资源回收，无参数，返回清理函数，无异常。 */
  function release() { return cancel; }
  useEffect(release, []);
  const status = <>
    {stage && <div className="clip-progress" role="status">
      <span><LoaderCircle className="clip-spin" size={16} />{stage}</span>
      <progress aria-label={stage} value={progress ?? undefined} max={100} />
      {progress !== null && <span>{progress}%</span>}
    </div>}
    {error && <div className="notice danger" role="alert">{error}</div>}
  </>;
  return { busy: Boolean(stage), begin, finish, cancel, report, setError, status };
}

/** 导入界面依赖当前适配器信息、关闭回调与新任务接管回调。 */
interface ImportProps {
  jobs: Jobs;
  example?: () => void;
  working: (value: boolean) => void;
  close: () => void;
  created: (job: Job, file: File, metrics: Metrics) => void;
}

/** 生成客户端幂等标识。无参数，返回随机 UUID 字符串，随机源不可用时抛浏览器异常。 */
function requestId(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  // 普通内网 HTTP 上可能没有 randomUUID，仍使用浏览器随机源。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  let id = "";
  for (const [index, byte] of bytes.entries()) {
    if ([4, 6, 8, 10].includes(index)) id += "-";
    id += byte.toString(16).padStart(2, "0");
  }
  return id;
}

/** 根据 ImportProps 渲染新建任务表单，返回 JSX。媒体和 HTTP 异常在表单内报告。 */
export function ClipImport({ jobs, close, created, example, working }: ImportProps) {
  const [file, setFile] = useState<File>();
  const [duration, setDuration] = useState(0);
  const [title, setTitle] = useState("");
  const [subtitle, setSubtitle] = useState("");
  const [subtitleName, setSubtitleName] = useState("");
  const [template, setTemplate] = useState<keyof typeof templates>("live");
  const original = useRef<HTMLInputElement>(null);
  const identifier = useRef("");
  const op = useOperation();
  /** 将本地处理锁同步给外层导航，无参数、返回值或异常。 */
  function lockNavigation(): void { working(op.busy); }
  useEffect(lockNavigation, [op.busy, working]);
  const [uploading, setUploading] = useState(false);
  const [energy, setEnergy] = useState(false);
  const canRecognize = jobs.asr_ready === true && jobs.asr_mode !== "local";
  const allowEnergy = jobs.production === false && jobs.asr_mode === "local";
  const hasSource = Boolean(subtitle) || canRecognize || (energy && allowEnergy);
  /** 接收复选框 ChangeEvent，明确选用演示环境的音量选段。无返回值或异常。 */
  function toggleEnergy(event: ChangeEvent<HTMLInputElement>): void { setEnergy(event.target.checked); }
  /** 修改任意输入时使旧请求号失效，无参数、返回值或异常。 */
  function changed(): void { identifier.current = ""; }
  /** 打开本地文件对话框，无参数、返回值或异常。 */
  function browse(): void { original.current?.click(); }
  /** 展示任务标题输入框的 ChangeEvent 新值，无返回值或异常。 */
  function changeTitle(event: ChangeEvent<HTMLInputElement>): void { setTitle(event.target.value); }
  /** 从选择框 ChangeEvent 更新模板，无返回值或异常。 */
  function changeTemplate(event: ChangeEvent<HTMLSelectElement>): void {
    setTemplate(event.target.value as keyof typeof templates);
  }
  /** 取消字幕关联，无参数、返回值或异常。 */
  function removeSubtitle(): void { changed(); setSubtitle(""); setSubtitleName(""); }
  /** 核对用户选择的本地 File，返回 Promise<void>，解码失败后清除旧文件防止误传。 */
  async function choose(local: File): Promise<void> {
    const signal = op.begin("读取媒体信息");
    setFile(undefined);
    setEnergy(false);
    removeSubtitle();
    try {
      const length = await durationOf(local);
      signal.throwIfAborted();
      setFile(local);
      setTitle(local.name.replace(/\.[^.]+$/, "").slice(0, 100));
      setDuration(length);
    } catch (error) { op.setError(problem(error)); }
    finally { op.finish(); }
  }
  /** 接收文件输入 ChangeEvent，允许重选同一原片，无返回值或异常。 */
  function localFile(event: ChangeEvent<HTMLInputElement>): void {
    const source = event.target.files?.[0];
    event.target.value = "";
    if (source) void choose(source);
  }
  /** 读取字幕 ChangeEvent 中的 UTF-8 文件，返回 Promise<void>，解析错误显示在表单。 */
  async function captions(event: ChangeEvent<HTMLInputElement>): Promise<void> {
    const text = event.target.files?.[0];
    event.target.value = "";
    if (!text) return;
    const signal = op.begin("读取字幕");
    try {
      if (text.size > 1_000_000) throw new Error("字幕请控制在 1 MB 以内。");
      const body = await text.text();
      if (!body.trim() || !body.includes("-->")) throw new Error("请选择带时间码的 SRT 或 WebVTT 字幕。");
      signal.throwIfAborted();
      setEnergy(false);
      setSubtitle(body);
      setSubtitleName(text.name);
    } catch (error) { op.setError(problem(error)); }
    finally { op.finish(); }
  }
  /** 接收表单提交事件，提音后提交并转交新任务。返回 Promise<void>，失败保留原片和未改动请求的幂等标识。 */
  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (!file || op.busy || !hasSource) return;
    const form = new FormData(event.currentTarget);
    const product = String(form.get("product_id") ?? "").trim();
    const metrics: Metrics = {};
    const signal = op.begin("准备原片");
    try {
      if (!title.trim() || !product) throw new Error("请填写任务标题和商品编码。");
      const audio = await extract({ file, signal, metrics, report: op.report });
      signal.throwIfAborted();
      // 显式构造白名单，绝不把承载原片的 input 或源文件名透传到上传请求。
      const payload = new FormData();
      payload.set("audio", audio);
      payload.set("original_bytes", String(file.size));
      payload.set("product_id", product);
      payload.set("title", title.trim());
      payload.set("template", template);
      if (subtitle) payload.set("subtitles", subtitle);
      identifier.current ||= requestId();
      payload.set("request_id", identifier.current);
      setUploading(true);
      op.report("正在提交音轨 · " + capacity(audio.size), null);
      const started = performance.now();
      const job = await api<Job>("/api/jobs", {
        method: "POST", body: payload, signal: AbortSignal.any([signal, AbortSignal.timeout(600000)]),
      });
      metrics.upload_ms = Math.round(performance.now() - started);
      created(job, file, metrics);
    } catch (error) {
      op.setError(signal.aborted && metrics.extract_ms !== undefined
        ? "已停止等待，提交结果未确认。可按原参数重试或查看任务记录。" : problem(error));
    } finally { setUploading(false); op.finish(); }
  }
  // 没有字幕且未启用语音识别时，后端只分析声音能量，不能把部署中的文本模型算作本次来源。
  const energyOnly = !subtitle && allowEnergy && energy;
  return <section className="panel stack clip-import-page" aria-label="新建切片任务">
    <div className="panel-head"><h2>导入原片</h2><span className="badge info">{analyses[jobs.analysis_mode]}</span></div>
    <div className="inset stack">
      <div className="between"><strong>{subtitle ? voices.subtitles : jobs.production && jobs.asr_mode === "local" ? "语音识别未配置" : voices[jobs.asr_mode]}</strong>
        <span>{subtitle ? "已选择字幕 · 人工回流" : energyOnly ? "仅音量 · 禁止回流" : canRecognize ? (jobs.auto_feedback ? "识别后自动送审" : "识别后人工回流") : "需导入带时间码字幕"}</span></div>
      {jobs.asr_note && !subtitle && <p>{jobs.asr_note}</p>}
    </div>
    <form id="clip-import" className="stack" onSubmit={submit} onChange={changed}>
      <div className="clip-source">
        {file ? <FileVideo2 size={30} /> : <FolderOpen size={32} />}
        <strong>{file ? file.name : "选择有声视频"}</strong>
        <small>{file ? timecode(duration, true) + " · " + capacity(file.size) : "MP4、WebM 或浏览器支持的其他视频"}</small>
        <div className="actions">
          <input hidden ref={original} aria-label="原片文件" type="file" accept="video/*" onChange={localFile} />
          <button type="button" onClick={browse} disabled={op.busy}>{file ? "更换原片" : "选择本地原片"}</button>
          {jobs.production === false && jobs.sample_available && example && <button type="button" onClick={example} disabled={op.busy}><Film />打开合成示例</button>}
        </div>
      </div>
      <label>任务标题<input required value={title} onChange={changeTitle} disabled={op.busy} maxLength={100} placeholder="填写本次回放的名称" /></label>
      <div className="form-grid">
        <label>商品编码<input name="product_id" placeholder="输入本店商品编码" required maxLength={80} pattern="[a-zA-Z0-9._\-]+" title="仅支持英文字母、数字、点、下划线和连字符" disabled={op.busy} /></label>
        <label>分析模板<select value={template} onChange={changeTemplate} disabled={op.busy}>
          <option value="live">直播 · 卖点演示</option><option value="interview">访谈 / 面试 · 完整问答</option><option value="lecture">讲座 · 知识要点</option>
        </select></label>
      </div>
      {subtitle ? <div className="between"><span>字幕 · {subtitleName}</span><button type="button" className="link" onClick={removeSubtitle} disabled={op.busy}>移除字幕</button></div>
        : <label>配套字幕（{canRecognize || energyOnly ? "可选" : "必填"}，SRT 或 WebVTT）<input type="file" accept=".vtt,.srt" onChange={captions} disabled={!file || op.busy} /></label>}
      {!subtitle && allowEnergy && <label className="check">
        <input type="checkbox" checked={energy} onChange={toggleEnergy} disabled={op.busy || !file} />仅按声音强度选段（无语义转写）
      </label>}
      <div className="clip-privacy"><ShieldCheck size={18} /><div>原片留在浏览器，仅提交 MP3 音轨和所选字幕。<br />
        <small>{!hasSource ? "待选择字幕" : (subtitle ? voices.subtitles : voices[jobs.asr_mode]) + " · " + analyses[energyOnly ? "local" : jobs.analysis_mode]}</small></div></div>
      {op.status}
    </form>
    <footer className="form-actions">
      {op.busy ? <button onClick={op.cancel}>{uploading ? "停止等待" : "取消处理"}</button> : <button onClick={close}>取消</button>}
      <button className="primary" form="clip-import" disabled={!file || !hasSource || op.busy}><AudioLines />提取音轨并分析</button>
    </footer>
  </section>;
}
