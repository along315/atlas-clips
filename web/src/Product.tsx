import { useEffect, useRef, useState } from "react";
import { BarChart3, ChevronRight, Film, History, Layers3, LogOut, Menu, Plus, RefreshCw, Scissors, ShieldCheck, Store, Video, X } from "lucide-react";
import { api, logout, type User } from "./api";
import { ClipImport } from "./ClipImport";
import { ClipEditor } from "./ClipEditor";
import { HistoryPanel, JobProgress, ProcessingData, Status } from "./ClipRecords";
import { analyses, feedbackLabel, inProgress, problem, roles, sending, templates, timecode, voices, type Job, type JobEvent, type Jobs, type Metrics } from "./clipModel";
import "./atlas.css";
import "./product.css";

const pages = { edit: "切片工作台", history: "任务记录", metrics: "处理数据" };
type Page = keyof typeof pages;
const menu = [["edit", Scissors], ["history", History], ["metrics", BarChart3]] as const;

/** 获取指定任务进度。参数为 Job 或空值及完整详情替换函数，返回连接状态字符串，网络异常自动降级。 */
function useEvents(job: Job | undefined, replace: (next: Job) => void): string {
  const [status, setStatus] = useState("");
  const tracking = job && inProgress(job) ? job.id : "";
  /** 只在进入处理态或切换任务时创建订阅，无参数，返回可选清理函数，网络异常由轮询接管。 */
  function subscribe() {
    if (!job || !tracking) { setStatus(""); return; }
    const path = "/api/jobs/" + tracking;
    const signal = new AbortController();
    let snapshot = job;
    let cursor = job.events.at(-1)?.id ?? 0;
    let stream: EventSource | undefined;
    let timer = 0;
    let reading = false;
    /** 以持久化快照覆盖缺口，终态前按最新游标重连，无参数，返回 Promise<void>，异常按延迟重试。 */
    async function recover(): Promise<void> {
      if (reading || signal.signal.aborted) return;
      reading = true;
      stream?.close();
      window.clearTimeout(timer);
      try {
        snapshot = await api<Job>(path, { signal: AbortSignal.any([signal.signal, AbortSignal.timeout(15000)]) });
        if (signal.signal.aborted) return;
        cursor = snapshot.events.at(-1)?.id ?? 0;
        replace(snapshot);
        if (inProgress(snapshot)) timer = window.setTimeout(connect, 1800);
      } catch {
        if (!signal.signal.aborted) {
          setStatus("连接中断，正在重试");
          timer = window.setTimeout(recover, 3500);
        }
      } finally { reading = false; }
    }
    /** 接收 SSE MessageEvent 字符串，按单任务序号去重，无返回值，事件异常时改读完整详情。 */
    function receive(event: MessageEvent<string>): void {
      if (signal.signal.aborted || reading) return;
      try {
        const row: JobEvent = JSON.parse(event.data);
        if (row.job_id !== tracking || row.id <= cursor) return;
        if (row.id !== cursor + 1 || row.status === "completed" || row.status === "failed") {
          void recover();
          return;
        }
        cursor = row.id;
        snapshot = { ...snapshot, status: row.status, stage: row.stage, progress: row.progress, events: [...snapshot.events, row] };
        replace(snapshot);
      } catch { void recover(); }
    }
    /** 标记实时通道可用，无参数、返回值或异常。 */
    function online(): void { setStatus("实时更新"); }
    /** 从最近一次已确认游标开始连接，无参数、返回值或异常。 */
    function connect(): void {
      if (signal.signal.aborted) return;
      if (typeof EventSource === "undefined") { setStatus("定时更新"); void recover(); return; }
      setStatus("正在同步");
      stream = new EventSource(path + "/events?after=" + cursor);
      // 部分代理会吞掉事件但保持连接，定期核对快照，避免没有 error 事件时永远停在旧阶段。
      timer = window.setTimeout(recover, 25000);
      stream.onopen = online;
      stream.onmessage = receive;
      stream.onerror = recover;
    }
    connect();
    /** 仅关闭当前页面订阅，服务端继续处理，无参数、返回值或异常。 */
    function release(): void { signal.abort(); window.clearTimeout(timer); stream?.close(); }
    return release;
  }
  useEffect(subscribe, [tracking]);
  return status;
}

