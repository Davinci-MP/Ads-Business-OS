"use client";

import { useEffect, useState } from "react";
import { fetchJson } from "../../lib/api";

export type CustomerRef = { id: number; name: string };
export type BuyerRef = { id: number; name: string; contact: string | null; linked_customer_id: number | null };

export function useParties() {
  const [customers, setCustomers] = useState<CustomerRef[]>([]);
  const [buyers, setBuyers] = useState<BuyerRef[]>([]);
  const reloadBuyers = () => fetchJson<BuyerRef[]>("/materials/buyers").then(setBuyers).catch(() => undefined);
  useEffect(() => {
    fetchJson<CustomerRef[]>("/customers").then(setCustomers).catch(() => undefined);
    void reloadBuyers();
  }, []);
  return { customers, buyers, reloadBuyers };
}

export function Notice({ text, error }: { text: string; error?: boolean }) {
  if (!text) return null;
  return <p role={error ? "alert" : "status"} className={`text-xs ${error ? "text-red-600" : "text-emerald-700"}`}>{text}</p>;
}

export function errText(e: unknown, fallback = "Không xử lý được."): string {
  return e instanceof Error ? e.message : fallback;
}

export async function copyText(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}

export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [done, setDone] = useState(false);
  return <button type="button" className="btn" onClick={async () => { setDone(await copyText(value)); setTimeout(() => setDone(false), 1500); }}>{done ? "Đã copy" : label}</button>;
}

export const inputCls = "mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-xs";
