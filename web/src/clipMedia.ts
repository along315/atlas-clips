import type { FFmpeg } from "@ffmpeg/ffmpeg";
import coreURL from "@ffmpeg/core?url";
import wasmURL from "@ffmpeg/core/wasm?url";
import { Zip, ZipPassThrough, strToU8 } from "fflate";
import { problem, type Clip, type Job, type Metrics } from "./clipModel";

/** 每个处理阶段只暴露可测的完成比例；null 表示没有可靠分母。 */
export type Report = (stage: string, progress: number | null) => void;
const input = "/source/video";
const audio = "speech.mp3";
const movie = "clip.mp4";

/** 获取授权示例，signal 为 AbortSignal 取消标记，返回 File 的承诺。网络错误、取消和无效响应将抛异常。 */
export async function sampleFile(signal: AbortSignal): Promise<File> {
  const response = await fetch("/api/sample", {
    credentials: "same-origin", mode: "same-origin", signal: AbortSignal.any([signal, AbortSignal.timeout(60000)]),
  });
  if (!response.ok || !response.headers.get("content-type")?.startsWith("video/")) {
    throw new Error("示例视频暂不可用，请检查登录状态与合成样本。");
  }
  return new File([await response.blob()], "guide.mp4", { type: "video/mp4" });
}

/** 保存本地 Blob 文件，name 为建议文件名字符串。无返回值，浏览器禁止下载时可能抛出 DOM 异常。 */
export function download(content: Blob, name: string): void {
  const url = URL.createObjectURL(content);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  // 浏览器异步消费下载链接，立即释放可能中断保存。
  /** 延迟回收临时 URL，无参数、返回值或异常。 */
  function revoke(): void { URL.revokeObjectURL(url); }
  window.setTimeout(revoke, 60000);
}

/** 构造安全的压缩包条目或下载文件名。title 为标题字符串，返回文件名主体字符串，无异常。 */
export function fileStem(title: string): string {
  return title.replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_").replace(/^\.+|[. ]+$/g, "").slice(0, 60) || "片段";
}

/** 判断本地 File 是否与当前 Job 的长度和时长相符。返回 Promise<void>，不匹配或无法解码时抛中文错误。 */
export async function checkSource(file: File, job: Job): Promise<void> {
  if (file.size !== job.original_bytes) throw new Error("文件大小不匹配，请选择创建此任务时使用的原片。");
  // MP3 编码器会添加少量前后填充，允许视频容器与音轨时长有亚秒差异。
  if (Math.abs(await durationOf(file) - job.duration) > 1) throw new Error("视频和任务时长不匹配，请重新选择原片。");
}

/** 读取 Blob 解码时长，返回秒数的承诺，缺图像轨、超时或时长无效时抛异常。 */
export async function durationOf(file: Blob): Promise<number> {
  const url = URL.createObjectURL(file);
  const video = document.createElement("video");
  /** 等待元数据，resolve 为成功回调，reject 为异常回调；无返回值，解码失败通过回调报告。 */
  function inspect(resolve: (duration: number) => void, reject: (error: Error) => void): void {
    /** 读取浏览器解码器识别的视频时长，无参数、返回值或同步异常。 */
    function ready(): void {
      if (Number.isFinite(video.duration) && video.duration > 0 && video.videoWidth > 0) resolve(video.duration);
      else failed();
    }
    /** 合并超时与解码失败路径，无参数、返回值或同步异常。 */
    function failed(): void { reject(new Error("无法读取视频，请确认浏览器支持该格式。")); }
    video.onloadedmetadata = ready;
    video.onerror = failed;
    video.preload = "metadata";
    video.src = url;
    timer = window.setTimeout(failed, 15000);
  }
  let timer = 0;
  try { return await new Promise<number>(inspect); }
  finally {
    window.clearTimeout(timer);
    video.onloadedmetadata = video.onerror = null;
    URL.revokeObjectURL(url);
  }
}

/** 限定一次本地处理使用的 FFmpeg 实例、原片、进度回调、取消信号和实测数据。 */
interface Operation {
  file: File;
  signal: AbortSignal;
  report: Report;
  metrics: Metrics;
}

/**
 * 在专用 Worker 的 WORKERFS 中挂载原片并执行回调，离开作用域时释放整个虚拟文件系统。
 * @param op Operation，输入原片和本地状态。
 * @param run 接收 FFmpeg、返回 Promise<T> 的媒体处理函数。
 * @returns 处理结果 Promise<T>。
 * @throws 用户取消、内核初始化或挂载失败、处理回调异常。
 */
