export function getSessionToken(): string | null;
export function getSessionUser(): any;
export function saveSession(token: string, user: unknown): void;
export function clearSession(): void;
