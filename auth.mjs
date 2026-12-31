import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { createAuthClient } from "@neon/auth";
import { BetterAuthVanillaAdapter } from "@neon/auth/vanilla";

const BASE_DIR = dirname(fileURLToPath(import.meta.url));

function loadEnvFileIfPresent(filename) {
  const path = resolve(BASE_DIR, filename);
  if (!existsSync(path)) return;
  for (const rawLine of readFileSync(path, "utf8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq === -1) continue;
    const key = line.slice(0, eq).trim();
    let value = line.slice(eq + 1).trim();
    if (
      (value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    if (process.env[key] === undefined) {
      process.env[key] = value;
    }
  }
}

loadEnvFileIfPresent(".env.local");
loadEnvFileIfPresent(".env");

export function getAuthBaseUrl() {
  const url = process.env.NEON_AUTH_BASE_URL;
  if (!url) {
    throw new Error(
      "NEON_AUTH_BASE_URL is not set. Run `neon deploy` or `neon env pull` to populate .env.local."
    );
  }
  return url;
}

/**
 * Create a Neon Managed Better Auth client using `@neon/auth`.
 *
 * In Node.js (no browser cookie jar), this keeps `Set-Cookie` values in memory
 * for the lifetime of the client instance so `getSession()` / `signOut()` work
 * immediately after `signUp.email()` or `signIn.email()`.
 */
export function createTarnfieldAuth({
  baseUrl = getAuthBaseUrl(),
  origin = process.env.APP_ORIGIN || "http://localhost:8000",
} = {}) {
  const cookies = new Map();

  const updateCookiesFromResponse = (response) => {
    const setCookies =
      typeof response.headers.getSetCookie === "function"
        ? response.headers.getSetCookie()
        : [];
    for (const raw of setCookies) {
      const pair = raw.split(";", 1)[0];
      const eq = pair.indexOf("=");
      if (eq === -1) continue;
      const name = pair.slice(0, eq).trim();
      const value = pair.slice(eq + 1).trim();
      if (!value || /;\s*Max-Age=0/i.test(raw)) {
        cookies.delete(name);
      } else {
        cookies.set(name, value);
      }
    }
  };

  const cookieHeader = () =>
    Array.from(cookies.entries())
      .map(([k, v]) => `${k}=${v}`)
      .join("; ");

  const authClient = createAuthClient(baseUrl, {
    adapter: BetterAuthVanillaAdapter({
      fetchOptions: {
        onRequest: (context) => {
          if (!context.headers.has("origin")) {
            context.headers.set("origin", origin);
          }
          const jar = cookieHeader();
          if (jar && !context.headers.has("cookie")) {
            context.headers.set("cookie", jar);
          }
        },
        onSuccess: (context) => {
          if (context.response) {
            updateCookiesFromResponse(context.response);
          }
        },
      },
    }),
  });

  return {
    authClient,
    async signUpWithEmail({ email, password, name }) {
      const result = await authClient.signUp.email({ email, password, name });
      if (result.error) {
        throw new Error(result.error.message || "Sign-up failed");
      }
      return result.data;
    },
    async signInWithEmail({ email, password }) {
      const result = await authClient.signIn.email({ email, password });
      if (result.error) {
        throw new Error(result.error.message || "Sign-in failed");
      }
      return result.data;
    },
    async getCurrentUser() {
      const result = await authClient.getSession();
      if (result.error) {
        throw new Error(result.error.message || "Failed to read session");
      }
      return result.data?.user ?? null;
    },
    async signOut() {
      const result = await authClient.signOut();
      if (result.error) {
        throw new Error(result.error.message || "Sign-out failed");
      }
      cookies.clear();
      return result.data;
    },
  };
}
