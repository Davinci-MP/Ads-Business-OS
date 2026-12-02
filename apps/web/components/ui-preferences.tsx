"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { fetchJson, putJson } from "../lib/api";
import { DEFAULT_FX_RATES, normalizeFxRates, type DisplayCurrency, type FxRates } from "../lib/currency";
import type { Customer } from "../types/admin";

export type UiPreferences = {
  display_currency: DisplayCurrency;
  fx_rates: FxRates;
  dashboard_date: string;
  dashboard_date_from: string;
  dashboard_date_to: string;
  customers_month: string;
  staff_month: string;
  filters: Record<string, unknown>;
};

const STORAGE_KEY = "adsos.ui_prefs";

function defaultUiPreferences(): UiPreferences {
  return {
    display_currency: "VND",
    fx_rates: { ...DEFAULT_FX_RATES },
    dashboard_date: "",
    dashboard_date_from: "",
    dashboard_date_to: "",
    customers_month: "",
    staff_month: "",
    filters: {},
  };
}

function readLocalPrefs(): UiPreferences {
  const base = defaultUiPreferences();
  if (typeof window === "undefined") return base;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return base;
    const parsed = JSON.parse(raw) as Partial<UiPreferences>;
    return {
      display_currency: parsed.display_currency === "USD" ? "USD" : "VND",
      fx_rates: normalizeFxRates(parsed.fx_rates),
      dashboard_date: typeof parsed.dashboard_date === "string" ? parsed.dashboard_date : "",
      dashboard_date_from: typeof parsed.dashboard_date_from === "string" ? parsed.dashboard_date_from : "",
      dashboard_date_to: typeof parsed.dashboard_date_to === "string" ? parsed.dashboard_date_to : "",
      customers_month: typeof parsed.customers_month === "string" ? parsed.customers_month : "",
      staff_month: typeof parsed.staff_month === "string" ? parsed.staff_month : "",
      filters: parsed.filters && typeof parsed.filters === "object" ? parsed.filters : {},
    };
  } catch {
    return base;
  }
}

function writeLocalPrefs(prefs: UiPreferences) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // ignore storage quota errors
  }
}

export const PAGE_CACHE_TTL_MS = 120_000;

export type PageCacheEntry<T = unknown> = {
  data: T;
  updatedAt: number;
};

type UiPreferencesContextValue = {
  prefs: UiPreferences;
  displayCurrency: DisplayCurrency;
  fxRates: FxRates;
  setDisplayCurrency: (currency: DisplayCurrency) => void;
  updatePreferences: (patch: Partial<UiPreferences>) => Promise<void>;
  customersCacheByMonth: Record<string, Customer[]>;
  setCustomersCacheForMonth: (monthKey: string, rows: Customer[]) => void;
  customerReportCache: Record<string, unknown>;
  setCustomerReportCache: (cacheKey: string, report: unknown) => void;
  invalidateCustomersCache: () => void;
  getPageCache: <T>(key: string) => PageCacheEntry<T> | undefined;
  setPageCache: <T>(key: string, data: T) => void;
  invalidatePageCache: (prefix?: string) => void;
};

const UiPreferencesContext = createContext<UiPreferencesContextValue>({
  prefs: defaultUiPreferences(),
  displayCurrency: "VND",
  fxRates: DEFAULT_FX_RATES,
  setDisplayCurrency: () => {},
  updatePreferences: async () => {},
  customersCacheByMonth: {},
  setCustomersCacheForMonth: () => {},
  customerReportCache: {},
  setCustomerReportCache: () => {},
  invalidateCustomersCache: () => {},
  getPageCache: () => undefined,
  setPageCache: () => {},
  invalidatePageCache: () => {},
});

