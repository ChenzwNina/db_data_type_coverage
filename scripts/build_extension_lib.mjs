// Extracts the browser-side SingleFile core script from single-file-cli
// into extension/lib/single-file-core.js so the Chrome Extension produces
// authentic SingleFile single-file frozen HTML directly from live tabs.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { script } from "../node_modules/single-file-cli/lib/single-file-bundle.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outDir = path.resolve(__dirname, "../extension/lib");
fs.mkdirSync(outDir, { recursive: true });
const outFile = path.join(outDir, "single-file-core.js");

const header = `/* Extracted from single-file-cli (Gildas Lormeau, AGPL-3.0-or-later) for Chrome Extension live-tab archiving */\n`;
const footer = `\nif (typeof singlefile !== "undefined") { globalThis.singlefile = singlefile; }\n`;
fs.writeFileSync(outFile, header + script + footer, "utf8");
console.log(`Wrote ${outFile} (${(Buffer.byteLength(script) / 1024).toFixed(1)} KB)`);
