import { useEffect, useRef } from "react";
import { useDesign, type EffectId } from "../design";
import { CANVAS_FX, fxColors } from "../effects";

/** 一块特效画面：整窗背景和设计库里的预览卡共用。active=false 时只留静止的 CSS 底纹。 */
export function FxSurface({ effect, intensity, theme, active = true, follow = false, still = false }: {
  effect: EffectId;
  intensity: number;
  /** 配色键（主题 + 自定义强调色）：变了就用新颜色重画 */
  theme: string;
  active?: boolean;
  /** 只画一帧静止画面 */
  still?: boolean;
  /** 点阵网格跟着鼠标亮起（只给整窗背景用） */
  follow?: boolean;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const isCanvas = effect in CANVAS_FX;

  useEffect(() => {
    if (!isCanvas || !active || !canvas.current) return;
    return CANVAS_FX[effect](canvas.current, { ...fxColors(), intensity, still });
  }, [effect, intensity, theme, active, isCanvas, still]);

  useEffect(() => {
    if (!follow || effect !== "grid") return;
    let raf = 0;
    const move = (e: PointerEvent) => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        box.current?.style.setProperty("--gx", `${e.clientX}px`);
        box.current?.style.setProperty("--gy", `${e.clientY}px`);
      });
    };
    window.addEventListener("pointermove", move);
    return () => {
      window.removeEventListener("pointermove", move);
      cancelAnimationFrame(raf);
    };
  }, [follow, effect]);

  return (
    <div ref={box} className="absolute inset-0 overflow-hidden" style={{ ["--fx" as string]: String(intensity) }}>
      {effect === "grid" && <div className="fx-grid absolute inset-0" />}
      {effect === "scan" && <div className="fx-scan absolute inset-0" />}
      {effect === "aurora" && (
        <div className={`fx-aurora absolute inset-0 ${active && !still ? "" : "fx-paused"}`}>
          <i />
          <i />
          <i />
        </div>
      )}
      {isCanvas && <canvas ref={canvas} className="absolute inset-0 size-full" style={{ opacity: 0.35 + intensity * 0.5 }} />}
    </div>
  );
}

/** 整个窗口的背景层：本地背景图 + 特效，放在所有内容下面，不接收鼠标 */
export function Backdrop() {
  const d = useDesign();
  return (
    <div aria-hidden className="pointer-events-none fixed inset-0 -z-10">
      {d.bgImage && (
        <>
          <div
            className="absolute -inset-6 bg-cover bg-center"
            style={{ backgroundImage: `url(${d.bgImage})`, filter: d.bgBlur ? `blur(${d.bgBlur}px)` : undefined }}
          />
          <div className="absolute inset-0" style={{ background: `color-mix(in srgb, var(--color-canvas) ${Math.round(d.bgDim * 100)}%, transparent)` }} />
        </>
      )}
      <FxSurface effect={d.effect} intensity={d.intensity} theme={`${d.theme}${d.accent ?? ""}`} still={d.motion !== "full"} follow />
    </div>
  );
}
