import { Avatar, Button, ContentContainer, ContentContainerHeader, ContentContainerSection, EverestProvider, HighlightedIcon, Icon, IconButton, TextField } from "@ceridianhcm/components";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { HashRouter, Link, NavLink, Route, Routes } from "react-router-dom";
import { api, session, SIGNED_OUT } from "./api";
import { BuildDetail } from "./BuildDetail";
import { InlineAlert, initials, TeamsLink } from "./components";
import { Home } from "./Home";
import { useLiveEvents, useMe, useSettings } from "./hooks";

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: true, retry: 1, staleTime: 5_000 } },
});

function SignIn({ onSignedIn }: { onSignedIn: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ready = /^\S+@\S+\.\S+$/.test(email.trim()) && password.length > 0;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      await api.login(email.trim(), password);
      setPassword("");
      onSignedIn();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="br-signin">
      <form onSubmit={submit} className="br-signin__form">
        <ContentContainer id="signin-card" density="spacious">
          <ContentContainerSection id="signin-body">
            <ContentContainerHeader
              id="signin-header"
              title="Sign in to Build Room"
              subtitle="Dayforce agentic feature builds"
              media={<HighlightedIcon id="signin-icon" iconName="rocketship" fill="blue" size="md" />}
              mediaAlignment="top"
            />
            <div className="br-stack">
              <TextField
                id="signin-email"
                label="Work email"
                required
                autocomplete="username"
                value={email}
                onChange={setEmail}
                status={error ? "error" : "default"}
              />
              <TextField
                id="signin-password"
                type="password"
                label="Password"
                required
                autocomplete="current-password"
                value={password}
                onChange={setPassword}
                helpText="Ask your Build Room admin if you don't have an account."
                status={error ? "error" : "default"}
              />
              {error && <InlineAlert tone="error">{error}</InlineAlert>}
              <Button id="signin-submit" type="submit" variant="primary" label={busy ? "Signing in…" : "Sign in"} disabled={busy || !ready} fullWidth />
            </div>
          </ContentContainerSection>
        </ContentContainer>
      </form>
    </main>
  );
}

function Shell() {
  const me = useMe();
  const settings = useSettings();
  const live = useLiveEvents();

  return (
    <div className="br-shell">
      <aside className="br-nav-rail" aria-label="Build Room">
        <Link className="br-brand" to="/" aria-label="Build Room home">
          <HighlightedIcon id="brand-icon" iconName="rocketship" fill="blue" size="sm" />
          <span><strong className="evrBodyText1 evrDemiBold">Build Room</strong><small className="evrCaptionText">Dayforce</small></span>
        </Link>
        <nav className="br-nav" aria-label="Main navigation">
          <NavLink end to="/" className={({ isActive }) => `br-nav__item${isActive ? " is-active" : ""}`}>
            <Icon name="home" size="md" />Build space
          </NavLink>
        </nav>
        <div className="br-nav-rail__footer">
          <p className="br-live evrCaptionText" role="status">
            <span className={`br-live__dot${live ? " is-live" : ""}`} aria-hidden />{live ? "Live updates on" : "Connecting…"}
          </p>
          <div className="br-nav-rail__actions">
            <TeamsLink url={settings.data?.teams_channel_url} label="Open the team's Teams channel" />
          </div>
          {me.data && (
            <div className="br-user">
              <Avatar id="user-avatar" size="sm" initials={initials(me.data.name)} title={me.data.name} />
              <span className="br-user__text"><strong className="evrBodyText2 evrDemiBold">{me.data.name}</strong><small className="evrCaptionText">{me.data.role}</small></span>
              <IconButton id="sign-out" iconName="logout" variant="tertiaryNeutral" size="small" ariaLabel="Sign out" onClick={() => void api.logout()} />
            </div>
          )}
        </div>
      </aside>
      <main id="main-content" className="br-content">
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/builds/:id" element={<BuildDetail />} />
          <Route path="*" element={<div className="br-page-state"><h1 className="evrHeading2">Page not found</h1><Link className="evrHyperlink" to="/">Back to Build space</Link></div>} />
        </Routes>
      </main>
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
