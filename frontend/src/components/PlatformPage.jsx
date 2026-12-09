import React from 'react';
import {
  Activity, Archive, AudioLines, Bell, Clock3, File, FileImage, FileText,
  Folder, Heart, Home, LockKeyhole, Settings, Shield, Users,
  Video, XCircle,
} from 'lucide-react';

const USER_LINKS = [
  { href: '/dashboard.html', label: 'Dashboard', icon: Home },
  { href: '/files.html', label: 'All files', icon: Folder },
  { href: '/photos.html', label: 'Photos', icon: FileImage },
  { href: '/videos.html', label: 'Videos', icon: Video },
  { href: '/documents.html', label: 'Documents', icon: FileText },
  { href: '/audio.html', label: 'Audio', icon: AudioLines },
  { href: '/others.html', label: 'Other files', icon: Archive },
  { href: '/favorites.html', label: 'Favorites', icon: Heart },
  { href: '/shared.html', label: 'Shared library', icon: Users },
  { href: '/recent.html', label: 'Recent', icon: Clock3 },
  { href: '/recycle-bin.html', label: 'Recycle bin', icon: XCircle },
  { href: '/vault.html', label: 'Private vault', icon: LockKeyhole },
];

const ACCOUNT_LINKS = [
  { href: '/profile.html', label: 'Profile', icon: Users },
  { href: '/settings.html', label: 'Settings', icon: Settings },
  { href: '/activity.html', label: 'Activity', icon: Activity },
  { href: '/notifications.html', label: 'Notifications', icon: Bell },
];

const ADMIN_LINKS = [
  { href: '/admin.html', label: 'Overview', icon: Home },
  { href: '/admin-users.html', label: 'Users', icon: Users },
  { href: '/admin-files.html', label: 'Files', icon: Folder },
  { href: '/admin-analytics.html', label: 'Analytics', icon: Activity },
  { href: '/admin-settings.html', label: 'Settings', icon: Settings },
  { href: '/admin-logs.html', label: 'Audit logs', icon: FileText },
];

const PAGE_DETAILS = {
  'admin.html': {
    title: 'Admin overview',
    description: 'Administrative workspace landing page.',
    message: 'Protected administrative data is not connected to this page yet.',
    admin: true,
  },
  'login.html': {
    title: 'Sign in',
    description: 'Sign-in page layout.',
    message: 'Account sign-in UI is not connected yet. No credentials were submitted.',
    links: [['/signup.html', 'Create an account'], ['/forgot-password.html', 'Password recovery']],
    layout: 'auth',
  },
  'signup.html': {
    title: 'Create your account',
    description: 'Registration page layout.',
    message: 'Account registration UI is not connected yet. No account was created.',
    links: [['/login.html', 'Sign in'], ['/forgot-password.html', 'Password recovery']],
    layout: 'auth',
  },
  'forgot-password.html': {
    title: 'Password recovery',
    description: 'Password recovery page layout.',
    message: 'Password recovery is not available yet. No reset request was submitted.',
    links: [['/login.html', 'Return to sign in']],
    layout: 'auth',
  },
  'shared.html': {
    title: 'Shared library',
    description: 'Browse files made available to the shared library.',
    message: 'Shared-library browsing is not connected yet.',
    links: [['/files.html', 'Browse your files']],
  },
  'recycle-bin.html': {
    title: 'Recycle bin',
    description: 'Review items removed from your drive.',
    message: 'Recycle-bin actions and records are not available yet.',
    links: [['/files.html', 'Return to files']],
  },
  'recent.html': {
    title: 'Recent files',
    description: 'Find recently added items.',
    message: 'A dedicated recent-files view is not available yet.',
    links: [['/files.html', 'Browse all files']],
  },
  'profile.html': {
    title: 'Profile',
    description: 'View your account profile.',
    message: 'Registered account profiles are not connected to this page yet.',
    links: [['/settings.html', 'Account settings']],
  },
  'settings.html': {
    title: 'Settings',
    description: 'Manage account and application preferences.',
    message: 'Account settings are not connected to this page yet.',
    links: [['/profile.html', 'View profile'], ['/vault.html', 'Private vault']],
  },
  'activity.html': {
    title: 'Activity',
    description: 'Review recent account activity.',
    message: 'Account activity records are not available yet.',
    links: [['/notifications.html', 'Notifications']],
  },
  'notifications.html': {
    title: 'Notifications',
    description: 'Review account notifications.',
    message: 'Notifications are not connected to this page yet.',
    links: [['/activity.html', 'View activity']],
  },
  'vault.html': {
    title: 'Private vault',
    description: 'A private area for protected files.',
    message: 'The existing vault is available from the dashboard. This separate page is not connected yet.',
    links: [['/dashboard.html', 'Open the existing dashboard']],
  },
  'admin-login.html': {
    title: 'Administrator sign in',
    description: 'Administrator access entry point.',
    message: 'This page does not authenticate administrators. No admin session was created.',
    links: [['/login.html', 'User sign in'], ['/admin.html', 'Admin overview']],
    layout: 'auth',
    admin: true,
  },
  'admin-users.html': {
    title: 'User management',
    description: 'Administrative user-management workspace.',
    message: 'User-management data and actions are not connected yet.',
    admin: true,
  },
  'admin-files.html': {
    title: 'File management',
    description: 'Administrative file-management workspace.',
    message: 'Admin file data and moderation actions are not connected yet.',
    admin: true,
  },
  'admin-analytics.html': {
    title: 'Analytics',
    description: 'Platform-level operational analytics.',
    message: 'Administrative analytics are not connected yet.',
    admin: true,
  },
  'admin-settings.html': {
    title: 'Platform settings',
    description: 'Administrative platform configuration.',
    message: 'Platform settings are not connected yet.',
    admin: true,
  },
  'admin-logs.html': {
    title: 'Audit logs',
    description: 'Administrative audit history.',
    message: 'Audit-log data is not connected yet.',
    admin: true,
  },
  'others.html': {
    title: 'Other files',
    description: 'Browse files that do not match the current media categories.',
    message: 'The existing dashboard includes an Other files section.',
    links: [['/dashboard.html', 'Open the existing dashboard']],
  },
  '404.html': {
    title: 'Page not found',
    description: 'The page you requested is not available.',
    message: 'Check the address or return to the dashboard.',
    links: [['/dashboard.html', 'Go to dashboard'], ['/files.html', 'Browse files']],
    icon: XCircle,
  },
};

