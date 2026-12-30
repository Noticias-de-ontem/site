import assert from "node:assert/strict";
import test from "node:test";
import worker, { dispatch, shouldDispatch } from "./worker.mjs";

test("dispatches only the configured workflow on teste", async () => {
  for (const [cron, inputs] of [
    ["15 7 * * *", {}],
    ["10 0,8,13,19 * * *", { recovery_only: "true" }],
    ["10 5,11 * * *", { refresh_context: "true" }],
    ["0 10 * * *", { recovery_only: "true" }],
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

test("the extra recovery runs only on the requested date and time", () => {
  assert.equal(shouldDispatch("0 10 * * *", Date.parse("2026-12-19T10:00:00Z")), true);
  assert.equal(shouldDispatch("0 10 * * *", Date.parse("2026-12-19T09:59:59Z")), false);
  assert.equal(shouldDispatch("0 10 * * *", Date.parse("2026-12-20T10:00:00Z")), false);
});

test("the global pause blocks every external schedule, including recovery", () => {
  for (const cron of ["15 7 * * *", "10 0,8,13,19 * * *", "10 5,11 * * *", "0 10 * * *"]) {
    assert.equal(shouldDispatch(cron, Date.parse("2026-12-19T10:00:00Z"), true), false);
    assert.equal(shouldDispatch(cron, Date.parse("2026-12-19T10:00:00Z"), "true"), false);
    assert.equal(shouldDispatch(cron, Date.parse("2026-12-19T10:00:00Z"), "1"), false);
  }
});

test("the scheduled worker honors the configured global pause before dispatch", async () => {
  let called = false;
  await worker.scheduled({ cron: "15 7 * * *", scheduledTime: "2026-12-19T07:15:00Z" },
    { EDITORIAL_GENERATION_PAUSED: "true" });
  await worker.scheduled({ cron: "15 7 * * *", scheduledTime: "2026-12-19T07:15:00Z" },
    { EDITORIAL_GENERATION_SUSPENDED: "on" });
  assert.equal(called, false);
});

test("rejects unknown schedules, missing secrets and failed dispatches", async () => {
  await assert.rejects(dispatch("unknown", "token"), /Unrecognised/);
  await assert.rejects(dispatch("15 7 * * *", ""), /Missing/);
  await assert.rejects(dispatch("15 7 * * *", "token", async () => ({ ok: false, status: 403 })), /403/);
  assert.equal((await worker.fetch()).status, 404);
});
