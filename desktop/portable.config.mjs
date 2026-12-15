import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// 产物全部打进 exe：样式和脚本各一个文件，不依赖任何本机服务。
export default {
  plugins: [react(), tailwindcss()],
  clearScreen: false,
  publicDir: false,
  server: { port: 5181, strictPort: true },
  build: { target: "es2022", modulePreload: false, cssCodeSplit: false, chunkSizeWarningLimit: 900 },
};
