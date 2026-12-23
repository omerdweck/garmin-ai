/**
 * Passkeys (Face ID, a fingerprint, a security key) through the browser's
 * WebAuthn API. The server sends its options as JSON, with binary fields in
 * base64url; the browser wants ArrayBuffers - and the answer goes back the
 * other way. Everything that matters is checked on the server.
 */

import { ApiError, apiGet, apiPost } from "./api";
import { tg } from "./telegram";

export type PasskeyRow = { id: number; name: string; created_at: string; last_used_at: string | null };

/** WebAuthn in a real browser tab. Telegram's in-app view doesn't offer it reliably. */
export function passkeysSupported(): boolean {
  return !tg && typeof window !== "undefined" && "PublicKeyCredential" in window && !!navigator.credentials;
}

function fromB64url(text: string): ArrayBuffer {
  const b64 = text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4);
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  return bytes.buffer;
}

function toB64url(buffer: ArrayBuffer | null): string | null {
  if (!buffer) return null;
  let text = "";
  new Uint8Array(buffer).forEach((b) => (text += String.fromCharCode(b)));
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

/** "The person closed the sheet" is not an error worth a red message. */
function cancelled(err: unknown): boolean {
  return err instanceof DOMException && (err.name === "NotAllowedError" || err.name === "AbortError");
}

const CANCELLED = "הפעולה בוטלה.";

export async function addPasskey(): Promise<void> {
  const { flow, options } = await apiPost<{ flow: string; options: Json }>("/api/web/auth/passkeys/register/start");
  const publicKey: PublicKeyCredentialCreationOptions = {
    ...options,
    challenge: fromB64url(options.challenge),
    user: { ...options.user, id: fromB64url(options.user.id) },
    excludeCredentials: (options.excludeCredentials ?? []).map((c: Json) => ({ ...c, id: fromB64url(c.id) })),
  } as PublicKeyCredentialCreationOptions;

  let credential: PublicKeyCredential;
  try {
    credential = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential;
  } catch (err) {
    if (err instanceof DOMException && err.name === "InvalidStateError") {
      throw new ApiError(400, "המכשיר הזה כבר שמור כמפתח גישה.");
    }
    throw new ApiError(0, cancelled(err) ? CANCELLED : "המכשיר לא הצליח ליצור מפתח גישה.");
  }
  const response = credential.response as AuthenticatorAttestationResponse;
  await apiPost("/api/web/auth/passkeys/register/finish", {
    flow,
    credential: {
      id: credential.id,
      rawId: toB64url(credential.rawId),
      type: credential.type,
      response: {
        clientDataJSON: toB64url(response.clientDataJSON),
        attestationObject: toB64url(response.attestationObject),
        transports: response.getTransports?.() ?? [],
      },
      clientExtensionResults: credential.getClientExtensionResults(),
    },
  });
}

export const listPasskeys = () => apiGet<{ passkeys: PasskeyRow[] }>("/api/web/auth/passkeys").then((r) => r.passkeys);
export const removePasskey = (id: number) => apiPost(`/api/web/auth/passkeys/${id}/delete`);

/** Log in with a passkey - not through apiPost: there is no session yet to refresh. */
export async function loginWithPasskey(): Promise<void> {
  const post = async (path: string, body: unknown) => {
    const res = await fetch(`/api/web/auth/passkeys/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "garmin-ai" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const hebrew = typeof data.detail === "string" && /[֐-׿]/.test(data.detail);
      throw new ApiError(res.status, hebrew ? data.detail : res.status === 429 ? "יותר מדי ניסיונות. אפשר לנסות שוב בעוד כמה דקות." : "הכניסה עם מפתח הגישה נכשלה.");
    }
    return data;
  };

  const { flow, options } = await post("login/start", {});
  const publicKey: PublicKeyCredentialRequestOptions = {
    ...options,
    challenge: fromB64url(options.challenge),
    allowCredentials: (options.allowCredentials ?? []).map((c: Json) => ({ ...c, id: fromB64url(c.id) })),
  } as PublicKeyCredentialRequestOptions;

  let credential: PublicKeyCredential;
  try {
    credential = (await navigator.credentials.get({ publicKey })) as PublicKeyCredential;
  } catch (err) {
    throw new ApiError(0, cancelled(err) ? CANCELLED : "המכשיר לא הצליח להשתמש במפתח הגישה.");
  }
  const response = credential.response as AuthenticatorAssertionResponse;
  await post("login/finish", {
    flow,
    credential: {
      id: credential.id,
      rawId: toB64url(credential.rawId),
      type: credential.type,
      response: {
        clientDataJSON: toB64url(response.clientDataJSON),
        authenticatorData: toB64url(response.authenticatorData),
        signature: toB64url(response.signature),
        userHandle: toB64url(response.userHandle),
      },
      clientExtensionResults: credential.getClientExtensionResults(),
    },
  });
}
