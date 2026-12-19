import React from 'react';
import {AbsoluteFill, OffthreadVideo, Img, Sequence, staticFile, useCurrentFrame, interpolate, Easing} from 'remotion';
import data from './data.json';

const F = data.facts;
const FPS = data.fps;
const C = {bg: '#0b0e13', ink: '#eef2f7', dim: '#9aa6b5', ok: '#34d399', bad: '#f87171', warn: '#fbbf24', acc: '#7dd3fc'};
const font = 'Inter, "Helvetica Neue", Arial, sans-serif';
const mono = '"JetBrains Mono", "DejaVu Sans Mono", monospace';

type Box = {x: number; y: number; width: number; height: number} | null;
const TITLES: Record<string, string> = {
  hook: 'The problem', company: '1 · A virtual company', work: '2 · Agents work over MCP', false: '3 · The false success',
  cause: '4 · Find the cause', travel: '5 · Time travel', recover: '6 · Selective recovery', proof: '7 · Proof', close: '',
};
// on-screen callouts: every figure comes from the recorded run's evidence (src/data.json)
// on-screen callouts only where the studio does not already show the figure; every value comes from the recorded run (src/data.json)
const CALLOUT: Record<string, {label: string; lines: [string, string][]; pos: React.CSSProperties; win: [number, number]}> = {
  company: {label: 'Reproducible scenario · real MCP calls', pos: {left: 60, top: 430}, win: [0.8, 8.0],
    lines: [['Company', 'Meridian Industries'], ['Opening budget', F.opening], ['Agents', 'Atlas · Scout · Forge · Ledger'], ['Agent protocol', 'MCP · localhost']]},
  cause: {label: 'Root cause', pos: {right: 36, top: 30}, win: [0.8, 14.0],
    lines: [['Missing supplier', F.missing_name ?? ''], ['Expected vendor', F.missing_vendor ?? ''], ['Left untouched', F.untouched.join(', ')]]},
};

const sentences = (t: string) => t.match(/[^.!?]+[.!?]+/g)?.map((s) => s.trim()) ?? [t];
// caption cues: sentences spread over the narration clip by character count (the same cues go into captions.srt)
export const cues = (s: (typeof data.scenes)[number]) => {
  const parts = sentences(s.text);
  const total = parts.reduce((a, p) => a + p.length, 0);
  let t = 0.3;
  return parts.map((p) => {
    const d = (p.length / total) * s.audio;
    const c = {from: t, to: t + d, text: p};
    t += d;
    return c;
  });
};