export function UiPreferencesProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<UiPreferences>(() => readLocalPrefs());
  const [customersCacheByMonth, setCustomersCacheByMonth] = useState<Record<string, Customer[]>>({});
  const [customerReportCache, setCustomerReportCacheState] = useState<Record<string, unknown>>({});
  const pageCacheRef = useRef<Record<string, PageCacheEntry>>({});
  const mountedRef = useRef(true);

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      const navEntries = window.performance?.getEntriesByType?.("navigation") as PerformanceNavigationTiming[] | undefined;
      const isReload = navEntries?.[0]?.type === "reload";
      if (isReload) {
        for (let i = window.sessionStorage.length - 1; i >= 0; i--) {
          const k = window.sessionStorage.key(i);
          if (k && k.startsWith("adsos.page_cache.dashboard:")) {
            window.sessionStorage.removeItem(k);
          }
        }
      }
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    fetchJson<Partial<UiPreferences>>("/preferences/ui", { signal: controller.signal })
      .then((remote: Partial<UiPreferences>) => {
        if (!mountedRef.current || !remote) return;
        setPrefs((prev) => {
          const merged: UiPreferences = {
            display_currency: remote.display_currency === "USD" ? "USD" : remote.display_currency === "VND" ? "VND" : prev.display_currency,
            fx_rates: normalizeFxRates(remote.fx_rates || prev.fx_rates),
            dashboard_date: typeof remote.dashboard_date === "string" && remote.dashboard_date ? remote.dashboard_date : prev.dashboard_date,
            dashboard_date_from: typeof remote.dashboard_date_from === "string" && remote.dashboard_date_from ? remote.dashboard_date_from : prev.dashboard_date_from,
            dashboard_date_to: typeof remote.dashboard_date_to === "string" && remote.dashboard_date_to ? remote.dashboard_date_to : prev.dashboard_date_to,
            customers_month: typeof remote.customers_month === "string" && remote.customers_month ? remote.customers_month : prev.customers_month,
            staff_month: typeof remote.staff_month === "string" && remote.staff_month ? remote.staff_month : prev.staff_month,
            filters: remote.filters && typeof remote.filters === "object" ? { ...prev.filters, ...remote.filters } : prev.filters,
          };
          writeLocalPrefs(merged);
          return merged;
        });
      })
      .catch(() => {
        // Ignore when unauthenticated or offline; localStorage remains active
      });
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, []);

  const updatePreferences = useCallback(async (patch: Partial<UiPreferences>) => {
    await putJson("/preferences/ui", patch);
    setPrefs((prev) => {
      const next: UiPreferences = {
        ...prev,
        ...patch,
        display_currency:
          patch.display_currency === "USD"
            ? "USD"
            : patch.display_currency === "VND"
              ? "VND"
              : prev.display_currency,
        fx_rates: patch.fx_rates ? normalizeFxRates(patch.fx_rates) : prev.fx_rates,
        filters: patch.filters ? { ...prev.filters, ...patch.filters } : prev.filters,
      };
      writeLocalPrefs(next);
      return next;
    });
    if (patch.fx_rates !== undefined || patch.display_currency !== undefined) {
      setCustomersCacheByMonth({});
      setCustomerReportCacheState({});
    }
  }, []);

  const setDisplayCurrency = useCallback(
    (currency: DisplayCurrency) => {
      void updatePreferences({ display_currency: currency }).catch(() => null);
    },
    [updatePreferences],
  );

  const setCustomersCacheForMonth = useCallback((monthKey: string, rows: Customer[]) => {
    setCustomersCacheByMonth((prev) => ({ ...prev, [monthKey]: rows }));
  }, []);

  const setCustomerReportCache = useCallback((cacheKey: string, report: unknown) => {
    setCustomerReportCacheState((prev) => ({ ...prev, [cacheKey]: report }));
  }, []);

  const invalidateCustomersCache = useCallback(() => {
    setCustomersCacheByMonth({});
    setCustomerReportCacheState({});
    for (const k of Object.keys(pageCacheRef.current)) {
      if (k.startsWith("customers:") || k.startsWith("dashboard:")) {
        delete pageCacheRef.current[k];
      }
    }
  }, []);

  const getPageCache = useCallback(<T,>(key: string): PageCacheEntry<T> | undefined => {
    const inMem = pageCacheRef.current[key] as PageCacheEntry<T> | undefined;
    if (inMem) return inMem;
    if (typeof window !== "undefined" && key.startsWith("dashboard:")) {
      try {
        const raw = window.sessionStorage.getItem(`adsos.page_cache.${key}`);
        if (raw) {
          const parsed = JSON.parse(raw) as PageCacheEntry<T>;
          if (parsed && parsed.data) {
            pageCacheRef.current[key] = parsed;
            return parsed;
          }
        }
      } catch {
        // ignore
      }
    }
    return undefined;
  }, []);

  const setPageCache = useCallback(<T,>(key: string, data: T) => {
    const entry = { data, updatedAt: Date.now() };
    pageCacheRef.current[key] = entry;
    if (typeof window !== "undefined" && key.startsWith("dashboard:")) {
      try {
        window.sessionStorage.setItem(`adsos.page_cache.${key}`, JSON.stringify(entry));
      } catch {
        // ignore quota errors
      }
    }
  }, []);

  const invalidatePageCache = useCallback((prefix?: string) => {
    if (!prefix) {
      pageCacheRef.current = {};
      return;
    }
    for (const k of Object.keys(pageCacheRef.current)) {
      if (k.startsWith(prefix)) {
        delete pageCacheRef.current[k];
      }
    }
  }, []);

  return (
    <UiPreferencesContext.Provider
      value={{
        prefs,
        displayCurrency: prefs.display_currency,
        fxRates: prefs.fx_rates,
        setDisplayCurrency,
        updatePreferences,
        customersCacheByMonth,
        setCustomersCacheForMonth,
        customerReportCache,
        setCustomerReportCache,
        invalidateCustomersCache,
        getPageCache,
        setPageCache,
        invalidatePageCache,
      }}
    >
      {children}
    </UiPreferencesContext.Provider>
  );
}

export function useUiPreferences() {
  return useContext(UiPreferencesContext);
}

export function usePersistentState<T>(storageKey: string, initialValue: T): [T, (next: T | ((prev: T) => T)) => void] {
  const [value, setValue] = useState<T>(() => {
    if (typeof window === "undefined") return initialValue;
    try {
      const raw = window.localStorage.getItem(storageKey);
      return raw !== null ? (JSON.parse(raw) as T) : initialValue;
    } catch {
      return initialValue;
    }
  });

  const setPersistent = useCallback(
    (next: T | ((prev: T) => T)) => {
      setValue((prev) => {
        const resolved = typeof next === "function" ? (next as (p: T) => T)(prev) : next;
        if (typeof window !== "undefined") {
          try {
            window.localStorage.setItem(storageKey, JSON.stringify(resolved));
          } catch {
            // ignore
          }
        }
        return resolved;
      });
    },
    [storageKey],
  );

  return [value, setPersistent];
}
