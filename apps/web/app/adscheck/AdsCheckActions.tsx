"use client";

import { useState, type FormEvent } from "react";
import { importRawViasAndSync, shareBmAccounts, updateAdsCheckAccount } from "../../lib/api";
import type { AssetRow } from "../../components/workspace/AssetTable";
import type { Account } from "./assets";

type ReportAction = (message: string, success: boolean) => void;
const cleanIds = (input: FormDataEntryValue | null) => String(input || "").trim().split(/[\s,;]+/).filter(Boolean);

export function AccountFeeAction({ account, report }: { account?: Account; report: ReportAction }) {
  const [saving, setSaving] = useState(false);
  if (!account) return <p>Chọn một tài khoản trong bảng để cập nhật phí riêng.</p>;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!account || saving) return;
    const value = String(new FormData(event.currentTarget).get("fee") || "").trim();
    setSaving(true);
    try {
      const result = await updateAdsCheckAccount(account.act_id, { service_fee_percent: value === "" ? null : value });
      report(result.message, result.success);
    } catch (error) {
      report(error instanceof Error ? error.message : "Không lưu được phí dịch vụ.", false);
    } finally { setSaving(false); }
  }

  return <form key={account.id} onSubmit={save}>
    <p>{account.name} <span className="ws-numeric">({account.act_id})</span></p>
    <label>Phí dịch vụ (%)<input name="fee" type="number" min="0" max="100" step="0.01" defaultValue={account.service_fee_percent ?? ""}
      placeholder="Để trống để dùng phí mặc định" disabled={saving} /></label>
    <button type="submit" className="ws-button ws-primary" disabled={saving}>{saving ? "Đang lưu…" : "Lưu phí dịch vụ"}</button>
  </form>;
}

export function ShareAccountsAction({ bmId, selectedAccounts, report }: { bmId?: string; selectedAccounts: AssetRow[]; report: ReportAction }) {
  const [sending, setSending] = useState(false);
  const [resultId, setResultId] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending) return;
    const form = new FormData(event.currentTarget);
    const destination = String(form.get("bm") || bmId || "").trim();
    const emailList = cleanIds(form.get("emails"));
    const manualIds = cleanIds(form.get("accounts"));
    const accountIds = manualIds.length ? manualIds : selectedAccounts.map((item) => item.id);
    const tasks = form.getAll("tasks").map(String);
    if (!/^[0-9]+$/.test(destination) || !emailList.length || !accountIds.length || !tasks.length) {
      report("Nhập BM ID, email, ID TKQC và chọn ít nhất một quyền.", false);
      return;
    }
    setSending(true);
    setResultId("");
    try {
      const response = await shareBmAccounts({
        bm_id: destination, customer_emails: emailList, bm_role: String(form.get("role")),
        ad_account_tasks: tasks, account_ids: accountIds,
      });
      if (response.success) setResultId(response.command_id);
      report(response.message, response.success);
    } catch (error) {
      report(error instanceof Error ? error.message : "Không xếp được lệnh chia sẻ BM.", false);
    } finally { setSending(false); }
  }

  return <form onSubmit={submit}>
    <label>BM ID<input name="bm" inputMode="numeric" placeholder={bmId || "ID Business Manager"} disabled={sending} /></label>
    <label>Email người nhận<textarea name="emails" placeholder="Tách email bằng dấu phẩy hoặc xuống dòng" required disabled={sending} /></label>
    <label>ID tài khoản quảng cáo<input name="accounts" placeholder={selectedAccounts.length ? `Dùng ${selectedAccounts.length} TKQC đã chọn` : "Danh sách ID TKQC"} disabled={sending} /></label>
    <label>Vai trò BM<select name="role" disabled={sending}>
      <option value="EMPLOYEE">Nhân viên</option><option value="ADMIN">Quản trị</option>
      <option value="FINANCE_ANALYST">Phân tích tài chính</option><option value="FINANCE_EDITOR">Chỉnh sửa tài chính</option>
      <option value="DEVELOPER">Nhà phát triển</option>
    </select></label>
    <div className="ws-inline-fields" role="group" aria-label="Quyền tài khoản quảng cáo">
      <label className="ws-check-label"><input name="tasks" type="checkbox" value="ADVERTISE" defaultChecked disabled={sending} />Quảng cáo</label>
      <label className="ws-check-label"><input name="tasks" type="checkbox" value="ANALYZE" defaultChecked disabled={sending} />Phân tích</label>
      <label className="ws-check-label"><input name="tasks" type="checkbox" value="MANAGE" disabled={sending} />Quản lý</label>
    </div>
    <button type="submit" className="ws-button ws-primary" disabled={sending}>{sending ? "Đang xếp lệnh…" : "Xếp lệnh chia sẻ BM"}</button>
    {resultId && <p role="status">Đã xếp lệnh <span className="ws-numeric">{resultId}</span>.</p>}
  </form>;
}

export function ImportViaAction({ report }: { report: ReportAction }) {
  const [importing, setImporting] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (importing) return;
    const form = event.currentTarget;
    const uids = [...new Set(cleanIds(new FormData(form).get("uids")))];
    if (!uids.length || uids.length > 100 || uids.some((uid) => !/^\d{3,32}$/.test(uid))) {
      report("Nhập tối đa 100 UID hợp lệ, mỗi UID chỉ gồm chữ số.", false);
      return;
    }
    setImporting(true);
    try {
      const result = await importRawViasAndSync({ raw_vias_text: uids.map((uid) => `${uid}|`).join("\n"), auto_login_and_scan: false });
      report(`Đã nhập ${result.imported_count} VIA. Cấp quyền Meta để bắt đầu quét.`, result.success);
      if (result.success) form.reset();
    } catch (error) {
      report(error instanceof Error ? error.message : "Không nhập được hồ sơ VIA.", false);
    } finally { setImporting(false); }
  }

  return <form onSubmit={submit}>
    <label>UID tài khoản<textarea name="uids" placeholder="Một UID mỗi dòng" required disabled={importing} /></label>
    <p>Sau khi nhập, cấp quyền Meta trong <a href="/vias">Dàn VIA</a> để quét tài sản.</p>
    <button type="submit" className="ws-button ws-primary" disabled={importing}>{importing ? "Đang nhập…" : "Nhập hồ sơ VIA"}</button>
  </form>;
}
