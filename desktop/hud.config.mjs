import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default {
  root: resolve(import.meta.dirname, "hud/src/hud"),
  base: "/hud/",
  plugins: [react(), tailwindcss()],
  build: {
    outDir: resolve(import.meta.dirname, "../consumer-runtime/dist-hud"),
    emptyOutDir: true,
  },
};
