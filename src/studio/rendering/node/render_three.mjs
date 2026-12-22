import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

function findChromiumExecutable() {
  const envPath =
    process.env.STUDIO_CHROMIUM_PATH ||
    process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  if (envPath && fs.existsSync(envPath)) return envPath;

  const pwCache = path.join(os.homedir(), ".cache", "ms-playwright");
  if (fs.existsSync(pwCache)) {
    const entries = fs.readdirSync(pwCache).sort();
    for (const entry of entries) {
      if (entry.startsWith("chromium_headless_shell-")) {
        const candidate = path.join(pwCache, entry, "chrome-linux", "headless_shell");
        if (fs.existsSync(candidate)) return candidate;
      }
      if (entry.startsWith("chromium-")) {
        const candidate = path.join(pwCache, entry, "chrome-linux", "chrome");
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  }

  for (const sysPath of [
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/brave-browser",
  ]) {
    if (fs.existsSync(sysPath)) return sysPath;
  }
  return null;
}

function startLocalServer() {
  const htmlPath = path.join(__dirname, "three_scene.html");
  const threeModulePath = path.join(
    __dirname,
    "node_modules",
    "three",
    "build",
    "three.module.js"
  );
  const threeCorePath = path.join(
    __dirname,
    "node_modules",
    "three",
    "build",
    "three.core.js"
  );

  const server = http.createServer((req, res) => {
    if (req.url === "/" || req.url === "/three_scene.html") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      fs.createReadStream(htmlPath).pipe(res);
      return;
    }
    if (req.url === "/three/three.module.js") {
      res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
      fs.createReadStream(threeModulePath).pipe(res);
      return;
    }
    if (req.url === "/three/three.core.js" && fs.existsSync(threeCorePath)) {
      res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
      fs.createReadStream(threeCorePath).pipe(res);
      return;
    }
    res.writeHead(404);
    res.end("Not found");
  });

  return new Promise((resolve, reject) => {
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, port: addr.port });
    });
  });
}

async function main() {
  const specPath = process.argv[2];
  if (!specPath) {
    console.error("Usage: node render_three.mjs <three_spec.json>");
    process.exit(2);
  }
  const spec = JSON.parse(fs.readFileSync(specPath, "utf-8"));
  const executablePath = findChromiumExecutable();
  if (!executablePath) {
    console.error(
      "No Chromium executable found. Set STUDIO_CHROMIUM_PATH or install Playwright Chromium."
    );
    process.exit(1);
  }

  fs.mkdirSync(spec.frames_dir, { recursive: true });
  const { server, port } = await startLocalServer();
  let browser = null;
  try {
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-gl=angle",
        "--use-angle=swiftshader",
        "--enable-webgl",
        "--ignore-gpu-blocklist",
      ],
    });
    const page = await browser.newPage({
      viewport: { width: spec.width, height: spec.height },
      deviceScaleFactor: 1,
    });
    const errors = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await page.goto(`http://127.0.0.1:${port}/three_scene.html`, {
      waitUntil: "load",
    });
    await page.evaluate((payload) => window.__initThreeScene(payload), spec);
    if (errors.length > 0) {
      throw new Error(`Browser page errors: ${errors.join("; ")}`);
    }

    for (let i = 0; i < spec.total_frames; i++) {
      await page.evaluate((idx) => window.__renderThreeFrame(idx), i);
      const frameName = `frame_${String(i + 1).padStart(6, "0")}.png`;
      await page.screenshot({
        path: path.join(spec.frames_dir, frameName),
        type: "png",
      });
    }
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
