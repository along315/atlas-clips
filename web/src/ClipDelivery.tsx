import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Archive, CheckCircle2, Download, FileVideo2, FolderInput, RefreshCw, Send } from "lucide-react";
import { api } from "./api";
import { archive, download, fileStem, renderBatch, sampleFile, type Result } from "./clipMedia";
import { capacity, deliverable, problem, sending, timecode, type Clip, type Job, type Metrics } from "./clipModel";
import { Dialog, useOperation } from "./ClipImport";

/** 渲染或投递使用的任务、回读和关闭入口。 */
interface DeliveryProps {
  job: Job;
  close: () => void;
  reload: () => Promise<void>;
}

/** 批量处理以打开时的选段为准，避免中途切换筛选条件影响输出内容。 */
interface BatchProps extends DeliveryProps {
  clips: Clip[];
  source?: File;
  metrics: (values: Metrics) => Promise<void>;
  modified: Set<string>;
}

/** 对给定 Blob 创建临时地址并随组件释放，返回可选地址字符串。分配失败时浏览器可能抛出异常。 */
export function useMediaURL(file?: Blob): string | undefined {
  const [url, setURL] = useState<string>();
  /** 根据文件变化替换媒体地址，无参数，返回可选清理回调，地址分配异常由浏览器抛出。 */
  function attach() {
    if (!file) { setURL(undefined); return; }
    const next = URL.createObjectURL(file);
    setURL(next);
    /** 释放本次创建的地址，无参数、返回值或异常。 */
    function release(): void { URL.revokeObjectURL(next); }
    return release;
  }
  useEffect(attach, [file]);
  return url;
}

/** 根据 DeliveryProps 渲染转写回流确认。返回 JSX，提交失败就地展示，提交前和提交后均回读。 */
export function Feedback({ job, close, reload }: DeliveryProps) {
  const op = useOperation();
  const [receipt, setReceipt] = useState(job.feedback_id);
  /** 用户明确提交后才发起回流。无参数，返回 Promise<void>，接口异常在界面显示。 */
  async function submit(): Promise<void> {
    const signal = op.begin("核对回流进度");
    try {
      const path = "/api/jobs/" + job.id;
      const latest = await api<Job>(path, { signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]) });
      if (latest.feedback_id) setReceipt(latest.feedback_id);
      else if (!deliverable(latest) || sending(latest) || latest.feedback_status === "sent" || !latest.transcript.length) {
        throw new Error("当前任务不能重复回流，请核对最新状态。");
      }
      else {
        op.report("正在提交转写", null);
        const result = await api<{ id: string }>(path + "/feedback", {
          method: "POST", signal: AbortSignal.any([signal, AbortSignal.timeout(90000)]),
        });
        setReceipt(result.id);
      }
      await reload();
    } catch (error) {
      op.setError(problem(error));
      // 下游失败也可能已保存投递状态，回读失败时保留最初的操作错误。
      try { await reload(); } catch { /* 仍可重新核对原请求。 */ }
    } finally { op.finish(); }
  }
  return <Dialog title="回流转写" close={close} busy={op.busy}>
    <div className="modal-body stack">
      <h3>{job.title}</h3>
      <p>商品 {job.product_id} · 共 {job.transcript.length} 条转写</p>
      {receipt ? <div className="notice success">待审记录 · {receipt}</div> :
        <blockquote className="inset">{job.transcript[0]?.text}</blockquote>}
      {op.status}
    </div>
    <footer className="modal-foot">
      <button disabled={op.busy} onClick={close}>{receipt ? "完成" : "取消"}</button>
      {!receipt && <button className="primary" disabled={op.busy} onClick={submit}><Send />确认送至对话待审区</button>}
    </footer>
  </Dialog>;
}

