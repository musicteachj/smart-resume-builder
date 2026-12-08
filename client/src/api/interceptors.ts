import type { AxiosError, InternalAxiosRequestConfig } from "axios";

import { isAuthenticated, useAuthStore } from "@/stores/auth";

import { AXIOS_INSTANCE } from "./axios";

/** A new access token, or why the refresh failed (`ended`: it was a 401, so the session is over). */
export type RefreshResult = { access: string } | { error: unknown; ended: boolean };

// Single-flight refresh: concurrent 401s share one refresh request.
let refreshing: Promise<RefreshResult> | null = null;

async function refreshAccessToken(): Promise<RefreshResult> {
  const { setAccessToken, logout } = useAuthStore.getState();
  const wasSignedIn = isAuthenticated();
  try {
    // The refresh token rides along as an httpOnly cookie, so no request body is needed.
    const { data } = await AXIOS_INSTANCE.post<{ access: string }>("/api/auth/refresh");
    setAccessToken(data.access);
    return { access: data.access };
  } catch (err) {
    // Only a 401 ends the session. While a session was in use that means it ended under us:
    // refused (`session_ended`), or its cookie is gone (`no_session`: a demo past its 24 hours,
    // whose cookie the browser dropped, or one ended in another tab).
    // A 429 (several visitors behind one office IP), a 5xx, or a network error says nothing about
    // the session, so it stays as it is and the original request fails with the refresh's own error
    // (not the original 401), so callers see the real cause and can retry it (autosave does). The next
    // request that gets a 401 tries the refresh once more.
    const ended = (err as AxiosError)?.response?.status === 401;
    if (ended) logout({ sessionEnded: wasSignedIn });
    return { error: err, ended };
  }
}

/** Refresh the access token, sharing one request with any refresh already in flight (the axios
 * interceptor and the streaming fetch both come through here). */
export async function refreshAccessTokenOnce(): Promise<RefreshResult> {
  refreshing = refreshing ?? refreshAccessToken();
  const result = await refreshing;
  refreshing = null;
  return result;
}

// Public auth endpoints: they never get the Bearer (an expired one would make the server
// 401 the refresh/logout itself) and a 401 from them never triggers a refresh.
// `/api/auth/delete-account` is deliberately NOT listed: it is authenticated, so it needs
// the Bearer, and an expired token there should refresh and retry like any API call.
const AUTH_ENDPOINTS = [
  "/api/auth/login",
  "/api/auth/refresh",
  "/api/auth/register",
  "/api/auth/logout",
  "/api/auth/password-reset",
  "/api/auth/password-reset/confirm",
];

const isAuthEndpoint = (url: string | undefined) => AUTH_ENDPOINTS.some((p) => (url ?? "").includes(p));

/** Attach the JWT to every request and transparently refresh it on 401. */
export function installAuthInterceptors() {
  AXIOS_INSTANCE.interceptors.request.use((config: InternalAxiosRequestConfig) => {
    const token = useAuthStore.getState().accessToken;
    if (token && !isAuthEndpoint(config.url)) config.headers.set("Authorization", `Bearer ${token}`);
    return config;
  });

  AXIOS_INSTANCE.interceptors.response.use(
    (response) => response,
    async (error: AxiosError) => {
      const original = error.config as
        | (InternalAxiosRequestConfig & { _retry?: boolean })
        | undefined;
      const isAuthCall = isAuthEndpoint(original?.url);

      // No access token means no session in use (signed out, or it just ended): a late 401
      // then never starts another refresh, so a failed refresh can't loop.
      const hasSession = useAuthStore.getState().accessToken !== null;
      if (error.response?.status === 401 && original && !original._retry && !isAuthCall && hasSession) {
        original._retry = true;
        const result = await refreshAccessTokenOnce();
        if ("access" in result) {
          original.headers.set("Authorization", `Bearer ${result.access}`);
          return AXIOS_INSTANCE(original);
        }
        // The session is still in use but the refresh couldn't run (429, 5xx, offline): surface that.
        if (!result.ended) return Promise.reject(result.error);
      }
      return Promise.reject(error);
    },
  );
}
