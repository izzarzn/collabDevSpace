import { Button, ContentContainer, ContentContainerHeader, ContentContainerSection, EverestProvider, HighlightedIcon, Icon, IconButton, TextField } from "@ceridianhcm/components";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ComponentProps, type FormEvent } from "react";
import { HashRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, session, SIGNED_OUT } from "./api";
import { BuildDetail } from "./BuildDetail";
import { CopyButton, InlineAlert, ProfileMenu, timeAgo, upperFirst } from "./components";
import { Home } from "./Home";
import { useLiveEvents, useMe } from "./hooks";

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: true, retry: 1, staleTime: 5_000 } },
});

const MIN_PASSWORD = 8;

// Everest TextField has no show/hide option, so an Everest IconButton sits over the right end of the input.
function PasswordField({ id, label, value, onChange, autocomplete, helpText, status }: {
  id: string; label: string; value: string; onChange: (value: string) => void;
  autocomplete: ComponentProps<typeof TextField>["autocomplete"]; helpText?: string; status: "default" | "error";
}) {
  const [shown, setShown] = useState(false);
  return (
    <div className="br-password">
      <TextField id={id} type={shown ? "text" : "password"} label={label} required autocomplete={autocomplete}
        value={value} onChange={onChange} helpText={helpText} status={status} />
      <IconButton id={`${id}-toggle`} type="button" className="br-password__toggle" iconName={shown ? "view" : "viewOff"}
        variant="tertiaryNeutral" size="small" ariaLabel={shown ? "Hide password" : "Show password"} ariaPressed={shown}
        onClick={() => setShown(!shown)} />
    </div>
  );
}

