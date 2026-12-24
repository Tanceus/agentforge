import { FormEvent, useState } from "react";
import { Link, Navigate, useNavigate } from "react-router";
import { ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { useServerConfig } from "../lib/useServerConfig";

export function Login() {
  const { user, login, tryDemo } = useAuth();
  const config = useServerConfig();
  const navigate = useNavigate();
  const [email, setEmail] = useState("demo@example.com");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  if (user) return <Navigate to="/" replace />;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void signIn(() => login(email, password));
  }

  async function signIn(start: () => Promise<void>) {
    setPending(true);
    setError("");
    try {
      await start();
      navigate("/");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Login failed");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="auth-screen">
      <form className="auth-card" onSubmit={onSubmit}>
        <p className="eyebrow">AgentForge</p>
        <h1>Sign in</h1>
        <p className="lede">Run agents, follow live task status, and inspect the execution record.</p>
        <label>
          Email
          <input value={email} onChange={(event) => setEmail(event.target.value)} type="email" required autoComplete="username" />
        </label>
        <label>
          Password
          <input
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            type="password"
            required
            autoComplete="current-password"
          />
        </label>
        {error ? <p className="form-error">{error}</p> : null}
        <button className="button" type="submit" disabled={pending}>
          {pending ? "Signing in…" : "Sign in"}
        </button>
        {config?.demo ? (
          <>
            <button className="button secondary" type="button" disabled={pending} onClick={() => signIn(tryDemo)}>
              Try the demo
            </button>
            <p className="fine">Other visitors share the demo account, so do not enter private data.</p>
          </>
        ) : null}
        {config?.registration ? (
          <p className="fine">
            New here? <Link to="/register">Create an account</Link>
          </p>
        ) : null}
      </form>
    </div>
  );
}
