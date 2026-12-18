import assert from "node:assert/strict";
import test from "node:test";
import worker, { dispatch } from "./worker.mjs";

test("dispatches only the configured workflow on teste", async () => {
  for (const [cron, inputs] of [
    ["15 7 * * *", {}],
    ["10 8,13,19 * * *", { recovery_only: "true" }],
    ["10 5,11 * * *", { refresh_context: "true" }],
    ["0 12 18 12 *", { scheduler_probe: "true" }],
  ]) {
    await dispatch(cron, "test-token", async (url, request) => {
      assert.match(url, /\/Noticias-de-ontem\/site\/actions\/workflows\/pregenerate_daily\.yml\/dispatches$/);
      assert.equal(request.redirect, "manual");
      assert.equal(request.headers.Authorization, "Bearer test-token");
      assert.deepEqual(JSON.parse(request.body), { ref: "teste", inputs });
      return { ok: true };
    });
  }
});

test("rejects unknown schedules, missing secrets and failed dispatches", async () => {
  await assert.rejects(dispatch("unknown", "token"), /Unrecognised/);
  await assert.rejects(dispatch("15 7 * * *", ""), /Missing/);
  await assert.rejects(dispatch("15 7 * * *", "token", async () => ({ ok: false, status: 403 })), /403/);
  assert.equal((await worker.fetch()).status, 404);
});
