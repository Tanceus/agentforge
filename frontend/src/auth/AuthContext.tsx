import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError, clearTokens, getAccessToken, setTokens, type TokenResponse, type User } from "../api/client";

type AuthState = {
  user: User | null;
  loading: boolean;
  error: string | null;
  retry: () => void;
  login: (email: string, password: string) => Promise<void>;
  tryDemo: () => Promise<void>;
  register: (fullName: string, email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

function storeSession(payload: TokenResponse): User {
  setTokens(payload.access_token, payload.refresh_token);
  return payload.user;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  async function refreshUser() {
    const me = await api<User>("/api/v1/auth/me");
    setUser(me);
  }

  function loadSession() {
    setError(null);
    if (!getAccessToken()) {
      setLoading(false);
      return;
    }
    setLoading(true);
    refreshUser()
      .catch((cause: unknown) => {
        // Only a 401 means the session is over. An outage must not sign the user out.
        if (cause instanceof ApiError && cause.status === 401) clearTokens();
        else setError(cause instanceof Error ? cause.message : "Could not check your session");
      })
      .finally(() => setLoading(false));
  }

  useEffect(loadSession, []);

  const value = useMemo<AuthState>(
    () => ({
      user,
      loading,
      error,
      retry: loadSession,
      refreshUser,
      async login(email, password) {
        const payload = await api<TokenResponse>("/api/v1/auth/login", {
          method: "POST",
          body: { email, password },
        });
        setUser(storeSession(payload));
      },
      async tryDemo() {
        setUser(storeSession(await api<TokenResponse>("/api/v1/auth/demo", { method: "POST" })));
      },
      async register(fullName, email, password) {
        const payload = await api<TokenResponse>("/api/v1/auth/register", {
          method: "POST",
          body: { full_name: fullName, email, password },
        });
        setUser(storeSession(payload));
      },
      async logout() {
        const refresh = localStorage.getItem("agentforge_refresh_token");
        try {
          if (refresh) {
            await api("/api/v1/auth/logout", { method: "POST", body: { refresh_token: refresh } });
          }
        } finally {
          clearTokens();
          setUser(null);
        }
      },
    }),
    [user, loading, error],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider is missing");
  return value;
}
