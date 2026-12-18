import { spawnSync } from "node:child_process";
import { createPrivateKey } from "node:crypto";
import { mkdtempSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { githubToken } from "./github-auth.mjs";

const workflow = "https://api.github.com/repos/Noticias-de-ontem/site/actions/workflows/pregenerate_daily.yml/dispatches";
const workerName = "noticias-editorial-test-scheduler";
const expectedCrons = ["15 7 * * *", "10 0,8,13,19 * * *", "10 5,11 * * *", "0 10 * * *"];

export async function verifyDispatch(token, fetcher = fetch) {
  if (!token) throw new Error("Missing EDITORIAL_DISPATCH_TOKEN");
  // This dispatch validates access without using model quotas or changing the queue.
  const response = await fetcher(workflow, {
    method: "POST",
    redirect: "error",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "User-Agent": "noticias-editorial-test-scheduler",
      "X-GitHub-Api-Version": "2026-03-10",
    },
    body: JSON.stringify({ ref: "teste", inputs: { scheduler_probe: true } }),
  });
  if (!response.ok) throw new Error(`GitHub dispatch validation failed (${response.status})`);
}

export async function verifySchedules(account, token, fetcher = fetch) {
  const url = `https://api.cloudflare.com/client/v4/accounts/${account}/workers/scripts/${workerName}/schedules`;
  const response = await fetcher(url, { headers: { Authorization: `Bearer ${token}` }, redirect: "error" });
  if (!response.ok) throw new Error(`Cloudflare schedule verification failed (${response.status})`);
  const body = await response.json();
  const actual = (body.result?.schedules || []).map((item) => item.cron);
  if (!body.success || expectedCrons.some((cron) => !actual.includes(cron)) || actual.length !== expectedCrons.length) {
    throw new Error("Cloudflare schedules do not match the configuration");
  }
}

async function probe() {
  const { CLOUDFLARE_ACCOUNT_ID: account, CLOUDFLARE_API_TOKEN: token } = process.env;
  if (!account || !token) { console.log("Cloudflare credentials unavailable."); return; }
  const url = `https://api.cloudflare.com/client/v4/accounts/${account}/workers/scripts/${workerName}/settings`;
  const response = await fetch(url, { headers: { Authorization: `Bearer ${token}` }, redirect: "error" });
  const body = await response.json();
  const missing = (body.errors || []).some((error) => error.code === 10007);
  console.log(`Cloudflare Worker metadata: HTTP ${response.status}${missing ? ", Worker absent" : ""}.`);
  console.log("Metadata access alone does not establish deployment permission.");
}

async function main() {
  const { CLOUDFLARE_ACCOUNT_ID: account, CLOUDFLARE_API_TOKEN: cfToken,
    CLOUDFLARE_FREE_ONLY: free } = process.env;
  if (free !== "1" || !account || !cfToken) {
    throw new Error("Free-plan confirmation and both deployment credentials are required");
  }
  const app = [process.env.GITHUB_APP_CLIENT_ID, process.env.GITHUB_APP_INSTALLATION_ID,
    process.env.GITHUB_APP_PRIVATE_KEY];
  const secrets = app.some(Boolean) ? {
    GITHUB_APP_CLIENT_ID: app[0], GITHUB_APP_INSTALLATION_ID: app[1],
    GITHUB_APP_PRIVATE_KEY: app[2] && createPrivateKey(app[2]).export({ type: "pkcs8", format: "pem" }).toString(),
  } : { GITHUB_ACTIONS_TOKEN: process.env.EDITORIAL_DISPATCH_TOKEN };
  const dispatchToken = await githubToken(secrets);
  await verifyDispatch(dispatchToken);
  const directory = mkdtempSync(join(tmpdir(), "editorial-scheduler-"));
  const secretFile = join(directory, "secrets.json");
  try {
    writeFileSync(secretFile, JSON.stringify(secrets), { mode: 0o600 });
    const env = { ...process.env };
    delete env.EDITORIAL_DISPATCH_TOKEN;
    delete env.GITHUB_APP_PRIVATE_KEY;
    delete env.GITHUB_APP_CLIENT_ID;
    delete env.GITHUB_APP_INSTALLATION_ID;
    const config = fileURLToPath(new URL("./wrangler.jsonc", import.meta.url));
    const command = spawnSync("npx", ["--yes", "wrangler@4.176.0", "deploy", "--config", config,
      "--secrets-file", secretFile], { env, stdio: "inherit", shell: false });
    if (command.error || command.status !== 0) throw new Error("Cloudflare Worker deployment failed");
    await verifySchedules(account, cfToken);
    console.log("Worker deployed and all schedules verified.");
  } finally {
    try { unlinkSync(secretFile); } catch { /* The file may not have been created. */ }
    rmdirSync(directory);
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  (process.argv.includes("--probe") ? probe() : main()).catch((error) => {
    console.error(error.message); process.exitCode = 1;
  });
}