function SignIn({ onSignedIn }: { onSignedIn: () => void }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [created, setCreated] = useState<{ name: string; agentToken: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const signup = mode === "signup";
  const emailOk = /^\S+@\S+\.\S+$/.test(email.trim());
  const mismatch = signup && confirm.length > 0 && confirm !== password;
  const ready = emailOk && (signup ? password.length >= MIN_PASSWORD && confirm === password : password.length > 0);

  function switchMode(next: "signin" | "signup") {
    setMode(next);
    setError(null);
    setPassword("");
    setConfirm("");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      if (signup) {
        const account = await api.signup(email.trim(), password);
        setCreated({ name: account.name, agentToken: account.agent_token });
      } else {
        await api.login(email.trim(), password);
        onSignedIn();
      }
      setPassword("");
      setConfirm("");
    } catch (err) {
      setError(err instanceof Error ? err.message : signup ? "Sign-up failed." : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  if (created) {
    return (
      <main className="br-signin">
        <div className="br-signin__form">
          <ContentContainer id="signup-done" density="spacious">
            <ContentContainerSection id="signup-done-body">
              <ContentContainerHeader
                id="signup-done-header"
                title={`Welcome, ${created.name}`}
                subtitle="Your account is ready. Next time, sign in with your email and password."
                media={<HighlightedIcon id="signup-done-icon" iconName="check" fill="green" size="md" />}
                mediaAlignment="top"
              />
              <div className="br-stack">
                <InlineAlert tone="warning">
                  This VS Code agent token is shown only once. Copy it into the "buildroom" MCP server settings in VS Code if you run agents.
                </InlineAlert>
                <code className="br-token">{created.agentToken}</code>
                <CopyButton text={created.agentToken} label="Copy agent token" />
                <Button id="signup-continue" variant="primary" label="Continue to Build Space" onClick={onSignedIn} fullWidth />
              </div>
            </ContentContainerSection>
          </ContentContainer>
        </div>
      </main>
    );
  }

  return (
    <main className="br-signin">
      <form onSubmit={submit} className="br-signin__form" noValidate>
        <ContentContainer id="signin-card" density="spacious">
          <ContentContainerSection id="signin-body">
            <ContentContainerHeader
              id="signin-header"
              title={signup ? "Create Your CollabDevSpace Account" : "Sign In to CollabDevSpace"}
              subtitle="Dayforce agentic feature builds"
              media={<HighlightedIcon id="signin-icon" iconName="people" fill="blue" size="md" />}
              mediaAlignment="top"
            />
            <div className="br-stack">
              <TextField
                id="signin-email"
                label="Work email"
                required
                autocomplete={signup ? "email" : "username"}
                value={email}
                onChange={setEmail}
                status={error ? "error" : "default"}
              />
              <PasswordField
                id="signin-password"
                label="Password"
                autocomplete={signup ? "new-password" : "current-password"}
                value={password}
                onChange={setPassword}
                helpText={signup ? `At least ${MIN_PASSWORD} characters.` : undefined}
                status={error ? "error" : "default"}
              />
              {signup && (
                <PasswordField
                  id="signup-confirm"
                  label="Confirm password"
                  autocomplete="new-password"
                  value={confirm}
                  onChange={setConfirm}
                  status={mismatch ? "error" : "default"}
                  helpText={mismatch ? "Passwords do not match." : undefined}
                />
              )}
              {error && <InlineAlert tone="error">{error}</InlineAlert>}
              <Button
                id="signin-submit"
                type="submit"
                variant="primary"
                label={busy ? (signup ? "Creating account…" : "Signing in…") : signup ? "Create account" : "Sign in"}
                disabled={busy || !ready}
                fullWidth
              />
              <p className="br-signin__switch evrBodyText2">
                {signup ? "Already have an account?" : "New to CollabDevSpace?"}
                <Button
                  id="signin-switch"
                  variant="tertiary"
                  size="small"
                  label={signup ? "Sign in" : "Create an account"}
                  onClick={() => switchMode(signup ? "signin" : "signup")}
                />
              </p>
            </div>
          </ContentContainerSection>
        </ContentContainer>
      </form>
    </main>
  );
}

function RecentBuilds() {
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  const location = useLocation();
  const focused = location.pathname === "/" ? new URLSearchParams(location.search).get("build") : null;
  const list = (runs.data ?? []).slice().sort((a, b) => b.created_at.localeCompare(a.created_at));
  const [expanded, setExpanded] = useState(true);
  return (
    <nav className="br-recent" aria-label="Recent Builds">
      <button type="button" className="br-nav__item br-recent__toggle" aria-expanded={expanded} aria-controls="recent-builds-list"
        onClick={() => setExpanded(!expanded)}>
        <HighlightedIcon id="recent-builds-icon" iconName="timeUndo" fill="blue" size="sm" shape="square" />
        <span className="br-recent__label">Recent Builds</span>
        <Icon name={expanded ? "chevronUp" : "chevronDown"} size="sm" fill={expanded ? "--evr-interactive-primary-default" : undefined} />
      </button>
      {expanded && (list.length ? (
        <ul id="recent-builds-list" className="br-recent__list">
          {list.map((r) => (
            <li key={r.id}>
              <Link to={`/?build=${encodeURIComponent(r.id)}`} className={`br-recent__item evrBodyText2${focused === r.id ? " is-active" : ""}`}
                aria-current={focused === r.id ? "true" : undefined} title={`${upperFirst(r.title)} · ${timeAgo(r.created_at)}`}>
                {upperFirst(r.title)}
              </Link>
            </li>
          ))}
        </ul>
      ) : <p id="recent-builds-list" className="evrCaptionText br-muted br-recent__empty">{runs.isLoading ? "Loading…" : "No builds yet."}</p>)}
    </nav>
  );
}

function Shell() {
  const me = useMe();
  useLiveEvents();
  const [navOpen, setNavOpen] = useState(false);

  return (
    <div className="br-app">
      <header className="br-header">
        <div className="br-header__start">
          <IconButton id="nav-toggle" iconName="menu" variant="tertiaryNeutral" size="large"
            ariaLabel={navOpen ? "Hide navigation" : "Show navigation"} ariaExpanded={navOpen} ariaControls="app-nav"
            onClick={() => setNavOpen(!navOpen)} />
          <Link className="br-brand" to="/" aria-label="CollabDevSpace home">
            <HighlightedIcon id="brand-icon" iconName="people" fill="blue" size="sm" />
            <span className="evrHeading3">CollabDevSpace</span>
          </Link>
        </div>
        <div className="br-header__end">
          {me.data && <ProfileMenu me={me.data} />}
        </div>
      </header>
      <div className={`br-shell${navOpen ? "" : " br-shell--nav-hidden"}`}>
        <aside id="app-nav" className="br-nav-rail" aria-label="CollabDevSpace" hidden={!navOpen}>
          <nav className="br-nav" aria-label="Main navigation">
            <NavLink end to="/" className={({ isActive }) => `br-nav__item${isActive ? " is-active" : ""}`}>
              <Icon name="home" size="md" />Build Space
            </NavLink>
          </nav>
          <RecentBuilds />
        </aside>
        <main id="main-content" className="br-content">
          <Routes>
            <Route path="/" element={<Home />} />
            <Route path="/builds/:id" element={<BuildDetail />} />
            <Route path="*" element={<div className="br-page-state"><h1 className="evrHeading2">Page Not Found</h1><Link className="evrHyperlink" to="/">Back to Build Space</Link></div>} />
          </Routes>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  const [signedIn, setSignedIn] = useState(Boolean(session.token()));
  useEffect(() => {
    const onSignOut = () => {
      queryClient.clear();
      setSignedIn(false);
    };
    window.addEventListener(SIGNED_OUT, onSignOut);
    return () => window.removeEventListener(SIGNED_OUT, onSignOut);
  }, []);

  if (!signedIn) return <EverestProvider id="everest-root"><SignIn onSignedIn={() => setSignedIn(true)} /></EverestProvider>;
  return (
    <EverestProvider id="everest-root">
      <QueryClientProvider client={queryClient}>
        <HashRouter>
          <Shell />
        </HashRouter>
      </QueryClientProvider>
    </EverestProvider>
  );
}
