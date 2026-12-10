// Bundles sidecar/main.ts (+ the @openfront/engine packages from
// OPENFRONT_REPO_DIR) into dist/main.mjs at target ES2020.
//
// Why bundle, and why ES2020: tsx/esbuild at native-field targets emits
// class fields as native initializers, which run BEFORE constructor-body
// parameter-property assignments. Engine classes like NationNukeBehavior
// call this.cost() (reading this.game) from a field initializer and crash
// ("Cannot read properties of undefined (reading 'unitInfo')") when a
// nation behavior first initializes. At ES2020 esbuild lowers fields to
// in-order constructor assignments after the parameter properties. This
// was verified empirically against tick 201 of a World/nations game.
// Run: node build.mjs   (env OPENFRONT_REPO_DIR, default ../../OpenFrontIO)
import * as esbuild from "esbuild";
import * as fs from "fs";
import * as path from "path";
import { fileURLToPath } from "url";

const root = path.dirname(fileURLToPath(import.meta.url));
const repo = process.env.OPENFRONT_REPO_DIR || path.join(root, "..", "..", "OpenFrontIO");
const resourcesDir = path.join(root, "resources");
const zodDir = path.join(root, "node_modules", "zod");

const alias = {
  "@openfront/zbin": path.join(repo, "packages/zbin/src/index.ts"),
  "@openfront/engine-api": path.join(repo, "packages/engine-api/src"),
  "@openfront/engine-lib": path.join(repo, "packages/engine-lib/src"),
  "@openfront/engine": path.join(repo, "packages/engine/src"),
  "@openfront/shared": path.join(repo, "packages/shared/src"),
  "resources": resourcesDir,
  "zod/v4": path.join(zodDir, "v4/index.js"),
  "zod": path.join(zodDir, "index.js"),
};
fs.mkdirSync(path.join(root, "dist"), { recursive: true });
await esbuild.build({
  entryPoints: [path.join(root, "main.ts")],
  bundle: true,
  platform: "node",
  format: "esm",
  target: "es2020",
  outfile: path.join(root, "dist/main.mjs"),
  alias,
  logLevel: "warning",
});
console.log(`built dist/main.mjs from repo ${repo}`);
