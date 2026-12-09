import { Button, ContentContainer, ContentContainerHeader, ContentContainerSection, Divider, EverestProvider, HighlightedIcon, Icon, IconButton, Tag, TextField } from "@ceridianhcm/components";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { HashRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, session, SIGNED_OUT } from "./api";
import { BuildDetail } from "./BuildDetail";
import { CopyButton, InlineAlert, ProfileMenu, timeAgo } from "./components";
import { Home } from "./Home";
import { useLiveEvents, useMe } from "./hooks";

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: true, retry: 1, staleTime: 5_000 } },
});

const MIN_PASSWORD = 12;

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
                  This VS Code agent token is shown only once. Copy it into your Build Room MCP settings if you run agents.
                </InlineAlert>
                <code className="br-token">{created.agentToken}</code>
                <CopyButton text={created.agentToken} label="Copy agent token" />
                <Button id="signup-continue" variant="primary" label="Continue to Build space" onClick={onSignedIn} fullWidth />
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
              title={signup ? "Create your Build Room account" : "Sign in to Build Room"}
              subtitle="Dayforce agentic feature builds"
              media={<HighlightedIcon id="signin-icon" iconName="rocketship" fill="blue" size="md" />}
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
              <TextField
                id="signin-password"
                type="password"
                label="Password"
                required
                autocomplete={signup ? "new-password" : "current-password"}
                value={password}
                onChange={setPassword}
                helpText={signup ? `At least ${MIN_PASSWORD} characters.` : undefined}
                status={error ? "error" : "default"}
              />
              {signup && (
                <TextField
                  id="signup-confirm"
                  type="password"
                  label="Confirm password"
                  required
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
                {signup ? "Already have an account?" : "New to Build Room?"}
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
    <nav className="br-recent" aria-label="Recent builds">
      <button type="button" className="br-nav__item br-recent__toggle" aria-expanded={expanded} aria-controls="recent-builds-list"
        onClick={() => setExpanded(!expanded)}>
        <HighlightedIcon id="recent-builds-icon" iconName="timeUndo" fill="blue" size="sm" shape="square" />
        <span className="br-recent__label">Recent builds</span>
        <Icon name={expanded ? "chevronUp" : "chevronDown"} size="sm" fill={expanded ? "--evr-interactive-primary-default" : undefined} />
      </button>
      {expanded && (list.length ? (
        <ul id="recent-builds-list" className="br-recent__list">
          {list.map((r) => (
            <li key={r.id}>
              <Link to={`/?build=${encodeURIComponent(r.id)}`} className={`br-recent__item evrBodyText2${focused === r.id ? " is-active" : ""}`}
                aria-current={focused === r.id ? "true" : undefined} title={`${r.title} · ${timeAgo(r.created_at)}`}>
                {r.title}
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
  const live = useLiveEvents();
  const [navOpen, setNavOpen] = useState(false);

  return (
    <div className="br-app">
      <header className="br-header">
        <div className="br-header__start">
          <IconButton id="nav-toggle" iconName="menu" variant="tertiaryNeutral" size="large"
            ariaLabel={navOpen ? "Hide navigation" : "Show navigation"} ariaExpanded={navOpen} ariaControls="app-nav"
            onClick={() => setNavOpen(!navOpen)} />
          <Link className="br-brand" to="/" aria-label="Build Room home">
            <HighlightedIcon id="brand-icon" iconName="rocketship" fill="blue" size="sm" />
            <span className="evrHeading3">Build Room</span>
          </Link>
          <Divider vertical variant="lowEmp" className="br-header__divider" />
          <span className="br-header__product evrBodyText1 br-muted">Dayforce</span>
        </div>
        <div className="br-header__end">
          <span role="status">
            <Tag id="live-status" label={live ? "Live updates on" : "Connecting…"} status={live ? "success" : "default"} startIcon="broadcast" />
          </span>
          {me.data && <ProfileMenu me={me.data} />}
        </div>
      </header>
      <div className={`br-shell${navOpen ? "" : " br-shell--nav-hidden"}`}>
        <aside id="app-nav" className="br-nav-rail" aria-label="Build Room" hidden={!navOpen}>
          <nav className="br-nav" aria-label="Main navigation">
            <NavLink end to="/" className={({ isActive }) => `br-nav__item${isActive ? " is-active" : ""}`}>
              <Icon name="home" size="md" />Build space
            </NavLink>
          </nav>
          <RecentBuilds />
        </aside>
        <main id="main-content" className="br-content">
          <Routes>
            <Route path="/" element={<Home />} />
            <Route path="/builds/:id" element={<BuildDetail />} />
            <Route path="*" element={<div className="br-page-state"><h1 className="evrHeading2">Page not found</h1><Link className="evrHyperlink" to="/">Back to Build space</Link></div>} />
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
