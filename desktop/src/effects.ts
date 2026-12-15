// 背景特效的画布引擎。代码雨、樱花、二进制 LED 的思路来自本机的「樱花背景」SakuraOverlay。
// 每个特效：run(canvas, opts) → stop()。30 fps，窗口隐藏时暂停，「减少动态效果」时只画一帧。

export interface FxOpts {
  accent: string;
  accent2: string;
  ink: string;
  intensity: number;
  /** 只画一帧静止画面（动态效果设为「减弱 / 关闭」时） */
  still?: boolean;
}

type Frame = (ctx: CanvasRenderingContext2D, w: number, h: number, t: number, dt: number) => void;

function loop(canvas: HTMLCanvasElement, setup: (w: number, h: number) => Frame, stillOpt = false): () => void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return () => {};
  const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  let w = 0;
  let h = 0;
  let frame: Frame = () => {};
  const resize = () => {
    w = canvas.clientWidth;
    h = canvas.clientHeight;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    frame = setup(w, h);
  };
  resize();
  const ro = new ResizeObserver(resize);
  ro.observe(canvas);

  const still = stillOpt || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let raf = 0;
  let last = performance.now();
  let acc = 0;
  const tick = (now: number) => {
    raf = requestAnimationFrame(tick);
    if (document.hidden) {
      last = now;
      return;
    }
    acc += now - last;
    const dt = Math.min(0.1, (now - last) / 1000);
    last = now;
    if (acc < 1000 / 30) return;
    acc = 0;
    frame(ctx, w, h, now / 1000, dt * 2);
  };
  if (still) {
    for (let i = 0; i < 90; i++) frame(ctx, w, h, i / 30, 1 / 30);
  } else {
    raf = requestAnimationFrame(tick);
  }
  return () => {
    cancelAnimationFrame(raf);
    ro.disconnect();
    ctx.clearRect(0, 0, w, h);
  };
}

const rand = (a: number, b: number) => a + Math.random() * (b - a);

function rgba(hex: string, a: number) {
  const n = parseInt(hex.replace("#", "").slice(0, 6), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

// ---------------------------------------------------------------- 代码雨
const PETAL = ["#ffb7c5", "#f9a8d4", "#f4a3b8", "#fbc4d4", "#f08fb0"];

function sakura(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const n = Math.round((w * h) / 26000 * (0.4 + o.intensity));
    const make = (top: boolean) => ({
      x: rand(-40, w),
      y: top ? rand(-60, -10) : rand(0, h),
      r: rand(5, 11),
      rot: rand(0, Math.PI * 2),
      vr: rand(-1.2, 1.2),
      flip: rand(0, Math.PI * 2),
      vf: rand(1, 3),
      vy: rand(18, 42),
      sway: rand(0, Math.PI * 2),
      c: PETAL[(Math.random() * PETAL.length) | 0],
    });
    const petals = Array.from({ length: n }, () => make(false));
    let gust = 0;
    let gustT = rand(4, 9);
    return (ctx, _w, _h, t, dt) => {
      ctx.clearRect(0, 0, w, h);
      gustT -= dt;
      if (gustT < 0) {
        gust = rand(40, 90);
        gustT = rand(6, 12);
      }
      gust *= 1 - dt * 0.6;
      const wind = 14 + Math.sin(t * 0.3) * 10 + gust;
      for (const p of petals) {
        p.y += p.vy * dt;
        p.x += (wind + Math.sin(t * 1.3 + p.sway) * 16) * dt;
        p.rot += p.vr * dt;
        p.flip += p.vf * dt;
        if (p.y > h + 20 || p.x > w + 40) Object.assign(p, make(true), { x: rand(-w * 0.3, w) });
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.scale(1, 0.35 + Math.abs(Math.cos(p.flip)) * 0.65);
        const r = p.r;
        ctx.beginPath();
        ctx.moveTo(0, r);
        ctx.bezierCurveTo(r * 1.1, r * 0.4, r * 0.9, -r * 0.8, r * 0.18, -r);
        ctx.lineTo(0, -r * 0.72);
        ctx.lineTo(-r * 0.18, -r);
        ctx.bezierCurveTo(-r * 0.9, -r * 0.8, -r * 1.1, r * 0.4, 0, r);
        const g = ctx.createLinearGradient(0, r, 0, -r);
        g.addColorStop(0, rgba(p.c, 0.95));
        g.addColorStop(1, rgba(p.c, 0.6));
        ctx.fillStyle = g;
        ctx.globalAlpha = 0.55 + o.intensity * 0.4;
        ctx.fill();
        ctx.restore();
      }
      ctx.globalAlpha = 1;
    };
  }, o.still);
}