const DASHBOARD_ROUTES = {
  'files.html': 'all',
  'photos.html': 'photos',
  'videos.html': 'videos',
  'documents.html': 'documents',
  'audio.html': 'audio',
  'others.html': 'others',
  'favorites.html': 'favorites',
  'vault.html': 'vault',
};

export function dashboardSectionForPath(pathname) {
  return DASHBOARD_ROUTES[pathname.split('/').pop()] || 'dashboard';
}

function NavigationLinks({ links, currentPath }) {
  return links.map(({ href, label, icon: Icon }) => (
    <a
      key={href}
      href={href}
      aria-current={currentPath === href ? 'page' : undefined}
      className={`flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm transition ${
        currentPath === href
          ? 'bg-sky-400/10 font-semibold text-sky-200'
          : 'text-slate-400 hover:bg-white/5 hover:text-white'
      }`}
    >
      <Icon className="h-4 w-4 shrink-0" />
      <span>{label}</span>
    </a>
  ));
}

function PlatformHeader({ admin }) {
  return (
    <header className="sticky top-0 z-30 border-b border-white/10 bg-[#080c14]/90 backdrop-blur-xl">
      <div className="mx-auto flex h-16 max-w-[1500px] items-center justify-between gap-4 px-4 sm:px-6">
        <a href={admin ? '/admin.html' : '/dashboard.html'} className="font-bold tracking-tight text-white">
          DarzDrive
          {admin && <span className="ml-2 rounded-full bg-amber-300/10 px-2 py-1 text-[10px] font-semibold uppercase text-amber-200">Admin</span>}
        </a>
        <nav className="hidden items-center gap-4 text-sm sm:flex" aria-label="Account navigation">
          {admin ? (
            <a href="/admin-login.html" className="text-slate-400 hover:text-white">Admin sign in</a>
          ) : (
            <>
              <a href="/profile.html" className="text-slate-400 hover:text-white">Profile</a>
              <a href="/settings.html" className="text-slate-400 hover:text-white">Settings</a>
              <a href="/login.html" className="text-slate-400 hover:text-white">Sign in</a>
            </>
          )}
        </nav>
        <a href={admin ? '/dashboard.html' : '/admin.html'} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-slate-300 hover:bg-white/5">
          {admin ? 'User area' : 'Admin area'}
        </a>
      </div>
    </header>
  );
}

function PlatformSidebar({ admin, links, currentPath }) {
  return (
    <aside className={`hidden border-r px-4 py-6 lg:block ${
      admin ? 'border-amber-300/15 bg-amber-300/[0.04]' : 'border-white/5 bg-white/[0.02]'
    }`}>
      <p className={`mb-4 px-3 text-[10px] font-semibold uppercase tracking-[0.2em] ${
        admin ? 'text-amber-200' : 'text-sky-300'
      }`}>
        {admin ? 'Administration' : 'Your drive'}
      </p>
      <nav className="space-y-1" aria-label={admin ? 'Admin navigation' : 'Drive navigation'}>
        <NavigationLinks links={links} currentPath={currentPath} />
      </nav>
      {!admin && (
        <>
          <div className="my-5 border-t border-white/10" />
          <p className="mb-3 px-3 text-[10px] font-semibold uppercase tracking-[0.2em] text-slate-500">Account</p>
          <nav className="space-y-1" aria-label="Account navigation">
            <NavigationLinks links={ACCOUNT_LINKS} currentPath={currentPath} />
          </nav>
        </>
      )}
    </aside>
  );
}

