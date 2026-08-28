import { useEffect, useState } from 'react';
import { Settings, SettingsResponse, api } from '../api';

const AUTH_MODES = ['interactive', 'azure_cli', 'managed_identity', 'service_principal'];

const EMPTY: Settings = {
  sharepoint: { site_id: '', library: '', folder_path: '', tenant_id: '', subscription_id: '' },
  aoai: { endpoint: '', deployment: '', api_version: '', tenant_id: '', subscription_id: '', api_key: '' },
  auth: { mode: 'interactive', home_tenant_id: '', client_id: '' },
};

interface Props {
  onSaved?: () => void;
}

export function SettingsPage({ onSaved }: Props) {
  const [resp, setResp] = useState<SettingsResponse | null>(null);
  const [form, setForm] = useState<Settings>(EMPTY);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<number | null>(null);

  useEffect(() => {
    api.getSettings()
      .then(r => { setResp(r); setForm(r.settings); })
      .catch(e => setErr(String(e)));
  }, []);

  const save = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.putSettings(form);
      setResp(r); setForm(r.settings); setSavedAt(Date.now());
      onSaved?.();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const reset = () => { if (resp) setForm(resp.settings); };

  const input = (
    label: string,
    value: string,
    onChange: (v: string) => void,
    placeholder = '',
    type: 'text' | 'password' = 'text',
  ) => (
    <label className="block mb-2">
      <div className="text-xs font-medium text-slate-600 mb-1">{label}</div>
      <input
        type={type}
        value={value}
        onChange={e => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-full px-3 py-1.5 border border-slate-300 rounded text-sm"
      />
    </label>
  );

  return (
    <div className="max-w-3xl">
      <h2 className="text-xl font-semibold mb-1">Settings</h2>
      <p className="text-sm text-slate-600 mb-4">
        Reconfigure Azure OpenAI and the customer-tenant access method. Changes are saved to{' '}
        <code className="text-xs">{resp?.env_path || '.env'}</code> and applied
        on the next request — your current sign-in and any data already
        fetched in this session stay intact.
      </p>

      {err && (
        <div className="bg-red-100 border border-red-300 text-red-800 text-sm rounded p-2 mb-3">
          {err}
        </div>
      )}
      {savedAt && !err && (
        <div className="bg-emerald-100 border border-emerald-300 text-emerald-800 text-sm rounded p-2 mb-3">
          Saved. Existing access stays active; new values apply to the next call.
        </div>
      )}

      <section className="border border-slate-200 rounded p-4 mb-4">
        <h3 className="font-semibold mb-2">Azure OpenAI</h3>
        {input('Endpoint', form.aoai.endpoint,
          v => setForm({ ...form, aoai: { ...form.aoai, endpoint: v } }),
          'https://<your-resource>.services.ai.azure.com/openai/v1')}
        {input('Deployment', form.aoai.deployment,
          v => setForm({ ...form, aoai: { ...form.aoai, deployment: v } }), 'gpt-4.1')}
        {input('API version (legacy openai.azure.com endpoints only)', form.aoai.api_version,
          v => setForm({ ...form, aoai: { ...form.aoai, api_version: v } }), '2024-10-21')}
        {input('Tenant ID', form.aoai.tenant_id,
          v => setForm({ ...form, aoai: { ...form.aoai, tenant_id: v } }),
          'GUID of the tenant that owns the AI resource')}
        {input('Subscription ID', form.aoai.subscription_id,
          v => setForm({ ...form, aoai: { ...form.aoai, subscription_id: v } }),
          'optional; alternative to tenant ID')}
        <p className="text-xs text-slate-500 -mt-1 mb-2">
          Set a tenant or subscription ID to pin Entra sign-in to the account that owns the
          AI resource &mdash; required when your signed-in Azure account is in a different tenant.
        </p>
        {input('API key (optional, overrides Entra sign-in)', form.aoai.api_key,
          v => setForm({ ...form, aoai: { ...form.aoai, api_key: v } }),
          'leave blank to use Entra sign-in', 'password')}
        <p className="text-xs text-slate-500 -mt-1">
          {resp?.settings.aoai.api_key
            ? 'A key is already saved. Keep the masked value to leave it unchanged, or clear the field to remove it.'
            : 'Leave blank to authenticate with your signed-in Azure identity.'}
        </p>
      </section>

      <section className="border border-slate-200 rounded p-4 mb-4">
        <h3 className="font-semibold mb-2">Customer tenant access</h3>
        <label className="block mb-2">
          <div className="text-xs font-medium text-slate-600 mb-1">Auth mode</div>
          <select
            value={form.auth.mode}
            onChange={e => setForm({ ...form, auth: { ...form.auth, mode: e.target.value } })}
            className="w-full px-3 py-1.5 border border-slate-300 rounded text-sm bg-white"
          >
            {AUTH_MODES.map(m => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        {input('Home tenant ID (AAD_TENANT_ID, optional)', form.auth.home_tenant_id,
          v => setForm({ ...form, auth: { ...form.auth, home_tenant_id: v } }))}
        {input('Client ID (AAD_CLIENT_ID, optional)', form.auth.client_id,
          v => setForm({ ...form, auth: { ...form.auth, client_id: v } }),
          'leave blank to use Azure CLI public client')}
      </section>

      <div className="flex gap-2">
        <button
          onClick={save}
          disabled={busy}
          className="px-4 py-1.5 bg-azure-700 text-white rounded text-sm hover:bg-azure-600 disabled:opacity-50"
        >{busy ? 'Saving…' : 'Save'}</button>
        <button
          onClick={reset}
          disabled={busy || !resp}
          className="px-4 py-1.5 border border-slate-300 rounded text-sm hover:bg-slate-100 disabled:opacity-50"
        >Reset</button>
      </div>
    </div>
  );
}