/**
 * 组装直播切片工作台，管理店铺权限、原片绑定、任务列表与进度订阅。
 * @param props 包含已验证身份 user 的对象，类型为 User。
 * @returns 当前身份对应的应用 JSX。
 * @throws 接口错误在页面提示，未预期的渲染错误交给公共错误边界。
 */
export default function Product({ user }: { user: User }) {
  const canWrite = user.role === "admin" || user.role === "operator";
  const allowed = canWrite || user.role === "reviewer";
  const [page, setPage] = useState<Page>("edit");
  const [open, setOpen] = useState(false);
  const [jobs, setJobs] = useState<Jobs>();
  const [job, setJob] = useState<Job>();
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [feedbackOffline, setFeedbackOffline] = useState(false);
  const [failedSelection, setFailedSelection] = useState("");
  const [busy, setBusy] = useState(allowed);
  const [error, setError] = useState("");
  const [warning, setWarning] = useState("");
  const [file, setFile] = useState<File>();
  const sources = useRef(new Map<string, File>());
  const current = useRef("");
  const request = useRef<AbortController | undefined>(undefined);
  const toggle = useRef<HTMLButtonElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const latestSnapshot = useRef<Job | undefined>(undefined);
  /** 将同一任务的最新状态写入列表，未加载时保持空值。接收 Job，无返回值或异常。 */
  function replace(next: Job): void {
    if (current.current !== next.id) return;
    const previous = latestSnapshot.current;
    // SSE、指标回读和回流状态独立到达。旧响应不能覆盖新事件或已经确认的投递凭证。
    if (previous?.id === next.id) {
      if ((previous.events.at(-1)?.id ?? 0) > (next.events.at(-1)?.id ?? 0)) return;
      if (previous.feedback_id && !next.feedback_id) return;
      if ((previous.feedback_attempts ?? 0) > (next.feedback_attempts ?? 0)) return;
      if (previous.feedback_status === "failed" && sending(next) && previous.feedback_attempts === next.feedback_attempts) return;
      const confirmed = new Map<string, string>();
      for (const clip of previous.clips) if (clip.asset_id) confirmed.set(clip.id, clip.asset_id);
      for (const clip of next.clips) if (confirmed.has(clip.id) && !clip.asset_id) return;
    }
    latestSnapshot.current = next;
    setJob(next);
    /** 按任务编号替换 Jobs 的摘要，返回新 Jobs 或空值，无异常。 */
    function update(list?: Jobs): Jobs | undefined {
      if (!list) return list;
      const items = [...list.items];
      for (const [index, item] of items.entries()) if (item.id === next.id) items[index] = next;
      return { ...list, items };
    }
    setJobs(update);
  }
  const channel = useEvents(job, replace);
  const pendingId = job && sending(job) ? job.id : "";
  /** 分析终态后单独跟踪自动回流。无参数，返回可选清理函数，断线时延长轮询间隔。 */
  function followDelivery() {
    setFeedbackOffline(false);
    if (!pendingId) return;
    const controller = new AbortController();
    let timer = window.setTimeout(poll, 1500);
    /** 逐次读取 Job，等待上次完成再调度，无参数，返回 Promise<void>，请求失败显示断线状态。 */
    async function poll(): Promise<void> {
      try {
        const data = await api<Job>("/api/jobs/" + encodeURIComponent(pendingId), {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
        });
        if (controller.signal.aborted) return;
        setFeedbackOffline(false);
        replace(data);
        if (sending(data)) timer = window.setTimeout(poll, 3000);
      } catch {
        if (controller.signal.aborted) return;
        setFeedbackOffline(true);
        timer = window.setTimeout(poll, 8000);
      }
    }
    /** 停止前一任务的回流监听，无参数、返回值或异常。 */
    function release(): void { controller.abort(); window.clearTimeout(timer); }
    return release;
  }
  useEffect(followDelivery, [pendingId]);
  /** 激活 Job 并恢复仅存在于本次会话内的文件引用，无返回值或异常。 */
  function select(next: Job): void {
    current.current = next.id;
    setFailedSelection("");
    setFile(sources.current.get(next.id));
    setWarning("");
    const url = new URL(window.location.href);
    url.searchParams.set("job", next.id);
    window.history.replaceState(null, "", url);
    replace(next);
  }
  /** 对给定任务编号字符串重新请求详情，返回 Promise<void>，网络及权限异常传给调用界面。 */
  async function read(id: string): Promise<void> {
    const latest = await api<Job>("/api/jobs/" + encodeURIComponent(id), { signal: AbortSignal.timeout(15000) });
    replace(latest);
  }
  /** 供投递后回读使用，无参数，返回 Promise<void>，HTTP 异常传给投递面板。 */
  async function reload(): Promise<void> { await read(current.current); }
  /** 中止过期列表读取，无参数、返回值或异常。 */
  function abort(): void { request.current?.abort(); }
  /** 按可选任务编号字符串和数字页码加载记录。返回 Promise<void>，网络异常在页面中显示。 */
  async function load(id?: string, index = 0): Promise<void> {
    if (!allowed) return;
    abort();
    if (id && id !== current.current) setFailedSelection(id);
    const controller = new AbortController();
    request.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
    setBusy(true);
    setError("");
    try {
      const list = await api<Jobs>("/api/jobs?limit=51&offset=" + index * 50, { signal });
      signal.throwIfAborted();
      setJobs(list);
      setOffset(index);
      const selected = id || current.current || list.items[0]?.id;
      if (selected) {
        const next = await api<Job>("/api/jobs/" + encodeURIComponent(selected), { signal });
        signal.throwIfAborted();
        select(next);
      }
    } catch (reason) { if (!controller.signal.aborted) setError(problem(reason)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  /** 首屏按店铺登录态读取请求参数关联的任务，无参数，返回中止读取函数，无异常。 */
  function initialize() {
    const id = new URL(window.location.href).searchParams.get("job");
    void load(id && /^[a-f0-9]{32}$/.test(id) ? id : undefined);
    return abort;
  }
  useEffect(initialize, [user.user_id]);
  /** 移动视图打开导航，无参数、返回值或异常。 */
  function showNav(): void { setOpen(true); }
  /** 收起导航并将焦点交还菜单按钮，无参数、返回值或异常。 */
  function closeNav(): void {
    setOpen(false);
    /** 等待工作区取消 inert 后还原焦点，无参数、返回值或异常。 */
    function focus(): void { toggle.current?.focus(); }
    if (open) requestAnimationFrame(focus);
  }
  /** 监控移动导航的键盘和视口，无参数，返回解绑函数，无异常。 */
  function navigation() {
    if (!open) return;
    sidebar.current?.querySelector<HTMLButtonElement>(".nav-item.active")?.focus();
    const desktop = matchMedia("(min-width: 901px)");
    /** 响应 KeyboardEvent 的退出键，无返回值或异常。 */
    function key(event: KeyboardEvent): void { if (event.key === "Escape") closeNav(); }
    window.addEventListener("keydown", key);
    desktop.addEventListener("change", closeNav);
    /** 清理键盘和窗口监听，无参数、返回值或异常。 */
    function clear(): void { window.removeEventListener("keydown", key); desktop.removeEventListener("change", closeNav); }
    return clear;
  }
  useEffect(navigation, [open]);
  /** 切换到 Page 业务视图，无返回值或异常。 */
  function change(destination: Page): void {
    if (importing) return;
    setCreating(false);
    setPage(destination);
    closeNav();
    if (destination === "history") void load(undefined, offset);
    window.scrollTo(0, 0);
  }
  /** 按任务编号字符串打开历史项，无返回值或异常。 */
  function openJob(id: string): void { change("edit"); void load(id, offset); }
  /** 加载数字页码指定的记录，无返回值或异常。 */
  function loadPage(index: number): void { void load(undefined, index); }
  /** 刷新当前任务和列表，无参数、返回值或异常。 */
  function refresh(): void { void load(failedSelection || undefined, offset); }
  /** 清除无权访问或已过期的分享链接，回到当前店铺的任务记录。无参数、返回值或异常。 */
  function listInstead(): void {
    setFailedSelection("");
    const url = new URL(window.location.href);
    url.searchParams.delete("job");
    window.history.replaceState(null, "", url);
    change("history");
  }
  /** 退出前清除分享地址中的任务编号，防止下一个店铺继承上次任务链接。无参数，返回 Promise<void>，失败由公共会话组件提示。 */
  async function signOut(): Promise<void> {
    const url = new URL(window.location.href);
    url.searchParams.delete("job");
    window.history.replaceState(null, "", url);
    await logout();
  }
  /** 打开新建任务窗口，无参数、返回值或异常。 */
  function create(): void { setCreating(true); window.scrollTo(0, 0); }
  /** 关闭新建任务窗口，无参数、返回值或异常。 */
  function closeImport(): void { setImporting(false); setCreating(false); }
  /** 只打开已有且被后端标为示例的任务，样本不得重新包装成普通上传。无参数、返回值或异常。 */
  function openExample(): void {
    if (jobs?.production === false && jobs.sample_available && sampleId) openJob(sampleId);
  }
  /** 按字符串任务编号保留最多八个 File 句柄，以免连续导入样本时长期占用内存。无返回值或异常。 */
  function retain(id: string, source: File): void {
    const cache = sources.current;
    cache.delete(id);
    cache.set(id, source);
    const oldest = cache.keys().next().value;
    if (cache.size > 8 && oldest) cache.delete(oldest);
  }
  /** 将校验过的 File 关联到当前任务，无返回值或异常。 */
  function associate(source: File): void {
    if (job?.id !== current.current) return;
    retain(job.id, source);
    setFile(source);
  }
  /** 为字符串编号的任务提交实际 Metrics 并重新回读，返回 Promise<void>，附属数据失败不取消媒体处理。 */
  async function measure(id: string, values: Metrics): Promise<void> {
    if (!canWrite || !Object.keys(values).length) return;
    try {
      await api("/api/jobs/" + id + "/metrics", {
        method: "POST", body: JSON.stringify(values), signal: AbortSignal.timeout(10000),
      });
      await read(id);
    } catch (reason) {
      if (current.current === id) setWarning("处理数据未确认，可刷新核对。" + problem(reason));
    }
  }
  /** 存储当前任务的 Metrics，返回 Promise<void>，失败提示由测量入口统一处理。 */
  async function metrics(values: Metrics): Promise<void> { if (job) await measure(job.id, values); }
  /** 接管创建成功的 Job、File 和 Metrics，将状态更新与测量上报分开，无返回值或异常。 */
  function created(next: Job, source: File, values: Metrics): void {
    abort();
    setBusy(false);
    setError("");
    retain(next.id, source);
    select(next);
    setOffset(0);
    closeImport();
    setPage("edit");
    window.scrollTo(0, 0);
    void measure(next.id, values);
  }
  /** 从已保存的任务状态重试失败步骤，无参数，返回 Promise<void>，冲突时允许刷新状态。 */
  async function retry(): Promise<void> {
    if (!job || !canWrite || busy) return;
    setBusy(true);
    setError("");
    try {
      const updated = await api<Job>("/api/jobs/" + job.id + "/retry", { method: "POST", signal: AbortSignal.timeout(30000) });
      replace(updated);
      await read(job.id);
    } catch (reason) { setError(problem(reason)); }
    finally { setBusy(false); }
  }
  const blockedSample = job?.sample && (jobs?.production !== false || !jobs.sample_available);
  const links = [];
  for (const [key, Icon] of menu) {
    /** 定位对应侧栏页面，无参数、返回值或异常。 */
    function go(): void { change(key); }
    links.push(<button key={key} className={"nav-item" + (page === key ? " active" : "")} onClick={go}
      aria-current={page === key ? "page" : undefined} disabled={!allowed || importing || (key === "metrics" && (!job || !!failedSelection || !!blockedSample))}>
      <Icon />{pages[key]}</button>);
  }
  const shop = user.shop_id;
  let sampleId = "";
  for (const item of jobs?.items ?? []) if (item.sample) { sampleId = item.id; break; }
  const editor = page !== "history";
  const mode = jobs ? (jobs.asr_ready && jobs.asr_mode !== "local" ? voices[jobs.asr_mode] : "字幕导入") + " · " + analyses[jobs.analysis_mode] : "";
  return <div className={open ? "app nav-open" : "app"} data-product="clips">
    <aside ref={sidebar} className="sidebar" id="nav" aria-label="主导航">
      <div className="brand"><span className="brand-mark"><Layers3 /></span>Atlas
        {open && <button className="icon-btn" onClick={closeNav} aria-label="关闭菜单"><X /></button>}</div>
      <div className="product"><Video /><strong>直播切片</strong></div>
      <nav className="nav"><div className="nav-label">工作空间</div>{links}</nav>
      <div className="sidebar-footer"><span className="avatar">{user.name.slice(0, 1)}</span>
        <div>{user.name}<small>{roles[user.role] || "无访问权限"}</small></div>
        <button className="icon-btn" onClick={signOut} disabled={importing} title="退出登录" aria-label="退出登录"><LogOut /></button></div>
    </aside>
    {open && <button className="backdrop" aria-label="收起导航" onClick={closeNav} />}
    <div className="workspace" inert={open}>
      <header className="topbar">
        <button ref={toggle} className="icon-btn menu-toggle" aria-label="菜单" aria-controls="nav" aria-expanded={open} onClick={showNav}><Menu /></button>
        <div className="breadcrumb"><span>直播切片</span><ChevronRight /><strong>{pages[page]}</strong></div>
        <div className="top-actions">
          {jobs && <span className="badge info">{mode}</span>}
          {allowed && !canWrite && <span className="badge neutral">只读</span>}
          <span className="clip-shop"><Store size={16} />{shop}</span>
        </div>
      </header>
      <main className="content">
        {!allowed ? <section className="panel empty"><ShieldCheck /><h1>暂无访问权限</h1><p>当前身份没有本店的切片查看权限。</p></section> : <>
          {creating && jobs && canWrite && <ClipImport jobs={jobs} close={closeImport} created={created} example={sampleId ? openExample : undefined} working={setImporting} />}
          <div className="page-head" hidden={creating}>
            <div>
              <div className="row"><h1>{page === "edit" && job && !failedSelection && !blockedSample ? job.title : pages[page]}</h1>
                {editor && job && !failedSelection && !blockedSample && <Status item={job} />}</div>
              {editor && job && !failedSelection && !blockedSample && <p className="clip-meta">{page === "metrics" && <strong>{job.title}</strong>}
                <span>{job.product_id}</span><span>{templates[job.template]}模板</span><span>{timecode(job.duration)}</span>
                <span>{voices[job.asr_mode]}{job.asr_mode === "local" ? " · 无语义转写" : ""}</span>
                <span>{analyses[job.analysis_mode]}</span>{inProgress(job) && <span>{channel}</span>}</p>}
            </div>
            <div className="actions">
              <button className="icon-btn" onClick={refresh} disabled={busy} aria-label="刷新任务" title="刷新任务"><RefreshCw className={busy ? "clip-spin" : ""} /></button>
              {canWrite && <button className="primary" onClick={create} disabled={!jobs || busy}><Plus />新建任务</button>}
            </div>
          </div>
          {error && <div role="alert" className="notice danger between">{error}{failedSelection && <button onClick={listInstead} disabled={busy}>返回本店记录</button>}<button onClick={refresh} disabled={busy}>重新读取</button></div>}
          {warning && <div role="status" className="notice warning">{warning}</div>}
          {busy && !job && <div className="loading" role="status">正在读取任务…</div>}
          {!busy && !job && !creating && !error && editor && <section className="panel empty">
            <Film size={34} /><h2>还没有切片任务</h2>
            <p>{canWrite ? "新建任务后即可在本机预览、选择和下载片段。" : "运营提交任务后，可在这里查看分析结果。"}</p>
          </section>}
          {!creating && page === "history" && jobs && <HistoryPanel list={jobs.items} page={offset} open={openJob} load={loadPage} busy={busy} />}
          {blockedSample && editor && !creating && <p className="notice warning">此环境已停用合成示例。</p>}
          {job && !blockedSample && editor && !creating && !failedSelection && (sending(job) || job.feedback_status === "failed") &&
            <div role="status" className={"notice " + (job.feedback_status === "failed" ? "warning" : "info")}>
              {feedbackLabel(job)}{job.feedback_attempts > 0 && " · 第 " + job.feedback_attempts + " 次尝试"} {job.feedback_error || ""}{feedbackOffline && " · 网络中断，正在重试"}
            </div>}
          {job?.status === "completed" && !blockedSample && !failedSelection && <ClipEditor key={job.id} job={job} canWrite={canWrite} visible={page === "edit" && !creating}
            file={file} connect={associate} reload={reload} metrics={metrics} />}
          {!creating && !failedSelection && !blockedSample && page === "metrics" && job && <ProcessingData job={job} />}
          {!creating && !failedSelection && !blockedSample && editor && job && (page === "metrics" || job.status !== "completed") &&
            <JobProgress job={job} busy={busy} retry={canWrite ? retry : undefined} />}

        </>}
      </main>
    </div>
  </div>;
}
