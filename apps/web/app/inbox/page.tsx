import { Suspense } from "react";
import { InboxClient } from "./inbox-client";

export default function InboxPage() {
  return (
    <Suspense fallback={<div className="p-6 text-sm">Đang tải Hộp thư…</div>}>
      <InboxClient />
    </Suspense>
  );
}
