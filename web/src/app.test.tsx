import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./app";

const sdkMocks = vi.hoisted(() => ({
  agentState: "disconnected",
  connectionState: "disconnected",
  end: vi.fn((): Promise<void> => Promise.resolve()),
  endpoint: vi.fn((endpointUrl: string, options: unknown): object => ({
    endpointUrl,
    options,
  })),
  isMicrophoneEnabled: false,
  isUserSpeaking: false,
  messages: [] as Array<{
    id: string;
    message: string;
    timestamp: number;
    type: "agentTranscript" | "userTranscript";
  }>,
  roomName: "",
  setMicrophoneEnabled: vi.fn((enabled: boolean): Promise<void> => {
    void enabled;
    return Promise.resolve();
  }),
  start: vi.fn((): Promise<void> => Promise.resolve()),
  startError: null as Error | null,
  useSession: vi.fn((tokenSource: unknown, options: unknown): void => {
    void tokenSource;
    void options;
  }),
}));

const fetchMock = vi.fn<typeof fetch>();

vi.mock("livekit-client", () => ({
  ConnectionState: {
    Connected: "connected",
    Reconnecting: "reconnecting",
    SignalReconnecting: "signalReconnecting",
  },
  TokenSource: {
    endpoint: sdkMocks.endpoint,
  },
}));

vi.mock("@livekit/components-react", () => ({
  RoomAudioRenderer: (): React.JSX.Element => (
    <div data-testid="remote-audio-renderer" />
  ),
  SessionProvider: ({ children }: { children: ReactNode }): ReactNode => children,
  StartAudio: ({ label }: { label: string }): React.JSX.Element => (
    <button type="button">{label}</button>
  ),
  useAgent: () => ({
    isPending:
      sdkMocks.agentState === "connecting" || sdkMocks.agentState === "initializing",
    state: sdkMocks.agentState,
  }),
  useIsSpeaking: () => sdkMocks.isUserSpeaking,
  useLocalParticipant: () => ({
    isMicrophoneEnabled: sdkMocks.isMicrophoneEnabled,
    localParticipant: {
      setMicrophoneEnabled: sdkMocks.setMicrophoneEnabled,
    },
  }),
  useSession: (tokenSource: unknown, options: unknown) => {
    sdkMocks.useSession(tokenSource, options);
    return {
      connectionState: sdkMocks.connectionState,
      end: sdkMocks.end,
      isConnected: sdkMocks.connectionState === "connected",
      room: {
        localParticipant: {
          setMicrophoneEnabled: sdkMocks.setMicrophoneEnabled,
        },
        name: sdkMocks.roomName,
      },
      start: async (): Promise<void> => {
        await sdkMocks.start();
        if (sdkMocks.startError !== null) {
          throw sdkMocks.startError;
        }
      },
    };
  },
  useSessionMessages: () => ({ messages: sdkMocks.messages }),
}));

describe("MotorMitra voice console", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  beforeEach(() => {
    sdkMocks.agentState = "disconnected";
    sdkMocks.connectionState = "disconnected";
    sdkMocks.isMicrophoneEnabled = false;
    sdkMocks.isUserSpeaking = false;
    sdkMocks.messages = [];
    sdkMocks.roomName = "";
    sdkMocks.startError = null;
    sdkMocks.end.mockClear();
    sdkMocks.endpoint.mockClear();
    sdkMocks.setMicrophoneEnabled.mockClear();
    sdkMocks.start.mockClear();
    sdkMocks.useSession.mockClear();
    fetchMock.mockReset();
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ access_token: "customer-jwt" }), {
        headers: { "Content-Type": "application/json" },
        status: 200,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
  });

  it("renders the voice-first customer booking landing page", () => {
    render(<App />);

    expect(
      screen.getByRole("heading", {
        name: "Meet Mita, your agent for vehicle servicing.",
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Describe the issue" })).toBeInTheDocument();
    expect(sdkMocks.endpoint).not.toHaveBeenCalled();
  });

  it("connects with an authenticated TokenSource endpoint request", async () => {
    sdkMocks.connectionState = "connected";
    sdkMocks.agentState = "listening";
    sdkMocks.isMicrophoneEnabled = true;
    sdkMocks.roomName = "voice-session-123";
    const user = userEvent.setup();
    render(<App />);

    await submitConnectionForm(user);

    await waitFor(() => expect(sdkMocks.start).toHaveBeenCalledOnce());
    expect(fetchMock).toHaveBeenCalledWith("http://localhost:8000/auth/login", {
      body: JSON.stringify({ password: "demo-password", phone: "+910000000001" }),
      headers: { "Content-Type": "application/json" },
      method: "POST",
    });
    expect(sdkMocks.endpoint).toHaveBeenCalledWith("http://localhost:8000/api/token", {
      headers: { Authorization: "Bearer customer-jwt" },
    });
    expect(sdkMocks.useSession).toHaveBeenCalledWith(expect.any(Object), {
      participantName: "Priya Sharma",
    });
    expect(screen.getAllByText("voice-session-123")).not.toHaveLength(0);
    expect(screen.getByTestId("remote-audio-renderer")).toBeInTheDocument();
    expect(screen.getAllByText("listening")).not.toHaveLength(0);
    expect(screen.queryByText("customer-jwt")).not.toBeInTheDocument();
  });

  it("reports connection errors and permits an explicit retry", async () => {
    sdkMocks.startError = new Error("Token endpoint rejected credentials");
    const user = userEvent.setup();
    render(<App />);

    await submitConnectionForm(user);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Token endpoint rejected credentials");
    await user.click(screen.getByRole("button", { name: "Retry connection" }));
    await waitFor(() => expect(sdkMocks.start).toHaveBeenCalledTimes(2));
  });

  it("disconnects cleanly and clears the active session", async () => {
    sdkMocks.connectionState = "connected";
    sdkMocks.agentState = "listening";
    sdkMocks.isMicrophoneEnabled = true;
    sdkMocks.roomName = "voice-session-456";
    const user = userEvent.setup();
    render(<App />);

    await submitConnectionForm(user);
    const disconnectButton = await screen.findByRole("button", { name: "Disconnect" });
    await waitFor(() => expect(disconnectButton).toBeEnabled());
    await user.click(disconnectButton);

    await waitFor(() => expect(sdkMocks.end).toHaveBeenCalledOnce());
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("voice-session-456")).not.toBeInTheDocument();
  });

  it("toggles the published microphone track", async () => {
    sdkMocks.connectionState = "connected";
    sdkMocks.agentState = "listening";
    sdkMocks.isMicrophoneEnabled = true;
    const user = userEvent.setup();
    render(<App />);

    await submitConnectionForm(user);
    const microphoneButton = await screen.findByRole("button", {
      name: /Mute microphone/,
    });
    await waitFor(() => expect(microphoneButton).toBeEnabled());
    await user.click(microphoneButton);

    expect(sdkMocks.setMicrophoneEnabled).toHaveBeenCalledWith(false);
  });
});

async function submitConnectionForm(
  user: ReturnType<typeof userEvent.setup>,
): Promise<void> {
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await user.type(screen.getByLabelText("Your name"), "  Priya Sharma  ");
  await user.type(screen.getByLabelText("Phone number"), "  +910000000001  ");
  await user.type(screen.getByLabelText("Password"), "demo-password");
  await user.click(screen.getByRole("button", { name: /Start voice conversation/ }));
}
