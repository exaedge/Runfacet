import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { execFileSync } from "node:child_process";
import { copyFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const staticDir = fileURLToPath(new URL("../src/agent_usage_insights/static", import.meta.url));
const noticeSource = fileURLToPath(new URL("../THIRD_PARTY_NOTICES.md", import.meta.url));
const buildInfoScript = fileURLToPath(new URL("../scripts/build-info.py", import.meta.url));

function runfacetBuild() {
  let outputDir: string;
  let building: boolean;
  let metadata: string | undefined;
  const generateMetadata = (args: string[] = []) =>
    execFileSync("python3", [buildInfoScript, ...args], { encoding: "utf8" }).trim();

  return {
    name: "runfacet-build",
    configResolved(config) {
      outputDir = resolve(config.root, config.build.outDir);
      building = config.command === "build";
      if (building && process.env.RUNFACET_REUSE_WEB_BUILD === "1") {
        metadata = generateMetadata(["--reuse-web-build", resolve(outputDir, "index.html")]);
      }
    },
    transformIndexHtml() {
      metadata ??= generateMetadata();
      return [{ tag: "meta", attrs: { name: "runfacet-build", content: encodeURIComponent(metadata) }, injectTo: "head" as const }];
    },
    closeBundle() {
      if (building) copyFileSync(noticeSource, resolve(outputDir, "THIRD_PARTY_NOTICES.md"));
    },
  } satisfies import("vite").Plugin;
}

export default defineConfig({
  plugins: [react(), tailwindcss(), runfacetBuild()],
  server: { host: "127.0.0.1" },
  build: { outDir: staticDir, emptyOutDir: true },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
});
