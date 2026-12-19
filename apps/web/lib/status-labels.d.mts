export type Tone = "success" | "warning" | "danger" | "info" | "neutral";
export const TONES: Tone[];
export const KNOWN_STATUS_CODES: string[];
export function statusInfo(code: unknown): { label: string; tone: Tone; code: string };
