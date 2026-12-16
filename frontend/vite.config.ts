import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (/[\\/]node_modules[\\/]echarts-gl[\\/]/.test(id)) return "echarts-gl";
          if (/[\\/]node_modules[\\/]zrender[\\/]/.test(id)) return "echarts-core";
          if (/[\\/]node_modules[\\/]echarts[\\/](core|charts|components|renderers)\.js/.test(id)) {
            return "echarts-core";
          }
          if (/[\\/]node_modules[\\/]framer-motion[\\/]/.test(id)) return "framer-motion";
          if (/[\\/]node_modules[\\/](react|react-dom)[\\/]/.test(id)) {
            return "react-vendor";
          }
        },
      },
    },
  },
});
