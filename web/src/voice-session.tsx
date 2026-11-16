import {
  RoomAudioRenderer,
  SessionProvider,
  StartAudio,
  useAgent,
  useIsSpeaking,
  useLocalParticipant,
  useSession,
  useSessionMessages,
} from "@livekit/components-react";
import type {
  ReceivedMessage,
  UseAgentReturn,
  UseSessionReturn,
} from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { createTokenSource } from "./token-source";

type TraceKind =
  | "connection"
  | "agent"
  | "user"
  | "session"
  | "user-transcript"
  | "agent-transcript"
  | "error";

interface TraceEntry {
  detail: string;
  id: string;
  kind: TraceKind;
  occurredAt: number;
  title: string;
}

interface VoiceSessionProps {
  agentName: string;
  accessToken: string;
  onSessionClosed: () => void;
  participantName: string;
  tokenEndpointUrl: string;
}

/** Mount a managed LiveKit voice session for one participant. */
export function VoiceSession({
  agentName,
  accessToken,
  onSessionClosed,
  participantName,
  tokenEndpointUrl,
}: VoiceSessionProps): React.JSX.Element {
  const tokenSource = useMemo(
    () => createTokenSource(tokenEndpointUrl, accessToken),
    [accessToken, tokenEndpointUrl],
  );
  const session = useSession(tokenSource, { participantName });

  return (
    <SessionProvider session={session}>
      <SessionConsole
        agentName={agentName}
        onSessionClosed={onSessionClosed}
        participantName={participantName}
        session={session}
        tokenEndpointUrl={tokenEndpointUrl}
      />
    </SessionProvider>
  );
}

interface SessionConsoleProps {
  agentName: string;
  onSessionClosed: () => void;
  participantName: string;
  session: UseSessionReturn;
  tokenEndpointUrl: string;
}

