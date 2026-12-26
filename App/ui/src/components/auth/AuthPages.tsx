/**
 * Built-in auth screens: first-run setup, sign-in, invite-based sign-up, and
 * forgot-password instructions (recovery is an admin reset; this instance has no mail).
 *
 * Rendered by `main.tsx` before the app shell mounts. The form sits in the chat column;
 * the canvas column is the agent's face. The server owns every rule (password policy,
 * invite requirement, throttling) and the error message it returns is shown verbatim.
 */
import { useState, type FormEvent } from "react";
import { SignInButton } from "@clerk/react";
import type { Me } from "../../state/types";
import { login, setupFirstAccount, signup, type Credentials } from "../../services/localAuth";
import logoUrl from "../../../../assets/pona-flow-white.svg";
import { SignedOutLayout } from "./SignedOutLayout";
import "./auth.css";

type Mode = "setup" | "login" | "signup" | "recover";

interface AuthPagesProps {
  /** Start on the setup page (fresh instance) or the sign-in page. */
  initialMode: "setup" | "login";
  openSignup: boolean;
  onSignedIn: (me: Me) => void;
}

const COPY: Record<Mode, { title: string; blurb: string; submit: string; busy: string }> = {
  setup: {
    title: "set up pona flow",
    blurb:
      "create the first account for this instance. it becomes the instance administrator " +
      "and can invite everyone else.",
    submit: "create admin account",
    busy: "creating..."
  },
  login: {
    title: "sign in",
    blurb: "use the email and password for your account on this instance.",
    submit: "sign in",
    busy: "signing in..."
  },
  signup: {
    title: "create your account",
    blurb:
      "use the email address a space admin invited. your account is attached to that " +
      "invitation as soon as it is created.",
    submit: "create account",
    busy: "creating..."
  },
  recover: {
    title: "forgot your password?",
    blurb:
      "this instance does not send reset email. ask an instance administrator to set a " +
      "new password for your account from space settings → users.",
    submit: "",
    busy: ""
  }
};

export function AuthPages({ initialMode, openSignup, onSignedIn }: AuthPagesProps) {
  const [mode, setMode] = useState<Mode>(initialMode);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const copy = COPY[mode];
  const wantsName = mode === "setup" || mode === "signup";
  const isRecover = mode === "recover";

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy || isRecover) return;
    setError(null);
    setBusy(true);
    const credentials: Credentials = {
      email: email.trim(),
      password,
      displayName: displayName.trim() || undefined
    };
    try {
      const action = mode === "setup" ? setupFirstAccount : mode === "signup" ? signup : login;
      const me = await action(credentials);
      onSignedIn(me);
    } catch (e) {
      setError(e instanceof Error ? e.message : "something went wrong.");
    } finally {
      setBusy(false);
    }
  }

  function switchMode(next: Mode) {
    setMode(next);
    setError(null);
    setPassword("");
  }

  return (
    <SignedOutLayout>
      <form className="authCard screenFade" key={mode} onSubmit={handleSubmit} noValidate>
        <img className="authLogo" src={logoUrl} alt="" aria-hidden="true" />
        <h1>{copy.title}</h1>
        <p className="muted">{copy.blurb}</p>

        {isRecover ? (
          <>
            <p className="muted">
              if you are the instance administrator and cannot sign in, someone with access
              to the server can run{" "}
              <code>python tools/reset_password.py you@example.com</code>.
            </p>
            <p className="authSwitch muted">
              <button type="button" className="linkButton" onClick={() => switchMode("login")}>
                back to sign in
              </button>
            </p>
          </>
        ) : (
          <>
            {wantsName ? (
              <label className="field">
                <span>name</span>
                <input
                  type="text"
                  autoComplete="name"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="how you want to appear to teammates"
                  disabled={busy}
                />
              </label>
            ) : null}

            <div className="authFields">
              <div className="authInlineField">
                <span className="authInlineTip" />
                <label className="authInlineLabel" htmlFor="auth-email">
                  email:
                </label>
                <div className="authInlineControl">
                  <input
                    id="auth-email"
                    type="email"
                    autoComplete="username"
                    required
                    autoFocus
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    disabled={busy}
                  />
                </div>
              </div>
              <div className="authInlineField">
                <span className="authInlineTip" />
                <label className="authInlineLabel" htmlFor="auth-password">
                  password:
                </label>
                <div className="authInlineControl">
                  <input
                    id="auth-password"
                    type="password"
                    autoComplete={mode === "login" ? "current-password" : "new-password"}
                    required
                    minLength={mode === "login" ? undefined : 10}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    disabled={busy}
                  />
                </div>
              </div>
            </div>
            {mode !== "login" ? <small className="muted">at least 10 characters.</small> : null}

            {error ? (
              <p className="authError" role="alert">
                {error}
              </p>
            ) : null}

            <button type="submit" className="btnPrimary" disabled={busy || !email.trim() || !password}>
              {busy ? copy.busy : copy.submit}
            </button>

            {mode === "login" ? (
              <>
                <p className="authSwitch muted">
                  <button
                    type="button"
                    className="linkButton"
                    data-testid="auth-forgot-password"
                    onClick={() => switchMode("recover")}
                  >
                    forgot password?
                  </button>
                </p>
                <p className="authSwitch muted">
                  {openSignup ? "new here?" : "have an invitation?"}{" "}
                  <button type="button" className="linkButton" onClick={() => switchMode("signup")}>
                    create an account
                  </button>
                </p>
              </>
            ) : null}
            {mode === "signup" ? (
              <p className="authSwitch muted">
                already have an account?{" "}
                <button type="button" className="linkButton" onClick={() => switchMode("login")}>
                  sign in
                </button>
              </p>
            ) : null}
          </>
        )}
      </form>
    </SignedOutLayout>
  );
}

/** Clerk mode: same canvas face, with the hosted sign-in started from the chat column. */
export function ClerkSignInGate() {
  return (
    <SignedOutLayout>
      <div className="authCard">
        <img className="authLogo" src={logoUrl} alt="" aria-hidden="true" />
        <h1>sign in</h1>
        <p className="muted">use your account to open a space and talk with the agent.</p>
        <SignInButton mode="redirect">
          <button type="button" className="btnPrimary">
            sign in
          </button>
        </SignInButton>
      </div>
    </SignedOutLayout>
  );
}

/** Shown when `/api/auth/status` itself cannot be reached (API down or misconfigured). */
export function ApiUnreachable({ onRetry }: { onRetry: () => void }) {
  return (
    <SignedOutLayout>
      <div className="authCard">
        <h1>cannot reach the pona flow api</h1>
        <p className="muted">
          the browser loaded the app but <code>/api/auth/status</code> did not answer. if you
          just started the server, give it a few seconds; otherwise check that the api process
          is running and that this page is served from the same origin.
        </p>
        <button type="button" className="btnPrimary" onClick={onRetry}>
          retry
        </button>
      </div>
    </SignedOutLayout>
  );
}