function PlatformFooter({ admin }) {
  return (
    <footer className="border-t border-white/5 px-4 py-5 text-center text-xs text-slate-500">
      DarzDrive · {admin ? 'Administrative workspace' : 'Private Telegram cloud drive'}
    </footer>
  );
}

function PageShell({ page, children }) {
  const admin = !!page.admin;
  const links = admin ? ADMIN_LINKS : USER_LINKS;
  const currentPath = `/${window.location.pathname.split('/').pop()}`;

  return (
    <div className="min-h-screen bg-[#080c14] text-slate-100">
      <PlatformHeader admin={admin} />

      <div className="mx-auto grid max-w-[1500px] lg:grid-cols-[230px_minmax(0,1fr)]">
        <PlatformSidebar admin={admin} links={links} currentPath={currentPath} />

        <main className="min-w-0 px-4 py-7 sm:px-6 lg:px-9">
          <nav className="mb-6 flex gap-2 overflow-x-auto pb-2 lg:hidden" aria-label={admin ? 'Admin navigation' : 'Drive navigation'}>
            {[...links, ...(!admin ? ACCOUNT_LINKS : [])].map(({ href, label }) => (
              <a
                key={href}
                href={href}
                aria-current={currentPath === href ? 'page' : undefined}
                className={`shrink-0 rounded-full border px-3 py-2 text-xs ${
                  currentPath === href ? 'border-sky-300/40 bg-sky-300/10 text-sky-100' : 'border-white/10 text-slate-400'
                }`}
              >
                {label}
              </a>
            ))}
          </nav>
          {children}
        </main>
      </div>

      <PlatformFooter admin={admin} />
    </div>
  );
}

function FeaturePage({ pageName }) {
  const page = PAGE_DETAILS[pageName] || {
    title: pageName.replace(/\.html$/, '').replaceAll('-', ' '),
    description: 'DarzDrive page.',
    message: 'This page is not connected yet.',
  };
  const Icon = page.icon || (page.admin ? Shield : File);
  const pageLinks = page.admin ? ADMIN_LINKS : USER_LINKS;

  if (page.layout === 'auth') {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#080c14] px-4 py-10 text-slate-100">
        <section className="w-full max-w-md rounded-3xl border border-white/10 bg-slate-900/70 p-7 shadow-2xl sm:p-9">
          <a href="/" className="text-lg font-bold text-white">DarzDrive</a>
          {page.admin && <p className="mt-4 text-xs font-semibold uppercase tracking-widest text-amber-200">Administration</p>}
          <h1 className="mt-7 text-2xl font-semibold text-white">{page.title}</h1>
          <p className="mt-2 text-sm text-slate-400">{page.description}</p>
          <div role="status" className="mt-6 rounded-2xl border border-amber-300/20 bg-amber-300/5 p-4 text-sm leading-6 text-amber-100">
            {page.message}
          </div>
          <nav className="mt-6 flex flex-wrap gap-4 text-sm" aria-label="Related pages">
            {(page.links || []).map(([href, label]) => (
              <a key={href} href={href} className="text-sky-300 hover:text-sky-200">{label}</a>
            ))}
          </nav>
        </section>
      </main>
    );
  }

  return (
    <PageShell page={page}>
      <section className={`rounded-3xl border p-6 sm:p-9 ${page.admin ? 'border-amber-300/15 bg-amber-300/[0.025]' : 'border-white/10 bg-slate-900/40'}`}>
        <div className={`mb-5 inline-flex rounded-2xl p-3 ${page.admin ? 'bg-amber-300/10 text-amber-200' : 'bg-sky-300/10 text-sky-200'}`}>
          <Icon className="h-6 w-6" />
        </div>
        <p className={`text-xs font-semibold uppercase tracking-[0.18em] ${page.admin ? 'text-amber-200' : 'text-sky-300'}`}>
          {page.admin ? 'Admin workspace' : 'DarzDrive'}
        </p>
        <h1 className="mt-2 text-3xl font-semibold capitalize tracking-tight text-white">{page.title}</h1>
        <p className="mt-2 text-sm text-slate-400">{page.description}</p>
        <div role="status" className="mt-7 max-w-2xl rounded-2xl border border-white/10 bg-black/10 p-4 text-sm leading-6 text-slate-300">
          {page.message}
        </div>
        <nav className="mt-7 flex flex-wrap gap-3" aria-label="Related pages">
          {(page.links || []).map(([href, label]) => (
            <a key={href} href={href} className="rounded-xl border border-white/10 px-4 py-2.5 text-sm text-sky-200 hover:bg-white/5">
              {label}
            </a>
          ))}
          {!page.links && pageLinks.filter((link) => link.href !== `/${pageName}`).slice(0, 4).map(({ href, label }) => (
            <a key={href} href={href} className="rounded-xl border border-white/10 px-4 py-2.5 text-sm text-slate-300 hover:bg-white/5">
              {label}
            </a>
          ))}
        </nav>
      </section>
    </PageShell>
  );
}

export default FeaturePage;
