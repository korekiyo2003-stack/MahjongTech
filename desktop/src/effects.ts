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
const KANA = "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン".split("");
const WORDS = ["立直", "一発", "自摸", "栄和", "平和", "断幺", "宝牌", "聴牌", "向聴", "riichi", "tsumo", "dora", "mortal", "0x7878", "8790"];

function rain(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const size = 15;
    const cols = Math.ceil(w / (size * 1.25));
    const drops = Array.from({ length: cols }, () => ({
      y: rand(-h, 0),
      v: rand(40, 120),
      word: "" as string,
      wi: 0,
      on: Math.random() < 0.35 + o.intensity * 0.5,
    }));
    return (ctx, _w, _h, _t, dt) => {
      ctx.globalCompositeOperation = "destination-out";
      ctx.fillStyle = "rgba(0,0,0,0.085)";
      ctx.fillRect(0, 0, w, h);
      ctx.globalCompositeOperation = "source-over";
      ctx.font = `${size}px "Cascadia Mono", "Yu Gothic UI", "Microsoft YaHei UI", monospace`;
      ctx.textAlign = "center";
      drops.forEach((d, i) => {
        if (!d.on) return;
        const prev = Math.floor(d.y / size);
        d.y += d.v * dt;
        if (Math.floor(d.y / size) === prev) return;
        let ch: string;
        if (d.word) {
          ch = d.word[d.wi++] ?? "";
          if (d.wi >= d.word.length) d.word = "";
        } else if (Math.random() < 0.02) {
          d.word = WORDS[(Math.random() * WORDS.length) | 0];
          d.wi = 0;
          ch = d.word[d.wi++];
        } else {
          ch = Math.random() < 0.2 ? String((Math.random() * 2) | 0) : KANA[(Math.random() * KANA.length) | 0];
        }
        const x = i * size * 1.25 + size / 2;
        ctx.fillStyle = rgba(o.accent, 0.95);
        ctx.shadowColor = rgba(o.accent, 0.8);
        ctx.shadowBlur = 8;
        ctx.fillText(ch, x, d.y);
        ctx.shadowBlur = 0;
        if (d.y > h + size * 4) {
          d.y = rand(-h * 0.5, 0);
          d.v = rand(40, 120);
          d.on = Math.random() < 0.35 + o.intensity * 0.5;
        }
      });
    };
  }, o.still);
}

