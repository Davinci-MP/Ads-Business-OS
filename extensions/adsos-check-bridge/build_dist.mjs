import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";
import JavaScriptObfuscator from "javascript-obfuscator";
import AdmZip from "adm-zip";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = __dirname;
const stageDir = path.join(rootDir, ".dist_stage");
const outZip = path.resolve(rootDir, "..", "dist", "adsos-ads-extension.zip");

const OBFUSCATOR_OPTIONS = {
  compact: true,
  controlFlowFlattening: true,
  controlFlowFlatteningThreshold: 0.5,
  deadCodeInjection: false,
  debugProtection: false,
  disableConsoleOutput: false,
  identifierNamesGenerator: "hexadecimal",
  renameGlobals: false,
  selfDefending: false,
  splitStrings: false,
  stringArray: true,
  stringArrayEncoding: ["rc4"],
  stringArrayThreshold: 0.75,
  target: "browser",
  unicodeEscapeSequence: false,
};

function cleanDir(dir) {
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
}

function copyStaticFile(relPath) {
  const src = path.join(rootDir, relPath);
  if (!fs.existsSync(src)) return;
  const dst = path.join(stageDir, relPath);
  fs.mkdirSync(path.dirname(dst), { recursive: true });
  fs.copyFileSync(src, dst);
}

function copyStaticDir(relDir) {
  const srcDir = path.join(rootDir, relDir);
  if (!fs.existsSync(srcDir)) return;
  for (const entry of fs.readdirSync(srcDir, { withFileTypes: true })) {
    const rel = path.join(relDir, entry.name);
    if (entry.isDirectory()) {
      copyStaticDir(rel);
    } else if (entry.isFile()) {
      copyStaticFile(rel);
    }
  }
}

async function buildAndObfuscateJs(relJsPath) {
  const srcPath = path.join(rootDir, relJsPath);
  if (!fs.existsSync(srcPath)) return;
  const result = await esbuild.build({
    entryPoints: [srcPath],
    bundle: false,
    minify: true,
    legalComments: "none",
    sourcemap: false,
    write: false,
    target: ["chrome114"],
  });
  const minifiedCode = result.outputFiles[0].text;
  const obfuscated = JavaScriptObfuscator.obfuscate(minifiedCode, OBFUSCATOR_OPTIONS).getObfuscatedCode();
  const outPath = path.join(stageDir, relJsPath);
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, obfuscated, "utf8");
}

async function main() {
  cleanDir(stageDir);

  // Validate manifest.json
  const manifestRaw = fs.readFileSync(path.join(rootDir, "manifest.json"), "utf8");
  JSON.parse(manifestRaw);

  copyStaticFile("manifest.json");
  copyStaticFile("offscreen.html");
  copyStaticFile("ads.html");
  copyStaticDir("css");
  copyStaticDir("img");

  const jsDir = path.join(rootDir, "js");
  const jsFiles = fs.readdirSync(jsDir).filter((f) => f.endsWith(".js"));
  for (const file of jsFiles) {
    await buildAndObfuscateJs(path.join("js", file));
  }

  fs.mkdirSync(path.dirname(outZip), { recursive: true });
  const zip = new AdmZip();
  zip.addLocalFolder(stageDir);
  zip.writeZip(outZip);
  // Docker của API chỉ copy apps/api nên cần một bản đi kèm.
  const bundled = path.resolve(rootDir, "..", "..", "apps", "api", "app", "static", "extension", "adsos-ads-extension.zip");
  fs.mkdirSync(path.dirname(bundled), { recursive: true });
  fs.copyFileSync(outZip, bundled);

  fs.rmSync(stageDir, { recursive: true, force: true });
  const stat = fs.statSync(outZip);
  console.log(`Built obfuscated MV3 package: ${outZip} (${stat.size} bytes)`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
