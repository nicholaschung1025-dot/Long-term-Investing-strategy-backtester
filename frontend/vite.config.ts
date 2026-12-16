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
          // Tree-shaken surface files used eagerly by EChartBox.
          if (/[\\/]node_modules[\\/]echarts[\\/](core|charts|components|renderers|features)\.js$/.test(id)) {
            return "echarts-core";
          }
          if (/[\\/]node_modules[\\/]echarts[\\/]lib[\\/]export[\\/](core|charts|components|renderers|api|features)\.js$/.test(id)) {
            return "echarts-core";
          }
          // Full-echarts entry glue: only reached via the dynamic import("echarts")
          // in EChartBox.ensureEchartsGL(), so it stays a lazy chunk.
          if (/[\\/]node_modules[\\/]echarts[\\/](index\.js|lib[\\/]echarts\.js|lib[\\/]export[\\/](all|option)\.js)$/.test(id)) {
            return "echarts-full";
          }
          // Chart / component / coord / renderer modules used ONLY by the full
          // echarts graph (nothing in the tree-shaken graph references them, so
          // tree-shaking keeps them out of the eager chunk) go lazy.
          if (/[\\/]node_modules[\\/]echarts[\\/]lib[\\/]chart[\\/](boxplot|candlestick|custom|effectScatter|funnel|gauge|graph|lines|map|parallel|pie|radar|sankey|sunburst|themeRiver|tree|treemap)[\\/]/.test(id)) {
            return "echarts-full";
          }
          if (/[\\/]node_modules[\\/]echarts[\\/]lib[\\/]component[\\/](aria|calendar|dataset|geo|graphic|parallel|polar|radar|singleAxis|timeline|title|transform)[\\/]/.test(id)) {
            return "echarts-full";
          }
          if (/[\\/]node_modules[\\/]echarts[\\/]lib[\\/]coord[\\/](calendar|geo|parallel|polar|radar)[\\/]/.test(id)) {
            return "echarts-full";
          }
          if (/[\\/]node_modules[\\/]echarts[\\/]lib[\\/]renderer[\\/]svg[\\/]/.test(id)) {
            return "echarts-full";
          }
          if (/[\\/]node_modules[\\/]echarts[\\/]/.test(id)) return "echarts-core";
          if (/[\\/]node_modules[\\/]framer-motion[\\/]/.test(id)) return "framer-motion";
          if (/[\\/]node_modules[\\/](react|react-dom)[\\/]/.test(id)) {
            return "react-vendor";
          }
        },
      },
    },
  },
});
