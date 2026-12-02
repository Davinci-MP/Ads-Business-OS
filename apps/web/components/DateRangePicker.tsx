"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

export type DateRangeValue = {
  dateFrom: string;
  dateTo: string;
};

type PresetKey =
  | "today"
  | "yesterday"
  | "today_and_yesterday"
  | "last7"
  | "last14"
  | "last28"
  | "last30"
  | "thisMonth"
  | "lastMonth"
  | "custom";

const PRESETS: Array<{ key: PresetKey; label: string }> = [
  { key: "today", label: "Hôm nay" },
  { key: "yesterday", label: "Hôm qua" },
  { key: "today_and_yesterday", label: "Hôm nay và hôm qua" },
  { key: "last7", label: "7 ngày qua" },
  { key: "last14", label: "14 ngày qua" },
  { key: "last28", label: "28 ngày qua" },
  { key: "last30", label: "30 ngày qua" },
  { key: "thisMonth", label: "Tháng này" },
  { key: "lastMonth", label: "Tháng trước" },
  { key: "custom", label: "Tùy chỉnh" },
];

const WEEKDAYS = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"];
const MONTH_NAMES = [
  "Tháng 1", "Tháng 2", "Tháng 3", "Tháng 4", "Tháng 5", "Tháng 6",
  "Tháng 7", "Tháng 8", "Tháng 9", "Tháng 10", "Tháng 11", "Tháng 12",
];

