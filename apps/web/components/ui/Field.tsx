import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";

/** Nhãn phía trên + gợi ý/lỗi phía dưới (DESIGN.md §7.6). */
export function Field({ label, hint, error, children }: { label: ReactNode; hint?: ReactNode; error?: ReactNode; children: ReactNode }) {
  return <label className="field"><span className="field-label">{label}</span>{children}
    {error ? <span className="field-error">{error}</span> : hint ? <span className="field-hint">{hint}</span> : null}</label>;
}
export function Input(props: InputHTMLAttributes<HTMLInputElement>) { return <input {...props} />; }
export function Select(props: SelectHTMLAttributes<HTMLSelectElement>) { return <select {...props} />; }
