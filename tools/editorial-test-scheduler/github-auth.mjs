const encoder = new TextEncoder();
const api = "https://api.github.com";

function base64url(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

export async function appJwt(clientId, privateKey, now = Math.floor(Date.now() / 1000)) {
  const pem = privateKey.replace(/-----BEGIN PRIVATE KEY-----|-----END PRIVATE KEY-----|\s/g, "");
  const der = Uint8Array.from(atob(pem), (char) => char.charCodeAt(0));
  const key = await crypto.subtle.importKey("pkcs8", der, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
  const header = base64url(encoder.encode(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const claims = base64url(encoder.encode(JSON.stringify({ iat: now - 60, exp: now + 540, iss: clientId })));
  const content = `${header}.${claims}`;
  const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, encoder.encode(content));
  return `${content}.${base64url(new Uint8Array(signature))}`;
}

export async function githubToken(env, fetcher = fetch) {
  const { GITHUB_APP_CLIENT_ID: client, GITHUB_APP_INSTALLATION_ID: installation,
    GITHUB_APP_PRIVATE_KEY: key, GITHUB_ACTIONS_TOKEN: fallback } = env;
  if (!client && !installation && !key) {
    if (!fallback) throw new Error("Missing GitHub authentication");
    return fallback;
  }
  if (!client || !/^\d+$/.test(installation || "") || !key) throw new Error("Incomplete GitHub App credentials");
  const jwt = await appJwt(client, key);
  const response = await fetcher(`${api}/app/installations/${installation}/access_tokens`, {
    method: "POST", redirect: "manual",
    headers: { Accept: "application/vnd.github+json", Authorization: `Bearer ${jwt}`,
      "Content-Type": "application/json", "User-Agent": "noticias-editorial-test-scheduler",
      "X-GitHub-Api-Version": "2026-03-10" },
    body: JSON.stringify({ repositories: ["site"], permissions: { actions: "write" } }),
  });
  if (!response.ok) throw new Error(`GitHub App authentication failed (${response.status})`);
  const result = await response.json();
  if (!result.token) throw new Error("GitHub App returned no installation token");
  return result.token;
}