async function mounted<T>(op: Operation, run: (engine: FFmpeg) => Promise<T>): Promise<T> {
  const { file, report, signal, metrics } = op;
  report("正在加载本地媒体引擎", null);
  const { FFmpeg, FFFSType } = await import("@ffmpeg/ffmpeg");
  signal.throwIfAborted();
  const engine = new FFmpeg();
  const perf = performance as Performance & { measureUserAgentSpecificMemory?: () => Promise<{ bytes: number }> };
  let measuring = false;
  let finished = false;
  /** 采集可用的页面及 Worker 内存样本，无参数，返回 Promise<void>；浏览器拒绝时不补造数值。 */
  async function measure(): Promise<void> {
    if (measuring || !crossOriginIsolated || !perf.measureUserAgentSpecificMemory) return;
    measuring = true;
    try {
      const { bytes } = await perf.measureUserAgentSpecificMemory();
      if (!finished && bytes > 0) metrics.peak_memory_bytes = Math.max(metrics.peak_memory_bytes ?? 0, bytes);
    } catch {
      // JS 堆无法覆盖原片映射和 WASM 内存，不能拿它代替页面内存。
    } finally { measuring = false; }
  }
  /** 停止正在执行的 WASM 指令并拒绝未完成的请求，无参数、返回值或异常。 */
  function terminate(): void { engine.terminate(); }
  const sampler = window.setInterval(measure, 1500);
  void measure();
  signal.addEventListener("abort", terminate);
  const timeout = window.setTimeout(terminate, 60000);
  try {
    try {
      await engine.load({ coreURL, wasmURL });
      window.clearTimeout(timeout);
      await engine.createDir("/source");
      // 只把 Blob 引用传给 WORKERFS。固定虚拟路径以避免文件名中的路径符号影响挂载。
      const mounted = await engine.mount(FFFSType.WORKERFS, { blobs: [{ name: "video", data: file }] }, "/source");
      if (!mounted) throw new Error("WORKERFS 挂载失败");
    } catch {
      signal.throwIfAborted();
      throw new Error("本地媒体引擎加载失败，请检查站点的 WASM 资源后重试。");
    }
    return await run(engine);
  } catch (error) {
    signal.throwIfAborted();
    throw error;
  } finally {
    finished = true;
    window.clearInterval(sampler);
    window.clearTimeout(timeout);
    signal.removeEventListener("abort", terminate);
    terminate();
  }
}

/**
 * 运行单条转码命令并回收 WASM 输出文件，避免批量导出时文件在 Worker 叠加。
 * @param engine 正在运行的 FFmpeg 实例。
 * @param args 命令行字符串数组，输出路径单独传入。
 * @param name 输出文件名字符串。
 * @param failure 业务错误文案字符串。
 * @returns 实际编码后的 Uint8Array 承诺。
 * @throws 编解码失败或空输出抛中文错误，用户取消由外层区分。
 */
async function encode(engine: FFmpeg, args: string[], name: string, failure: string): Promise<Uint8Array<ArrayBuffer>> {
  try {
    if (await engine.exec([...args, name]) !== 0) throw new Error(failure);
    const result = await engine.readFile(name);
    await engine.deleteFile(name);
    if (typeof result === "string" || !result.length) throw new Error(failure);
    return result.buffer instanceof ArrayBuffer ? result as Uint8Array<ArrayBuffer> : new Uint8Array(result);
  } catch { throw new Error(failure); }
}

/** 从 Operation 的原片提取单声道 MP3。返回 File 的承诺，取消、无音轨或解码失败抛异常。 */
export async function extract(op: Operation): Promise<File> {
  const started = performance.now();
  /** 使用已挂载的 FFmpeg 实例提取首条音轨，返回 MP3 File 承诺，转码失败抛出异常。 */
  async function run(engine: FFmpeg): Promise<File> {
    op.report("正在提取音轨", 0);
    /** 接收 FFmpeg 数值进度事件，无返回值或异常，保留最后 1% 供文件回读。 */
    function update({ progress }: { progress: number }): void {
      if (Number.isFinite(progress)) op.report("正在提取音轨", Math.min(99, Math.max(0, Math.round(progress * 100))));
    }
    engine.on("progress", update);
    const bytes = await encode(engine, [
      "-i", input, "-map", "0:a:0", "-vn", "-map_metadata", "-1",
      "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k",
    ], audio, "提音失败，请选择带有可解码音轨的原片，并检查浏览器内存。");
    // 从实际输出解析 MPEG-2 Layer III 帧；16 kHz、单声道、64 kbps 的每帧为 576 个采样点。
    const id3 = bytes[0] === 73 && bytes[1] === 68 && bytes[2] === 51;
    let offset = id3 ? 10 + (bytes[6] << 21) + (bytes[7] << 14) + (bytes[8] << 7) + bytes[9] : 0;
    let frames = 0;
    while (offset < bytes.length) {
      if (bytes[offset] !== 255 || (bytes[offset + 1] & 254) !== 242 ||
          (bytes[offset + 2] & 252) !== 136 || (bytes[offset + 3] & 192) !== 192) {
        throw new Error("音轨参数不符，已停止上传。");
      }
      offset += 288 + ((bytes[offset + 2] >> 1) & 1);
      frames++;
    }
    if (offset !== bytes.length || frames < 28 || frames * 576 / 16000 > 25200.25) {
      throw new Error("请使用时长在 1 秒至 7 小时内的完整音轨。");
    }
    op.metrics.extract_ms = Math.round(performance.now() - started);
    return new File([bytes], audio, { type: "audio/mpeg" });
  }
  return mounted(op, run);
}

