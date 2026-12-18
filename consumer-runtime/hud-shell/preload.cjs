'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hudOverlay', {
  setAlwaysOnTop: (enabled) => ipcRenderer.invoke('hud:set-topmost', Boolean(enabled)),
  setOpacity: (value) => ipcRenderer.invoke('hud:set-opacity', Number(value)),
  setIgnoreMouseEvents: (ignore) => ipcRenderer.invoke('hud:set-clickthrough', Boolean(ignore)),
  setStartupMode: (mode) => ipcRenderer.invoke('hud:set-startup-mode', String(mode || 'clickable')),
  setInteractiveZoneHover: (hovering) => ipcRenderer.send('hud:hover-interactive', Boolean(hovering)),
  setInteractiveRects: (rects) => ipcRenderer.send('hud:set-interactive-rects', Array.isArray(rects) ? rects : []),
  startDrag: () => ipcRenderer.send('hud:drag-start'),
  endDrag: () => ipcRenderer.send('hud:drag-end'),
  setNativePopupOpen: (open) => ipcRenderer.send('hud:popup-open', Boolean(open)),
  setMinimized: (minimized) => ipcRenderer.invoke('hud:set-minimized', Boolean(minimized)),
  hideWindow: () => ipcRenderer.invoke('hud:hide'),
  showWindow: () => ipcRenderer.invoke('hud:show'),
  quitApp: () => ipcRenderer.invoke('hud:quit'),
  setWindowLayout: (layout) => ipcRenderer.invoke('hud:set-window-layout', Number(layout)),
  resetBounds: () => ipcRenderer.invoke('hud:reset-bounds'),
  onStateChange: (cb) => {
    if (typeof cb !== 'function') return () => {};
    const handler = (_ev, next) => cb(next);
    ipcRenderer.on('hud:state-changed', handler);
    return () => ipcRenderer.removeListener('hud:state-changed', handler);
  },
  getState: () => ipcRenderer.invoke('hud:get-state'),
});
