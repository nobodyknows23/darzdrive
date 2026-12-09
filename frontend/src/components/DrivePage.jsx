import React, { useEffect, useMemo, useRef, useState } from 'react';
import { getAdminKey, getFileTypeInfo, formatBytes } from '../utils';
import Navbar from './DriveNavbar';

function FileCard({ file, onDelete, canManage }) {
  const type = getFileTypeInfo(file.mime_type, file.name);
  const downloadUrl = `/stream/${file.message_id}/${encodeURIComponent(file.name)}?dl=1`;
  const kind = type.isVideo ? 'Video' : type.isAudio ? 'Audio' : type.isImage ? 'Image' : type.isDoc ? 'Document' : 'File';
  const missing = !!file.telegram_deleted;

  return (
    <article className={`flex flex-col gap-3 rounded-2xl border bg-[#111726] p-4 ${missing ? 'border-rose-500/40' : 'border-white/10'}`}>
      {missing ? (
        <div className="min-w-0">
          <div className="relative mb-3 flex aspect-video items-center justify-center rounded-xl bg-slate-950 text-sky-400">
            <span className="text-sm font-bold uppercase tracking-widest">{type.ext}</span>
            <span className="absolute right-3 top-3 h-2.5 w-2.5 rounded-full bg-rose-500" aria-hidden="true" />
          </div>
          <h2 className="truncate text-sm font-semibold text-slate-100" title={file.name}>{file.name}</h2>
        </div>
      ) : (
        <a href={`/watch/${file.message_id}`} className="min-w-0">
          <div className="mb-3 flex aspect-video items-center justify-center rounded-xl bg-slate-950 text-sky-400">
            <span className="text-sm font-bold uppercase tracking-widest">{type.ext}</span>
          </div>
          <h2 className="truncate text-sm font-semibold text-slate-100" title={file.name}>{file.name}</h2>
        </a>
      )}
      <div className="flex items-center justify-between text-xs text-slate-400">
        <span>{kind} · {formatBytes(file.size)}</span>
        <span>{file.created_at ? new Date(file.created_at).toLocaleDateString() : ''}</span>
      </div>
      {missing && <p className="text-xs font-medium text-rose-300">Message deleted from Telegram</p>}
      {!missing && file.duplicate_count > 1 && (
        <p className="text-xs font-medium text-amber-300">
          Matching Telegram fingerprint · {file.duplicate_count} copies
        </p>
      )}
      {file.caption && <p className="line-clamp-2 text-xs text-slate-500" title={file.caption}>{file.caption}</p>}
      <div className="mt-auto flex items-center justify-between border-t border-white/5 pt-3">
        {missing ? (
          <span className="text-xs text-slate-500">Unavailable</span>
        ) : (
          <a href={`/watch/${file.message_id}`} className="text-xs font-semibold text-sky-400 hover:text-sky-300">Preview</a>
        )}
        <div className="flex gap-3">
          {canManage && (
            <button type="button" onClick={() => onDelete(file)} className="text-xs text-rose-400 hover:text-rose-300">
              {missing ? 'Remove record' : 'Delete'}
            </button>
          )}
          {!missing && <a href={downloadUrl} className="text-xs font-semibold text-slate-300 hover:text-white">Download</a>}
        </div>
      </div>
    </article>
  );
}

