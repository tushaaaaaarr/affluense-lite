import { useState } from "react";
import { CircleAlert, Eye, EyeOff, LoaderCircle, LogIn } from "lucide-react";
import { api, apiError, errorDetail } from "./shared";

export default function Login({ onSignedIn }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const response = await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim(), password }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(errorDetail(body, "Could not sign in."));
      setPassword("");
      onSignedIn(body);
    } catch (reason) {
      setError(apiError(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-shell">
      <section className="login-card" aria-labelledby="login-heading">
        <span className="wordmark"><span className="mark"><span /></span><span>affluense<span className="wordmark-lite">lite</span></span></span>
        <h1 id="login-heading">Sign in</h1>
        <p>For invited relationship managers. Ask your admin for an account.</p>
        <form onSubmit={submit}>
          <label htmlFor="login-email">Work email</label>
          <input id="login-email" type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} required autoFocus />
          <label htmlFor="login-password">Password</label>
          <div className="password-field">
            <input id="login-password" type={showPassword ? "text" : "password"} autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required />
            <button className="password-toggle" type="button" aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword} title={showPassword ? "Hide password" : "Show password"} onClick={() => setShowPassword((visible) => !visible)}>
              {showPassword ? <EyeOff size={17} /> : <Eye size={17} />}
            </button>
          </div>
          {error && <div className="error-message" role="alert"><CircleAlert size={16} /> {error}</div>}
          <button className="analyze-button" type="submit" disabled={busy}>
            {busy ? <LoaderCircle className="spin" size={17} /> : <LogIn size={17} />} {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </section>
    </main>
  );
}
