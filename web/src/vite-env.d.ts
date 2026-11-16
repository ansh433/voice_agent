/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_LIVEKIT_AGENT_NAME?: string;
  readonly VITE_TOKEN_ENDPOINT_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
