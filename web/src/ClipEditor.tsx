import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { AudioLines, Check, ChevronLeft, ChevronRight, Clipboard, FileText, Film, FolderOpen, ListFilter, PencilLine, Play, Scissors, Search, Send, Sparkles, SquarePlay } from "lucide-react";
import { ClipDelivery, Feedback } from "./ClipDelivery";
import { Dialog } from "./ClipImport";
import { ClipPlayer, type Transport } from "./ClipPlayer";
import { capacity, deliverable, feedbackLabel, problem, sending, timecode, type Clip, type Job, type Metrics } from "./clipModel";
import { checkSource } from "./clipMedia";

/** 本地导出草稿。原始候选不变，入库时仅使用未经修改的原记录。 */
interface EditProps {
  clip: Clip;
  limit: number;
  position: number;
  save: (clip?: Clip) => void;
  close: () => void;
}

/** 显示 EditProps 指定的时间、标题和文案编辑器，返回 JSX，非法时间区间在表单内提示。 */
function EditClip({ clip, limit, position, save, close }: EditProps) {
  const [error, setError] = useState("");
  const start = useRef<HTMLInputElement>(null);
  const end = useRef<HTMLInputElement>(null);
  /** 以当前原片秒数设置草稿起点，无参数、返回值或异常。 */
  function markIn(): void { if (start.current) start.current.value = position.toFixed(3); }
  /** 以当前原片秒数设置草稿终点，无参数、返回值或异常。 */
  function markOut(): void { if (end.current) end.current.value = position.toFixed(3); }
  /** 丢弃这段的本地调整，无参数、返回值或异常。 */
  function restore(): void { save(); }
  /** 从 FormEvent 提交本地版本，无返回值，格式错误在界面反馈。 */
  function submit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const from = Number(data.get("start"));
    const to = Number(data.get("end"));
    const title = String(data.get("title")).trim();
    const copy = String(data.get("copy")).trim();
    if (!title || !copy) { setError("标题和文案不能为空。"); return; }
    if (from < 0 || to > limit || to <= from || to - from >= limit - 0.1) {
      setError("请在原片内选择一段非空区间，结束时间需晚于开始时间，并保留至少 0.1 秒未选区间。");
      return;
    }
    save({ ...clip, start: from, end: to, title, copy, asset_id: null });
  }
  return <Dialog title="编辑本地导出稿" close={close}>
    <form className="modal-body stack" id="clip-edit" onSubmit={submit}>
      <label>片段标题<input name="title" required defaultValue={clip.title} maxLength={100} /></label>
      <div className="form-grid">
        <div><label className="field">开始（秒）<input ref={start} type="number" name="start" min="0" max={limit} step="0.001" defaultValue={clip.start} required /></label>
          <button type="button" className="link" onClick={markIn}>用当前位置作起点</button></div>
        <div><label className="field">结束（秒）<input ref={end} type="number" name="end" min="0" max={limit} step="0.001" defaultValue={clip.end} required /></label>
          <button type="button" className="link" onClick={markOut}>用当前位置作终点</button></div>
      </div>
      <label>片段文案<textarea name="copy" rows={4} defaultValue={clip.copy} maxLength={600} required /></label>
      <small>当前位置 {timecode(position, true)} · 仅保留在当前任务页面，原候选不变。</small>
      {error && <div role="alert" className="error">{error}</div>}
    </form>
    <footer className="modal-foot"><button onClick={restore}>恢复原候选</button><button form="clip-edit" className="primary">应用到导出稿</button></footer>
  </Dialog>;
}

/** 编辑器接收完整任务、权限和父层持有的文件与回读方法。 */
interface EditorProps {
  job: Job;
  canWrite: boolean;
  visible: boolean;
  file?: File;
  connect: (file: File) => void;
  reload: () => Promise<void>;
  metrics: (values: Metrics) => Promise<void>;
}

