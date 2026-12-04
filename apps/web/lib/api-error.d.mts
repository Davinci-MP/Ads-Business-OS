export const USERNAME_PATTERN: RegExp;
export function usernameProblem(value: string): string;
export function formatValidationDetail(detail: unknown): string | null;
export function formatApiError(status: number, body: unknown): string;
