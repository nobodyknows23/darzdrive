import React, { useState } from 'react';
import { ArrowRight, Cloud, LoaderCircle } from 'lucide-react';
import { setAdminKey } from '../utils';

const PAGE_COPY = {
  'login.html': {
    title: 'Welcome back',
    description: 'Sign in with your username, email, or 7-digit User ID.',
    submit: 'Sign in',
  },
  'signup.html': {
    title: 'Create your account',
    description: 'Create a DarzDrive account to access your private drive.',
    submit: 'Create account',
  },
  'forgot-password.html': {
    title: 'Recover your account',
    description: 'Request help recovering access to your account.',
    submit: 'Request recovery',
  },
  'admin-login.html': {
    title: 'Administrator sign in',
    description: 'Use an account that has been assigned an administrator role.',
    submit: 'Sign in as administrator',
  },
};

async function postJson(path, payload) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(result?.detail || `Request failed (HTTP ${response.status}).`);
  }
  return result;
}

async function revokeLegacyAdminSession() {
  const response = await fetch('/api/auth/admin-session/logout', { method: 'POST' });
  if (!response.ok) throw new Error('Unable to close the previous administrator session.');
  setAdminKey('');
}

function safeDestination(fallback = '/dashboard.html') {
  const requested = new URLSearchParams(window.location.search).get('next');
  if (requested && requested.startsWith('/') && !requested.startsWith('//') && !requested.includes('\\')) {
    return requested;
  }
  return fallback;
}