/** 呈现 BatchProps 中的选段处理结果，返回 JSX，失败项可单独重试，投递与下载互不影响。 */
export function ClipDelivery({ job, clips, source, metrics, modified, reload, close }: BatchProps) {
  const op = useOperation();
  const results = useRef(new Map<string, Result>());
  const loaded = useRef(source);
  const [rows, setRows] = useState<Result[]>([]);
  const [previewId, setPreviewId] = useState(clips[0].id);
  const [confirm, setConfirm] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [receipts, setReceipts] = useState<Record<string, string>>({});
  const [downloaded, setDownloaded] = useState(false);
  const pending: Clip[] = [];
  let selected: Result | undefined;
  let success = 0;
  for (const clip of clips) {
    const item = results.current.get(clip.id);
    if (!item || "error" in item) pending.push(clip);
    else success++;
    if (clip.id === previewId) selected = item;
  }
  const rendered = selected && "blob" in selected ? selected : undefined;
  const url = useMediaURL(rendered?.blob);
  let receipt = receipts[previewId] || rendered?.clip.asset_id;
  for (const saved of job.clips) if (saved.id === previewId && saved.asset_id) receipt = saved.asset_id;
  const edited = modified.has(previewId);
  const oversized = (rendered?.blob.size ?? 0) > 64 * 1024 * 1024;
  /** 记录一项 Result 并按用户选段顺序更新列表，无返回值或异常。 */
  function record(result: Result): void {
    results.current.set(result.clip.id, result);
    const updated: Result[] = [];
    for (const clip of clips) {
      const row = results.current.get(clip.id);
      if (row) updated.push(row);
    }
    setRows(updated);
  }
  /** 首次处理或重试本批未完成段，无参数，返回 Promise<void>。媒体异常就地显示。 */
  async function process(): Promise<void> {
    const signal = op.begin("读取原片");
    const values: Metrics = {};
    try {
      // 只有带后端样本标记的演示任务可以使用内置原片，缺失本地文件绝不能替换为样本。
      if (!loaded.current && !job.sample) throw new Error("请先重新关联本地原片。");
      loaded.current ??= await sampleFile(signal);
      await renderBatch({ file: loaded.current, signal, report: op.report, metrics: values }, pending, record);
      signal.throwIfAborted();
      if (!("blob" in (results.current.get(previewId) ?? {}))) {
        for (const item of results.current.values()) {
          if ("blob" in item) { setPreviewId(item.clip.id); break; }
        }
      }
      await metrics(values);
    } catch (error) { op.setError(problem(error)); }
    finally { op.finish(); }
  }
  /** 在真正挂载后处理一次，不让严格模式的试挂载启动两个 Worker。无参数，返回定时器清理函数，无异常。 */
  function autoStart() {
    const timer = window.setTimeout(process, 0);
    /** 清除未开始的处理请求，无参数、返回值或异常。 */
    function clear(): void { window.clearTimeout(timer); }
    return clear;
  }
  useEffect(autoStart, []);
  /** 读取下拉框 ChangeEvent 对应的实际输出文件，无返回值或异常。 */
  function pick(event: ChangeEvent<HTMLSelectElement>): void { setPreviewId(event.target.value); setConfirm(false); }
  /** 下载当前播放的 MP4，无参数或返回值，浏览器禁止保存时显示错误。 */
  function saveClip(): void {
    try { if (rendered) download(rendered.blob, fileStem(rendered.clip.title) + ".mp4"); }
    catch (error) { op.setError(problem(error)); }
  }
  /** 仅对成功项生成 ZIP 并记录打包耗时。无参数，返回 Promise<void>，下载失败保留已裁成的视频。 */
  async function saveZip(): Promise<void> {
    const signal = op.begin("打包视频与清单");
    const started = performance.now();
    try {
      const blob = await archive(job, rows);
      signal.throwIfAborted();
      const zip_ms = Math.round(performance.now() - started);
      download(blob, fileStem(job.title) + ".zip");
      setDownloaded(true);
      await metrics({ zip_ms });
    } catch (error) { op.setError(problem(error)); }
    finally { op.finish(); }
  }
  /** 切换入库确认状态，无参数、返回值或异常。 */
  function review(): void { setConfirm(!confirm); }
  /** 发送已预览的单份成片，无参数，返回 Promise<void>。失败保留输出供核对与重试。 */
  async function publish(): Promise<void> {
    if (!deliverable(job) || !rendered || !confirm || edited || oversized || receipt || op.busy) return;
    setPublishing(true);
    const signal = op.begin("核对入库记录");
    try {
      const path = "/api/jobs/" + job.id;
      const current = await api<Job>(path, { signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]) });
      const existing = current.clips.find(matches);
      /** 检查 Clip 是否为当前预览的片段，返回布尔值，无异常。 */
      function matches(clip: Clip): boolean { return clip.id === previewId; }
      if (!deliverable(current) || !existing || existing.start !== rendered.clip.start || existing.end !== rendered.clip.end) {
        throw new Error("候选片段已变化，请刷新任务后重新裁切。");
      }
      let id = existing.asset_id;
      if (!id) {
        const data = new FormData();
        data.set("file", rendered.blob, "clip.mp4");
        op.report("正在发送当前成片", null);
        const response = await api<{ id: string }>(path + "/clips/" + previewId + "/publish", {
          method: "POST", body: data, signal: AbortSignal.any([signal, AbortSignal.timeout(120000)]),
        });
        id = response.id;
      }
      setReceipts({ ...receipts, [previewId]: id });
      setConfirm(false);
      await reload();
    } catch (error) {
      op.setError(problem(error));
      try { await reload(); } catch { /* 避免回读异常覆盖上传失败原因。 */ }
    } finally { op.finish(); setPublishing(false); }
  }
  const items = [];
  const choices = [];
  for (const clip of clips) {
    const row = results.current.get(clip.id);
    if (row && "blob" in row) choices.push(<option value={clip.id} key={clip.id}>{clip.title}</option>);
    items.push(<li key={clip.id}><span className="truncate">{clip.title}</span>
      {!row ? <small>等待裁切</small> : "error" in row ? <span className="error">{row.error}</span>
        : <small className="clip-good"><CheckCircle2 size={14} />{timecode(row.duration, true)} · {capacity(row.blob.size)}</small>}
    </li>);
  }
  return <Dialog title={clips.length > 1 ? "批量裁切" : "成片预览"} close={close} busy={op.busy}>
    <div className="modal-body stack">
      {choices.length > 1 && <label className="field">预览成片<select value={previewId} disabled={op.busy || (confirm && !receipt)} onChange={pick}>{choices}</select></label>}
      {url && rendered && <video className="clip-output" src={url} controls playsInline preload="metadata" aria-label="成片播放器" />}
      <ul className="clip-output-list">{items}</ul>
      {op.status}
      {!op.busy && pending.length > 0 && <button onClick={process}><RefreshCw />重试未完成的 {pending.length} 段</button>}
      {rendered && !op.busy && <div className="between">
        <button onClick={saveClip}><FileVideo2 />下载 MP4</button>
        {receipt ? <small className="clip-good">已入素材库 · {receipt}</small>
          : edited ? <small>本地编辑版仅供下载</small> : oversized ? <small>文件超过 64 MiB，无法入库</small>
          : deliverable(job) && !confirm && <button onClick={review}><FolderInput />选用入库</button>}
      </div>}
      {deliverable(job) && confirm && !receipt && rendered && <div className="inset stack">
        <strong>将「{rendered.clip.title}」送至素材库？</strong>
        <span>{job.product_id} · {timecode(rendered.clip.start, true)} – {timecode(rendered.clip.end, true)} · {capacity(rendered.blob.size)}</span>
        <div className="actions"><button onClick={review} disabled={op.busy}>返回</button>
          <button className="primary" onClick={publish} disabled={op.busy}><Send />确认入库此片段</button></div>
      </div>}
      {downloaded && <small role="status">已发起 ZIP 下载，包内含成功成片及 manifest.json。</small>}
    </div>
    <footer className="modal-foot">
      {op.busy ? <button onClick={op.cancel} disabled={publishing}>取消处理</button> : <button onClick={close}>关闭预览</button>}
      <button className="primary" disabled={op.busy || !success || (confirm && !receipt)} onClick={saveZip}>
        {success > 1 ? <Archive /> : <Download />}下载 ZIP（{success}）
      </button>
    </footer>
  </Dialog>;
}