export function todayInHCM(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Ho_Chi_Minh",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function shiftIsoDate(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function formatDisplayDate(iso: string): string {
  if (!iso || iso.length < 10) return "—";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

function parseYM(iso: string): { year: number; month: number } {
  const [y, m] = iso.split("-").map(Number);
  return { year: y || 2026, month: (m || 1) - 1 };
}

function addMonths(ym: { year: number; month: number }, delta: number): { year: number; month: number } {
  const total = ym.year * 12 + ym.month + delta;
  return { year: Math.floor(total / 12), month: ((total % 12) + 12) % 12 };
}

function buildMonthDays(year: number, month: number): Array<string | null> {
  const firstDay = new Date(Date.UTC(year, month, 1));
  const mondayBasedOffset = (firstDay.getUTCDay() + 6) % 7;
  const daysInMonth = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const cells: Array<string | null> = [];
  for (let i = 0; i < mondayBasedOffset; i++) cells.push(null);
  for (let day = 1; day <= daysInMonth; day++) {
    cells.push(`${year}-${String(month + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`);
  }
  return cells;
}

function presetToRange(key: PresetKey, today: string): DateRangeValue {
  if (key === "today") return { dateFrom: today, dateTo: today };
  if (key === "yesterday") {
    const y = shiftIsoDate(today, -1);
    return { dateFrom: y, dateTo: y };
  }
  if (key === "today_and_yesterday") {
    return { dateFrom: shiftIsoDate(today, -1), dateTo: today };
  }
  if (key === "last7") return { dateFrom: shiftIsoDate(today, -6), dateTo: today };
  if (key === "last14") return { dateFrom: shiftIsoDate(today, -13), dateTo: today };
  if (key === "last28") return { dateFrom: shiftIsoDate(today, -27), dateTo: today };
  if (key === "last30") return { dateFrom: shiftIsoDate(today, -29), dateTo: today };
  if (key === "thisMonth") {
    return { dateFrom: `${today.slice(0, 7)}-01`, dateTo: today };
  }
  if (key === "lastMonth") {
    const { year, month } = parseYM(today);
    const prev = addMonths({ year, month }, -1);
    const lastDay = new Date(Date.UTC(prev.year, prev.month + 1, 0)).getUTCDate();
    const ymStr = `${prev.year}-${String(prev.month + 1).padStart(2, "0")}`;
    return { dateFrom: `${ymStr}-01`, dateTo: `${ymStr}-${String(lastDay).padStart(2, "0")}` };
  }
  return { dateFrom: today, dateTo: today };
}

function detectPreset(dateFrom: string, dateTo: string, today: string): PresetKey {
  for (const p of PRESETS) {
    if (p.key === "custom") continue;
    const r = presetToRange(p.key, today);
    if (r.dateFrom === dateFrom && r.dateTo === dateTo) return p.key;
  }
  return "custom";
}

export function DateRangePicker({
  dateFrom,
  dateTo,
  onApply,
}: {
  dateFrom: string;
  dateTo: string;
  onApply: (next: DateRangeValue) => void;
}) {
  const today = useMemo(() => todayInHCM(), []);
  const [open, setOpen] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [draftFrom, setDraftFrom] = useState(dateFrom || today);
  const [draftTo, setDraftTo] = useState(dateTo || today);
  const [pickingEnd, setPickingEnd] = useState(false);
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const [activePreset, setActivePreset] = useState<PresetKey>(() => detectPreset(dateFrom || today, dateTo || today, today));
  const [leftYM, setLeftYM] = useState<{ year: number; month: number }>(() => {
    const base = parseYM(dateTo || today);
    return addMonths(base, -1);
  });
  const [coords, setCoords] = useState<{ top: number; left: number; width: number }>({
    top: 80,
    left: 24,
    width: 710,
  });

  const triggerRef = useRef<HTMLButtonElement>(null);
  const popupRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    setDraftFrom(dateFrom || today);
    setDraftTo(dateTo || today);
    setActivePreset(detectPreset(dateFrom || today, dateTo || today, today));
  }, [dateFrom, dateTo, today]);

  const updatePosition = useCallback(() => {
    if (!triggerRef.current || typeof window === "undefined") return;
    const rect = triggerRef.current.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const margin = 12;
    const popupWidth = Math.min(710, vw - margin * 2);
    const estHeight = popupRef.current?.offsetHeight || 420;

    let left = rect.right - popupWidth;
    if (left < margin) left = rect.left;
    if (left + popupWidth > vw - margin) left = vw - popupWidth - margin;
    if (left < margin) left = margin;

    let top = rect.bottom + 8;
    if (top + estHeight > vh - margin && rect.top - estHeight - 8 >= margin) {
      top = rect.top - estHeight - 8;
    } else if (top + estHeight > vh - margin) {
      top = Math.max(margin, vh - estHeight - margin);
    }

    setCoords({ top, left, width: popupWidth });
  }, []);

  useEffect(() => {
    if (!open) return;
    updatePosition();
    const raf = window.requestAnimationFrame(updatePosition);

    const handleMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        popupRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const handleViewportChange = () => updatePosition();

    document.addEventListener("mousedown", handleMouseDown);
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("resize", handleViewportChange);
    window.addEventListener("scroll", handleViewportChange, true);
    return () => {
      window.cancelAnimationFrame(raf);
      document.removeEventListener("mousedown", handleMouseDown);
      document.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("resize", handleViewportChange);
      window.removeEventListener("scroll", handleViewportChange, true);
    };
  }, [open, updatePosition]);

  const rightYM = useMemo(() => addMonths(leftYM, 1), [leftYM]);
  const years = useMemo(() => {
    const curYear = Number(today.slice(0, 4));
    const list: number[] = [];
    for (let y = curYear - 3; y <= curYear + 1; y++) list.push(y);
    return list;
  }, [today]);

  const handleDayClick = (iso: string) => {
    if (iso > today) return;
    setActivePreset("custom");
    if (!pickingEnd) {
      setDraftFrom(iso);
      setDraftTo(iso);
      setPickingEnd(true);
    } else {
      if (iso < draftFrom) {
        setDraftTo(draftFrom);
        setDraftFrom(iso);
      } else {
        setDraftTo(iso);
      }
      setPickingEnd(false);
    }
  };

  const handlePresetClick = (key: PresetKey) => {
    setActivePreset(key);
    setPickingEnd(false);
    if (key === "custom") return;
    const next = presetToRange(key, today);
    setDraftFrom(next.dateFrom);
    setDraftTo(next.dateTo);
    setLeftYM(addMonths(parseYM(next.dateTo), -1));
  };

  const buttonLabel = useMemo(() => {
    const matched = PRESETS.find((p) => p.key !== "custom" && detectPreset(dateFrom, dateTo, today) === p.key);
    const rangeText =
      dateFrom === dateTo
        ? formatDisplayDate(dateFrom)
        : `${formatDisplayDate(dateFrom)} – ${formatDisplayDate(dateTo)}`;
    return matched ? `${matched.label}: ${rangeText}` : rangeText;
  }, [dateFrom, dateTo, today]);

  const previewEnd = pickingEnd && hoverDate && hoverDate >= draftFrom ? hoverDate : draftTo;

  const renderMonth = (ym: { year: number; month: number }, isLeft: boolean) => {
    const cells = buildMonthDays(ym.year, ym.month);
    return (
      <div className="w-[236px]">
        <div className="mb-2 flex items-center justify-between gap-1">
          {isLeft ? (
            <button
              type="button"
              onClick={() => setLeftYM((prev) => addMonths(prev, -1))}
              className="rounded border border-slate-300 px-2 py-1 text-xs font-bold text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
              aria-label="Tháng trước"
            >
              ‹
            </button>
          ) : (
            <span className="w-6" />
          )}
          <div className="flex items-center gap-1">
            <select
              aria-label="Chọn tháng"
              value={ym.month}
              onChange={(e) => {
                const nextMonth = Number(e.target.value);
                setLeftYM(isLeft ? { year: ym.year, month: nextMonth } : addMonths({ year: ym.year, month: nextMonth }, -1));
              }}
              className="rounded border border-slate-300 bg-white px-1.5 py-1 text-xs font-semibold text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
            >
              {MONTH_NAMES.map((name, idx) => (
                <option key={name} value={idx}>{name}</option>
              ))}
            </select>
            <select
              aria-label="Chọn năm"
              value={ym.year}
              onChange={(e) => {
                const nextYear = Number(e.target.value);
                setLeftYM(isLeft ? { year: nextYear, month: ym.month } : addMonths({ year: nextYear, month: ym.month }, -1));
              }}
              className="rounded border border-slate-300 bg-white px-1.5 py-1 text-xs font-semibold text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
            >
              {years.map((y) => (
                <option key={y} value={y}>{y}</option>
              ))}
            </select>
          </div>
          {!isLeft ? (
            <button
              type="button"
              onClick={() => setLeftYM((prev) => addMonths(prev, 1))}
              className="rounded border border-slate-300 px-2 py-1 text-xs font-bold text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
              aria-label="Tháng sau"
            >
              ›
            </button>
          ) : (
            <span className="w-6" />
          )}
        </div>
        <div className="grid grid-cols-7 gap-0.5 text-center text-[10px] font-bold text-slate-500">
          {WEEKDAYS.map((w) => (
            <div key={w} className="py-1">{w}</div>
          ))}
        </div>
        <div className="grid grid-cols-7 gap-0.5 text-center text-xs">
          {cells.map((iso, idx) => {
            if (!iso) return <div key={`empty-${idx}`} className="h-7" />;
            const disabled = iso > today;
            const isStart = iso === draftFrom;
            const isEnd = iso === previewEnd;
            const inRange = iso > draftFrom && iso < previewEnd;
            return (
              <button
                key={iso}
                type="button"
                disabled={disabled}
                onMouseEnter={() => { if (pickingEnd && !disabled) setHoverDate(iso); }}
                onClick={() => handleDayClick(iso)}
                className={`h-7 rounded text-xs font-semibold tabular-nums transition ${
                  disabled
                    ? "cursor-not-allowed text-slate-300 dark:text-slate-600"
                    : isStart || isEnd
                    ? "bg-[#2563eb] text-white font-bold"
                    : inRange
                    ? "bg-blue-100 text-blue-900 dark:bg-blue-950/60 dark:text-blue-200"
                    : "text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800"
                }`}
              >
                {Number(iso.slice(8, 10))}
              </button>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <div className="relative inline-block">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="btn flex items-center gap-2 text-xs font-bold"
        style={{
          background: "var(--surface-2)",
          color: "var(--ink)",
          borderColor: "var(--line)",
        }}
      >
        <span aria-hidden="true">📅</span>
        <span className="tabular-nums">{buttonLabel}</span>
        <span className="text-[10px] opacity-70">▾</span>
      </button>

      {open && mounted && createPortal(
        <div
          ref={popupRef}
          style={{
            position: "fixed",
            top: `${coords.top}px`,
            left: `${coords.left}px`,
            width: `${coords.width}px`,
            zIndex: 9999,
            background: "var(--surface)",
            color: "var(--ink)",
            borderColor: "var(--line)",
          }}
          className="max-h-[calc(100vh-24px)] overflow-y-auto rounded-xl border p-4 shadow-2xl"
        >
          <div className="flex flex-col gap-4 md:flex-row">
            {/* Cột trái: Preset nhanh */}
            <div className="w-full shrink-0 border-b border-slate-200 pb-3 md:w-44 md:border-b-0 md:border-r md:pb-0 md:pr-3 dark:border-slate-800">
              <div className="mb-2 text-[10px] font-bold uppercase tracking-wider text-slate-500">
                Khoảng thời gian
              </div>
              <div className="grid grid-cols-2 gap-1 md:grid-cols-1">
                {PRESETS.map((p) => {
                  const active = activePreset === p.key;
                  return (
                    <button
                      key={p.key}
                      type="button"
                      onClick={() => handlePresetClick(p.key)}
                      className={`rounded-md px-2.5 py-1.5 text-left text-xs font-semibold transition ${
                        active
                          ? "bg-[#2563eb] text-white"
                          : "text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800"
                      }`}
                    >
                      {p.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Cột phải: Lịch 2 tháng song song */}
            <div className="flex-1 space-y-3">
              <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs dark:border-slate-800 dark:bg-slate-950/40">
                <span className="font-semibold text-slate-500">Khoảng chọn:</span>
                <span className="rounded border border-slate-300 bg-white px-2 py-0.5 font-bold tabular-nums text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100">
                  {formatDisplayDate(draftFrom)}
                </span>
                <span className="text-slate-400">→</span>
                <span className="rounded border border-slate-300 bg-white px-2 py-0.5 font-bold tabular-nums text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100">
                  {formatDisplayDate(draftTo)}
                </span>
                {pickingEnd && (
                  <span className="text-[11px] font-semibold text-blue-600">
                    Chọn ngày kết thúc…
                  </span>
                )}
              </div>

              <div className="flex flex-wrap justify-between gap-4">
                {renderMonth(leftYM, true)}
                {renderMonth(rightYM, false)}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-3 dark:border-slate-800">
                <span className="text-[11px] text-slate-500">
                  Ngày hiển thị theo Giờ TP Hồ Chí Minh
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setDraftFrom(dateFrom || today);
                      setDraftTo(dateTo || today);
                      setPickingEnd(false);
                      setOpen(false);
                    }}
                    className="btn"
                  >
                    Hủy
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const from = draftFrom <= draftTo ? draftFrom : draftTo;
                      const to = draftFrom <= draftTo ? draftTo : draftFrom;
                      onApply({ dateFrom: from, dateTo: to });
                      setPickingEnd(false);
                      setOpen(false);
                    }}
                    className="btn primary"
                  >
                    Cập nhật
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  );
}
