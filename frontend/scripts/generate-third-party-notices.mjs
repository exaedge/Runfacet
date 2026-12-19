import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const directPackage = (name) => dirname(require.resolve(`${name}/package.json`));
const dependencyPackage = (name, parent) => {
  const parentNodeModules = dirname(directPackage(parent));
  try { return dirname(require.resolve(`${name}/package.json`, { paths: [parentNodeModules] })); }
  catch { return dirname(require.resolve(name, { paths: [parentNodeModules] })); }
};
const read = (directory, file) => readFileSync(join(directory, file), "utf8").trim();
const metadata = (directory) => JSON.parse(readFileSync(join(directory, "package.json"), "utf8"));

const react = directPackage("react");
const reactDom = directPackage("react-dom");
const echarts = directPackage("echarts");
const vite = directPackage("vite");
const tailwind = directPackage("tailwindcss");
const scheduler = dependencyPackage("scheduler", "react-dom");
const zrender = dependencyPackage("zrender", "echarts");
const tslib = dependencyPackage("tslib", "echarts");
const bundled = [react, reactDom, scheduler, echarts, zrender, tslib, vite, tailwind];
const review = JSON.parse(readFileSync(join(repositoryRoot, "DEPENDENCY_LICENSES.json"), "utf8"));
const reviewedBundled = review.components.filter((item) => item.scope === "bundled-runtime");
const packageMetadata = new Map(bundled.map((directory) => {
  const item = metadata(directory);
  return [item.name, item];
}));
const expectedBundled = [...packageMetadata.keys()].sort();
const actualBundled = reviewedBundled.map((item) => item.name).sort();
if (JSON.stringify(expectedBundled) !== JSON.stringify(actualBundled)) {
  throw new Error(`Bundled notice inventory drift: ${actualBundled.join(", ")}`);
}
for (const item of reviewedBundled) {
  const installed = packageMetadata.get(item.name);
  if (!installed || installed.version !== item.version || installed.license !== item.license) {
    throw new Error(`Bundled package metadata drift: ${item.name}@${item.version}`);
  }
  if (!item.notice_disposition.includes("included")) {
    throw new Error(`Bundled notice disposition is not satisfied: ${item.name}`);
  }
}

const reactMeta = metadata(react);
const reactDomMeta = metadata(reactDom);
const schedulerMeta = metadata(scheduler);
const echartsMeta = metadata(echarts);
const zrenderMeta = metadata(zrender);
const tslibMeta = metadata(tslib);
const viteMeta = metadata(vite);
const tailwindMeta = metadata(tailwind);

const sections = [
  { title: `React ${reactMeta.version}`, packageName: "React", license: reactMeta.license, text: read(react, "LICENSE") },
  { title: `React DOM ${reactDomMeta.version}`, packageName: "React DOM", license: reactDomMeta.license, text: read(reactDom, "LICENSE") },
  { title: `Scheduler ${schedulerMeta.version}`, packageName: "Scheduler", license: schedulerMeta.license, text: read(scheduler, "LICENSE") },
  { title: `Apache ECharts ${echartsMeta.version} — License`, packageName: "Apache ECharts", license: echartsMeta.license, text: read(echarts, "LICENSE") },
  { title: `Apache ECharts ${echartsMeta.version} — NOTICE`, packageName: "Apache ECharts", license: "NOTICE", text: read(echarts, "NOTICE") },
  { title: "Apache ECharts bundled d3.js material", packageName: "Apache ECharts", license: "Bundled license", text: read(echarts, "licenses/LICENSE-d3") },
  { title: `ZRender ${zrenderMeta.version}`, packageName: "ZRender", license: zrenderMeta.license, text: read(zrender, "LICENSE") },
  { title: `tslib ${tslibMeta.version}`, packageName: "tslib", license: tslibMeta.license, text: read(tslib, "LICENSE.txt") },
  { title: `Vite ${viteMeta.version} bundled client runtime and module-preload notices`, packageName: "Vite", license: viteMeta.license, text: read(vite, "LICENSE.md") },
  { title: `Tailwind CSS ${tailwindMeta.version}`, packageName: "Tailwind CSS", license: tailwindMeta.license, text: read(tailwind, "LICENSE") },
];

