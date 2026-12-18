import { githubToken } from "./github-auth.mjs";
import resume from "./resume.json" with { type: "json" };

const workflowUrl = "https://api.github.com/repos/Noticias-de-ontem/site/actions/workflows/pregenerate_daily.yml/dispatches";

const schedules = new Map([
  ["15 7 * * *", {}],
  ["10 0,8,13,19 * * *", { recovery_only: "true" }],
  ["10 5,11 * * *", { refresh_context: "true" }],
  ["0 10 * * *", { recovery_only: "true" }],
]);

export function shouldDispatch(cron, scheduledTime) {
  if (cron !== "0 10 * * *") return true;
  const scheduled = new Date(scheduledTime);
  const resumeAt = new Date(resume.resume_at);
  return scheduled.toISOString().slice(0, 10) === resumeAt.toISOString().slice(0, 10)
    && scheduled >= resumeAt;
}

export async function dispatch(cron, token, fetcher = fetch) {
  if (!schedules.has(cron)) throw new Error("Unrecognised schedule");
  if (!token) throw new Error("Missing GitHub Actions token");
  const response = await fetcher(workflowUrl, {
    method: "POST",
    redirect: "manual",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "User-Agent": "noticias-editorial-test-scheduler",
      "X-GitHub-Api-Version": "2026-03-10",
    },
    body: JSON.stringify({ ref: "teste", inputs: schedules.get(cron) }),
  });
  if (!response.ok) throw new Error(`GitHub workflow dispatch failed (${response.status})`);
}

export default {
  async scheduled(controller, env) {
    console.log(JSON.stringify({ event: "scheduled", cron: controller.cron }));
    if (!shouldDispatch(controller.cron, controller.scheduledTime)) return;
    await dispatch(controller.cron, await githubToken(env));
    console.log(JSON.stringify({ event: "dispatched", cron: controller.cron }));
  },
  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};
