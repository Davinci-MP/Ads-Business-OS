"use client";

import { useState } from "react";
import { Badge, Button, Card, DataTable, Field, Input, KpiCard, Modal, PageHeader, Select, StatusBadge, Td, Th } from "../../components/ui/index";

/** Trang xem trước component gốc (DESIGN.md). Không gọi API, không dữ liệu thật — có thể xoá khi PR4 xong. */
export default function UiPreview() {
  const [open, setOpen] = useState(false);
  return <main className="space-y-4">
    <PageHeader title="Component gốc" description="Bản xem trước chuẩn giao diện (Button, Badge, Card, Table, Modal, Field, PageHeader)."
      primary={<Button variant="primary" onClick={() => setOpen(true)}>Mở modal</Button>}
      actions={<Button>Nút phụ</Button>}
      menu={[{ label: "Xuất CSV", onClick: () => {} }, { label: "Sao lưu", onClick: () => {} }, { label: "Xoá dữ liệu mẫu", danger: true, onClick: () => {} }]} />
    <div className="cards">
      <KpiCard label="Chi tiêu hôm nay" value="18.250.000 ₫" note="Theo Meta Verified" />
      <KpiCard label="Cảnh báo nguồn" value="3" note="Cần kiểm tra" tone="warning" />
      <KpiCard label="Số dư âm" value="-350.000 ₫" note="1 khách" tone="danger" />
      <KpiCard label="Đang đồng bộ" value="2" note="Tự sync 15 phút" tone="info" />
    </div>
    <Card title="Nút & badge" actions={<Button size="sm">Hành động</Button>}>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary">Chính</Button><Button>Phụ</Button><Button variant="ghost">Ghost</Button><Button variant="danger">Nguy hiểm</Button><Button disabled>Vô hiệu</Button>
        <StatusBadge code="ACTIVE" /><StatusBadge code="NEEDS_REVIEW" /><StatusBadge code="DIE" /><StatusBadge code="RUNNING" /><StatusBadge code="PAUSED" /><Badge tone="neutral">Chưa gắn khách</Badge>
      </div>
    </Card>
    <Card title="Biểu mẫu">
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Tên khách" hint="Tên hiển thị trong báo cáo"><Input placeholder="Nhập tên…" /></Field>
        <Field label="Trạng thái"><Select defaultValue="LIVE"><option value="LIVE">Sống</option><option value="DIE">Chết</option></Select></Field>
        <Field label="Số tiền" error="Không hợp lệ"><Input defaultValue="abc" /></Field>
      </div>
    </Card>
    <DataTable>
      <thead><tr><Th>Khách</Th><Th>Trạng thái</Th><Th num>Chi tiêu</Th><Th num>Số dư</Th><Th /></tr></thead>
      <tbody>
        <tr><Td>Khách Alpha</Td><Td><StatusBadge code="ACTIVE" /></Td><Td num>12.500.000 ₫</Td><Td num>1.200.000 ₫</Td><Td><Button size="sm" variant="ghost">Chi tiết</Button></Td></tr>
        <tr><Td>Khách Beta</Td><Td><StatusBadge code="NEEDS_REVIEW" /></Td><Td num>2.000.000 ₫</Td><Td num><span style={{ color: "var(--danger)" }}>-350.000 ₫</span></Td><Td><Button size="sm" variant="ghost">Chi tiết</Button></Td></tr>
        <tr><Td>Khách Gamma</Td><Td><Select defaultValue="LIVE" aria-label="Trạng thái"><option value="LIVE">Sống</option><option>Chết</option></Select></Td><Td num>3.200.000 ₫</Td><Td num>—</Td><Td><Button size="sm">Sửa</Button></Td></tr>
      </tbody>
    </DataTable>
    {open && <Modal title="Hộp thoại mẫu" size="sm" onClose={() => setOpen(false)}>
      <div className="space-y-3 p-4"><Field label="Ghi chú"><Input placeholder="Nhập…" /></Field>
        <div className="flex justify-end gap-2"><Button onClick={() => setOpen(false)}>Huỷ</Button><Button variant="primary" onClick={() => setOpen(false)}>Lưu</Button></div></div>
    </Modal>}
  </main>;
}
