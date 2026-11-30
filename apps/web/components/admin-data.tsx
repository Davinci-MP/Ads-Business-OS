"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, fetchJson, getAdsCheckData, getSyncedBMs, getVias, type SyncedAdAccount } from "../lib/api";
import type { AssetData, Customer } from "../types/admin";

const initial: AssetData = { accounts: [], bms: [], vias: [], stats: null, customers: [] };
const Context = createContext<{
  data: AssetData;
  loading: boolean;
  customersLoading: boolean;
  errors: string[];
  reload: () => Promise<void>;
  reloadCustomers: () => Promise<void>;
  accountsLoading: boolean;
  accountsError: string | null;
  reloadAccounts: () => Promise<void>;
}>({
  data: initial,
  loading: true,
  customersLoading: true,
  errors: [],
  reload: async () => {},
  reloadCustomers: async () => {},
  accountsLoading: true,
  accountsError: null,
  reloadAccounts: async () => {},
});

export async function loadAllAccounts() {
  const first = await getAdsCheckData({ tab: "accounts", page: 1, page_size: 500 });
  const items = [...(first.items as SyncedAdAccount[])];
  if (first.total_pages > 1) {
    const pages = Array.from({ length: first.total_pages - 1 }, (_, i) => i + 2);
    const settled = await Promise.allSettled(
      pages.map(page => getAdsCheckData({ tab: "accounts", page, page_size: 500 }))
    );
    for (const result of settled) {
      if (result.status !== "fulfilled" || !result.value.items.length) {
        throw new Error("Danh sách TKQC chưa đầy đủ; giữ dữ liệu trước đó.");
      }
      items.push(...(result.value.items as SyncedAdAccount[]));
    }
  }
  return items;
}

export function AdminDataProvider({ children }: { children: ReactNode }) {
  const [data, setData] = useState(initial);
  const [loading, setLoading] = useState(true);
  const [customersLoading, setCustomersLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);
  const [accountsLoading, setAccountsLoading] = useState(true);
  const [accountsError, setAccountsError] = useState<string | null>(null);
  const accountsRequest = useRef<Promise<void> | null>(null);
  const customersRequest = useRef<Promise<void> | null>(null);
  const reloadRequest = useRef<Promise<void> | null>(null);

  const reloadCustomers = useCallback(() => {
    if (customersRequest.current) return customersRequest.current;
    setCustomersLoading(true);
    const request = fetchJson<Customer[]>("/customers")
      .then(customers => {
        setData(previous => ({ ...previous, customers }));
        setErrors(prev => prev.filter(e => !e.startsWith("Khách hàng:")));
      }, (error: unknown) => {
        const message = error instanceof Error ? error.message : "Không thể tải dữ liệu";
        setErrors(prev => [...prev.filter(e => !e.startsWith("Khách hàng:")), `Khách hàng: ${message}`]);
      })
      .finally(() => {
        customersRequest.current = null;
        setCustomersLoading(false);
      });
    customersRequest.current = request;
    return request;
  }, []);

  const reloadAccounts = useCallback(() => {
    if (accountsRequest.current) return accountsRequest.current;
    setAccountsLoading(true);
    const request = loadAllAccounts().then(accounts => {
      setData(previous => ({ ...previous, accounts }));
      setAccountsError(null);
    }, (error: unknown) => {
      const message = error instanceof Error ? error.message : "Không thể tải dữ liệu";
      setAccountsError(error instanceof ApiError && !message.includes(`HTTP ${error.status}`) ? `HTTP ${error.status} · ${message}` : message);
    }).finally(() => {
      accountsRequest.current = null;
      setAccountsLoading(false);
    });
    accountsRequest.current = request;
    return request;
  }, []);

  const reload = useCallback(() => {
    if (reloadRequest.current) return reloadRequest.current;
    setLoading(true);
    const bmsPromise = getSyncedBMs().then(
      res => {
        setData(previous => ({ ...previous, bms: res.bms }));
        setErrors(prev => prev.filter(e => !e.startsWith("BM:")));
      },
      (error: unknown) => {
        const msg = error instanceof Error ? error.message : "Không thể tải dữ liệu";
        setErrors(prev => [...prev.filter(e => !e.startsWith("BM:")), `BM: ${msg}`]);
      },
    );
    const viasPromise = getVias().then(
      res => {
        setData(previous => ({ ...previous, vias: res.vias, stats: res.stats }));
        setErrors(prev => prev.filter(e => !e.startsWith("VIA:")));
      },
      (error: unknown) => {
        const msg = error instanceof Error ? error.message : "Không thể tải dữ liệu";
        setErrors(prev => [...prev.filter(e => !e.startsWith("VIA:")), `VIA: ${msg}`]);
      },
    );
    const request = Promise.allSettled([
      reloadAccounts(),
      reloadCustomers(),
      bmsPromise,
      viasPromise,
    ]).then(() => undefined).finally(() => {
      reloadRequest.current = null;
      setLoading(false);
    });
    reloadRequest.current = request;
    return request;
  }, [reloadAccounts, reloadCustomers]);
  useEffect(() => { void reload(); }, [reload]);
  return <Context.Provider value={{
    data,
    loading,
    customersLoading,
    errors: accountsError ? [`TKQC: ${accountsError}`, ...errors] : errors,
    reload,
    reloadCustomers,
    accountsLoading,
    accountsError,
    reloadAccounts,
  }}>{children}</Context.Provider>;
}
export const useAdminData = () => useContext(Context);
