"use client";

import type { FormEventHandler, ReactNode } from "react";
import { Modal } from "./admin-ui";

export function StaffFormModal({ title, onClose, onSubmit, children, footer }: {
  title: string;
  onClose: () => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  children: ReactNode;
  footer: ReactNode;
}) {
  return <Modal title={title} onClose={onClose} className="staff-form-modal max-h-[88vh] flex flex-col overflow-hidden rounded-2xl bg-white">
    <form autoComplete="off" onSubmit={onSubmit} className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="staff-modal-body admin-form min-h-0 flex-1 overflow-y-auto px-6 py-4">{children}</div>
      <div className="staff-modal-footer flex shrink-0 justify-end gap-2 border-t border-slate-200 px-6 py-4">{footer}</div>
    </form>
  </Modal>;
}
