export type DisplayCurrency = "VND" | "USD";

export type FxRates = Record<string, number>;

export const DEFAULT_FX_RATES: FxRates = {
  VND: 1,
  USD: 25450,
  EUR: 27200,
  GBP: 32100,
  THB: 740,
  INR: 300,
  AUD: 16500,
  SGD: 18900,
  JPY: 168,
  CAD: 18100,
  MYR: 5700,
  IDR: 1.6,
  PHP: 435,
  KRW: 18.2,
  TWD: 780,
};

export function hasFxRate(currency: string | null | undefined, fxRates?: FxRates | null): boolean {
  const src = (currency || "VND").trim().toUpperCase();
  if (src === "VND") return true;
  const rates = normalizeFxRates(fxRates);
  return typeof rates[src] === "number" && Number.isFinite(rates[src]) && rates[src] > 0;
}

export function plainAccountId(raw: string | null | undefined): string {
  if (!raw) return "";
  return String(raw).trim().replace(/^act_/i, "");
}

export function normalizeFxRates(rates?: FxRates | null): FxRates {
  const merged: FxRates = { ...DEFAULT_FX_RATES };
  if (rates) {
    for (const [key, val] of Object.entries(rates)) {
      const code = key.trim().toUpperCase();
      const num = Number(val);
      if (code && Number.isFinite(num) && num > 0) {
        merged[code] = num;
      }
    }
  }
  merged.VND = 1;
  return merged;
}

export function convertAmount(
  amount: number | string | null | undefined,
  fromCurrency: string | null | undefined,
  toCurrency: DisplayCurrency,
  fxRates?: FxRates | null,
): number {
  const numeric = Number(amount ?? 0);
  if (!Number.isFinite(numeric)) return 0;
  const src = (fromCurrency || "VND").trim().toUpperCase();
  if (src === toCurrency) return numeric;
  const rates = normalizeFxRates(fxRates);
  const srcToVnd = src === "VND" ? 1 : rates[src];
  if (srcToVnd === undefined || !Number.isFinite(srcToVnd) || srcToVnd <= 0) {
    // Không nhân ngầm với 1 khi thiếu tỷ giá
    return 0;
  }
  const inVnd = numeric * srcToVnd;
  if (toCurrency === "VND") {
    return Math.round(inVnd);
  }
  const usdRate = rates.USD || DEFAULT_FX_RATES.USD;
  return inVnd / usdRate;
}

export function sumConvertedAmounts(
  byCurrency: Record<string, number | string> | null | undefined,
  toCurrency: DisplayCurrency,
  fxRates?: FxRates | null,
): number {
  if (!byCurrency) return 0;
  let total = 0;
  for (const [curr, val] of Object.entries(byCurrency)) {
    total += convertAmount(val, curr, toCurrency, fxRates);
  }
  return toCurrency === "VND" ? Math.round(total) : total;
}

export function formatMoney(
  amount: number | string | null | undefined,
  currency: string = "VND",
): string {
  const numeric = Number(amount ?? 0);
  if (!Number.isFinite(numeric)) return "—";
  const curr = currency.trim().toUpperCase();
  if (curr === "VND") {
    return `${new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 }).format(Math.round(numeric))} ₫`;
  }
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: curr,
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(numeric);
}
