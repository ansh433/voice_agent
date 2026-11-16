import { lazy, Suspense, useState } from "react";
import type { FormEvent } from "react";

const VoiceSession = lazy(() =>
  import("./voice-session").then(({ VoiceSession: SessionComponent }) => ({
    default: SessionComponent,
  })),
);

const TOKEN_ENDPOINT_URL =
  import.meta.env.VITE_TOKEN_ENDPOINT_URL ?? "http://localhost:8000/api/token";
const AGENT_NAME =
  import.meta.env.VITE_LIVEKIT_AGENT_NAME ?? "motor-mitra-service-desk";

interface SessionCredentials {
  accessToken: string;
  participantName: string;
}

/** Render the MotorMitra browser voice console. */
export function App(): React.JSX.Element {
  const [sessionCredentials, setSessionCredentials] = useState<SessionCredentials | null>(null);

  if (sessionCredentials !== null) {
    return (
      <Suspense fallback={<SessionLoading participantName={sessionCredentials.participantName} />}>
        <VoiceSession
          accessToken={sessionCredentials.accessToken}
          agentName={AGENT_NAME}
          onSessionClosed={() => setSessionCredentials(null)}
          participantName={sessionCredentials.participantName}
          tokenEndpointUrl={TOKEN_ENDPOINT_URL}
        />
      </Suspense>
    );
  }

  return (
    <BookingLanding
      agentName={AGENT_NAME}
      onConnect={setSessionCredentials}
      tokenEndpointUrl={TOKEN_ENDPOINT_URL}
    />
  );
}

function SessionLoading({ participantName }: { participantName: string }): React.JSX.Element {
  return (
    <main className="session-loading" aria-live="polite">
      <span className="loading-mark" aria-hidden="true" />
      <p className="section-label">MotorMitra / live assistant</p>
      <h1>Getting Mita ready.</h1>
      <p>Connecting a private service conversation for {participantName}.</p>
    </main>
  );
}

interface BookingLandingProps {
  agentName: string;
  onConnect: (credentials: SessionCredentials) => void;
  tokenEndpointUrl: string;
}

function BookingLanding({ agentName, onConnect, tokenEndpointUrl }: BookingLandingProps): React.JSX.Element {
  const [isAccessOpen, setIsAccessOpen] = useState(false);
  const openConversation = (): void => setIsAccessOpen(true);

  return (
    <main className="concierge-page" id="main-content">
      <header className="concierge-header">
        <a className="concierge-wordmark" href="#main-content" aria-label="MotorMitra home">
          <span className="brand-name">motor<span>mitra</span></span>
        </a>
        <button className="sign-in-action" onClick={openConversation} type="button">
          Sign in <span aria-hidden="true">↗</span>
        </button>
      </header>

      <section className="concierge-layout" aria-labelledby="hero-heading">
        <div className="concierge-intro">
          <h1 id="hero-heading">Meet <em>Mita</em>, your agent for vehicle servicing.</h1>
        </div>

        <div className="voice-stage" aria-label="Start a voice booking with Mita">
          <div className="voice-experience">
            <div className="voice-orb" aria-hidden="true">
              <div className="voice-bars">
                <span /><span /><span /><span /><span /><span /><span />
                <span /><span /><span /><span /><span /><span />
              </div>
            </div>
          </div>

          <button className="start-conversation" onClick={openConversation} type="button">
            <span>Start a voice conversation</span>
            <span className="start-mic" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path d="M12 15.5a4 4 0 0 0 4-4V7a4 4 0 0 0-8 0v4.5a4 4 0 0 0 4 4Z" />
                <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M9 21h6" />
              </svg>
            </span>
          </button>
        </div>
      </section>

      <section className="service-cards" aria-label="Service options">
        <div className="service-cards-grid">
          <article className="service-card">
            <span>01</span>
            <h3>Describe the issue</h3>
            <p>Tell Mita what you’re hearing, feeling, or seeing. She’ll help identify the right service.</p>
          </article>
          <article className="service-card">
            <span>02</span>
            <h3>Book the service</h3>
            <p>Find an available time for your vehicle and get the next step ready.</p>
          </article>
          <article className="service-card">
            <span>03</span>
            <h3>Reschedule or cancel</h3>
            <p>Need to change plans? Ask Mita to find another time or cancel an appointment.</p>
          </article>
        </div>
      </section>

      {isAccessOpen ? <AccessDialog agentName={agentName} onClose={() => setIsAccessOpen(false)} onConnect={onConnect} tokenEndpointUrl={tokenEndpointUrl} /> : null}
    </main>
  );
}

interface AccessDialogProps extends BookingLandingProps {
  onClose: () => void;
}

function AccessDialog({ agentName, onClose, onConnect, tokenEndpointUrl }: AccessDialogProps): React.JSX.Element {
  const [participantName, setParticipantName] = useState("");
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const connectToVoiceRoom = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setError(null);
    setIsSubmitting(true);
    try {
      const response = await fetch(tokenEndpointUrl.replace(/\/api\/token$/, "/auth/login"), {
        body: JSON.stringify({ password, phone: phone.trim() }),
        headers: { "Content-Type": "application/json" },
        method: "POST",
      });
      if (!response.ok) throw new Error("Login failed. Check your phone number and password.");
      const body: unknown = await response.json();
      if (typeof body !== "object" || body === null || !("access_token" in body) || typeof body.access_token !== "string") throw new Error("Login response was invalid.");
      onConnect({ accessToken: body.access_token, participantName: participantName.trim() });
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : "Login failed. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="access-backdrop" role="presentation">
      <section aria-labelledby="access-heading" aria-modal="true" className="access-dialog" role="dialog">
        <button aria-label="Close sign in" className="dialog-close" onClick={onClose} type="button">×</button>
        <p className="section-label">Secure customer access</p>
        <h2 id="access-heading">Let’s get your service conversation started.</h2>
        <p className="dialog-summary">Sign in once, then Mita can securely look up your vehicle and available appointments.</p>
        <form onSubmit={(event) => void connectToVoiceRoom(event)}>
          <label htmlFor="participant-name">Your name</label>
          <input autoComplete="name" id="participant-name" maxLength={128} onChange={(event) => setParticipantName(event.target.value)} placeholder="e.g. Priya Sharma" required value={participantName} />
          <label htmlFor="phone">Phone number</label>
          <input autoComplete="tel" id="phone" onChange={(event) => setPhone(event.target.value)} placeholder="Your registered number" required type="tel" value={phone} />
          <label htmlFor="password">Password</label>
          <input autoComplete="current-password" id="password" onChange={(event) => setPassword(event.target.value)} required type="password" value={password} />
          <button className="dialog-submit" disabled={isSubmitting} type="submit">{isSubmitting ? "Connecting…" : "Start voice conversation"} <span aria-hidden="true">→</span></button>
          {error !== null ? <p className="dialog-error" role="alert">{error}</p> : null}
        </form>
        <p className="dialog-note">You are connecting to {agentName}. Your token is short-lived and is never shown in the browser.</p>
      </section>
    </div>
  );
}