// ---------------------------------------------------------------- 樱花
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
function led(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const gap = 14;
    const cols = Math.ceil(w / gap) + 1;
    const rows = Math.ceil(h / gap) + 1;
    const grid: number[][] = Array.from({ length: cols }, () => Array(rows).fill(0));
    const density = 0.18 + o.intensity * 0.25;
    const column = () => {
      const c = Array(rows).fill(0);
      // 一条条“数据带”：有的行段亮成串，像在滚动的比特流
      for (let r = 0; r < rows; r++) if ((r >> 3) % 2 === 0 && Math.random() < density) c[r] = 1;
      return c;
    };
    let shift = 0;
    return (ctx, _w, _h, _t, dt) => {
      shift += dt * 9;
      while (shift >= 1) {
        shift -= 1;
        grid.shift();
        grid.push(column());
      }
      ctx.clearRect(0, 0, w, h);
      for (let x = 0; x < cols; x++) {
        const px = x * gap - shift * gap;
        for (let y = 0; y < rows; y++) {
          const on = grid[x][y];
          ctx.fillStyle = on ? rgba(o.accent, 0.75) : rgba(o.ink, 0.05);
          ctx.beginPath();
          ctx.arc(px, y * gap, on ? 2.1 : 1.3, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    };
  }, o.still);
}

// ---------------------------------------------------------------- 粒子网络（指针斥力）
function particles(canvas: HTMLCanvasElement, o: FxOpts) {
  const m = { x: -1e4, y: -1e4 };
  const move = (e: PointerEvent) => {
    const r = canvas.getBoundingClientRect();
    m.x = e.clientX - r.left;
    m.y = e.clientY - r.top;
  };
  const away = () => {
    m.x = m.y = -1e4;
  };
  window.addEventListener("pointermove", move);
  document.documentElement.addEventListener("pointerleave", away);
  const stop = loop(
    canvas,
    (w, h) => {
      const n = Math.round(Math.min(150, ((w * h) / 12000) * (0.5 + o.intensity)));
      const ps = Array.from({ length: n }, () => ({ x: rand(0, w), y: rand(0, h), vx: rand(-14, 14), vy: rand(-14, 14) }));
      const R = Math.min(120, Math.max(60, Math.sqrt(w * h) / 9));
      return (ctx, _w, _h, _t, dt) => {
        ctx.clearRect(0, 0, w, h);
        for (const p of ps) {
          const dx = p.x - m.x;
          const dy = p.y - m.y;
          const d = Math.hypot(dx, dy);
          if (d < 150 && d > 0.5) {
            const f = (1 - d / 150) * 420 * dt;
            p.vx += (dx / d) * f;
            p.vy += (dy / d) * f;
          }
          p.vx *= 0.97;
          p.vy *= 0.97;
          const sp = Math.hypot(p.vx, p.vy);
          if (sp < 8) {
            p.vx += rand(-3, 3);
            p.vy += rand(-3, 3);
          } else if (sp > 120) {
            p.vx *= 120 / sp;
            p.vy *= 120 / sp;
          }
          p.x += p.vx * dt;
          p.y += p.vy * dt;
          if (p.x < 0 || p.x > w) p.vx *= -1;
          if (p.y < 0 || p.y > h) p.vy *= -1;
          p.x = Math.max(0, Math.min(w, p.x));
          p.y = Math.max(0, Math.min(h, p.y));
        }
        ctx.lineWidth = 1;
        for (let i = 0; i < ps.length; i++) {
          const a = ps[i];
          for (let j = i + 1; j < ps.length; j++) {
            const b = ps[j];
            const d = Math.hypot(a.x - b.x, a.y - b.y);
            if (d < R) {
              ctx.strokeStyle = rgba(o.accent, (1 - d / R) * 0.45);
              ctx.beginPath();
              ctx.moveTo(a.x, a.y);
              ctx.lineTo(b.x, b.y);
              ctx.stroke();
            }
          }
          const dm = Math.hypot(a.x - m.x, a.y - m.y);
          if (dm < 190) {
            ctx.strokeStyle = rgba(o.accent2, (1 - dm / 190) * 0.6);
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(m.x, m.y);
            ctx.stroke();
          }
        }
        for (const p of ps) {
          ctx.fillStyle = rgba(o.ink, 0.7);
          ctx.beginPath();
          ctx.arc(p.x, p.y, 1.7, 0, Math.PI * 2);
          ctx.fill();
        }
      };
    },
    o.still,
  );
  return () => {
    stop();
    window.removeEventListener("pointermove", move);
    document.documentElement.removeEventListener("pointerleave", away);
  };
}

// ---------------------------------------------------------------- 萤火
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
function scope(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const cx = w / 2;
    const cy = h / 2;
    const R = Math.min(w, h) * 0.32;
    const div = Math.max(40, Math.round(Math.min(w, h) / 8));
    let first = true;
    return (ctx, _w, _h, t) => {
      // 余辉：不清屏，用 destination-out 慢慢擦掉上一帧
      ctx.globalCompositeOperation = "destination-out";
      ctx.fillStyle = first ? "rgba(0,0,0,1)" : "rgba(0,0,0,0.22)";
      first = false;
      ctx.fillRect(0, 0, w, h);
      ctx.globalCompositeOperation = "source-over";
      ctx.strokeStyle = rgba(o.ink, 0.035);
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = cx % div; x < w; x += div) {
        ctx.moveTo(x, 0);
        ctx.lineTo(x, h);
      }
      for (let y = cy % div; y < h; y += div) {
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
      }
      ctx.stroke();
      // 通道 1：李萨如 3:2，相位缓慢漂移
      const ph = t * 0.35;
      ctx.strokeStyle = rgba(o.accent, 0.5 + o.intensity * 0.4);
      ctx.lineWidth = 1.6;
      ctx.shadowColor = o.accent;
      ctx.shadowBlur = 10;
      ctx.beginPath();
      for (let i = 0; i <= 360; i++) {
        const u = (i / 360) * Math.PI * 2;
        const x = cx + R * Math.sin(3 * u + ph);
        const y = cy + R * 0.8 * Math.sin(2 * u);
        if (i) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      }
      ctx.stroke();
      // 通道 2：横扫的合成波形
      ctx.strokeStyle = rgba(o.accent2, 0.35 + o.intensity * 0.3);
      ctx.shadowColor = o.accent2;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      const base = h * 0.84;
      for (let x = 0; x <= w; x += 3) {
        const k = x / w;
        const y = base + Math.sin(k * 22 - t * 3) * 14 * Math.sin(k * Math.PI) + Math.sin(k * 61 + t * 5) * 4;
        if (x) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      }
      ctx.stroke();
      ctx.shadowBlur = 0;
    };
  }, o.still);
}

