// HUD：同一份牌桌数据，按「HUD 皮肤库」选的形态、布局和配色来画。只用于已经打完的牌谱。
import { useHudSkin } from "../hud";
import { WINDS, type Meld, type Table } from "../table";
import type { ReviewDecision } from "../types";
import { Tile, actionText, pct, shantenText } from "./ReviewPage";

const REL = ["自己", "下家", "对家", "上家"];
const Back = () => <span className="mj-tile hud-back" />;

function Melds({ melds, seat }: { melds: Meld[]; seat: number }) {
  return (
    <>
      {melds.map((m, i) => (
        <span key={i} className="hud-meld" title={m.kind === "ankan" ? "暗杠" : `${REL[(m.from - seat + 4) % 4]}打出`}>
          {m.tiles.map((t, k) => (m.kind === "ankan" && (k === 0 || k === 3) ? <Back key={k} /> : <Tile key={k} t={t} />))}
        </span>
      ))}
    </>
  );
}

/** 复盘时在手牌上标出实际打的和模型首选 */
function marks(hand: string[], d: ReviewDecision | null) {
  const base = (t: string) => t.replace("r", "");
  const want = (a?: string) => (a?.startsWith("discard:") ? base(a.slice(8)) : null);
  // 同样的牌有几张时标最右边那张：摸切才会落在刚摸的牌上
  const a = hand.findLastIndex((t) => base(t) === want(d?.actual));
  const b = hand.findLastIndex((t) => base(t) === want(d?.best));
  return hand.map((_, i) => (i === a && i === b ? "both" : i === a ? "actual" : i === b ? "best" : undefined));
}

export function Hud({ table, seat, decision, names, ready }: {
  table: Table;
  seat: number;
  /** 当前这一步的复盘结果；这一步不用选，或者还没复盘时是 null */
  decision: ReviewDecision | null;
  names?: string[];
  /** 这份牌谱复盘过没有 */
  ready: boolean;
}) {
  const { prefs, attrs, style } = useHudSkin();
  const { show } = prefs;
  const slim = prefs.style === "minimal";
  const layout = slim ? 1 : prefs.layout;
  const view = [0, 1, 2, 3].map((k) => (seat + k) % 4);
  const wind = (s: number) => WINDS[(s - table.oya + 4) % 4];
  const me = table.seats[seat];
  const full = me.drawn ? [...me.hand, me.drawn] : me.hand;
  const mark = marks(full, decision);

  const head = (
    <div className="hud-card hud-head">
      <strong>{table.label}</strong>
      <span>{table.honba} 本场</span>
      <span>供托 {table.sticks}</span>
      <span>余 {table.left}</span>
      {show.dora && (
        <span className="hud-dora">
          宝牌指示
          {table.dora.map((t, i) => (
            <Tile key={i} t={t} />
          ))}
        </span>
      )}
      <span className="hud-now">
        {table.now.actor != null && `${REL[(table.now.actor - seat + 4) % 4]} `}
        {table.now.text}
      </span>
    </div>
  );

  const scores = show.scores && !slim && (
    <div className="hud-scores">
      {view.map((s, k) => (
        <div key={s} className="hud-card" data-me={k === 0 || undefined} data-turn={table.now.actor === s || undefined}>
          <span title={names?.[s]}>
            <b>{wind(s)}</b> {names?.[s] || REL[k]}
            {table.seats[s].riichi && <i>立直</i>}
          </span>
          <em>{table.scores[s].toLocaleString("en-US")}</em>
        </div>
      ))}
    </div>
  );

  const rivers = show.rivers && !slim && (
    <div className="hud-rivers">
      {view.map((s, k) => {
        const p = table.seats[s];
        return (
          <div key={s} className="hud-card">
            <p>
              {wind(s)} · {REL[k]}
            </p>
            <div className="hud-river">
              {p.river.map((r, i) => (
                <span
                  key={i}
                  data-quick={r.quick || undefined}
                  data-riichi={r.riichi || undefined}
                  data-taken={r.taken || undefined}
                  title={[r.quick ? "摸切" : "手切", r.riichi && "立直宣言牌", r.taken && "被鸣走"].filter(Boolean).join("，")}
                >
                  <Tile t={r.t} />
                </span>
              ))}
            </div>
            {k > 0 && (show.others || p.melds.length > 0) && (
              <div className="hud-other">
                {show.others && [...p.hand, ...(p.drawn ? [p.drawn] : [])].map((t, i) => (t === "?" ? <Back key={i} /> : <Tile key={i} t={t} />))}
                <Melds melds={p.melds} seat={s} />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );

  const hand = show.hand && (
    <div className="hud-card hud-hand">
      <div>
        {full.map((t, i) => (
          <span key={i} className={me.drawn && i === full.length - 1 ? "ml-2.5" : ""}>
            {t === "?" ? <Back /> : <Tile t={t} mark={mark[i]} />}
          </span>
        ))}
        {me.melds.length > 0 && (
          <span className="ml-auto flex gap-2">
            <Melds melds={me.melds} seat={seat} />
          </span>
        )}
      </div>
      {show.shanten && decision && (
        <p>
          向听：{shantenText(decision.shanten)}
          {decision.shanten_after_best != null && `，按首选打后 ${shantenText(decision.shanten_after_best)}`}
        </p>
      )}
    </div>
  );

  const side = (
    <>
      {show.advice && (
        <div className="hud-card hud-advice" data-match={decision?.match}>
          {decision ? (
            <>
              <div>
                <span>实际</span>
                <b>{actionText(decision.actual, decision.actual_label)}</b>
                <em>{pct(decision.actual_prob)}</em>
              </div>
              <div data-best>
                <span>模型首选</span>
                <b>{actionText(decision.best, decision.best_label)}</b>
                <em>{pct(decision.best_prob)}</em>
              </div>
            </>
          ) : (
            <p>{ready ? "这一步没有需要选择的地方。" : "开始复盘后，这里显示每一手的对照。"}</p>
          )}
        </div>
      )}
      {show.candidates && !slim && decision && (
        <ul className="hud-card hud-cands">
          {decision.top.map((t) => (
            <li key={t.action} data-best={t.action === decision.best || undefined} data-actual={t.action === decision.actual || undefined}>
              <span>{actionText(t.action, t.label)}</span>
              <i>
                <s style={{ width: `${Math.max(1, t.prob * 100)}%` }} />
              </i>
              <em>{pct(t.prob)}</em>
            </li>
          ))}
        </ul>
      )}
    </>
  );

  // 一栏：全部叠在一起；两栏：牌桌 | 手牌和对照；三栏：手牌在上，牌桌和对照在下
  const panes =
    layout === 1
      ? [[head, scores, rivers, hand, side]]
      : layout === 2
        ? [[head, scores, rivers], [hand, side]]
        : [[head, hand], [scores, rivers], [side]];
  return (
    <div className="hud-root" {...attrs} data-layout={layout} style={style} data-testid="hud">
      {panes.map((parts, i) => (
        <div key={`${layout}-${i}`} className="hud-shell">
          {parts.map((p, k) => (
            <div key={k} className="contents">
              {p}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
