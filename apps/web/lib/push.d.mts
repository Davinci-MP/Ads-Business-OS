export function safeNextPath(next: unknown, fallback?: string): string;
export function loginUrlFor(pathname: string, search?: string): string;
export function parseChatParam(search: string | null | undefined): string | null;
export function urlBase64ToUint8Array(base64: string): Uint8Array;
export type PushUiState = "unsupported" | "ios-install" | "denied" | "server-off" | "off" | "on";
export function pushUiState(input: { hasPush: boolean; isIos: boolean; standalone: boolean; permission: string; serverEnabled: boolean | null; subscribed: boolean }): PushUiState;
export const IOS_INSTALL_HINT: string;
export const DENIED_HINT: string;
