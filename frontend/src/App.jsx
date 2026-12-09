import React, { useState, useEffect } from 'react';
import CloudDashboard from './components/CloudDashboard';
import PreviewPage from './components/PreviewPage';
import FeaturePage, { dashboardSectionForPath } from './components/PlatformPage';
import AuthPage from './components/AuthPage';

const PLATFORM_PAGES = new Set([
  'login.html',
  'signup.html',
  'forgot-password.html',
  'dashboard.html',
  'files.html',
  'photos.html',
  'videos.html',
  'documents.html',
  'audio.html',
  'shared.html',
  'favorites.html',
  'recycle-bin.html',
  'recent.html',
  'profile.html',
  'settings.html',
  'activity.html',
  'notifications.html',
  'vault.html',
  'admin.html',
  'admin-login.html',
  'admin-users.html',
  'admin-files.html',
  'admin-analytics.html',
  'admin-settings.html',
  'admin-logs.html',
  'others.html',
  '404.html',
]);

export default function App() {
  const [searchQuery, setSearchQuery] = useState('');
  const [messageId, setMessageId] = useState(null);
  const [auth, setAuth] = useState({ loading: true, user: null, error: '' });
  const pageName = window.location.pathname.split('/').pop();
  const authPage = ['login.html', 'signup.html', 'forgot-password.html', 'admin-login.html'].includes(pageName);
  const adminPage = pageName.startsWith('admin-') && pageName !== 'admin-login.html' || pageName === 'admin.html';
  const sharedPreview = /^\/watch\/\d+\/?$/.test(window.location.pathname)
    && new URLSearchParams(window.location.search).has('share_token');
  const protectedPage = !authPage && pageName !== '404.html' && !sharedPreview;

  useEffect(() => {
    let active = true;
    fetch('/api/auth/me', { credentials: 'same-origin' })
      .then(async (response) => {
        if (response.status === 401) return null;
        const result = await response.json().catch(() => null);
        if (!response.ok) throw new Error(result?.detail || 'Unable to verify your session.');
        return result?.user || null;
      })
      .then((user) => {
        if (active) setAuth({ loading: false, user, error: '' });
      })
      .catch((error) => {
        if (active) setAuth({ loading: false, user: null, error: error.message || 'Unable to verify your session.' });
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (auth.loading || auth.error) return;
    const user = auth.user;
    const isAdmin = user && ['admin', 'super_admin'].includes(user.role);
    if (protectedPage && !user) {
      const next = `${window.location.pathname}${window.location.search}`;
      window.location.replace(`/login.html?next=${encodeURIComponent(next)}`);
      return;
    }
    if (adminPage && user && !isAdmin) {
      window.location.replace('/dashboard.html');
      return;
    }
    if (authPage && user && pageName !== 'admin-login.html') {
      window.location.replace(isAdmin ? '/admin.html' : '/dashboard.html');
    }
  }, [adminPage, auth.error, auth.loading, auth.user, authPage, pageName, protectedPage]);

  useEffect(() => {
    const updateRoute = () => {
      const match = window.location.pathname.match(/^\/watch\/(\d+)\/?$/);
      setMessageId(match ? match[1] : null);
    };

    updateRoute();
    window.addEventListener('popstate', updateRoute);

    const handleKeyDown = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault();
        const searchInput = document.querySelector('input[type="search"]');
        if (searchInput) searchInput.focus();
      }
    };
    window.addEventListener('keydown', handleKeyDown);

    return () => {
      window.removeEventListener('popstate', updateRoute);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, []);

  useEffect(() => {
    const titles = {
      'login.html': 'Sign in',
      'signup.html': 'Create account',
      'forgot-password.html': 'Password recovery',
      'dashboard.html': 'Dashboard',
      'files.html': 'All files',
      'photos.html': 'Photos',
      'videos.html': 'Videos',
      'documents.html': 'Documents',
      'audio.html': 'Audio',
      'favorites.html': 'Favorites',
      'vault.html': 'Private vault',
    };
    document.title = `${titles[pageName] || 'DarzDrive'} — DarzDrive`;
  }, [pageName]);

  if (auth.error) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#080c14] p-5 text-rose-200">
        <p role="alert" className="max-w-lg rounded-2xl border border-rose-300/20 bg-rose-300/5 p-5 text-sm">
          {auth.error} Refresh the page to try again.
        </p>
      </main>
    );
  }
  if (auth.loading && protectedPage) {
    return <main className="flex min-h-screen items-center justify-center bg-[#080c14] text-sm text-slate-400">Checking your session…</main>;
  }
  if (protectedPage && !auth.user) {
    return <main className="flex min-h-screen items-center justify-center bg-[#080c14] text-sm text-slate-400">Redirecting to sign in…</main>;
  }
  if (adminPage && auth.user && !['admin', 'super_admin'].includes(auth.user.role)) {
    return <main className="flex min-h-screen items-center justify-center bg-[#080c14] text-sm text-slate-400">Redirecting to your drive…</main>;
  }
  if (authPage) {
    if (auth.loading) {
      return <main className="flex min-h-screen items-center justify-center bg-[#080c14] text-sm text-slate-400">Checking your session…</main>;
    }
    if (pageName === 'admin-login.html' && auth.user && ['admin', 'super_admin'].includes(auth.user.role)) {
      window.location.replace('/admin.html');
      return null;
    }
    if (auth.user && pageName !== 'admin-login.html') return null;
    return <AuthPage pageName={pageName} />;
  }
  if (auth.user?.role === 'guest' && pageName !== '404.html') {
    return <GuestDashboard user={auth.user} />;
  }
  if (messageId) {
    return <PreviewPage messageId={messageId} />;
  }
  if (PLATFORM_PAGES.has(pageName)) {
    const section = dashboardSectionForPath(pageName);
    if (pageName === 'dashboard.html' || section !== 'dashboard') {
      return (
        <CloudDashboard
          initialSection={section}
          searchQuery={searchQuery}
          setSearchQuery={setSearchQuery}
          user={auth.user}
        />
      );
    }
    return <FeaturePage pageName={pageName} />;
  }
  if (pageName.endsWith('.html')) {
    return <FeaturePage pageName="404.html" />;
  }

  return (
    <CloudDashboard searchQuery={searchQuery} setSearchQuery={setSearchQuery} user={auth.user} />
  );
}