/** 渲染 EditorProps 对应的剪辑工作区，返回 JSX。文件、剪贴板和下载异常在对应操作区域呈现。 */
export function ClipEditor({ job, canWrite, visible, file, connect, reload, metrics }: EditorProps) {
  const player = useRef<Transport>(null);
  const cardsRef = useRef<HTMLOListElement>(null);
  const original = useRef<HTMLInputElement>(null);
  const [activeId, setActiveId] = useState(job.clips[0]?.id);
  const [chosen, setChosen] = useState(new Set<string>());
  const [score, setScore] = useState(0);
  const [transcript, setTranscript] = useState(false);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [drafts, setDrafts] = useState(new Map<string, Clip>());
  const [editing, setEditing] = useState(false);
  const [batch, setBatch] = useState<Clip[]>();
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [feedback, setFeedback] = useState(false);
  const [copied, setCopied] = useState("");
  const clips: Clip[] = [];
  const filtered: Clip[] = [];
  const selected: Clip[] = [];
  let active: Clip | undefined;
  let all = true;
  const linked = Boolean(file || job.sample);
  for (const saved of job.clips) {
    const clip = drafts.get(saved.id) ?? saved;
    clips.push(clip);
    if (chosen.has(clip.id)) selected.push(clip);
    if (clip.score < score) continue;
    if (!chosen.has(clip.id)) all = false;
    filtered.push(clip);
    if (clip.id === activeId) active = clip;
  }
  active ??= filtered[0];
  /** 切换视图时保留草稿并暂停媒体，无参数、返回值或异常。 */
  function suspend(): void { if (!visible) player.current?.pause(); }
  useEffect(suspend, [visible]);
  /** 时间轴跳转时仅移动候选列表内部滚动位置，无参数、返回值或异常。 */
  function reveal(): void {
    const list = cardsRef.current;
    const row = list?.querySelector<HTMLElement>(".is-active");
    if (!list || !row || !visible) return;
    const box = list.getBoundingClientRect();
    const card = row.getBoundingClientRect();
    if (card.top < box.top || card.bottom > box.bottom) list.scrollTop += card.top - box.top;
  }
  useEffect(reveal, [active?.id, transcript, visible]);
  /** 打开重新关联文件选择器，无参数、返回值或异常。 */
  function reconnect(): void { if (!checking && !job.sample) original.current?.click(); }
  /** 比对实际 File与当前任务，返回 Promise<void>，不匹配时不替换旧文件。 */
  async function associate(candidate: File): Promise<void> {
    setError("");
    setChecking(true);
    try {
      const source = candidate;
      await checkSource(source, job);
      connect(source);
    } catch (error) { setError(problem(error)); }
    finally { setChecking(false); }
  }
  /** 接收文件输入 ChangeEvent 并发起核对，无返回值或异常。 */
  function picked(event: ChangeEvent<HTMLInputElement>): void {
    const candidate = event.target.files?.[0];
    event.target.value = "";
    if (candidate) void associate(candidate);
  }
  /** 由 Clip 候选定位到实际起点，选择筛选外的波形区间时解除筛选，无返回值或异常。 */
  function activate(clip: Clip): void {
    if (clip.score < score) setScore(0);
    setTranscript(false);
    setActiveId(clip.id);
    player.current?.seek(clip.start, clip.end);
  }
  /** 从下拉框 ChangeEvent 更新最低分，并定位首个命中项。无返回值或异常。 */
  function filter(event: ChangeEvent<HTMLSelectElement>): void {
    const minimum = Number(event.target.value);
    setScore(minimum);
    for (const clip of clips) {
      if (clip.score >= minimum) { setActiveId(clip.id); player.current?.seek(clip.start, clip.end); break; }
    }
  }
  /** 切换当前过滤结果中的选择，不影响被过滤的其他选段。无参数、返回值或异常。 */
  function selectAll(): void {
    const next = new Set(chosen);
    for (const clip of filtered) {
      if (all) next.delete(clip.id);
      else next.add(clip.id);
    }
    setChosen(next);
  }
  /** 清空全量选择，无参数、返回值或异常。 */
  function clearAll(): void { setChosen(new Set()); }
  /** 切换到候选面板，无参数、返回值或异常。 */
  function showClips(): void { setTranscript(false); }
  /** 切换到转写面板，无参数、返回值或异常。 */
  function showText(): void { setTranscript(true); }
  /** 根据搜索框 ChangeEvent 重新筛选转写，无返回值或异常。 */
  function search(event: ChangeEvent<HTMLInputElement>): void { setQuery(event.target.value); setPage(0); }
  /** 返回上一页转写，无参数、返回值或异常。 */
  function previous(): void { setPage(page - 1); }
  /** 查看下一页转写，无参数、返回值或异常。 */
  function next(): void { setPage(page + 1); }
  /** 播放当前选段到结束时间，无参数、返回值或异常。 */
  function audition(): void { if (active) player.current?.seek(active.start, active.end, true); }
  /** 打开本地编辑，无参数、返回值或异常。 */
  function edit(): void { player.current?.pause(); setEditing(true); }
  /** 关闭本地编辑，无参数、返回值或异常。 */
  function cancelEdit(): void { setEditing(false); }
  /** 保存可选的 Clip 草稿，缺省则还原原候选。无返回值或异常。 */
  function save(draft?: Clip): void {
    if (!active) return;
    const updated = new Map(drafts);
    if (draft) updated.set(active.id, draft);
    else updated.delete(active.id);
    setDrafts(updated);
    setCopied("");
    for (const clip of job.clips) if (clip.id === active.id) activate(draft ?? clip);
    setEditing(false);
  }
  /** 复制当前文案，无参数，返回 Promise<void>，被浏览器拒绝后保留可选中的文本。 */
  async function copy(): Promise<void> {
    if (!active) return;
    try { await navigator.clipboard.writeText(active.copy); setCopied(active.id); }
    catch { setError("浏览器未授权复制，请在文案区手动选择文本。"); }
  }
  /** 打开当前成片，无参数、返回值或异常。 */
  function single(): void { if (active) { player.current?.pause(); setBatch([active]); } }
  /** 打开当前已勾选区间的批量处理，无参数、返回值或异常。 */
  function many(): void { player.current?.pause(); setBatch(selected); }
  /** 关闭成片预览，无参数、返回值或异常。 */
  function closeBatch(): void { setBatch(undefined); }
  /** 打开转写回流确认，无参数、返回值或异常。 */
  function send(): void { player.current?.pause(); setFeedback(true); }
  /** 关闭转写回流确认，无参数、返回值或异常。 */
  function closeFeedback(): void { setFeedback(false); }
  const cards = [];
  for (const clip of filtered) {
    const current = clip.id === active?.id;
    /** 定位本卡片，无参数、返回值或异常。 */
    function select(): void { activate(clip); }
    /** 切换本卡片的批量导出勾选，无参数、返回值或异常。 */
    function toggle(): void {
      const updated = new Set(chosen);
      if (updated.has(clip.id)) updated.delete(clip.id);
      else updated.add(clip.id);
      setChosen(updated);
    }
    cards.push(<li key={clip.id} className={"clip-card" + (current ? " is-active" : "")}>
      <div className="clip-card-head">
        {canWrite && <input type="checkbox" checked={chosen.has(clip.id)} onChange={toggle} aria-label={"选择 " + clip.title} />}
        <button className="clip-target" onClick={select} aria-pressed={current}>
          <span className="clip-title">{clip.title}</span>
          <span className="clip-score">{clip.score}<small> 分</small></span>
          <span className="clip-range"><span className="timecode">{timecode(clip.start)} – {timecode(clip.end)}</span>
            {drafts.has(clip.id) ? <span>已编辑</span> : clip.asset_id ? <span>已入库</span> : <span>{Number((clip.end - clip.start).toFixed(3))} 秒</span>}
          </span>
        </button>
      </div>
      {current && <div className="clip-card-body">
        <p>{clip.copy}</p>{clip.evidence && <small>选段依据 · {clip.evidence}</small>}<div className="clip-advice"><Sparkles size={15} />{clip.suggestion}</div>
        <div className="actions">
          <button className="small" onClick={audition} disabled={!linked}><Play />播放选段</button>
          {canWrite && <button className="primary small" onClick={single} disabled={!linked}><SquarePlay />生成成片</button>}
          {canWrite && <button className="icon-btn small" title="编辑本地导出稿" aria-label="编辑本地导出稿" onClick={edit}><PencilLine /></button>}
          <button className="icon-btn small" title="复制文案" aria-label={copied === clip.id ? "已复制" : "复制文案"} onClick={copy}>
            {copied === clip.id ? <Check /> : <Clipboard />}</button>
        </div>
      </div>}
    </li>);
  }
  const matches = [];
  const term = query.trim().toLowerCase();
  for (const row of job.transcript) if (row.text.toLowerCase().includes(term)) matches.push(row);
  const textRows = [];
  for (const [index, row] of matches.slice(page * 50, (page + 1) * 50).entries()) {
    /** 从转写句子跳到原片相同时刻，无参数、返回值或异常。 */
    function playLine(): void { player.current?.seek(row.start, row.end, true); }
    textRows.push(<li key={index}><button onClick={playLine} disabled={!linked}>
      <span className="timecode">{timecode(row.start, true)}</span><span>{row.text}</span>
    </button></li>);
  }
  return <div className="clip-layout" hidden={!visible}>
    <div className="clip-stage">
      <ClipPlayer ref={player} job={job} clips={clips} file={file} active={active} activate={activate} reconnect={reconnect} checking={checking} />
      <input type="file" hidden ref={original} aria-label="重新关联原片" accept="video/*" onChange={picked} />
      <div className="between clip-file">
        <span><Film size={16} />{job.sample ? "合成示例" : file?.name ?? "本地原片"} · {capacity(job.original_bytes)}</span>
        <div className="actions">
          {!job.sample && linked && <button className="link" onClick={reconnect} disabled={checking}><FolderOpen />{checking ? "核对中" : "重新关联"}</button>}
        </div>
      </div>
      {error && <div className="notice danger" role="alert">{error}</div>}
    </div>
    <section className="panel clip-candidates">
      <div className="tabs">
        <button className={transcript ? "" : "active"} onClick={showClips} aria-pressed={!transcript}><AudioLines />候选片段 <span>{clips.length}</span></button>
        <button className={transcript ? "active" : ""} onClick={showText} aria-pressed={transcript}><FileText />转写稿 <span>{job.transcript.length}</span></button>
      </div>
      {transcript ? <>
        <div className="clip-filter"><label className="search"><Search /><input aria-label="搜索转写" placeholder="搜索转写内容" value={query} onChange={search} /></label></div>
        <ul className="clip-scroll clip-lines">{textRows.length ? textRows : <li className="empty">{job.transcript.length ? "没有匹配的句子" : "本次仅按声音强度选段，无语义转写。"}</li>}</ul>
        {matches.length > 50 && <div className="pagination"><button onClick={previous} disabled={!page} aria-label="上一页"><ChevronLeft /></button>
          {page + 1} / {Math.ceil(matches.length / 50)}<button onClick={next} disabled={(page + 1) * 50 >= matches.length} aria-label="下一页"><ChevronRight /></button></div>}
        <div className="clip-bottom">{job.feedback_id ? <small className="clip-good">已回流 · {job.feedback_id}</small> :
          canWrite && deliverable(job) && job.transcript.length > 0 && !sending(job) && job.feedback_status !== "sent" ?
          <button className="wide" onClick={send}><Send />{job.feedback_status === "failed" ? "重试回流" : "回流转写"}</button> : <small>{!job.sample && !deliverable(job) && job.transcript.length ? "来源待核实" : feedbackLabel(job)} · 共 {matches.length} 条</small>}</div>
      </> : <>
        <div className="clip-filter between">
          {canWrite ? <label className="check"><input type="checkbox" checked={all && filtered.length > 0} disabled={!filtered.length} onChange={selectAll} />全选当前</label> : <small>只读预览</small>}
          <label className="clip-minimum"><ListFilter size={15} /><select aria-label="最低分数" value={score} onChange={filter}>
            <option value="0">全部评分</option><option value="60">≥ 60 分</option><option value="70">≥ 70 分</option>
            <option value="80">≥ 80 分</option><option value="90">≥ 90 分</option>
          </select></label>
        </div>
        <ol ref={cardsRef} className="clip-scroll clip-cards">{cards.length ? cards : <li className="empty">{clips.length ? "没有符合评分的片段" : "没有可选片段，请检查音轨或导入字幕。"}</li>}</ol>
        {canWrite && <div className="clip-bottom between"><span>已选 <b>{selected.length}</b> 段</span>
          {selected.length > 0 && <button className="link" onClick={clearAll}>清空</button>}
          <button className="primary" disabled={!selected.length || !linked || checking} onClick={many}><Scissors />批量裁切</button></div>}
      </>}
    </section>
    {editing && active && <EditClip clip={active} limit={job.duration} position={player.current?.current() ?? 0} save={save} close={cancelEdit} />}
    {batch && <ClipDelivery clips={batch} source={file} job={job} close={closeBatch} reload={reload} metrics={metrics} modified={new Set(drafts.keys())} />}
    {feedback && canWrite && deliverable(job) && <Feedback job={job} close={closeFeedback} reload={reload} />}
  </div>;
}
