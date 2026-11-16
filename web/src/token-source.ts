import { TokenSource } from "livekit-client";
import type { TokenSourceEndpoint } from "livekit-client";

/** Build the authenticated standard LiveKit endpoint token source. */
export function createTokenSource(
  tokenEndpointUrl: string,
  accessToken: string,
): TokenSourceEndpoint {
  return TokenSource.endpoint(tokenEndpointUrl, {
    headers: {
      Authorization: `Bearer ${accessToken}`,
    },
  });
}
