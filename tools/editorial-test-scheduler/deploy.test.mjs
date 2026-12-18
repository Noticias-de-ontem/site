import assert from "node:assert/strict";
import test from "node:test";
import { verifyDispatch, verifySchedules } from "./deploy.mjs";

test("dispatch validation only requests a no-op probe on teste", async () => {
  await verifyDispatch("test-token", async (url, request) => {
    assert.match(url, /\/Noticias-de-ontem\/site\/actions\/workflows\/pregenerate_daily\.yml\/dispatches$/);
    assert.equal(request.headers.Authorization, "Bearer test-token");
    assert.deepEqual(JSON.parse(request.body), { ref: "teste", inputs: { scheduler_probe: true } });
    return { ok: true };
  });
  await assert.rejects(verifyDispatch(""), /Missing/);
  await assert.rejects(verifyDispatch("token", async () => ({ ok: false, status: 403 })), /403/);
});

test("schedule verification requires the complete Cloudflare schedule list", async () => {
  const schedules = ["15 7 * * *", "10 8,13,19 * * *", "10 5,11 * * *", "0 12 18 12 *"].map((cron) => ({ cron }));
  await verifySchedules("account", "token", async () => ({ ok: true, json: async () => ({
    success: true, result: { schedules },
  }) }));
  await assert.rejects(verifySchedules("account", "token", async () => ({ ok: true, json: async () => ({
    success: true, result: { schedules: [] },
  }) })), /do not match/);
  await assert.rejects(verifySchedules("account", "token", async () => ({ ok: false, status: 403 })), /403/);
});
