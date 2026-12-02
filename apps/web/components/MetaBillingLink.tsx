export function MetaBillingLink({ accountId }: { accountId: string }) {
  const id = accountId.replace(/^act_/, "");
  if (!/^\d+$/.test(id)) return null;
  return <a className="ws-button text-sky-600" href={`https://adsmanager.facebook.com/ads/manager/billing_hub/accounts/details/?act=${id}`}
    target="_blank" rel="noopener noreferrer">Thanh toán ↗</a>;
}