// ---------------------------------------------------------------- 雷达扫描
function radar(canvas: HTMLCanvasElement, o: FxOpts) {
  return loop(canvas, (w, h) => {
    const cx = w * 0.5;
    const cy = h * 0.55;
    const R = Math.hypot(w, h) * 0.55;
    const ring = Math.max(70, Math.min(w, h) / 6);
    const n = Math.round(10 + o.intensity * 22);
    const blips = Array.from({ length: n }, () => ({ a: rand(0, Math.PI * 2), r: rand(ring * 0.6, R * 0.9), lit: 0 }));
    let ang = 0;
    return (ctx, _w, _h, _t, dt) => {
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = rgba(o.accent, 0.1);
      ctx.lineWidth = 1;
      for (let r = ring; r < R; r += ring) {
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.moveTo(cx - R, cy);
      ctx.lineTo(cx + R, cy);
      ctx.moveTo(cx, cy - R);
      ctx.lineTo(cx, cy + R);
      ctx.stroke();
      const prev = ang;
      ang = (ang + dt * 0.9) % (Math.PI * 2);
      const sweep = 0.9;
      const g = ctx.createConicGradient(ang - sweep, cx, cy);
      g.addColorStop(0, rgba(o.accent, 0));
      g.addColorStop(sweep / (Math.PI * 2), rgba(o.accent, 0.16 + o.intensity * 0.12));
      g.addColorStop(sweep / (Math.PI * 2) + 0.001, rgba(o.accent, 0));
      g.addColorStop(1, rgba(o.accent, 0));
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, R, ang - sweep, ang);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = rgba(o.accent, 0.5);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(cx + Math.cos(ang) * R, cy + Math.sin(ang) * R);
      ctx.stroke();
      for (const b of blips) {
        const passed = prev <= ang ? b.a > prev && b.a <= ang : b.a > prev || b.a <= ang;
        if (passed) b.lit = 1;
        b.lit = Math.max(0, b.lit - dt * 0.45);
        if (b.lit <= 0) {
          if (Math.random() < 0.002) b.a = rand(0, Math.PI * 2);
          continue;
        }
        const x = cx + Math.cos(b.a) * b.r;
        const y = cy + Math.sin(b.a) * b.r;
        const gg = ctx.createRadialGradient(x, y, 0, x, y, 9);
        gg.addColorStop(0, rgba(o.accent2, b.lit));
        gg.addColorStop(1, rgba(o.accent2, 0));
        ctx.fillStyle = gg;
        ctx.fillRect(x - 9, y - 9, 18, 18);
      }
    };
  }, o.still);
}

export const CANVAS_FX: Record<string, (c: HTMLCanvasElement, o: FxOpts) => () => void> = {
  rain, sakura, stars, led, particles, fireflies, scope, radar,
};

export function fxColors(): Omit<FxOpts, "intensity"> {
  const s = getComputedStyle(document.documentElement);
  const v = (k: string, d: string) => s.getPropertyValue(k).trim() || d;
  return { accent: v("--color-accent", "#6366f1"), accent2: v("--color-accent-2", "#38bdf8"), ink: v("--color-ink", "#e2e4ee") };
}
