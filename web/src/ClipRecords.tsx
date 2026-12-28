import { useState, type ChangeEvent } from "react";
import { Activity, ArrowRight, AudioLines, CheckCircle2, ChevronLeft, ChevronRight, Clock3, FileVideo, Gauge, History, RefreshCw, Search, TriangleAlert } from "lucide-react";
import { analyses, capacity, feedbackLabel, inProgress, states, templates, timecode, timestamp, voices, type Job, type Summary } from "./clipModel";

/** 按任务摘要 Summary 展示真实状态，返回 JSX，无异常。 */
export function Status({ item }: { item: Summary }) {
  const tint = item.status === "completed" ? "success" : item.status === "failed" ? "danger" : "info";
  return <span className={"status " + tint}>{states[item.status]}</span>;
}

/** 哈希值为任务标识，列表仅在当前 50 条内筛选，额外一行用于判断后页。 */
interface HistoryProps {
  list: Summary[];
  page: number;
  open: (id: string) => void;
  load: (page: number) => void;
  busy: boolean;
}

/** 提供 HistoryProps 所示的店铺历史页，返回 JSX，取数异常由父层统一处理。 */
export function HistoryPanel({ list, page, open, load, busy }: HistoryProps) {
  const [term, setTerm] = useState("");
  const [state, setState] = useState("");
  const [template, setTemplate] = useState("");
  /** 更新关键词输入框 ChangeEvent 中的值，无返回值或异常。 */
  function keywords(event: ChangeEvent<HTMLInputElement>): void { setTerm(event.target.value); }
  /** 读取状态下拉框 ChangeEvent，无返回值或异常。 */
  function changeState(event: ChangeEvent<HTMLSelectElement>): void { setState(event.target.value); }
  /** 读取任务模板下拉框 ChangeEvent，无返回值或异常。 */
  function changeTemplate(event: ChangeEvent<HTMLSelectElement>): void { setTemplate(event.target.value); }
  /** 加载当前页上一批任务，无参数、返回值或异常。 */
  function previous(): void { load(page - 1); }
  /** 加载下一批任务，无参数、返回值或异常。 */
  function next(): void { load(page + 1); }
  /** 恢复全部本页记录，无参数、返回值或异常。 */
  function reset(): void { setState(""); setTemplate(""); setTerm(""); }
  const rows = [];
  for (const item of list.slice(0, 50)) {
    if ((state && item.status !== state) || (template && item.template !== template)) continue;
    if (![item.title, item.id, item.product_id].join(" ").toLowerCase().includes(term.toLowerCase().trim())) continue;
    /** 调入本条记录的时间轴，无参数、返回值或异常。 */
    function select(): void { open(item.id); }
    rows.push(<tr key={item.id}>
      <td className="wrap"><button className="link" disabled={busy} onClick={select}>{item.title}</button><small>{item.product_id} · {templates[item.template]}</small></td>
      <td className="timecode">{timecode(item.duration)}</td>
      <td><Status item={item} />{inProgress(item) && <small>{item.progress}%</small>}</td>
      <td>{voices[item.asr_mode]}<small>{feedbackLabel(item)}</small></td><td>{item.clip_count} 段</td>
      <td>{timestamp(item.created_at)}</td>
      <td><button className="small" onClick={select} disabled={busy}>打开<ArrowRight /></button></td>
    </tr>);
  }
  return <section className="panel clip-history">
    <div className="toolbar">
      <label className="search"><Search /><input placeholder="搜索本页标题、商品或任务编号" aria-label="搜索本页任务" value={term} onChange={keywords} /></label>
      <select aria-label="任务状态" value={state} onChange={changeState}>
        <option value="">全部状态</option><option value="queued">排队中</option><option value="running">分析中</option>
        <option value="completed">已完成</option><option value="failed">失败</option>
      </select>
      <select aria-label="任务模板" value={template} onChange={changeTemplate}>
        <option value="">全部模板</option><option value="live">直播</option><option value="interview">访谈</option><option value="lecture">讲座</option>
      </select>
      {(state || term || template) && <button className="link" onClick={reset}>清除筛选</button>}
    </div>
    {rows.length ? <div className="table-wrap"><table><thead><tr>
      <th>任务 / 商品</th><th>音轨时长</th><th>状态</th><th>转写 / 回流</th><th>候选</th><th>创建时间</th><th>操作</th>
    </tr></thead><tbody>{rows}</tbody></table></div> : <div className="empty">当前页没有匹配的任务。</div>}
    <div className="pagination">第 {page + 1} 页 · 本页命中 {rows.length} 项
      <button className="icon-btn" aria-label="上一页" disabled={busy || !page} onClick={previous}><ChevronLeft /></button>
      <button className="icon-btn" aria-label="下一页" disabled={busy || list.length <= 50} onClick={next}><ChevronRight /></button>
    </div>
  </section>;
}

/** 展示单项耗时，value 为可选毫秒数，返回可读字符串，缺失时不估算，无异常。 */
function elapsed(value?: number): string {
  return value == null ? "未测量" : value < 1000 ? value + " ms" : (value / 1000).toFixed(2) + " s";
}