function SessionConsole({
  agentName,
  onSessionClosed,
  participantName,
  session,
  tokenEndpointUrl,
}: SessionConsoleProps): React.JSX.Element {
  const agent = useAgent(session);
  const { localParticipant, isMicrophoneEnabled } = useLocalParticipant({
    room: session.room,
  });
  const isUserSpeaking = useIsSpeaking(localParticipant);
  const { messages } = useSessionMessages(session);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [isSessionActionPending, setIsSessionActionPending] = useState(true);
  const hasRequestedInitialConnection = useRef(false);
  const sessionHeading = useRef<HTMLHeadingElement>(null);

  const userState = session.isConnected
    ? isMicrophoneEnabled
      ? isUserSpeaking
        ? "speaking"
        : "ready"
      : "muted"
    : "offline";
  const traceEntries = useSessionTrace({
    agent,
    connectionState: session.connectionState,
    error: sessionError,
    messages,
    roomName: session.room.name,
    userState,
  });

  const connectToVoiceRoom = useCallback(async (): Promise<void> => {
    setIsSessionActionPending(true);
    setSessionError(null);
    try {
      await session.start({
        tracks: {
          microphone: {
            enabled: true,
            publishOptions: { preConnectBuffer: true },
          },
        },
      });
    } catch (error: unknown) {
      setSessionError(describeUnknownError(error));
    } finally {
      setIsSessionActionPending(false);
    }
  }, [session]);

  useEffect(() => {
    sessionHeading.current?.focus();
  }, []);

  useEffect(() => {
    if (hasRequestedInitialConnection.current) {
      return;
    }
    hasRequestedInitialConnection.current = true;
    void connectToVoiceRoom();
  }, [connectToVoiceRoom]);

  const disconnectFromVoiceRoom = async (): Promise<void> => {
    setIsSessionActionPending(true);
    setSessionError(null);
    try {
      await session.end();
      onSessionClosed();
    } catch (error: unknown) {
      setSessionError(describeUnknownError(error));
      setIsSessionActionPending(false);
    }
  };

  const toggleMicrophone = async (): Promise<void> => {
    setIsSessionActionPending(true);
    setSessionError(null);
    try {
      await localParticipant.setMicrophoneEnabled(!isMicrophoneEnabled);
    } catch (error: unknown) {
      setSessionError(describeUnknownError(error));
    } finally {
      setIsSessionActionPending(false);
    }
  };

  const retryConnection = (): void => {
    void connectToVoiceRoom();
  };

  return (
    <main className="console-shell">
      <RoomAudioRenderer room={session.room} />
      <StartAudio className="audio-permission" label="Enable agent audio" room={session.room} />

      <header className="console-header">
        <div>
          <p className="section-label">MotorMitra / Live voice</p>
          <h1 ref={sessionHeading} tabIndex={-1}>
            Session control
          </h1>
        </div>
        <div className="header-route" aria-label="Current route">
          <span>{participantName}</span>
          <span aria-hidden="true">→</span>
          <strong>{agentName}</strong>
        </div>
      </header>

      <p className="sr-only" aria-live="polite">
        Connection {readableState(session.connectionState)}, agent {readableState(agent.state)},
        microphone {userState}.
      </p>

      {sessionError !== null ? (
        <div className="error-banner" role="alert">
          <div>
            <strong>Session error</strong>
            <span>{sessionError}</span>
          </div>
          <button disabled={isSessionActionPending} onClick={retryConnection} type="button">
            Retry connection
          </button>
        </div>
      ) : null}

      <section className="instrument-panel" aria-labelledby="instrument-heading">
        <div className="instrument-intro">
          <h2 id="instrument-heading">Live instruments</h2>
          <p>SDK state, reported without interpretation.</p>
        </div>
        <dl className="state-readout">
          <StateReadout
            description="Room transport"
            label="Connection"
            state={readableState(session.connectionState)}
            tone={connectionTone(session.connectionState)}
          />
          <StateReadout
            description="Voice worker"
            label="Agent"
            state={readableState(agent.state)}
            tone={agentTone(agent)}
          />
          <StateReadout
            description="Local microphone"
            label="You"
            state={readableState(userState)}
            tone={userTone(userState)}
          />
        </dl>
      </section>

      <div className="console-grid">
        <section className="control-bay" aria-labelledby="controls-heading">
          <div className="panel-heading">
            <div>
              <h2 id="controls-heading">Session controls</h2>
              <p>Microphone publication and room lifecycle.</p>
            </div>
            <span className={session.isConnected ? "live-lamp is-on" : "live-lamp"}>
              {session.isConnected ? "Live" : "Standby"}
            </span>
          </div>

          <div className="control-actions">
            <button
              className="microphone-control"
              disabled={!session.isConnected || isSessionActionPending}
              onClick={() => void toggleMicrophone()}
              type="button"
            >
              <span className="control-icon" aria-hidden="true">
                {isMicrophoneEnabled ? "●" : "○"}
              </span>
              <span>
                <strong>{isMicrophoneEnabled ? "Mute microphone" : "Enable microphone"}</strong>
                <small>{isMicrophoneEnabled ? "Published to room" : "Audio input paused"}</small>
              </span>
            </button>

            <button
              className="disconnect-control"
              disabled={isSessionActionPending}
              onClick={() => void disconnectFromVoiceRoom()}
              type="button"
            >
              Disconnect
            </button>
          </div>

          <dl className="session-details">
            <div>
              <dt>Session ID</dt>
              <dd>{session.room.name || "Waiting for room"}</dd>
            </div>
            <div>
              <dt>Participant</dt>
              <dd>{participantName}</dd>
            </div>
            <div>
              <dt>Expected agent</dt>
              <dd>{agentName}</dd>
            </div>
            <div>
              <dt>Token endpoint</dt>
              <dd>{tokenEndpointUrl}</dd>
            </div>
          </dl>

          <p className="privacy-note">
            The development bearer token is held only for this connection and is excluded from
            the trace.
          </p>
        </section>

        <TracePanel entries={traceEntries} />
      </div>
    </main>
  );
}

interface StateReadoutProps {
  description: string;
  label: string;
  state: string;
  tone: "neutral" | "active" | "warning" | "danger";
}

function StateReadout({
  description,
  label,
  state,
  tone,
}: StateReadoutProps): React.JSX.Element {
  return (
    <div className={`state-cell state-${tone}`}>
      <dt>{label}</dt>
      <dd>
        <span className="state-dot" aria-hidden="true" />
        {state}
      </dd>
      <span>{description}</span>
    </div>
  );
}

interface TracePanelProps {
  entries: TraceEntry[];
}

