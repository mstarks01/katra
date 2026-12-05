// Builds the diagram reader into dist/ (ADR 0160). `npm run build` runs it.
// dist/ holds:
// - read.mjs, with each package it imports in one file;
// - read.mjs.LEGAL.txt, the licence comments that esbuild takes out of the code;
// - NOTICES.txt, the stated licence and each licence file of each package in
//   the bundle;
// - xhr-sync-worker.js, which jsdom resolves by its path beside the bundle.
//
// elkjs is replaced by elk-stub.mjs. The build fails where any elkjs file
// reaches the bundle, so a Mermaid release that imports elkjs by another path
// cannot bring it back unseen.
import { copyFileSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { build } from "esbuild";

const here = import.meta.dirname;
rmSync(`${here}/dist`, { recursive: true, force: true });
const { metafile } = await build({
  absWorkingDir: here,
  entryPoints: ["read.mjs"],
  outfile: "dist/read.mjs",
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node22",
  minify: true,
  legalComments: "linked",
  metafile: true,
  logLevel: "error",
  alias: { "elkjs/lib/elk.bundled.js": "./elk-stub.mjs" },
  // jsdom is CommonJS and calls require, which an ES module does not have.
  banner: {
    js: "import{createRequire as __createRequire}from'node:module';const require=__createRequire(import.meta.url);",
  },
});

// The directory of each package that a file of the bundle comes from.
const packages = [...new Set(Object.keys(metafile.inputs)
  .map((path) => path.match(/^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//)?.[1])
  .filter(Boolean))].sort();
const elk = packages.filter((dir) => dir.endsWith("node_modules/elkjs"));
if (elk.length) {
  console.error(`the bundle holds elkjs code from ${elk.join(", ")}`);
  process.exit(1);
}

const notices = packages.map((dir) => {
  const { name, version, license } = JSON.parse(readFileSync(`${here}/${dir}/package.json`, "utf8"));
  const texts = readdirSync(`${here}/${dir}`)
    .filter((file) => /^(licen[cs]e|copying|notice)/i.test(file))
    .map((file) => readFileSync(`${here}/${dir}/${file}`, "utf8").trim());
  return [`${name} ${version}: ${license ?? "no licence stated"}`, ...texts].join("\n\n");
});
writeFileSync(`${here}/dist/NOTICES.txt`, `${notices.join("\n\n\n")}\n`);

const require = createRequire(import.meta.url);
copyFileSync(require.resolve("jsdom/lib/jsdom/living/xhr/xhr-sync-worker.js"),
  `${here}/dist/xhr-sync-worker.js`);
