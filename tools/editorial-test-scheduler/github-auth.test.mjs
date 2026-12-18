import assert from "node:assert/strict";
import { generateKeyPairSync, verify } from "node:crypto";
import test from "node:test";
import { appJwt, githubToken } from "./github-auth.mjs";

const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
const pem = privateKey.export({ type: "pkcs8", format: "pem" }).toString();

test("signs a short-lived GitHub App JWT", async () => {
  const jwt = await appJwt("client-id", pem, 1000);
  const [header, claims, signature] = jwt.split(".");
  assert.deepEqual(JSON.parse(Buffer.from(header, "base64url")), { alg: "RS256", typ: "JWT" });
  assert.deepEqual(JSON.parse(Buffer.from(claims, "base64url")), { iat: 940, exp: 1540, iss: "client-id" });
  assert.equal(verify("RSA-SHA256", Buffer.from(`${header}.${claims}`), publicKey, Buffer.from(signature, "base64url")), true);
});

test("requests an installation token restricted to the repository and Actions", async () => {
  const env = { GITHUB_APP_CLIENT_ID: "client-id", GITHUB_APP_INSTALLATION_ID: "123", GITHUB_APP_PRIVATE_KEY: pem };
  const token = await githubToken(env, async (url, request) => {
    assert.equal(url, "https://api.github.com/app/installations/123/access_tokens");
    assert.equal(request.redirect, "manual");
    assert.match(request.headers.Authorization, /^Bearer [\w-]+\.[\w-]+\.[\w-]+$/);
    assert.deepEqual(JSON.parse(request.body), { repositories: ["site"], permissions: { actions: "write" } });
    return { ok: true, json: async () => ({ token: "temporary" }) };
  });
  assert.equal(token, "temporary");
});

test("rejects incomplete or failed App authentication and supports an explicit token", async () => {
  assert.equal(await githubToken({ GITHUB_ACTIONS_TOKEN: "pat" }), "pat");
  await assert.rejects(githubToken({ GITHUB_APP_CLIENT_ID: "client-id", GITHUB_ACTIONS_TOKEN: "pat" }), /Incomplete/);
  await assert.rejects(githubToken({ GITHUB_APP_CLIENT_ID: "client-id", GITHUB_APP_INSTALLATION_ID: "123",
    GITHUB_APP_PRIVATE_KEY: pem }, async () => ({ ok: false, status: 403 })), /403/);
});