const preface = `# Third-Party Notices

This file is generated from the exact packages resolved by \`pnpm-lock.yaml\`.
It accompanies the bundled browser runtime in the Python wheel. Do not edit it by hand.
The complete dependency register and review state are recorded in \`third-party.yml\`.
`;
const body = sections.map(({ title, text }) => `\n## ${title}\n\n\`\`\`text\n${text}\n\`\`\`\n`).join("");
writeFileSync(join(repositoryRoot, "THIRD_PARTY_NOTICES.md"), `${preface}${body}`, "utf8");

const escapeHtml = (value) => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const slug = (value, index) => `${value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "notice"}-${index + 1}`;
const packageCount = new Set(sections.map(({ packageName }) => packageName)).size;
const noticeCards = sections.map((section, index) => {
  const id = slug(section.packageName, index);
  return `<article class="notice-card" id="${id}">
    <div class="notice-heading">
      <div><p class="eyebrow">${escapeHtml(section.packageName)}</p><h2>${escapeHtml(section.title)}</h2></div>
      <span class="license-badge">${escapeHtml(section.license)}</span>
    </div>
    <details>
      <summary>View full license text</summary>
      <pre tabindex="0"><code>${escapeHtml(section.text)}</code></pre>
    </details>
  </article>`;
}).join("\n");
const quickLinks = sections.map((section, index) => `<li><a href="#${slug(section.packageName, index)}"><span>${escapeHtml(section.packageName)}</span><small>${escapeHtml(section.license)}</small></a></li>`).join("\n");
const html = `<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="light dark" />
  <!-- shared-html-css: allow type-tokens Baseline tokens and mappings are defined in the linked page stylesheet. -->
  <!-- shared-html-css: allow theme Light and dark theme tokens are defined in the linked page stylesheet. -->
  <!-- shared-html-css: allow print Print layout rules are defined in the linked page stylesheet. -->
  <title>Third-party notices | Runfacet</title>
  <link rel="icon" href="/favicon.svg" type="image/svg+xml" />
  <link rel="stylesheet" href="/third-party-notices.css" />
</head>
<body id="top">
  <a class="skip-link" href="#notices">Skip to notices</a>
  <header class="page-header">
    <nav aria-label="Breadcrumb"><a href="/">← Back to dashboard</a></nav>
    <p class="eyebrow">Runfacet</p>
    <h1>Third-party notices</h1>
    <p class="lead">Licenses and attribution notices for software included in the bundled browser runtime.</p>
    <div class="summary" aria-label="Notice summary">
      <div><strong>${packageCount}</strong><span>components</span></div>
      <div><strong>${sections.length}</strong><span>license sections</span></div>
      <div><strong>Lockfile</strong><span>verified source</span></div>
    </div>
  </header>
  <main id="notices" tabindex="-1">
    <section class="about" aria-labelledby="about-title">
      <h2 id="about-title">About these notices</h2>
      <p>This page is generated from the exact package versions resolved by <code>pnpm-lock.yaml</code>. Expand a component to read its complete license or notice text. The machine-friendly source remains available as <a href="/THIRD_PARTY_NOTICES.md">Markdown</a>.</p>
    </section>
    <nav class="contents" aria-label="Notice contents">
      <h2>Jump to a component</h2>
      <ul>${quickLinks}</ul>
    </nav>
    <section class="notice-list" aria-label="Full third-party notices">${noticeCards}</section>
  </main>
  <footer><p>Runfacet is developed by <a href="https://exaedge.ai/" rel="noreferrer">ExaEdge</a>.</p><a href="#top" class="back-top">Back to top ↑</a></footer>
</body>
</html>`;
writeFileSync(join(repositoryRoot, "frontend/public/third-party-notices.html"), html, "utf8");
