'use strict';

/**
 * Compute right-docked 480x900 overlay bounds inside primary workArea without obstructing left/center game window.
 * @param {{x:number,y:number,width:number,height:number}} workArea
 * @param {{x:number,y:number,width:number,height:number}|null|undefined} gameRect
 * @param {number} [targetWidth=480]
 * @param {number} [targetHeight=900]
 * @param {number} [margin=12]
 */
function computeRightDockBounds(workArea, gameRect = null, targetWidth = 480, targetHeight = 900, margin = 12) {
  const waX = Number(workArea.x || 0);
  const waY = Number(workArea.y || 0);
  const waW = Math.max(480, Number(workArea.width || 1920));
  const waH = Math.max(540, Number(workArea.height || 1080));

  const width = Math.min(targetWidth, Math.max(360, waW - margin * 2));
  const height = Math.min(targetHeight, Math.max(520, waH - margin * 2));
  const rightX = waX + waW - width - margin;

  let x = rightX;
  if (gameRect && Number.isFinite(gameRect.x) && Number.isFinite(gameRect.width)) {
    const gameRight = Number(gameRect.x) + Number(gameRect.width);
    const spaceRight = waX + waW - gameRight;
    if (spaceRight >= width + margin * 2) {
      x = Math.min(rightX, Math.max(gameRight + margin, rightX));
    }
  }

  const y = waY + Math.max(margin, Math.round((waH - height) / 2));
  return { x: Math.round(x), y: Math.round(y), width: Math.round(width), height: Math.round(height) };
}

/**
 * Compute multi-window bounds for 1-HUD / 2-HUD / 3-HUD modular layouts inside workArea.
 * @param {{x:number,y:number,width:number,height:number}} workArea
 * @param {'all'|'risk'|'decision'|'table'} pane
 * @param {number} layout 1 | 2 | 3
 */
function computeMultiPaneBounds(workArea, pane = 'all', layout = 1) {
  const waX = Number(workArea.x || 0);
  const waY = Number(workArea.y || 0);
  const waW = Math.max(640, Number(workArea.width || 1920));
  const waH = Math.max(600, Number(workArea.height || 1080));
  const margin = 12;

  if (layout === 2) {
    if (pane === 'risk') {
      const w = Math.min(350, Math.max(300, Math.round(waW * 0.24)));
      const h = Math.min(790, Math.max(520, waH - margin * 2));
      return {
        x: Math.round(waX + margin),
        y: Math.round(waY + Math.max(margin, (waH - h) / 2)),
        width: w,
        height: h,
      };
    }
    const w = Math.min(410, Math.max(330, Math.round(waW * 0.28)));
    const h = Math.min(860, Math.max(540, waH - margin * 2));
    return {
      x: Math.round(waX + waW - w - margin),
      y: Math.round(waY + Math.max(margin, (waH - h) / 2)),
      width: w,
      height: h,
    };
  }

  if (layout === 3) {
    if (pane === 'table') {
      const w = Math.min(560, Math.max(400, waW - 760));
      const h = 216;
      return {
        x: Math.round(waX + (waW - w) / 2),
        y: Math.round(waY + margin),
        width: w,
        height: h,
      };
    }
    if (pane === 'risk') {
      const w = Math.min(335, Math.max(290, Math.round(waW * 0.22)));
      const h = Math.min(720, Math.max(480, waH - margin * 2));
      return {
        x: Math.round(waX + margin),
        y: Math.round(waY + Math.max(margin, (waH - h) / 2)),
        width: w,
        height: h,
      };
    }
    const w = Math.min(395, Math.max(320, Math.round(waW * 0.26)));
    const h = Math.min(780, Math.max(520, waH - margin * 2));
    return {
      x: Math.round(waX + waW - w - margin),
      y: Math.round(waY + Math.max(margin, (waH - h) / 2)),
      width: w,
      height: h,
    };
  }

  return computeRightDockBounds(workArea, null, 480, 900, margin);
}

module.exports = { computeRightDockBounds, computeMultiPaneBounds };
