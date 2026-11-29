"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ErrorNotice, useToast } from "../../components/admin-ui";
import {
  FieldErrors,
  IntegrationCheck,
  IntegrationGroup,
  IntegrationItem,
  IntegrationsSnapshot,
  changePassword,
  clearIntegration,
  getIntegrations,
  saveIntegrations,
  testIntegration,
} from "../../lib/api";
import "./integrations.css";

const SOURCE_LABEL: Record<IntegrationItem["source"], { text: string; cls: string }> = {
  db: { text: "Đã lưu trên web", cls: "ok" },
  env: { text: "Từ biến môi trường", cls: "idle" },
  none: { text: "Chưa cấu hình", cls: "warn" },
  db_error: { text: "Không giải mã được — nhập lại", cls: "bad" },
};

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export default function IntegrationsPanel() {
  const notify = useToast();
  const [snapshot, setSnapshot] = useState<IntegrationsSnapshot | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string | boolean>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [pw, setPw] = useState({ current: "", next: "", confirm: "" });
  const [pwError, setPwError] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, IntegrationCheck | { ok: false; message: string; details: Record<string, never> }>>({});

  const load = useCallback(async () => {
    try {
      setSnapshot(await getIntegrations());
      setLoadError(null);
    } catch (error) {
      setLoadError(errorText(error, "Không tải được cấu hình tích hợp."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const setDraft = (key: string, value: string | boolean) => {
    setDrafts((current) => ({ ...current, [key]: value }));
    setFieldErrors((current) => {
      if (!(key in current)) return current;
      const { [key]: _removed, ...rest } = current;
      return rest;
    });
  };

  async function saveGroup(group: IntegrationGroup) {
    const values: Record<string, string | boolean> = {};
    for (const item of group.items) {
      if (!(item.key in drafts)) continue;
      const draft = drafts[item.key];
      if (item.kind === "bool") {
        if (draft !== item.value) values[item.key] = draft;
      } else if (typeof draft === "string" && draft.trim() !== "" && draft.trim() !== String(item.value ?? "")) {
        values[item.key] = draft; // ô bí mật để trống = giữ nguyên giá trị đang lưu
      }
    }
    if (!Object.keys(values).length) {
      notify("Chưa có thay đổi nào để lưu.", "info");
      return;
    }
    setBusy(`save:${group.id}`);
    try {
      const result = await saveIntegrations(values);
      setSnapshot(result);
      setDrafts((current) => Object.fromEntries(Object.entries(current).filter(([key]) => !(key in values))));
      setFieldErrors({});
      notify(`Đã lưu ${result.saved.length} mục cấu hình (mã hóa phía máy chủ).`);
    } catch (error) {
      if (error instanceof FieldErrors) setFieldErrors(error.errors);
      notify(errorText(error, "Không lưu được cấu hình."), "error");
    } finally {
      setBusy(null);
    }
  }

  async function clearItem(item: IntegrationItem) {
    if (!window.confirm(`Xóa "${item.label}" khỏi web? Hệ thống sẽ quay về giá trị biến môi trường (nếu có).`)) return;
    setBusy(`clear:${item.key}`);
    try {
      setSnapshot(await clearIntegration(item.key));
      setDrafts((current) => Object.fromEntries(Object.entries(current).filter(([key]) => key !== item.key)));
      notify("Đã xóa cấu hình đã lưu trên web.");
    } catch (error) {
      notify(errorText(error, "Không xóa được cấu hình."), "error");
    } finally {
      setBusy(null);
    }
  }

  async function submitPassword(event: FormEvent) {
    event.preventDefault();
    if (pw.next.length < 10) return setPwError("Mật khẩu mới cần ít nhất 10 ký tự.");
    if (pw.next !== pw.confirm) return setPwError("Nhập lại mật khẩu mới chưa khớp.");
    if (pw.next === pw.current) return setPwError("Mật khẩu mới phải khác mật khẩu hiện tại.");
    setPwError(null);
    setBusy("password");
    try {
      await changePassword(pw.current, pw.next);
      setPw({ current: "", next: "", confirm: "" });
      notify("Đã đổi mật khẩu. Lần đăng nhập sau dùng mật khẩu mới.");
      await load();
    } catch (error) {
      setPwError(errorText(error, "Không đổi được mật khẩu."));
    } finally {
      setBusy(null);
    }
  }

  async function runCheck(group: IntegrationGroup) {
    setBusy(`test:${group.id}`);
    try {
      const result = await testIntegration(group.id);
      setChecks((current) => ({ ...current, [group.id]: result }));
    } catch (error) {
      setChecks((current) => ({ ...current, [group.id]: { ok: false, message: errorText(error, "Không kiểm tra được."), details: {} } }));
    } finally {
      setBusy(null);
    }
  }

  if (loadError) return <ErrorNotice message={loadError} retry={() => void load()} />;
  if (!snapshot) return <p className="muted">Đang tải cấu hình tích hợp…</p>;

  const weakAdmin = snapshot.bootstrap.find((item) => item.id === "admin_password" && item.ok === false);

  return (
    <div className="integrations">
      {weakAdmin && (
        <div className="error-box" role="alert">
          <strong>Cần xử lý ngay:</strong> {weakAdmin.detail}. Ai biết mật khẩu mặc định đều đăng nhập được quyền OWNER.
          Dùng mục “Đổi mật khẩu” ngay bên dưới.
        </div>
      )}

      <section className="integrations-card">
        <h2>Biến nền (đặt trên máy chủ)</h2>
        <p className="muted">
          Chỉ còn vài biến phải đặt bằng biến môi trường vì chúng cần có trước khi hệ thống chạy. Mọi thứ khác nhập ngay bên dưới.
        </p>
        <ul className="integrations-boot">
          {snapshot.bootstrap.map((item) => (
            <li key={item.id}>
              <span className={`status ${item.ok === true ? "ok" : item.ok === false ? "bad" : "idle"}`}>
                {item.ok === true ? "Ổn" : item.ok === false ? "Cần xử lý" : item.readonly ? "Chỉ xem" : "Thông tin"}
              </span>
              <div>
                <b>{item.label}</b>
                <small>{item.detail}</small>
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="integrations-card" id="doi-mat-khau">
        <h2>Đổi mật khẩu của bạn</h2>
        <p className="muted">Áp dụng cho tài khoản đang đăng nhập. Không dùng lại mật khẩu mặc định của hệ thống.</p>
        <form className="admin-form integrations-form" onSubmit={(event) => void submitPassword(event)}>
          <div className="integrations-field">
            <label htmlFor="pw-current">Mật khẩu hiện tại</label>
            <input id="pw-current" type="password" autoComplete="current-password" required value={pw.current}
              onChange={(event) => setPw({ ...pw, current: event.target.value })} />
          </div>
          <div className="integrations-field">
            <label htmlFor="pw-next">Mật khẩu mới</label>
            <input id="pw-next" type="password" autoComplete="new-password" required minLength={10} value={pw.next}
              onChange={(event) => setPw({ ...pw, next: event.target.value })} />
            <small>Tối thiểu 10 ký tự; nên gồm chữ hoa, chữ thường, số và ký tự đặc biệt.</small>
          </div>
          <div className="integrations-field">
            <label htmlFor="pw-confirm">Nhập lại mật khẩu mới</label>
            <input id="pw-confirm" type="password" autoComplete="new-password" required value={pw.confirm}
              onChange={(event) => setPw({ ...pw, confirm: event.target.value })} />
            {pwError && <small className="integrations-error" role="alert">{pwError}</small>}
          </div>
          <div className="form-footer">
            <button className="btn primary" disabled={busy !== null}>{busy === "password" ? "Đang đổi…" : "Đổi mật khẩu"}</button>
          </div>
        </form>
      </section>

      {snapshot.groups.map((group) => {
        const check = checks[group.id];
        const configured = group.items.filter((item) => item.configured).length;
        return (
          <section className="integrations-card" key={group.id}>
            <header className="integrations-head">
              <div>
                <h2>{group.label}</h2>
                <p className="muted">{group.description}</p>
              </div>
              <div className="integrations-actions">
                {group.items.length > 0 && <span className="status idle">{configured}/{group.items.length} đã cấu hình</span>}
                {group.testable && (
                  <button className="btn" disabled={busy !== null} onClick={() => void runCheck(group)}>
                    {busy === `test:${group.id}` ? "Đang kiểm tra…" : "Kiểm tra kết nối"}
                  </button>
                )}
                {group.link && <Link className="btn" href={group.link}>Mở trang cấu hình →</Link>}
              </div>
            </header>

            {check && (
              <div className={check.ok ? "notice integrations-ok" : "error-box"} role="status">
                <strong>{check.ok ? "Thành công:" : "Chưa được:"}</strong> {check.message}
                {typeof check.details.service_account_email === "string" && (
                  <small className="integrations-detail">Email service account: {check.details.service_account_email}</small>
                )}
                {typeof check.details.reminder === "string" && <small className="integrations-detail">{check.details.reminder}</small>}
              </div>
            )}

            {group.items.length > 0 && (
              <form
                className="admin-form integrations-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void saveGroup(group);
                }}
              >
                {group.items.map((item) => {
                  const source = SOURCE_LABEL[item.source];
                  const draft = drafts[item.key];
                  const error = fieldErrors[item.key];
                  return (
                    <div className="integrations-field" key={item.key}>
                      <div className="integrations-field-head">
                        <label htmlFor={`cfg-${item.key}`}>{item.label}</label>
                        <span className={`status ${source.cls}`}>{source.text}</span>
                      </div>
                      {item.kind === "bool" ? (
                        <label className="integrations-toggle">
                          <input
                            id={`cfg-${item.key}`}
                            type="checkbox"
                            checked={typeof draft === "boolean" ? draft : item.value === true}
                            onChange={(event) => setDraft(item.key, event.target.checked)}
                          />
                          <span>{(typeof draft === "boolean" ? draft : item.value === true) ? "Đang bật" : "Đang tắt"}</span>
                        </label>
                      ) : item.kind === "secret_text" ? (
                        <textarea
                          id={`cfg-${item.key}`}
                          rows={6}
                          spellCheck={false}
                          autoComplete="off"
                          className="integrations-mono"
                          placeholder={item.configured ? `Đã đặt (${item.hint ?? "ẩn"}) — dán nội dung mới để thay` : "Dán nội dung file .json"}
                          value={typeof draft === "string" ? draft : ""}
                          onChange={(event) => setDraft(item.key, event.target.value)}
                        />
                      ) : (
                        <input
                          id={`cfg-${item.key}`}
                          type={item.kind === "secret" ? "password" : "text"}
                          autoComplete={item.kind === "secret" ? "new-password" : "off"}
                          spellCheck={false}
                          placeholder={
                            item.kind === "secret"
                              ? item.configured ? `Đã đặt (${item.hint ?? "ẩn"}) — nhập để thay` : "Nhập giá trị"
                              : item.placeholder
                          }
                          value={typeof draft === "string" ? draft : String(item.value ?? "")}
                          onChange={(event) => setDraft(item.key, event.target.value)}
                        />
                      )}
                      <small>{item.help}</small>
                      {error && <small className="integrations-error" role="alert">{error}</small>}
                      {item.source === "db" && (
                        <button type="button" className="link-btn" disabled={busy !== null} onClick={() => void clearItem(item)}>
                          Xóa khỏi web{item.updated_by ? ` (lưu bởi ${item.updated_by})` : ""}
                        </button>
                      )}
                    </div>
                  );
                })}
                <div className="form-footer">
                  <button className="btn primary" disabled={busy !== null}>
                    {busy === `save:${group.id}` ? "Đang lưu…" : "Lưu thay đổi"}
                  </button>
                </div>
              </form>
            )}
          </section>
        );
      })}
    </div>
  );
}