const Footage: React.FC<{s: (typeof data.scenes)[number]; t: number}> = ({s, t}) => {
  // zoom gently toward each click inside the scene, keeping the clicked control on screen
  const clicks = Object.entries(data.marks).filter(([, m]) => m.box && m.t !== null && m.t >= s.start - 0.5 && m.t <= s.start + s.dur)
    .map(([name, m]) => ({name, at: (m.t as number) - s.start, box: m.box as NonNullable<Box>}));
  let scale = 1, ox = 960, oy = 540;
  for (const c of clicks) {
    if (c.box.width > 700) continue;
    const k = interpolate(t, [c.at - 1.4, c.at - 0.2, c.at + 1.2, c.at + 2.4], [0, 1, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp', easing: Easing.inOut(Easing.cubic)});
    if (k > 0) { scale = 1 + 0.1 * k; ox = c.box.x + c.box.width / 2; oy = c.box.y + c.box.height / 2; }
  }
  let acc = 0;
  return (
    <AbsoluteFill style={{transform: `scale(${scale})`, transformOrigin: `${ox}px ${oy}px`}}>
      {s.pieces.map((p, i) => {
        const from = Math.round(acc * FPS), len = Math.round(p.dur * FPS);
        acc += p.dur;
        const rate = (p.to - p.from) / p.dur;
        return (
          <Sequence key={i} from={from} durationInFrames={len} layout="none">
            <AbsoluteFill>
              <OffthreadVideo src={staticFile('studio.mp4')} trimBefore={Math.round(p.from * FPS)}
                playbackRate={rate} muted style={{width: 1920, height: 1080}} />
            </AbsoluteFill>
          </Sequence>
        );
      })}
      {clicks.map((c) => {
        const k = interpolate(t, [c.at - 0.5, c.at - 0.05, c.at + 0.3], [0, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
        if (k <= 0) return null;
        const pad = 8 + (1 - k) * 18;
        return <div key={c.name} style={{position: 'absolute', left: c.box.x - pad, top: c.box.y - pad, width: c.box.width + pad * 2,
          height: c.box.height + pad * 2, border: `3px solid ${C.acc}`, borderRadius: 12, opacity: k, boxShadow: `0 0 30px ${C.acc}88`}} />;
      })}
    </AbsoluteFill>
  );
};

const Caption: React.FC<{s: (typeof data.scenes)[number]; t: number}> = ({s, t}) => {
  const c = cues(s).find((q) => t >= q.from && t < q.to + 0.25);
  if (!c) return null;
  const o = interpolate(t, [c.from, c.from + 0.15], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <div style={{position: 'absolute', left: 0, right: 0, bottom: 46, display: 'flex', justifyContent: 'center', opacity: o}}>
      <div style={{maxWidth: 1400, background: 'rgba(6,8,12,0.86)', color: C.ink, fontFamily: font, fontSize: 36, lineHeight: 1.32,
        padding: '14px 28px', borderRadius: 14, textAlign: 'center', border: '1px solid rgba(255,255,255,0.08)'}}>{c.text}</div>
    </div>
  );
};

const Chip: React.FC<{title: string; t: number}> = ({title, t}) => {
  if (!title) return null;
  const o = interpolate(t, [0, 0.4], [0, 1], {extrapolateRight: 'clamp'});
  return <div style={{position: 'absolute', left: '50%', top: 8, transform: 'translateX(-50%)', opacity: o, fontFamily: font, fontSize: 22, fontWeight: 600, color: C.ink,
    background: 'rgba(6,8,12,0.82)', padding: '7px 18px', borderRadius: 999, border: `1px solid ${C.acc}55`, letterSpacing: 0.3}}>{title}</div>;
};

const Callout: React.FC<{name: string; t: number; dur: number}> = ({name, t}) => {
  const c = CALLOUT[name];
  if (!c) return null;
  const [a, b] = c.win;
  const o = interpolate(t, [a, a + 0.5, b - 0.5, b], [0, 1, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const y = interpolate(o, [0, 1], [-12, 0]);
  const bad = name === 'cause';
  return (
    <div style={{position: 'absolute', ...c.pos, transform: `translateY(${y}px)`, opacity: o, width: 520, fontFamily: font, color: C.ink,
      background: 'rgba(8,10,15,0.97)', boxShadow: '0 12px 40px rgba(0,0,0,0.55)', borderRadius: 16, padding: '16px 20px', border: `1px solid ${bad ? C.bad : C.acc}66`}}>
      <div style={{fontSize: 17, color: bad ? C.bad : C.acc, textTransform: 'uppercase', letterSpacing: 1.2, marginBottom: 8}}>{c.label}</div>
      {c.lines.map(([k, v]) => (
        <div key={k} style={{display: 'flex', justifyContent: 'space-between', fontSize: 22, padding: '4px 0', gap: 16}}>
          <span style={{color: C.dim}}>{k}</span><span style={{fontFamily: mono, fontWeight: 700, textAlign: 'right'}}>{v}</span>
        </div>
      ))}
    </div>
  );
};

const Hook: React.FC<{t: number}> = ({t}) => {
  const a = (d: number) => interpolate(t, [d, d + 0.5], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const row = (d: number, color: string, mark: string, text: string) => (
    <div style={{opacity: a(d), transform: `translateY(${(1 - a(d)) * 14}px)`, display: 'flex', gap: 22, alignItems: 'center', fontSize: 46, margin: '14px 0'}}>
      <span style={{color, fontFamily: mono, fontWeight: 700, width: 40}}>{mark}</span><span>{text}</span></div>
  );
  return (
    <AbsoluteFill style={{background: C.bg}}>
      <Img src={staticFile('stills/01_floor_idle.png')} style={{width: 1920, height: 1080, opacity: 0.16, filter: 'blur(3px)'}} />
      <AbsoluteFill style={{justifyContent: 'center', paddingLeft: 220, fontFamily: font, color: C.ink}}>
        {row(0.4, C.ok, '✓', `Every agent finished`)}
        {row(2.0, C.ok, '✓', `${F.failed_calls} failed tool calls`)}
        {row(3.9, C.bad, '✗', `The business outcome is wrong`)}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

const Close: React.FC<{t: number}> = ({t}) => {
  const a = (d: number) => interpolate(t, [d, d + 0.7], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill style={{background: C.bg, justifyContent: 'center', alignItems: 'center', fontFamily: font, color: C.ink, textAlign: 'center'}}>
      <div style={{opacity: a(0.1), fontSize: 120, fontWeight: 800, letterSpacing: 18}}>RELAY</div>
      <div style={{opacity: a(0.6), fontSize: 44, color: C.acc, marginTop: 10}}>Time Travel for AI Agents</div>
      <div style={{opacity: a(1.3), fontSize: 32, color: C.dim, marginTop: 40}}>Verify outcomes. Trace consequences. Recover selectively.</div>
      <div style={{opacity: a(2.0), fontSize: 20, color: C.dim, marginTop: 70, fontFamily: mono}}>
        Recorded from a real local run · {F.case_id} · reproducible scenario · sandboxed business systems</div>
    </AbsoluteFill>
  );
};

export const SceneBody: React.FC<{index: number; frame: number}> = ({index, frame}) => {
  const s = data.scenes[index];
  const t = frame / FPS;
  const fadeIn = index === 0 ? 1 : interpolate(t, [0, 0.35], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill style={{background: C.bg}}>
      <AbsoluteFill style={{opacity: fadeIn}}>
        {s.name === 'hook' ? <Hook t={t} /> : s.name === 'close' ? <Close t={t} /> : <Footage s={s} t={t} />}
        <Chip title={TITLES[s.name]} t={t} />
        <Callout name={s.name} t={t} dur={s.dur} />
        <Caption s={s} t={t} />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

export const Scene: React.FC<{index: number}> = ({index}) => <SceneBody index={index} frame={useCurrentFrame()} />;

export const Full: React.FC = () => (
  <>{data.scenes.map((s, i) => (
    <Sequence key={s.name} from={Math.round(s.start * FPS)} durationInFrames={Math.round(s.dur * FPS)}><Scene index={i} /></Sequence>
  ))}</>
);
