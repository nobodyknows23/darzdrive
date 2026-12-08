import React, { useState } from 'react';
import { Key, Search, X } from 'lucide-react';
import { getAdminKey, setAdminKey } from '../utils';

export default function DriveNavbar({ searchQuery, setSearchQuery, missingCount = 0 }) {
  const [showAuthModal, setShowAuthModal] = useState(false);
  const [adminPassword, setAdminPassword] = useState(getAdminKey());
  const [hasAuth, setHasAuth] = useState(!!getAdminKey());

  const savePassword = () => {
    setAdminKey(adminPassword);
    setHasAuth(!!adminPassword);
    setShowAuthModal(false);
    window.location.reload();
  };

  return (
    <>
      <header className="sticky top-0 z-40 border-b border-white/10 bg-[#080c14]/90 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-7xl items-center gap-4 px-4 sm:px-6 lg:px-8">
          <a href="/" className="shrink-0 text-lg font-bold tracking-tight text-white">
            DarzDrive
            <span className="ml-2 hidden text-[10px] font-semibold uppercase tracking-wider text-slate-400 sm:inline">Personal Cloud Drive</span>
          </a>
          {missingCount > 0 && (
            <span
              className="h-2.5 w-2.5 shrink-0 rounded-full bg-rose-500"
              role="img"
              aria-label={`${missingCount} files are missing from Telegram`}
              title={`${missingCount} files are missing from Telegram`}
            />
          )}
          <div className="relative mx-auto w-full max-w-xl">
            <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="Search files and captions…"
              className="w-full rounded-full border border-white/10 bg-slate-900/80 py-2 pl-10 pr-4 text-sm text-white placeholder:text-slate-500 focus:border-sky-500/60 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={() => setShowAuthModal(true)}
            title={hasAuth ? 'Admin password saved in this browser' : 'Set admin password'}
            className={`shrink-0 rounded-xl border p-2 ${hasAuth ? 'border-emerald-500/30 text-emerald-400' : 'border-white/10 text-slate-400 hover:text-white'}`}
          >
            <Key className="h-4 w-4" />
          </button>
        </div>
      </header>

      {showAuthModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4">
          <section className="w-full max-w-sm rounded-2xl border border-white/15 bg-slate-900 p-6 shadow-2xl">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="font-bold text-white">Admin password</h2>
              <button onClick={() => setShowAuthModal(false)} aria-label="Close" className="text-slate-400 hover:text-white">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mb-4 text-xs text-slate-400">Used only for protected drive actions on this device.</p>
            <input
              type="password"
              autoComplete="current-password"
              value={adminPassword}
              onChange={(event) => setAdminPassword(event.target.value)}
              onKeyDown={(event) => event.key === 'Enter' && savePassword()}
              placeholder="Enter admin password"
              className="mb-5 w-full rounded-xl border border-white/15 bg-slate-950 px-4 py-2.5 text-sm text-white focus:border-sky-500 focus:outline-none"
            />
            <div className="flex justify-end gap-2">
              <button onClick={() => setShowAuthModal(false)} className="rounded-xl px-4 py-2 text-xs text-slate-400 hover:text-white">Cancel</button>
              <button onClick={savePassword} className="rounded-xl bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400">Save</button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