/** 渲染 Job 对应的实时进度和执行轨迹，返回 JSX，重试由回调发起并捕获异常。 */
export function JobProgress({ job, retry, busy }: { job: Job; retry?: () => void; busy: boolean }) {
  const events = [];
  for (const event of [...job.events].reverse()) {
    events.push(<li key={event.id} className={event.status === "failed" ? "danger" : event.status === "completed" ? "success" : "info"}>
      <strong>{event.stage} · {event.progress}%</strong><time>{timestamp(event.created_at)}</time><p>{event.message}</p>
    </li>);
  }
  return <section className="panel stack">
    <div className="panel-head"><h2><History />处理记录</h2><span className="muted">已尝试 {job.attempts} 次</span></div>
    {inProgress(job) && <div role="status"><div className="between"><strong>{job.stage}</strong>{job.progress}%</div>
      <progress aria-label="任务进度" value={job.progress} max={100} /></div>}
    {job.status === "failed" && <div className="notice danger between" role="alert">
      <span><TriangleAlert size={16} /> {job.error || job.stage}</span>
      {retry && <button onClick={retry} disabled={busy}><RefreshCw />重试任务</button>}
    </div>}
    <ol className="timeline clip-log">{events}</ol>
  </section>;
}

/** 展示指定 Job 的上传、分段、实测与投递信息，返回 JSX，无异常。 */
export function ProcessingData({ job }: { job: Job }) {
  const m = job.metrics;
  const receipts = [];
  if (job.feedback_id) receipts.push(<li key="feedback">对话待审区 · {job.feedback_id}</li>);
  for (const clip of job.clips) if (clip.asset_id) receipts.push(<li key={clip.id}>{clip.title} · {clip.asset_id}</li>);
  for (const [key, reason] of Object.entries(job.delivery_errors || {})) {
    receipts.push(<li className="error" key={key}>未确认 · {key} · {reason}</li>);
  }
  return <>
    <section className="stats clip-stats" aria-label="音轨数据">
      <div className="stat"><FileVideo /><span>原片大小</span><strong>{capacity(job.original_bytes)}</strong><small>{job.original_bytes.toLocaleString()} 字节</small></div>
      <div className="stat"><AudioLines /><span>{job.sample ? "合成音轨大小" : "实际上传音轨"}</span><strong>{capacity(job.audio_bytes)}</strong><small>{job.audio_bytes.toLocaleString()} 字节</small></div>
      <div className="stat"><Gauge /><span>{job.saved_percent >= 0 ? "音频较原片减少" : "音频较原片增加"}</span>
        <strong>{Math.abs(job.saved_percent).toFixed(2)}%</strong><small>按文件字节数计算</small></div>
      <div className="stat"><Clock3 /><span>音轨时长</span><strong>{timecode(job.duration, true)}</strong><small>16 kHz · 单声道 · 64 kbps</small></div>
    </section>
    <div className="grid-2">
      <section className="panel"><div className="panel-head"><h2><Activity />浏览器处理</h2></div>
        <dl className="kv"><dt>加载与提音</dt><dd>{elapsed(m.extract_ms)}</dd><dt>提交音轨往返</dt><dd>{elapsed(m.upload_ms)}</dd>
          <dt>最近裁切</dt><dd>{elapsed(m.cut_ms)}</dd><dt>最近打包</dt><dd>{elapsed(m.zip_ms)}</dd>
          <dt>页面内存采样峰值</dt><dd>{capacity(m.peak_memory_bytes)}</dd></dl>
        {job.sample && <p className="help">此任务由合成样本初始化，音轨大小取自服务端校验结果。</p>}
      </section>
      <section className="panel"><div className="panel-head"><h2><AudioLines />服务端处理</h2></div>
        <dl className="kv"><dt>{voices[job.asr_mode]}</dt><dd>{elapsed(m.audio_ms)}</dd><dt>{analyses[job.analysis_mode]}</dt><dd>{elapsed(m.analysis_ms)}</dd>
          <dt>{job.asr_mode === "subtitles" ? "字幕解析器" : job.asr_mode === "local" ? "音量算法" : "语音模型"}</dt><dd>{job.provenance?.asr_model || (job.asr_mode === "subtitles" || job.asr_mode === "local" ? "未调用" : "未记录")}</dd>
          <dt>{job.analysis_mode === "local" ? "分析算法" : "分析模型"}</dt><dd>{job.provenance?.analysis_model || (job.analysis_mode === "local" ? "本地规则" : "未记录")}</dd>
          {job.provenance?.language && <><dt>语音语言</dt><dd>{job.provenance.language}</dd></>}
          <dt>音频窗口 / 分析批次</dt><dd>{m.audio_windows ?? "—"} / {m.analysis_batches ?? "—"}</dd>
          <dt>恢复批次</dt><dd>{m.resumed_batches ?? "—"}</dd><dt>处理总耗时</dt><dd>{elapsed(m.total_ms)}</dd></dl>
      </section>
    </div>
    <section className="panel"><div className="panel-head"><h2><CheckCircle2 />投递记录</h2><small>任务编号 · {job.id}</small></div>
      <p>转写 · {feedbackLabel(job)} · 尝试 {job.feedback_attempts ?? "—"} 次</p>
      {receipts.length ? <ul className="clip-receipts">{receipts}</ul> : <span className="muted">暂未收到投递回执</span>}</section>
  </>;
}