function GuestDashboard({ user }) {
  const [error, setError] = useState('');
  const logout = async () => {
    setError('');
    try {
      const response = await fetch('/api/auth/logout', { method: 'POST' });
      if (!response.ok) throw new Error('Unable to end this guest session.');
      window.location.assign('/login.html');
    } catch (requestError) {
      setError(requestError.message);
    }
  };
  return (
    <main className="flex min-h-screen items-center justify-center bg-[#080c14] px-4 py-10 text-slate-100">
      <section className="w-full max-w-xl rounded-3xl border border-white/10 bg-slate-900/70 p-8 sm:p-10">
        <p className="text-xs font-semibold uppercase tracking-widest text-sky-300">Guest session</p>
        <h1 className="mt-3 text-3xl font-semibold text-white">Explore DarzDrive</h1>
        <p className="mt-3 text-sm leading-6 text-slate-400">
          You are signed in as a guest. Guest sessions cannot view, upload, or change stored files and expire automatically after 12 hours.
        </p>
        <p className="mt-5 rounded-xl border border-white/10 bg-black/10 p-4 text-sm text-slate-300">
          Guest User ID: <span className="font-mono font-semibold text-white">{user.account_id}</span>
        </p>
        {error && <p role="alert" className="mt-4 text-sm text-rose-200">{error}</p>}
        <div className="mt-6 flex flex-wrap gap-3">
          <a href="/signup.html" className="rounded-xl bg-sky-400 px-4 py-3 text-sm font-semibold text-slate-950 hover:bg-sky-300">Create an account</a>
          <button type="button" onClick={logout} className="rounded-xl border border-white/10 px-4 py-3 text-sm text-slate-200 hover:bg-white/5">End guest session</button>
        </div>
      </section>
    </main>
  );
}