export default function DrivePage({ searchQuery, setSearchQuery }) {
  const [data, setData] = useState({
    files: [],
    folders: ['/'],
    stats: { total_files: 0, total_size: 0, missing_files: 0, duplicate_files: 0 },
    category_stats: [],
    folder_stats: [],
  });
  const [folder, setFolder] = useState(new URLSearchParams(window.location.search).get('folder') || '/');
  const [loading, setLoading] = useState(true);
  const [hasLoadedFiles, setHasLoadedFiles] = useState(false);
  const [error, setError] = useState('');
  const [sync, setSync] = useState(null);
  const [uploading, setUploading] = useState(false);
  const inputRef = useRef(null);
  const adminKey = getAdminKey();

  const loadFiles = async () => {
    if (!adminKey) {
      setError('Enter your admin password using the key button to load drive data.');
      setLoading(false);
      return;
    }
    try {
      const response = await fetch('/api/files?all_files=true', {
        headers: { 'x-auth': adminKey },
      });
      const result = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(result?.detail || `Unable to load drive data (HTTP ${response.status}).`);
      }
      if (!result || !Array.isArray(result.files) || !result.stats) {
        throw new Error('The drive API returned an invalid data response.');
      }
      setData(result);
      setHasLoadedFiles(true);
      setError('');
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { loadFiles(); }, []);

  useEffect(() => {
    const timer = window.setInterval(loadFiles, 30000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!sync?.running) return undefined;
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch('/api/sync/status', { headers: { 'x-auth': getAdminKey() } });
        if (!response.ok) throw new Error('Unable to read sync progress.');
        const result = await response.json();
        setSync(result);
        if (!result.running) loadFiles();
      } catch (err) {
        setSync((previous) => ({ ...previous, error: err.message, running: false, status: 'failed' }));
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [sync?.running]);

  const files = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return data.files.filter((file) => file.folder === folder &&
      (!query || `${file.name} ${file.caption || ''}`.toLowerCase().includes(query)));
  }, [data.files, folder, searchQuery]);

  const chooseFolder = (value) => {
    setFolder(value);
    const url = new URL(window.location.href);
    if (value === '/') url.searchParams.delete('folder');
    else url.searchParams.set('folder', value);
    window.history.replaceState(null, '', `${url.pathname}${url.search}`);
  };

  const startSync = async () => {
    if (!adminKey) {
      setError('Enter your admin password before starting a channel sync.');
      return;
    }
    try {
      const response = await fetch('/api/sync', { method: 'POST', headers: { 'x-auth': adminKey } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to start channel sync.');
      setSync(result);
      setError('');
    } catch (err) {
      setError(err.message);
    }
  };

  const uploadFiles = async (event) => {
    const selected = Array.from(event.target.files || []);
    event.target.value = '';
    if (!selected.length) return;
    if (!adminKey) {
      setError('Enter your admin password before uploading files.');
      return;
    }
    setUploading(true);
    setError('');
    try {
      for (const file of selected) {
        const body = new FormData();
        body.append('file', file);
        body.append('folder', folder);
        const response = await fetch('/api/upload', {
          method: 'POST',
          headers: { 'x-auth': adminKey },
          body,
        });
        if (!response.ok) {
          const result = await response.json();
          throw new Error(result.detail || `Upload failed for ${file.name}.`);
        }
      }
      await loadFiles();
    } catch (err) {
      setError(err.message);
    } finally {
      setUploading(false);
    }
  };

  const createFolder = async () => {
    if (!adminKey) {
      setError('Enter your admin password before creating a folder.');
      return;
    }
    const name = window.prompt('New folder name');
    if (!name?.trim()) return;
    const path = `${folder === '/' ? '' : folder}/${name.trim()}`.replace(/\/+/g, '/');
    try {
      const response = await fetch('/api/folders', {
        method: 'POST',
        headers: { 'x-auth': adminKey, 'content-type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      if (!response.ok) {
        const result = await response.json();
        throw new Error(result.detail || 'Unable to create folder.');
      }
      await loadFiles();
      chooseFolder(path);
    } catch (err) {
      setError(err.message);
    }
  };

  const deleteFile = async (file) => {
    const action = file.telegram_deleted ? 'Remove the missing record for' : 'Permanently delete';
    if (!window.confirm(`${action} "${file.name}"${file.telegram_deleted ? '?' : ' from the Telegram channel?'}`)) return;
    try {
      const response = await fetch(`/api/files/${file.id}`, {
        method: 'DELETE',
        headers: { 'x-auth': adminKey },
      });
      if (!response.ok) throw new Error('Unable to delete file.');
      await loadFiles();
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <div className="min-h-screen bg-[#080c14] text-slate-100">
      <Navbar
        searchQuery={searchQuery}
        setSearchQuery={setSearchQuery}
        missingCount={data.stats.missing_files || 0}
      />
      <main className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
        <section className="mb-7 flex flex-col gap-4 border-b border-white/10 pb-6 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <p className="mb-2 text-xs font-semibold uppercase tracking-widest text-sky-400">Telegram Channel Storage</p>
            <h1 className="text-3xl font-bold text-white">My Drive</h1>
            <p className="mt-2 text-sm text-slate-400">
              {loading ? 'Loading drive data…' : !hasLoadedFiles ? 'Drive data unavailable' : `${data.stats.total_files} files · ${formatBytes(data.stats.total_size)}`}
            </p>
            {(data.stats.missing_files > 0 || data.stats.duplicate_files > 0) && (
              <p className="mt-1 text-xs text-slate-500">
                {data.stats.missing_files || 0} missing from Telegram · {data.stats.duplicate_files || 0} duplicate uploads
              </p>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <select
              value={folder}
              onChange={(event) => chooseFolder(event.target.value)}
              className="max-w-56 rounded-xl border border-white/10 bg-slate-900 px-3 py-2 text-sm text-slate-200"
              aria-label="Current folder"
            >
              {(data.folders || ['/']).map((path) => <option key={path} value={path}>{path}</option>)}
            </select>
            <button onClick={createFolder} className="rounded-xl border border-white/10 bg-slate-800 px-3 py-2 text-sm hover:bg-slate-700">
              New folder
            </button>
            <button onClick={() => inputRef.current?.click()} disabled={uploading} className="rounded-xl bg-sky-500 px-3 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50">
              {uploading ? 'Uploading…' : 'Upload'}
            </button>
            <input ref={inputRef} type="file" multiple hidden onChange={uploadFiles} />
            <button onClick={startSync} disabled={sync?.running} className="rounded-xl border border-sky-400/40 bg-sky-500/10 px-3 py-2 text-sm font-semibold text-sky-300 hover:bg-sky-500/20 disabled:opacity-50">
              {sync?.running ? 'Syncing…' : 'Sync channel'}
            </button>
          </div>
        </section>

        <section className="mb-7 rounded-2xl border border-white/10 bg-[#111726] p-5">
          <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold text-white">Storage explorer</h2>
            <p className="text-xs text-slate-400">
              {loading ? 'Loading drive data…' : !hasLoadedFiles ? 'Drive data unavailable' : `Available Telegram files · ${formatBytes(data.stats.total_size)} used`}
            </p>
          </div>
          <div className="grid gap-6 lg:grid-cols-2">
            <div>
              <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">By category</h3>
              {data.category_stats.length ? (
                <div className="grid grid-cols-2 gap-2">
                  {data.category_stats.map((item) => (
                    <div key={item.category} className="rounded-xl border border-white/5 bg-slate-950/60 p-3">
                      <p className="text-sm font-medium text-slate-200">{item.category}</p>
                      <p className="mt-1 text-xs text-slate-400">{item.count} files · {formatBytes(item.size)}</p>
                    </div>
                  ))}
                </div>
              ) : !hasLoadedFiles ? (
                <p className="text-sm text-slate-500">Category data unavailable.</p>
              ) : (
                <p className="text-sm text-slate-500">No available files to summarize.</p>
              )}
            </div>
            <div>
              <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">By folder</h3>
              {data.folder_stats.length ? (
                <div className="max-h-56 space-y-1 overflow-y-auto">
                  {data.folder_stats.map((item) => (
                    <button
                      key={item.path}
                      type="button"
                      onClick={() => chooseFolder(item.path)}
                      className="flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left hover:bg-white/5"
                    >
                      <span className="min-w-0 truncate text-sm text-slate-300">{item.path}</span>
                      <span className="shrink-0 text-xs text-slate-500">
                        {item.count} · {formatBytes(item.size)}
                      </span>
                    </button>
                  ))}
                </div>
              ) : !hasLoadedFiles ? (
                <p className="text-sm text-slate-500">Folder data unavailable.</p>
              ) : (
                <p className="text-sm text-slate-500">No folders with available files.</p>
              )}
            </div>
          </div>
        </section>

        {sync && (
          <section className="mb-6 rounded-xl border border-white/10 bg-slate-900/70 p-4 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong className="capitalize text-slate-100">Sync {sync.status}</strong>
              <span className="text-slate-300">
                Scanned {sync.scanned} · Imported {sync.imported} · Skipped {sync.skipped} · Failed {sync.failed} · Newly missing {sync.missing || 0}
              </span>
            </div>
            {sync.error && <p className="mt-2 text-rose-300">{sync.error}</p>}
          </section>
        )}

        {error && <p role="alert" className="mb-5 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">{error}</p>}
        {loading ? (
          <p className="py-16 text-center text-slate-400">Loading files…</p>
        ) : !hasLoadedFiles ? (
          <div role="alert" className="rounded-2xl border border-rose-500/30 bg-rose-500/10 px-5 py-16 text-center">
            <p className="text-sm text-rose-200">{error || 'Drive data is unavailable.'}</p>
            <button type="button" onClick={loadFiles} className="mt-4 rounded-xl border border-white/10 px-4 py-2 text-sm hover:bg-white/5">
              Retry
            </button>
          </div>
        ) : files.length ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {files.map((file) => <FileCard key={file.id} file={file} canManage={!!adminKey} onDelete={deleteFile} />)}
          </div>
        ) : (
          <div className="rounded-2xl border border-white/10 bg-[#111726] px-5 py-16 text-center">
            <h2 className="text-lg font-semibold text-white">This folder is empty</h2>
            <p className="mt-2 text-sm text-slate-400">Upload files or sync your Telegram channel to populate your drive.</p>
          </div>
        )}
      </main>
    </div>
  );
}