function TracePanel({ entries }: TracePanelProps): React.JSX.Element {
  const traceEnd = useRef<HTMLDivElement>(null);

  useEffect(() => {
    traceEnd.current?.scrollIntoView({ block: "nearest" });
  }, [entries]);

  return (
    <section className="trace-panel" aria-labelledby="trace-heading">
      <div className="panel-heading">
        <div>
          <h2 id="trace-heading">Chronological trace</h2>
          <p>State changes and SDK transcript streams.</p>
        </div>
        <span className="event-count">{entries.length} events</span>
      </div>

      <ol className="trace-list" aria-live="polite" aria-relevant="additions text">
        {entries.map((entry) => (
          <li className={`trace-entry trace-${entry.kind}`} key={entry.id}>
            <time dateTime={new Date(entry.occurredAt).toISOString()}>
              {formatTraceTime(entry.occurredAt)}
            </time>
            <div>
              <strong>{entry.title}</strong>
              <p>{entry.detail}</p>
            </div>
          </li>
        ))}
      </ol>
      <div ref={traceEnd} />
    </section>
  );
}

interface SessionTraceInput {
  agent: UseAgentReturn;
  connectionState: UseSessionReturn["connectionState"];
  error: string | null;
  messages: ReceivedMessage[];
  roomName: string;
  userState: string;
}

function useSessionTrace({
  agent,
  connectionState,
  error,
  messages,
  roomName,
  userState,
}: SessionTraceInput): TraceEntry[] {
  const [entries, setEntries] = useState<TraceEntry[]>([]);
  const nextEntryNumber = useRef(0);

  const recordStateChange = useCallback(
    (kind: TraceKind, title: string, detail: string): void => {
      nextEntryNumber.current += 1;
      const nextEntry: TraceEntry = {
        detail,
        id: `state-${nextEntryNumber.current}`,
        kind,
        occurredAt: Date.now(),
        title,
      };
      setEntries((currentEntries) => [...currentEntries, nextEntry]);
    },
    [],
  );

  useEffect(() => {
    recordStateChange(
      "connection",
      "Connection state",
      readableState(connectionState),
    );
  }, [connectionState, recordStateChange]);

  useEffect(() => {
    recordStateChange("agent", "Agent state", readableState(agent.state));
  }, [agent.state, recordStateChange]);

  useEffect(() => {
    recordStateChange("user", "User state", readableState(userState));
  }, [recordStateChange, userState]);

  useEffect(() => {
    if (roomName.length > 0) {
      recordStateChange("session", "Session assigned", roomName);
    }
  }, [recordStateChange, roomName]);

  useEffect(() => {
    if (error !== null) {
      recordStateChange("error", "Session error", error);
    }
  }, [error, recordStateChange]);

  return useMemo(() => {
    const transcriptEntries = messages.map((message): TraceEntry => {
      const isUserMessage = message.type === "userTranscript";
      return {
        detail: message.message,
        id: `transcript-${message.id}`,
        kind: isUserMessage ? "user-transcript" : "agent-transcript",
        occurredAt: normalizeMessageTimestamp(message.timestamp),
        title: isUserMessage ? "You said" : "Agent said",
      };
    });

    return [...entries, ...transcriptEntries].sort(
      (firstEntry, secondEntry) => firstEntry.occurredAt - secondEntry.occurredAt,
    );
  }, [entries, messages]);
}

function normalizeMessageTimestamp(timestamp: number): number {
  return timestamp < 10_000_000_000 ? timestamp * 1_000 : timestamp;
}

function formatTraceTime(timestamp: number): string {
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(timestamp);
}

function readableState(state: string): string {
  return state.replaceAll("-", " ");
}

function connectionTone(
  state: UseSessionReturn["connectionState"],
): StateReadoutProps["tone"] {
  if (state === ConnectionState.Connected) {
    return "active";
  }
  if (
    state === ConnectionState.Reconnecting ||
    state === ConnectionState.SignalReconnecting
  ) {
    return "warning";
  }
  return "neutral";
}

function agentTone(agent: UseAgentReturn): StateReadoutProps["tone"] {
  if (agent.state === "failed") {
    return "danger";
  }
  if (agent.state === "listening" || agent.state === "speaking") {
    return "active";
  }
  if (agent.state === "thinking" || agent.isPending) {
    return "warning";
  }
  return "neutral";
}

function userTone(userState: string): StateReadoutProps["tone"] {
  if (userState === "speaking" || userState === "ready") {
    return "active";
  }
  if (userState === "muted") {
    return "warning";
  }
  return "neutral";
}

function describeUnknownError(error: unknown): string {
  if (error instanceof Error && error.message.length > 0) {
    return error.message;
  }
  return "The voice session could not complete the requested operation.";
}
