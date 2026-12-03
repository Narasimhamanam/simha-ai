import process from "node:process";
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";

const viteBin = resolve("./node_modules/vite/bin/vite.js");
const args = ["--max-old-space-size=8192", viteBin, "build"];

const result = spawnSync(process.execPath, args, {
  stdio: "inherit",
  env: {
    ...process.env,
    RAYON_NUM_THREADS: "1",
    NODE_OPTIONS: "--max-old-space-size=8192",
  },
});

if (result.error) console.error(result.error);
if (result.signal) console.error(`Build terminated by ${result.signal}`);
process.exit(result.status ?? 1);
