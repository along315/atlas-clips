import { useEffect, useImperativeHandle, useRef, useState, type ChangeEvent, type Ref } from "react";
import { AudioLines, FileVideo, Maximize, Pause, Play, SkipBack, SkipForward, Volume2, VolumeX } from "lucide-react";
import { problem, timecode, type Clip, type Job } from "./clipModel";
import { useMediaURL } from "./ClipDelivery";

/** 播放器对候选列表和转写面板公开的时间控制，时间单位为秒。 */
export interface Transport {
  seek: (second: number, stop?: number, play?: boolean) => void;
  pause: () => void;
  current: () => number;
}

/** 传入受控候选和原片，波形取自同一任务。 */
interface PlayerProps {
  ref: Ref<Transport>;
  job: Job;
  file?: File;
  clips: Clip[];
  active?: Clip;
  activate: (clip: Clip) => void;
  reconnect: () => void;
  checking: boolean;
}

/** 渲染 PlayerProps 指定的视频、波形和候选区间，返回 JSX，媒体播放异常可见且不影响回看分析结果。 */
export function ClipPlayer({ ref, job, file, clips, active, activate, reconnect, checking }: PlayerProps) {
  const video = useRef<HTMLVideoElement>(null);
  const stopAt = useRef<number | undefined>(undefined);
  const [time, setTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState("");
  const [speed, setSpeed] = useState(1);
  const [failed, setFailed] = useState(false);
  const localURL = useMediaURL(file);
  const src = localURL || (job.sample ? "/api/sample" : undefined);
  const duration = job.duration || 1;
  const ready = Boolean(src && !failed);
  /** 清除上个文件的解码错误，无参数、返回值或异常。 */
  function reset(): void { setError(""); setFailed(false); setPlaying(false); setTime(0); stopAt.current = undefined; }
  useEffect(reset, [src]);
  /** 获取原片当前绝对秒数，无参数，返回 number，无异常。 */
  function current(): number { return video.current?.currentTime ?? time; }
  /** 暂停原片，无参数、返回值或异常。 */
  function pause(): void { video.current?.pause(); }
  /** 无参数开始播放，返回 Promise<void>，浏览器禁止播放时就地反馈。 */
  async function play(): Promise<void> {
    try { await video.current?.play(); }
    catch (reason) {
      if (!(reason instanceof DOMException && reason.name === "AbortError")) setError("无法播放，请检查浏览器支持的编码或重新关联原片。");
    }
  }
  /** 以数值秒定位，stop 为可选停止秒数，autoplay 为是否播放。无返回值，浏览器寻址异常在界面显示。 */
  function seek(second: number, stop?: number, autoplay = false): void {
    const at = Math.max(0, Math.min(second, duration));
    stopAt.current = stop;
    setTime(at);
    const media = video.current;
    if (!media) return;
    try {
      media.currentTime = at;
      if (autoplay) void play();
      else if (stop !== undefined) media.pause();
    } catch (error) { setError(problem(error)); }
  }
  /** 提供时间控制方法，无参数，返回 Transport，无异常。 */
  function transport(): Transport { return { seek, pause, current }; }
  useImperativeHandle(ref, transport);
  /** 同步时码并在选段尾部暂停，无参数、返回值或异常。 */
  function tick(): void {
    const now = current();
    const end = stopAt.current;
    if (end !== undefined && now >= end) {
      pause();
      stopAt.current = undefined;
      if (video.current) video.current.currentTime = end;
      setTime(end);
    } else setTime(now);
  }
  /** 播放中使用帧检查选段终点，避免仅依赖低频 timeupdate 播过边界。无参数，返回可选清理函数，无异常。 */
  function watch() {
    if (!playing) return;
    let frame = 0;
    /** 检查当前播放是否已越过终点，无参数、返回值或异常。 */
    function check(): void {
      if (stopAt.current !== undefined && current() >= stopAt.current) tick();
      frame = requestAnimationFrame(check);
    }
    frame = requestAnimationFrame(check);
    /** 释放帧监视器，无参数、返回值或异常。 */
    function clear(): void { cancelAnimationFrame(frame); }
    return clear;
  }
  useEffect(watch, [playing]);
  /** 切换连续播放和暂停，无参数、返回值或异常。 */
  function toggle(): void { if (playing) pause(); else void play(); }
  /** 按实际媒体状态显示播放，无参数、返回值或异常。 */
  function onPlay(): void { setPlaying(true); setError(""); }
  /** 按实际媒体状态显示暂停，无参数、返回值或异常。 */
  function onPause(): void { setPlaying(false); }
  /** 在媒体元数据就绪时保持用户选择的倍速，无参数、返回值或异常。 */
  function loaded(): void { if (video.current) video.current.playbackRate = speed; }
  /** 解码失败时留下重新关联入口，无参数、返回值或异常。 */
  function unavailable(): void { setFailed(true); setPlaying(false); setError(job.sample ? "合成示例无法播放。" : "原片无法播放，请重新关联受支持的视频。"); }
  /** 切换静音，无参数、返回值或异常。 */
  function mute(): void { setMuted(!muted); }
  /** 根据倍速框的 ChangeEvent 更新播放速度，无返回值或异常。 */
  function rate(event: ChangeEvent<HTMLSelectElement>): void {
    const value = Number(event.target.value);
    if (video.current) video.current.playbackRate = value;
    setSpeed(value);
  }
  /** 接收滑杆的 ChangeEvent 并换算成绝对秒，无返回值或异常。 */
  function scrub(event: ChangeEvent<HTMLInputElement>): void { seek(Number(event.target.value)); }
  /** 无参数退回五秒，无返回值或异常。 */
  function back(): void { seek(current() - 5); }
  /** 无参数前进五秒，无返回值或异常。 */
  function forward(): void { seek(current() + 5); }
  /** 请求原生全屏播放，无参数，返回 Promise<void>，不支持全屏时显示原因。 */
  async function fullscreen(): Promise<void> {
    try { await video.current?.requestFullscreen(); }
    catch { setError("当前浏览器不支持全屏播放。"); }
  }
  const bars = [];
  const segments = [];
  const ticks = [];
  for (const [index, value] of job.waveform.entries()) {
    const second = (index + 0.5) * duration / job.waveform.length;
    bars.push(<i key={index} className={active && second >= active.start && second < active.end ? "inside" : ""}
      style={{ height: Math.max(3, value * 100) + "%" }} />);
  }
  for (const [index, clip] of clips.entries()) {
    /** 在时间轴定位对应候选，无参数、返回值或异常。 */
    function select(): void { activate(clip); }
    segments.push(<button key={clip.id} className={"segment" + (clip.id === active?.id ? " active" : "")}
      style={{ left: 100 * clip.start / duration + "%", width: 100 * (clip.end - clip.start) / duration + "%" }}
      title={clip.title} aria-label={"定位 " + clip.title} onClick={select}>{String(index + 1).padStart(2, "0")}</button>);
  }
  for (let i = 0; i <= 4; i++) ticks.push(<span className="timecode" key={i}>{timecode(i * duration / 4)}</span>);
  return <section className="panel clip-monitor" aria-label="视频和时间轴">
    <div className="player">
      {ready ? <>
        <video ref={video} src={src} playsInline muted={muted} preload="auto" aria-label="原片"
          onLoadedMetadata={loaded} onTimeUpdate={tick} onPlay={onPlay} onPause={onPause} onError={unavailable} />
        <button className="clip-screen" onClick={toggle} aria-label={playing ? "暂停原片" : "播放原片"}>
          {!playing && <span><Play fill="currentColor" size={22} /></span>}
        </button>
      </> : <div className="clip-missing">
        <FileVideo size={34} />
        {job.sample ? <button onClick={reset}>重新载入示例</button> : <>
          <strong>重新关联本地原片</strong>
          <span>分析结果已保留，原片仅在本机打开。</span>
          <button onClick={reconnect} disabled={checking}>{checking ? "核对中" : "选择原片"}</button>
        </>}
      </div>}
    </div>
    <div className="clip-transport">
      <button className="icon-btn" onClick={back} aria-label="后退五秒" disabled={!ready}><SkipBack /></button>
      <button className="clip-play" onClick={toggle} aria-label={playing ? "暂停" : "播放"} disabled={!ready}>
        {playing ? <Pause fill="currentColor" /> : <Play fill="currentColor" />}</button>
      <button className="icon-btn" onClick={forward} aria-label="前进五秒" disabled={!ready}><SkipForward /></button>
      <span className="timecode"><b>{timecode(time)}</b> / {timecode(duration)}</span>
      <select aria-label="播放速度" onChange={rate} value={speed} disabled={!ready}>
        <option value="0.5">0.5×</option><option value="1">1.0×</option><option value="1.5">1.5×</option><option value="2">2.0×</option>
      </select>
      <button className="icon-btn" onClick={mute} aria-label={muted ? "开启声音" : "静音"} disabled={!ready}>{muted ? <VolumeX /> : <Volume2 />}</button>
      {document.fullscreenEnabled && <button className="icon-btn" onClick={fullscreen} aria-label="全屏" disabled={!ready}><Maximize /></button>}
    </div>
    {error && <div className="notice danger" role="alert">{error}</div>}
    <div className="clip-track">
      <div className="between"><h3><AudioLines size={17} /> 音频时间轴</h3>
        {active && <span className="timecode">{timecode(active.start, true)} – {timecode(active.end, true)}</span>}</div>
      <div className="clip-scale">{ticks}</div>
      <div className="clip-axis">
        <div className="waveform" aria-hidden="true">{bars}</div>
        <input aria-label="原片时间轴" type="range" min="0" max={duration} step="0.01" value={time}
          aria-valuetext={timecode(time, true)} onChange={scrub} />
        <div className="scrubber">{segments}</div>
        <i className="clip-needle" style={{ left: 100 * Math.min(time / duration, 1) + "%" }} />
      </div>
    </div>
  </section>;
}