/** 使用 FFmpeg 实例按 Clip 秒级区间重新编码一段 MP4，返回字节承诺，区间无效或编码失败抛异常。 */
async function cut(engine: FFmpeg, clip: Clip): Promise<Uint8Array<ArrayBuffer>> {
  if (!(clip.end > clip.start && clip.start >= 0)) throw new Error("选段区间无效。");
  // 重新编码保证起点不被退回上一个关键帧，同时保留音画相对时间，去掉原片附带的元信息。
  return encode(engine, [
    "-ss", clip.start.toFixed(3), "-i", input, "-t", (clip.end - clip.start).toFixed(3),
    "-map", "0:v:0", "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
    "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-preset", "ultrafast",
    "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
  ], movie, "裁切失败，请检查原片的音视频轨道和可用内存，或减少所选片段后重试。");
}

/** 每段拥有独立成功凭证或错误，缺失项在重试时重新处理。 */
export type Result = { clip: Clip; blob: Blob; duration: number } | { clip: Clip; error: string };

/**
 * 同一批只挂载一次原片，逐项交付结果，允许失败项单独重试。
 * @param op Operation，本次任务的浏览器资源。
 * @param clips Clip 数组，严格限定为已勾选且未成功的区间。
 * @param received 接收单项 Result 的回调。
 * @returns 全部结果的 Promise 数组。
 * @throws 取消或挂载失败时透传异常，编码和播放失败保存在对应条目上。
 */
export async function renderBatch(op: Operation, clips: Clip[], received: (item: Result) => void): Promise<Result[]> {
  /** 使用已挂载的 FFmpeg 实例串行裁切，返回结果数组承诺，用户取消时抛出异常。 */
  async function run(engine: FFmpeg): Promise<Result[]> {
    const results: Result[] = [];
    let elapsed = 0;
    for (const [index, clip] of clips.entries()) {
      op.signal.throwIfAborted();
      const label = "正在裁切 " + (index + 1) + " / " + clips.length;
      op.report(label, Math.round(index / clips.length * 100));
      // 单段转码长度与原片不同，按编码器输出的微秒时钟计算该段进度。
      /** 读取 FFmpeg 进度事件中的数值时钟，更新整批百分比，无返回值或异常。 */
      function update({ time }: { time: number }): void {
        if (!Number.isFinite(time) || time < 0) return;
        const ratio = Math.min(0.99, time / 1000000 / (clip.end - clip.start));
        op.report(label, Math.floor((index + ratio) / clips.length * 100));
      }
      engine.on("progress", update);
      const started = performance.now();
      let result: Result;
      try {
        const blob = new Blob([await cut(engine, clip)], { type: "video/mp4" });
        const duration = await durationOf(blob);
        if (Math.abs(duration - (clip.end - clip.start)) > 0.7) throw new Error("成片时长超出选段容差。");
        result = { clip, blob, duration };
      } catch (error) {
        op.signal.throwIfAborted();
        result = { clip, error: problem(error) };
      } finally { engine.off("progress", update); }
      elapsed += performance.now() - started;
      op.signal.throwIfAborted();
      results.push(result);
      received(result);
    }
    op.metrics.cut_ms = Math.round(elapsed);
    return results;
  }
  return mounted(op, run);
}

/** 将 Job 来源与 Result 数组的成功项按顺序写入 ZIP，返回 Blob 承诺，空包、写入失败或超限抛异常。 */
export async function archive(job: Job, results: Result[]): Promise<Blob> {
  const parts: Blob[] = [];
  let size = 0;
  let ended = false;
  const entries = [];
  /** 接收编码错误、字节块和结束标志，无返回值，压缩失败或超过 ZIP32 限额抛异常。 */
  function append(error: Error | null, data: Uint8Array, final: boolean): void {
    if (error) throw new Error("无法生成压缩包。");
    size += data.byteLength;
    if (size >= 0xffffffff) throw new Error("已达到 ZIP 容量上限，请分批导出。");
    parts.push(new Blob([data as Uint8Array<ArrayBuffer>]));
    ended = final;
  }
  const zip = new Zip(append);
  /** 按字符串文件名和 Uint8Array 内容写入单个条目，无返回值，压缩包写入错误直接抛出。 */
  function add(name: string, data: Uint8Array): void {
    const entry = new ZipPassThrough(name);
    zip.add(entry);
    entry.push(data, true);
  }
  for (const [index, result] of results.entries()) {
    if ("error" in result) continue;
    const { clip, blob, duration } = result;
    const name = String(index + 1).padStart(2, "0") + "-" + fileStem(clip.title) + ".mp4";
    // MP4 已压缩，逐段原样写入并交由 Blob 存储管理，避免同时展开所有视频。
    add(name, new Uint8Array(await blob.arrayBuffer()));
    entries.push({ file: name, duration, ...clip });
  }
  if (!entries.length) throw new Error("没有可导出的成片。");
  add("manifest.json", strToU8(JSON.stringify({ job_id: job.id, product_id: job.product_id, clips: entries }, null, 2)));
  zip.end();
  if (!ended) throw new Error("写入 ZIP 未完成，请重试。");
  return new Blob(parts, { type: "application/zip" });
}