export default function AuthPage({ pageName }) {
  const copy = PAGE_COPY[pageName] || PAGE_COPY['login.html'];
  const signup = pageName === 'signup.html';
  const recovery = pageName === 'forgot-password.html';
  const admin = pageName === 'admin-login.html';
  const [values, setValues] = useState({
    identifier: '',
    username: '',
    email: '',
    phone: '',
    password: '',
    confirm_password: '',
  });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [accountId, setAccountId] = useState('');

  const update = (event) => {
    setValues((current) => ({ ...current, [event.target.name]: event.target.value }));
  };

  const submit = async (event) => {
    event.preventDefault();
    setLoading(true);
    setError('');
    setNotice('');
    try {
      if (recovery) {
        const result = await postJson('/api/auth/password-reset', {
          identifier: values.identifier,
        });
        setNotice(result.message);
        return;
      }

      if (!admin) await revokeLegacyAdminSession();
      const result = await postJson(
        signup ? '/api/auth/register' : '/api/auth/login',
        signup
          ? {
            username: values.username,
            email: values.email,
            phone: values.phone,
            password: values.password,
            confirm_password: values.confirm_password,
          }
          : { identifier: values.identifier, password: values.password },
      );
      if (admin && !['admin', 'super_admin'].includes(result.user?.role)) {
        await postJson('/api/auth/logout', {});
        throw new Error('This account does not have administrator access.');
      }
      if (!['admin', 'super_admin'].includes(result.user?.role)) {
        setAdminKey('');
      }
      if (signup) {
        setAccountId(result.user.account_id);
        setNotice('Account created. Save your User ID before continuing.');
      } else {
        window.location.assign(safeDestination(admin ? '/admin.html' : '/dashboard.html'));
      }
    } catch (requestError) {
      setError(requestError.message || 'Unable to complete the request.');
    } finally {
      setLoading(false);
    }
  };

  const continueToDrive = () => window.location.assign(safeDestination());

  const startGuestSession = async () => {
    setLoading(true);
    setError('');
    try {
      await revokeLegacyAdminSession();
      const result = await postJson('/api/auth/guest', {});
      setNotice(`Guest access is active until ${new Date(`${result.expires_at.replace(' ', 'T')}Z`).toLocaleString()}.`);
      window.location.assign('/dashboard.html');
    } catch (requestError) {
      setError(requestError.message || 'Unable to start a guest session.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#080c14] px-4 py-10 text-slate-100">
      <section className="w-full max-w-md rounded-3xl border border-white/10 bg-slate-900/70 p-7 shadow-2xl sm:p-9">
        <a href="/login.html" className="inline-flex items-center gap-2 text-lg font-bold text-white">
          <Cloud className="h-5 w-5 text-sky-300" /> DarzDrive
        </a>
        {admin && <p className="mt-5 text-xs font-semibold uppercase tracking-widest text-amber-200">Administration</p>}
        <h1 className="mt-7 text-2xl font-semibold text-white">{copy.title}</h1>
        <p className="mt-2 text-sm leading-6 text-slate-400">{copy.description}</p>

        <form className="mt-6 space-y-4" onSubmit={submit}>
          {signup ? (
            <>
              <Field label="Username" name="username" value={values.username} onChange={update} autoComplete="username" required minLength={3} maxLength={32} />
              <Field label="Email" name="email" type="email" value={values.email} onChange={update} autoComplete="email" required maxLength={254} />
              <Field label="Phone number" name="phone" type="tel" value={values.phone} onChange={update} autoComplete="tel" required maxLength={24} />
            </>
          ) : (
            <Field
              label={recovery ? 'Username, email, or User ID' : 'Username, email, or User ID'}
              name="identifier"
              value={values.identifier}
              onChange={update}
              autoComplete="username"
              required
              maxLength={254}
            />
          )}
          {!recovery && (
            <Field
              label="Password"
              name="password"
              type="password"
              value={values.password}
              onChange={update}
              autoComplete={signup ? 'new-password' : 'current-password'}
              required
              minLength={signup ? 12 : undefined}
              maxLength={256}
            />
          )}
          {signup && (
            <Field
              label="Confirm password"
              name="confirm_password"
              type="password"
              value={values.confirm_password}
              onChange={update}
              autoComplete="new-password"
              required
              minLength={12}
              maxLength={256}
            />
          )}
          {error && <p role="alert" className="rounded-xl border border-rose-300/20 bg-rose-300/5 p-3 text-sm text-rose-200">{error}</p>}
          {notice && <p role="status" className="rounded-xl border border-sky-300/20 bg-sky-300/5 p-3 text-sm leading-6 text-sky-100">{notice}</p>}
          {accountId && (
            <p className="rounded-xl border border-amber-300/20 bg-amber-300/5 p-3 font-mono text-lg font-semibold tracking-widest text-amber-100">
              User ID: {accountId}
            </p>
          )}
          {accountId ? (
            <button type="button" onClick={continueToDrive} className="flex w-full items-center justify-center gap-2 rounded-xl bg-sky-400 px-4 py-3 text-sm font-semibold text-slate-950 hover:bg-sky-300">
              Continue to DarzDrive <ArrowRight className="h-4 w-4" />
            </button>
          ) : (
            <button type="submit" disabled={loading} className="flex w-full items-center justify-center gap-2 rounded-xl bg-sky-400 px-4 py-3 text-sm font-semibold text-slate-950 hover:bg-sky-300 disabled:cursor-wait disabled:opacity-60">
              {loading && <LoaderCircle className="h-4 w-4 animate-spin" />}
              {loading ? 'Please wait…' : copy.submit}
            </button>
          )}
        </form>

        {pageName === 'login.html' && (
          <button type="button" onClick={startGuestSession} disabled={loading} className="mt-3 w-full rounded-xl border border-white/10 px-4 py-3 text-sm font-medium text-slate-200 hover:bg-white/5 disabled:opacity-50">
            Continue as guest
          </button>
        )}

        <nav className="mt-6 flex flex-wrap justify-between gap-3 text-sm" aria-label="Authentication links">
          {signup ? (
            <a className="text-sky-300 hover:text-sky-200" href="/login.html">Already have an account? Sign in</a>
          ) : recovery ? (
            <a className="text-sky-300 hover:text-sky-200" href="/login.html">Back to sign in</a>
          ) : (
            <>
              {!admin && <a className="text-sky-300 hover:text-sky-200" href="/forgot-password.html">Forgot password?</a>}
              <a className="text-sky-300 hover:text-sky-200" href={admin ? '/login.html' : '/signup.html'}>
                {admin ? 'User sign in' : 'Create account'}
              </a>
            </>
          )}
        </nav>
      </section>
    </main>
  );
}

function Field({ label, name, type = 'text', value, onChange, ...attributes }) {
  return (
    <label className="block text-sm text-slate-300">
      <span className="mb-1.5 block">{label}</span>
      <input
        className="w-full rounded-xl border border-white/10 bg-slate-950 px-3.5 py-3 text-sm text-white outline-none transition focus:border-sky-400/60"
        name={name}
        type={type}
        value={value}
        onChange={onChange}
        {...attributes}
      />
    </label>
  );
}
