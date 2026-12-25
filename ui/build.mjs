import { build } from "esbuild";
import { readFileSync, writeFileSync } from "node:fs";

const root = "../src/whiplet/assets/";
const result = await build({
  loader: { ".woff2": "dataurl" },
  entryPoints: ["main.js"],
  bundle: true,
  minify: true,
  format: "iife",
  target: "safari17",
  legalComments: "none",
  metafile: true,
  outfile: root + "editor.js",
});
const read = (file) => readFileSync(file, "utf8").trim();
const modules = new Set();
for (const name of Object.keys(result.metafile.inputs)) {
  const pkg = name.match(/^node_modules\/((?:@[^/]+\/)?[^/]+)/);
  if (pkg) modules.add(pkg[1]);
}
const notices = [...modules].sort().map((name) => {
  const dir = "node_modules/" + name;
  const { version } = JSON.parse(read(dir + "/package.json"));
  return name + " " + version + "\n\n" + read(dir + "/LICENSE") + "\n";
});
writeFileSync(root + "editor-licenses.txt", notices.join("\n────────────────────\n\n"));
if (/<\/script/i.test(read(root + "editor.js"))) throw Error("Unsafe inline script");