// ---------------------------------------------------------------- 星空
function stars(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const n = Math.round((w * h) / 5000 * (0.4 + o.intensity));
    const pts = Array.from({ length: n }, () => ({
      x: rand(0, w),
      y: rand(0, h),
      z: Math.random() ** 2,
      ph: rand(0, Math.PI * 2),
      c: Math.random() < 0.25 ? o.accent : Math.random() < 0.15 ? o.accent2 : o.ink,
    }));
    let shoot: { x: number; y: number; vx: number; vy: number; life: number } | null = null;
    let next = rand(3, 8);
    return (ctx, _w, _h, t, dt) => {
      ctx.clearRect(0, 0, w, h);
      for (const p of pts) {
        p.x -= (2 + p.z * 10) * dt;
        if (p.x < -2) p.x = w + 2;
        const a = (0.25 + p.z * 0.75) * (0.6 + 0.4 * Math.sin(t * (1 + p.z * 2) + p.ph));
        ctx.fillStyle = rgba(p.c, a);
        const s = 0.6 + p.z * 1.6;
        ctx.fillRect(p.x, p.y, s, s);
      }
      next -= dt;
      if (!shoot && next < 0) {
        shoot = { x: rand(w * 0.3, w), y: rand(0, h * 0.4), vx: -rand(380, 560), vy: rand(120, 220), life: 1 };
        next = rand(6, 14) / (0.5 + o.intensity);
      }
      if (shoot) {
        const s = shoot;
        s.x += s.vx * dt;
        s.y += s.vy * dt;
        s.life -= dt * 0.9;
        const g = ctx.createLinearGradient(s.x, s.y, s.x - s.vx * 0.18, s.y - s.vy * 0.18);
        g.addColorStop(0, rgba(o.accent2, Math.max(0, s.life)));
        g.addColorStop(1, rgba(o.accent2, 0));
        ctx.strokeStyle = g;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(s.x, s.y);
        ctx.lineTo(s.x - s.vx * 0.18, s.y - s.vy * 0.18);
        ctx.stroke();
        if (s.life <= 0) shoot = null;
      }
    };
  }, o.still);
}

// ---------------------------------------------------------------- 二进制 LED
function fireflies(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const n = Math.round(14 + ((w * h) / (1280 * 800)) * 46 * o.intensity);
    const pal = [o.accent, o.accent2, "#fde68a"];
    const fs = Array.from({ length: n }, () => ({
      x: rand(0, w),
      y: rand(0, h),
      vx: rand(-10, 10),
      vy: rand(-10, 10),
      ph: rand(0, Math.PI * 2),
      rate: rand(0.6, 1.6),
      r: rand(6, 16),
      c: pal[Math.floor(Math.random() * pal.length)],
    }));
    return (ctx, _w, _h, t, dt) => {
      ctx.clearRect(0, 0, w, h);
      ctx.globalCompositeOperation = "lighter";
      for (const f of fs) {
        f.vx += rand(-1, 1) * 40 * dt;
        f.vy += rand(-1, 1) * 40 * dt - 2 * dt;
        f.vx *= 0.96;
        f.vy *= 0.96;
        f.x = (f.x + f.vx * dt + w) % w;
        f.y = (f.y + f.vy * dt + h) % h;
        const a = Math.max(0, Math.sin(t * f.rate + f.ph)) ** 3;
        if (a < 0.02) continue;
        const g = ctx.createRadialGradient(f.x, f.y, 0, f.x, f.y, f.r);
        g.addColorStop(0, rgba(f.c, 0.9 * a));
        g.addColorStop(0.25, rgba(f.c, 0.35 * a));
        g.addColorStop(1, rgba(f.c, 0));
        ctx.fillStyle = g;
        ctx.fillRect(f.x - f.r, f.y - f.r, f.r * 2, f.r * 2);
      }
      ctx.globalCompositeOperation = "source-over";
    };
  }, o.still);
}

// ---------------------------------------------------------------- 示波器（李萨如 + 余辉）
export const CANVAS_FX: Record<string, (c: HTMLCanvasElement, o: FxOpts) => () => void> = {
  sakura, stars, fireflies,
};

export function fxColors(): Omit<FxOpts, "intensity"> {
  const s = getComputedStyle(document.documentElement);
  const v = (k: string, d: string) => s.getPropertyValue(k).trim() || d;
  return { accent: v("--color-accent", "#6366f1"), accent2: v("--color-accent-2", "#38bdf8"), ink: v("--color-ink", "#e2e4ee") };
}
