import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Archive, ArrowLeft, AudioLines, Check, ChevronLeft, ChevronRight, Clock3,
  File, FileText, Film, Folder, HardDrive, Heart, Image, KeyRound, LayoutDashboard,
  List, LockKeyhole, Moon, MoreHorizontal, Play, ShieldCheck,
  Sparkles, Sun, Upload, Video, X,
} from 'lucide-react';
import { formatBytes, formatTime, getAdminKey, getFileTypeInfo } from '../utils';
import Navbar from './DriveNavbar';

const SECTIONS = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'photos', label: 'Photos', icon: Image },
  { id: 'videos', label: 'Videos', icon: Film },
  { id: 'documents', label: 'Documents', icon: FileText },
  { id: 'audio', label: 'Audio', icon: AudioLines },
  { id: 'others', label: 'Others', icon: Archive },
  { id: 'favorites', label: 'Favorites', icon: Heart },
  { id: 'all', label: 'All files', icon: HardDrive },
  { id: 'vault', label: 'Private vault', icon: LockKeyhole },
];

function categoryFor(file) {
  const type = getFileTypeInfo(file.mime_type, file.name);
  if (type.isImage) return 'photos';
  if (type.isVideo) return 'videos';
  if (type.isAudio) return 'audio';
  if (type.isDoc) return 'documents';
  return 'others';
}

function parseUploadDate(value) {
  if (!value) return null;
  const timestamp = typeof value === 'string' && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)
    ? `${value.replace(' ', 'T')}Z`
    : value;
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatUploadDate(value, options = {}) {
  const date = parseUploadDate(value);
  if (!date) return 'Date unavailable';
  return new Intl.DateTimeFormat('en-IN', {
    timeZone: 'Asia/Kolkata',
    dateStyle: options.dateStyle || 'medium',
    ...(options.timeStyle ? { timeStyle: options.timeStyle } : options.time ? { timeStyle: 'short' } : {}),
  }).format(date);
}

function uploadTimestamp(file) {
  return parseUploadDate(file.created_at)?.getTime() ?? 0;
}

function uploadFileWithProgress(file, folder, adminKey, onProgress) {
  return new Promise((resolve, reject) => {
    const body = new FormData();
    body.append('file', file);
    body.append('folder', folder);

    const request = new XMLHttpRequest();
    request.open('POST', '/api/upload');
    if (adminKey) request.setRequestHeader('x-auth', adminKey);
    request.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    });
    request.addEventListener('load', () => {
      let result;
      try {
        result = JSON.parse(request.responseText);
      } catch {
        reject(new Error(`Upload failed for ${file.name}: the server returned an invalid response.`));
        return;
      }
      if (request.status < 200 || request.status >= 300) {
        const detail = result && typeof result.detail === 'string' ? result.detail : `Upload failed for ${file.name}.`;
        reject(new Error(detail));
        return;
      }
      resolve(result);
    });
    request.addEventListener('error', () => reject(new Error(`Network error while uploading ${file.name}.`)));
    request.addEventListener('abort', () => reject(new Error(`Upload cancelled for ${file.name}.`)));
    request.send(body);
  });
}

function mediaUrl(file, vaultMode) {
  return vaultMode
    ? `/api/vault/stream/${encodeURIComponent(file.vault_id)}`
    : `/stream/${file.message_id}`;
}

function thumbnailUrl(file, vaultMode) {
  return vaultMode
    ? `/api/vault/thumb/${encodeURIComponent(file.vault_id)}`
    : `/thumb/${file.message_id}`;
}

function PdfThumbnail({ url, name }) {
  const containerRef = useRef(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let loadingTask;
    let cancelled = false;
    const renderPage = async () => {
      const pdfjs = window.pdfjsLib;
      const canvas = containerRef.current?.querySelector('canvas');
      if (!pdfjs || !canvas || cancelled) {
        setFailed(true);
        return;
      }
      try {
        pdfjs.GlobalWorkerOptions.workerSrc =
          'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
        loadingTask = pdfjs.getDocument({
          url,
          withCredentials: true,
          disableAutoFetch: true,
          disableStream: true,
          rangeChunkSize: 65536,
        });
        const document = await loadingTask.promise;
        const page = await document.getPage(1);
        if (cancelled) return;
        const viewport = page.getViewport({ scale: 0.65 });
        const context = canvas.getContext('2d');
        if (!context) throw new Error('Canvas is unavailable.');
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        await page.render({ canvasContext: context, viewport }).promise;
      } catch {
        if (!cancelled) setFailed(true);
      }
    };

    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        observer.disconnect();
        renderPage();
      }
    }, { rootMargin: '120px' });
    if (containerRef.current) observer.observe(containerRef.current);
    return () => {
      cancelled = true;
      observer.disconnect();
      loadingTask?.destroy();
    };
  }, [url]);

  if (failed) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-indigo-950/60 to-slate-950 text-indigo-200">
        <FileText className="h-8 w-8" />
        <span className="text-[10px] font-semibold uppercase tracking-[0.18em]">PDF</span>
      </div>
    );
  }
  return (
    <div ref={containerRef} className="flex h-full items-center justify-center overflow-hidden bg-slate-950 p-2">
      <canvas aria-label={`First page preview of ${name}`} className="h-full max-w-full object-contain shadow-xl" />
    </div>
  );
}

function FileCard({
  file, vaultMode, listMode, selected, onSelect, onPreview,
  onFavorite, onMoveToVault, onRestore, canManage, vaultUnlocked,
}) {
  const type = getFileTypeInfo(file.mime_type, file.name);
  const [thumbnailFailed, setThumbnailFailed] = useState(false);
  const previewable = type.isVideo || type.isImage;
  const missing = !!file.telegram_deleted;
  const streamUrl = mediaUrl(file, vaultMode);
  const imageUrl = type.isImage ? streamUrl : thumbnailUrl(file, vaultMode);
  const showImage = !missing && !thumbnailFailed && (type.isImage || type.isVideo);
  const Icon = type.isImage ? Image : type.isVideo ? Video : type.isAudio ? AudioLines : type.isDoc ? FileText : File;

  return (
    <article className={`group relative overflow-hidden rounded-2xl border transition duration-200 ${
      selected
        ? 'border-sky-400/70 bg-sky-400/5 ring-1 ring-sky-400/30'
        : missing
          ? 'border-rose-500/30 bg-rose-950/10'
          : 'border-slate-200/10 bg-slate-900/70 hover:-translate-y-0.5 hover:border-slate-300/20 hover:shadow-xl hover:shadow-black/20'
    } ${listMode ? 'flex items-center gap-4 p-3' : ''}`}>
      {!vaultMode && (
        <label className="theme-dark-control absolute left-3 top-3 z-10 flex h-8 w-8 cursor-pointer items-center justify-center rounded-full bg-slate-950/70 text-white opacity-100 backdrop-blur transition sm:opacity-0 sm:group-hover:opacity-100 has-[:checked]:opacity-100">
          <input
            type="checkbox"
            checked={selected}
            onChange={(event) => onSelect(file.id, event.target.checked)}
            aria-label={`Select ${file.name}`}
            className="peer sr-only"
          />
          <Check className="h-4 w-4 opacity-0 peer-checked:opacity-100" />
        </label>
      )}
      {!vaultMode && canManage && !missing && (
        <button
          type="button"
          onClick={() => onFavorite(file)}
          className={`theme-dark-control absolute right-3 top-3 z-10 flex h-8 w-8 items-center justify-center rounded-full backdrop-blur transition ${
            file.is_favorite ? 'bg-rose-500/90 text-white' : 'bg-slate-950/70 text-white opacity-0 group-hover:opacity-100 hover:bg-slate-800'
          }`}
          aria-label={file.is_favorite ? 'Remove from favorites' : 'Add to favorites'}
          title={file.is_favorite ? 'Remove favorite' : 'Add favorite'}
        >
          <Heart className={`h-4 w-4 ${file.is_favorite ? 'fill-current' : ''}`} />
        </button>
      )}

      <button
        type="button"
        onClick={() => !missing && (vaultMode || previewable || type.isAudio ? onPreview(file) : window.location.assign(`/watch/${file.message_id}`))}
        className={`relative block overflow-hidden bg-slate-950 text-left ${
          listMode ? 'h-20 w-28 shrink-0 rounded-xl' : 'aspect-[4/3] w-full'
        }`}
        aria-label={`Open ${file.name}`}
        disabled={missing}
      >
        {showImage ? (
          <img
            src={imageUrl}
            alt=""
            loading="lazy"
            onError={() => setThumbnailFailed(true)}
            className={`h-full w-full object-cover transition duration-500 group-hover:scale-[1.03] ${
              type.isVideo ? 'brightness-75' : ''
            }`}
          />
        ) : type.isPdf && !missing ? (
          <PdfThumbnail url={streamUrl} name={file.name} />
        ) : (
          <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-slate-900 to-slate-950 text-slate-400">
            <Icon className={`h-8 w-8 ${type.isVideo ? 'text-sky-300' : type.isDoc ? 'text-indigo-300' : 'text-slate-400'}`} />
            <span className="text-[10px] font-semibold uppercase tracking-[0.18em]">
              {missing ? 'Unavailable' : type.ext || 'FILE'}
            </span>
          </div>
        )}
        {type.isVideo && !missing && (
          <>
            <span className="theme-dark-control absolute inset-0 flex items-center justify-center text-white">
              <span className="flex h-11 w-11 items-center justify-center rounded-full border border-white/30 bg-black/35 backdrop-blur">
                <Play className="ml-0.5 h-5 w-5 fill-current" />
              </span>
            </span>
            {file.duration > 0 && (
              <span className="theme-dark-control absolute bottom-2 right-2 rounded-md bg-black/70 px-2 py-1 text-[10px] font-medium text-white">
                {formatTime(file.duration)}
              </span>
            )}
          </>
        )}
      </button>

      <div className={`min-w-0 flex-1 ${listMode ? '' : 'p-3.5'}`}>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold text-slate-100" title={file.name}>{file.name}</h3>
            <p className="mt-1 truncate text-xs text-slate-400">{file.folder || '/'}</p>
          </div>
          {vaultMode && (
            <span className="rounded-full bg-violet-400/10 p-1.5 text-violet-300" title="Encrypted metadata">
              <ShieldCheck className="h-3.5 w-3.5" />
            </span>
          )}
        </div>
        <div className="mt-3 flex items-center justify-between gap-2 text-[11px] text-slate-500">
          <span>{formatBytes(file.size)}</span>
          <span>{formatUploadDate(file.created_at)}</span>
        </div>
        {missing && <p className="mt-2 text-xs text-rose-300">Deleted from Telegram</p>}
        {!missing && !vaultMode && file.duplicate_count > 1 && (
          <p className="mt-2 text-[11px] text-amber-300">{file.duplicate_count} matching uploads</p>
        )}
        {!missing && (canManage || vaultMode) && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-white/5 pt-3">
            {canManage && !vaultMode && vaultUnlocked && (
              <button type="button" onClick={() => onMoveToVault(file)} className="text-[11px] font-medium text-violet-300 hover:text-violet-200">
                Move to vault
              </button>
            )}
            {vaultMode && canManage && (
              <button type="button" onClick={() => onRestore(file)} className="text-[11px] font-medium text-sky-300 hover:text-sky-200">
                Restore to drive
              </button>
            )}
          </div>
        )}
        <p className="mt-3 border-t border-white/5 pt-2 text-[10px] text-slate-500" title="Telegram upload time displayed in India Standard Time (UTC+05:30)">
          <time dateTime={file.created_at || undefined}>
            Uploaded {formatUploadDate(file.created_at, { dateStyle: 'short', timeStyle: 'medium' })} IST
          </time>
        </p>
      </div>
    </article>
  );
}

function PreviewOverlay({ file, files, vaultMode, onClose, onChange }) {
  const type = getFileTypeInfo(file.mime_type, file.name);
  const items = files.filter((item) => {
    const itemType = getFileTypeInfo(item.mime_type, item.name);
    return type.isImage ? itemType.isImage : type.isVideo ? itemType.isVideo : itemType.isAudio;
  });
  const index = items.findIndex((item) => (vaultMode ? item.vault_id === file.vault_id : item.id === file.id));
  const move = (offset) => {
    if (items.length < 2) return;
    onChange(items[(index + offset + items.length) % items.length]);
  };
  useEffect(() => {
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') onClose();
      if (event.key === 'ArrowLeft') move(-1);
      if (event.key === 'ArrowRight') move(1);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [file, index, items.length]);

  const stream = mediaUrl(file, vaultMode);
  let content;
  if (type.isImage) {
    content = <img src={stream} alt={file.name} className="max-h-[78vh] max-w-full object-contain" />;
  } else if (type.isVideo) {
    content = <video src={stream} controls autoPlay playsInline className="max-h-[78vh] w-full rounded-xl bg-black" />;
  } else if (type.isAudio) {
    content = (
      <div className="w-full max-w-2xl rounded-3xl border border-white/10 bg-slate-900 p-10 text-center">
        <AudioLines className="mx-auto mb-6 h-16 w-16 text-sky-300" />
        <audio src={stream} controls autoPlay className="w-full" />
      </div>
    );
  } else if (type.isPdf) {
    content = <iframe src={stream} title={file.name} className="h-[78vh] w-full rounded-xl bg-white" />;
  } else {
    content = (
      <div className="rounded-3xl border border-white/10 bg-slate-900 p-12 text-center">
        <FileText className="mx-auto mb-4 h-14 w-14 text-indigo-300" />
        <p className="text-sm text-slate-300">Preview is not available for this format.</p>
        <a href={`${stream}?dl=1`} className="mt-4 inline-block text-sm font-semibold text-sky-300">Download file</a>
      </div>
    );
  }

  return (
    <div className="fixed inset-0 z-[70] flex flex-col bg-[#05070c]/95 p-4 backdrop-blur-xl sm:p-8" role="dialog" aria-modal="true" aria-label={`Preview ${file.name}`}>
      <header className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold text-white">{file.name}</h2>
          <p className="mt-1 text-xs text-slate-400">{formatBytes(file.size)} · Uploaded {formatUploadDate(file.created_at, { dateStyle: 'short', timeStyle: 'medium' })} IST</p>
        </div>
        <div className="flex items-center gap-2">
          <a href={`${stream}?dl=1`} className="rounded-xl border border-white/10 px-3 py-2 text-xs text-slate-200 hover:bg-white/10">Download</a>
          <button type="button" onClick={onClose} aria-label="Back to files" className="inline-flex items-center gap-2 rounded-xl border border-white/10 px-3 py-2 text-xs text-slate-300 hover:bg-white/10">
            <ArrowLeft className="h-4 w-4" /> Back
          </button>
        </div>
      </header>
      <div className="relative flex min-h-0 flex-1 items-center justify-center py-6">
        {content}
        {items.length > 1 && (
          <>
            <button type="button" onClick={() => move(-1)} aria-label="Previous file" className="absolute left-0 rounded-full bg-white/10 p-3 text-white hover:bg-white/20">
              <ChevronLeft className="h-5 w-5" />
            </button>
            <button type="button" onClick={() => move(1)} aria-label="Next file" className="absolute right-0 rounded-full bg-white/10 p-3 text-white hover:bg-white/20">
              <ChevronRight className="h-5 w-5" />
            </button>
          </>
        )}
      </div>
      {file.caption && <p className="mx-auto max-w-3xl truncate text-center text-xs text-slate-500">{file.caption}</p>}
    </div>
  );
}

function LoadingGrid() {
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
      {Array.from({ length: 10 }, (_, index) => (
        <div key={index} className="animate-pulse overflow-hidden rounded-2xl border border-white/5 bg-slate-900/60">
          <div className="aspect-[4/3] bg-slate-800/80" />
          <div className="space-y-2 p-4">
            <div className="h-3 w-3/4 rounded bg-slate-800" />
            <div className="h-2.5 w-1/2 rounded bg-slate-800" />
          </div>
        </div>
      ))}
    </div>
  );
}

export default function CloudDashboard({ searchQuery, setSearchQuery, initialSection = 'dashboard', user }) {
  const [data, setData] = useState({ files: [], folders: ['/'], stats: {}, category_stats: [] });
  const [section, setSection] = useState(initialSection);
  const [folder, setFolder] = useState(
    new URLSearchParams(window.location.search).get('folder') || 'all',
  );
  const [sort, setSort] = useState('newest');
  const [dateFilter, setDateFilter] = useState('all');
  const [listMode, setListMode] = useState(false);
  const [selected, setSelected] = useState([]);
  const [loading, setLoading] = useState(true);
  const [hasLoadedFiles, setHasLoadedFiles] = useState(false);
  const [filesError, setFilesError] = useState('');
  const [error, setError] = useState('');
  const [sync, setSync] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(null);
  const [preview, setPreview] = useState(null);
  const [vaultFiles, setVaultFiles] = useState([]);
  const [vaultUnlocked, setVaultUnlocked] = useState(false);
  const [vaultConfigured, setVaultConfigured] = useState(false);
  const [vaultKey, setVaultKey] = useState('');
  const [vaultPrompt, setVaultPrompt] = useState(false);
  const [theme, setTheme] = useState(() => {
    const savedTheme = localStorage.getItem('darzdrive_theme');
    return savedTheme === 'dark' ? 'dark' : 'light';
  });
  const [moveFolder, setMoveFolder] = useState('/');
  const inputRef = useRef(null);
  const adminKey = getAdminKey();

  const loadFiles = useCallback(async () => {
    if (!adminKey && !user) {
      setFilesError('Sign in to load drive data.');
      setLoading(false);
      return;
    }
    try {
      const response = await fetch('/api/files?all_files=true', {
        headers: adminKey ? { 'x-auth': adminKey } : {},
        credentials: 'same-origin',
      });
      const result = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(
          result?.detail || `Unable to load drive data (HTTP ${response.status}).`,
        );
      }
      if (
        !result
        || !Array.isArray(result.files)
        || !result.stats
        || !Array.isArray(result.category_stats)
        || !Array.isArray(result.folder_stats)
      ) {
        throw new Error('The drive API returned an invalid data response.');
      }
      setData(result);
      setHasLoadedFiles(true);
      setFilesError('');
    } catch (err) {
      setFilesError(err.message || 'Unable to load drive data.');
    } finally {
      setLoading(false);
    }
  }, [adminKey, user]);

  const refreshVault = useCallback(async () => {
    if (!adminKey) {
      setVaultConfigured(false);
      setVaultUnlocked(false);
      setVaultFiles([]);
      return;
    }
    const statusResponse = await fetch('/api/vault/status');
    if (!statusResponse.ok) throw new Error('Unable to check Private Vault status.');
    const status = await statusResponse.json();
    setVaultConfigured(status.configured);
    setVaultUnlocked(status.unlocked);
    if (status.unlocked) {
      const response = await fetch('/api/vault/files');
      if (response.status === 401) {
        setVaultUnlocked(false);
        setVaultFiles([]);
        return;
      }
      if (!response.ok) throw new Error('Unable to load the Private Vault.');
      const result = await response.json();
      setVaultFiles(result.files || []);
    } else {
      setVaultFiles([]);
    }
  }, [adminKey]);

  const loadSyncStatus = useCallback(async () => {
    if (!adminKey) return;
    const response = await fetch('/api/sync/status', { headers: { 'x-auth': adminKey } });
    if (!response.ok) throw new Error('Unable to load synchronization status.');
    setSync(await response.json());
  }, [adminKey]);

  useEffect(() => { loadFiles(); }, [loadFiles]);
  useEffect(() => {
    refreshVault().catch((err) => setError(err.message));
    loadSyncStatus().catch((err) => setError(err.message));
  }, [loadSyncStatus, refreshVault]);
  useEffect(() => {
    const timer = window.setInterval(loadFiles, 30000);
    return () => window.clearInterval(timer);
  }, [loadFiles]);
  useEffect(() => {
    const timer = window.setInterval(
      () => refreshVault().catch((err) => setError(err.message)),
      30000,
    );
    return () => window.clearInterval(timer);
  }, [refreshVault]);
  useEffect(() => {
    const timer = window.setInterval(
      () => loadSyncStatus().catch((err) => setError(err.message)),
      sync?.running ? 2000 : 30000,
    );
    return () => window.clearInterval(timer);
  }, [loadSyncStatus, sync?.running]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('darzdrive_theme', theme);
  }, [theme]);

  const activeFiles = useMemo(() => data.files.filter((file) => !file.telegram_deleted), [data.files]);
  const counts = useMemo(() => ({
    photos: activeFiles.filter((file) => categoryFor(file) === 'photos').length,
    videos: activeFiles.filter((file) => categoryFor(file) === 'videos').length,
    documents: activeFiles.filter((file) => categoryFor(file) === 'documents').length,
    audio: activeFiles.filter((file) => categoryFor(file) === 'audio').length,
    others: activeFiles.filter((file) => categoryFor(file) === 'others').length,
    favorites: activeFiles.filter((file) => file.is_favorite).length,
  }), [activeFiles]);

  const sectionFiles = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    let files = section === 'vault' ? vaultFiles : activeFiles;
    if (section === 'favorites') files = files.filter((file) => file.is_favorite);
    else if (['photos', 'videos', 'documents', 'audio', 'others'].includes(section)) {
      files = files.filter((file) => categoryFor(file) === section);
    }
    if (section !== 'vault' && folder !== 'all') files = files.filter((file) => file.folder === folder);
    if (query) files = files.filter((file) => file.name.toLowerCase().includes(query));
    if (dateFilter !== 'all') {
      const threshold = Date.now() - (dateFilter === 'today' ? 86400000 : dateFilter === 'week' ? 604800000 : 2592000000);
      files = files.filter((file) => {
        const uploadedAt = parseUploadDate(file.created_at)?.getTime();
        return uploadedAt !== undefined && uploadedAt >= threshold;
      });
    }
    const sorted = [...files];
    if (sort === 'oldest') sorted.sort((a, b) => uploadTimestamp(a) - uploadTimestamp(b));
    else if (sort === 'largest') sorted.sort((a, b) => b.size - a.size);
    else if (sort === 'name') sorted.sort((a, b) => a.name.localeCompare(b.name));
    else sorted.sort((a, b) => uploadTimestamp(b) - uploadTimestamp(a));
    return sorted;
  }, [activeFiles, dateFilter, folder, searchQuery, section, sort, vaultFiles]);

  const timelineGroups = useMemo(() => {
    if (!['photos', 'all', 'videos', 'documents', 'audio', 'others'].includes(section)) return [];
    const groups = new Map();
    for (const file of sectionFiles) {
      const date = parseUploadDate(file.created_at);
      let groupKey = 'unknown';
      if (date) {
        const parts = new Intl.DateTimeFormat('en', {
          timeZone: 'Asia/Kolkata',
          year: 'numeric',
          month: '2-digit',
          day: '2-digit',
        }).formatToParts(date);
        groupKey = `${parts.find((part) => part.type === 'year')?.value}-${parts.find((part) => part.type === 'month')?.value}-${parts.find((part) => part.type === 'day')?.value}`;
      }
      if (!groups.has(groupKey)) groups.set(groupKey, []);
      groups.get(groupKey).push(file);
    }
    return [...groups.entries()];
  }, [section, sectionFiles]);
  const photos = useMemo(
    () => activeFiles
      .filter((file) => categoryFor(file) === 'photos')
      .sort((a, b) => uploadTimestamp(b) - uploadTimestamp(a)),
    [activeFiles],
  );
  const categoryStorage = useMemo(
    () => Object.fromEntries((data.category_stats || []).map((item) => [item.category.toLowerCase(), item])),
    [data.category_stats],
  );
  const sectionLabel = SECTIONS.find((item) => item.id === section)?.label || 'Dashboard';
  const statSize = activeFiles.reduce((sum, file) => sum + Number(file.size || 0), 0);
  const fileDataUnavailable = !hasLoadedFiles && !!filesError;

  const selectFile = (fileId, checked) => {
    setSelected((previous) => checked
      ? [...new Set([...previous, fileId])]
      : previous.filter((id) => id !== fileId));
  };

  const chooseFolder = (value) => {
    setFolder(value);
    const url = new URL(window.location.href);
    if (value === 'all') url.searchParams.delete('folder');
    else url.searchParams.set('folder', value);
    window.history.replaceState(null, '', `${url.pathname}${url.search}`);
  };

  const startSync = async (fullScan = false) => {
    if (!adminKey) {
      setError('Set your admin password using the key button before syncing.');
      return;
    }
    try {
      const response = await fetch(`/api/sync${fullScan ? '?full_scan=true' : ''}`, {
        method: 'POST',
        headers: { 'x-auth': adminKey },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to start channel sync.');
      setSync(result);
      setError('');
    } catch (err) {
      setError(err.message);
    }
  };

  const uploadFiles = async (event) => {
    const selectedFiles = Array.from(event.target.files || []);
    event.target.value = '';
    if (!selectedFiles.length) return;
    if (!adminKey && user?.role !== 'user') {
      setError('Only registered accounts and administrators can upload files.');
      return;
    }
    setUploading(true);
    setUploadProgress({ percent: 0, fileName: selectedFiles[0].name, fileIndex: 1, totalFiles: selectedFiles.length });
    setError('');
    try {
      const totalBytes = selectedFiles.reduce((sum, file) => sum + file.size, 0);
      let completedBytes = 0;
      for (const [index, file] of selectedFiles.entries()) {
        const percent = totalBytes ? Math.floor((completedBytes / totalBytes) * 100) : 0;
        setUploadProgress({ percent, fileName: file.name, fileIndex: index + 1, totalFiles: selectedFiles.length });
        await uploadFileWithProgress(file, folder === 'all' ? '/' : folder, adminKey, (ratio) => {
          const currentBytes = completedBytes + file.size * Math.min(ratio, 1);
          const percent = totalBytes ? Math.min(99, Math.floor((currentBytes / totalBytes) * 100)) : 0;
          setUploadProgress({ percent, fileName: file.name, fileIndex: index + 1, totalFiles: selectedFiles.length });
        });
        completedBytes += file.size;
      }
      setUploadProgress({ percent: 100, fileName: 'Upload complete', fileIndex: selectedFiles.length, totalFiles: selectedFiles.length });
      await loadFiles();
    } catch (err) {
      setError(err.message);
      setUploadProgress(null);
    } finally {
      setUploading(false);
    }
  };

  const createFolder = async () => {
    if (!adminKey) return setError('Set your admin password before creating a folder.');
    const name = window.prompt('New folder name');
    if (!name?.trim()) return;
    const base = folder === 'all' ? '/' : folder;
    const path = `${base === '/' ? '' : base}/${name.trim()}`.replace(/\/+/g, '/');
    try {
      const response = await fetch('/api/folders', {
        method: 'POST',
        headers: { 'x-auth': adminKey, 'content-type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to create folder.');
      await loadFiles();
      chooseFolder(path);
    } catch (err) {
      setError(err.message);
    }
  };

  const toggleFavorite = async (file) => {
    if (!adminKey) return setError('Set your admin password before changing favorites.');
    try {
      const response = await fetch(`/api/files/${file.id}/favorite`, {
        method: 'PATCH',
        headers: { 'x-auth': adminKey, 'content-type': 'application/json' },
        body: JSON.stringify({ favorite: !file.is_favorite }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to update favorite.');
      setData((previous) => ({
        ...previous,
        files: previous.files.map((item) => item.id === file.id ? { ...item, is_favorite: !file.is_favorite } : item),
      }));
    } catch (err) {
      setError(err.message);
    }
  };

  const unlockVault = async (event) => {
    event.preventDefault();
    try {
      const response = await fetch('/api/vault/unlock', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ secret: vaultKey }),
      });
      const result = await response.json();
      setVaultKey('');
      if (!response.ok) throw new Error(result.detail || 'Unable to unlock the vault.');
      setVaultPrompt(false);
      await refreshVault();
      setSection('vault');
      setError('');
    } catch (err) {
      setVaultKey('');
      setError(err.message);
    }
  };

  const lockVault = async () => {
    try {
      const response = await fetch('/api/vault/lock', { method: 'POST' });
      if (!response.ok) throw new Error('Unable to lock the Private Vault.');
      setVaultFiles([]);
      setVaultUnlocked(false);
      setPreview(null);
      setSection('dashboard');
    } catch (err) {
      setError(err.message);
    }
  };

  const moveToVault = async (file) => {
    if (!adminKey) return setError('Set your admin password before moving files into the vault.');
    if (!vaultUnlocked) {
      setSection('vault');
      setVaultPrompt(true);
      return;
    }
    if (!window.confirm(`Encrypt and move "${file.name}" into your Private Vault?`)) return;
    try {
      const response = await fetch(`/api/vault/files/${file.id}`, {
        method: 'POST',
        headers: { 'x-auth': adminKey },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to move file into the vault.');
      await Promise.all([loadFiles(), refreshVault()]);
    } catch (err) {
      setError(err.message);
    }
  };

  const restoreFromVault = async (file) => {
    if (!adminKey) return setError('Set your admin password before restoring vault files.');
    try {
      const response = await fetch(`/api/vault/files/${encodeURIComponent(file.vault_id)}/restore`, {
        method: 'POST',
        headers: { 'x-auth': adminKey },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to restore vault file.');
      await Promise.all([loadFiles(), refreshVault()]);
    } catch (err) {
      setError(err.message);
    }
  };

  const bulkMove = async () => {
    if (!adminKey) return setError('Set your admin password before moving files.');
    try {
      const response = await fetch('/api/files/bulk-move', {
        method: 'POST',
        headers: { 'x-auth': adminKey, 'content-type': 'application/json' },
        body: JSON.stringify({ ids: selected, folder: moveFolder }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to move selected files.');
      setSelected([]);
      await loadFiles();
    } catch (err) {
      setError(err.message);
    }
  };

  const bulkDelete = async () => {
    if (!adminKey) return setError('Set your admin password before deleting files.');
    if (!window.confirm(`Permanently delete ${selected.length} selected files from Telegram?`)) return;
    try {
      const response = await fetch('/api/files/batch-delete', {
        method: 'POST',
        headers: { 'x-auth': adminKey, 'content-type': 'application/json' },
        body: JSON.stringify({ ids: selected }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Unable to delete selected files.');
      setSelected([]);
      await loadFiles();
      if (result.failed) setError(`${result.deleted} deleted; ${result.failed} could not be deleted.`);
    } catch (err) {
      setError(err.message);
    }
  };

  const bulkDownload = () => {
    const chosen = activeFiles.filter((file) => selected.includes(file.id) && !file.telegram_deleted);
    chosen.forEach((file, index) => {
      window.setTimeout(() => {
        const anchor = document.createElement('a');
        anchor.href = `/stream/${file.message_id}/${encodeURIComponent(file.name)}?dl=1`;
        anchor.download = file.name;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
      }, index * 350);
    });
  };

  const changeSection = (nextSection) => {
    if (nextSection === 'vault' && !vaultUnlocked) {
      setSection(nextSection);
      setVaultPrompt(true);
      return;
    }
    setSection(nextSection);
    chooseFolder('all');
    setSelected([]);
  };

  const pageFiles = section === 'dashboard' ? sectionFiles.slice(0, 8) : sectionFiles;
  const latestSyncTime = sync?.last_success_at
    ? formatUploadDate(sync.last_success_at, { time: true })
    : 'Not synchronized yet';
  const renderFileCard = (file) => (
    <FileCard
      key={section === 'vault' ? file.vault_id : file.id}
      file={file}
      vaultMode={section === 'vault'}
      listMode={listMode}
      selected={selected.includes(file.id)}
      onSelect={selectFile}
      onPreview={setPreview}
      onFavorite={toggleFavorite}
      onMoveToVault={moveToVault}
      onRestore={restoreFromVault}
      canManage={!!adminKey}
      vaultUnlocked={vaultUnlocked}
    />
  );

  return (
    <div data-theme={theme} className="min-h-screen bg-[#080c14] text-slate-100 transition-colors duration-300">
      <Navbar searchQuery={searchQuery} setSearchQuery={setSearchQuery} missingCount={data.stats.missing_files || 0} user={user} />
      <div className="mx-auto flex max-w-[1700px]">
        <aside className="hidden w-64 shrink-0 border-r border-white/5 px-4 py-6 lg:block">
          <div className="mb-7 px-3">
            <p className="text-[10px] font-semibold uppercase tracking-[0.22em] text-sky-300">Your cloud space</p>
            <div className="mt-3 flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-sky-400 to-indigo-500 text-slate-950">
                <Sparkles className="h-5 w-5" />
              </div>
              <div>
                <p className="font-semibold tracking-tight text-white">DarzDrive</p>
                <p className="text-[11px] text-slate-500">Private Telegram cloud</p>
              </div>
            </div>
          </div>
          <nav className="space-y-1" aria-label="Drive sections">
            {SECTIONS.filter(({ id }) => id !== 'vault' || !!adminKey).map(({ id, label, icon: Icon }) => {
              const isVault = id === 'vault';
              const count = counts[id];
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() => changeSection(id)}
                  className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm transition ${
                    section === id ? 'bg-sky-400/10 font-semibold text-sky-200' : 'text-slate-400 hover:bg-white/5 hover:text-slate-100'
                  }`}
                >
                  <Icon className="h-[17px] w-[17px]" />
                  <span className="flex-1">{label}</span>
                  {isVault ? (
                    vaultUnlocked ? <ShieldCheck className="h-3.5 w-3.5 text-emerald-300" /> : <LockKeyhole className="h-3.5 w-3.5" />
                  ) : count > 0 ? <span className="text-[10px] text-slate-500">{count}</span> : null}
                </button>
              );
            })}
          </nav>
          <div className="my-6 border-t border-white/5" />
          <div className="rounded-2xl border border-white/5 bg-white/[0.025] p-4">
            <div className="flex items-center justify-between text-xs">
              <span className="text-slate-400">Storage used</span>
              <HardDrive className="h-4 w-4 text-sky-300" />
            </div>
            <p className="mt-2 text-lg font-semibold text-white">
              {loading ? 'Loading…' : fileDataUnavailable ? 'Unavailable' : formatBytes(statSize)}
            </p>
            <p className="mt-1 text-[11px] text-slate-500">Stored in the configured Telegram channel</p>
          </div>
          <button
            type="button"
            onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
            className="mt-5 flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm text-slate-400 hover:bg-white/5 hover:text-white"
          >
            {theme === 'dark' ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            Switch to {theme === 'dark' ? 'light' : 'dark'} theme
          </button>
        </aside>

        <main className="min-w-0 flex-1 px-4 pb-20 pt-6 sm:px-7 lg:px-9">
          <div className="mb-5 flex gap-2 overflow-x-auto pb-2 lg:hidden">
            {SECTIONS.filter(({ id }) => id !== 'vault' || !!adminKey).map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                onClick={() => changeSection(id)}
                className={`flex shrink-0 items-center gap-2 rounded-full border px-3 py-2 text-xs ${
                  section === id ? 'border-sky-300/40 bg-sky-300/10 text-sky-100' : 'border-white/10 text-slate-400'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />{label}
              </button>
            ))}
            <button type="button" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} className="rounded-full border border-white/10 p-2 text-slate-400" aria-label="Switch theme">
              {theme === 'dark' ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
          </div>

          <section className="mb-7 flex flex-wrap items-end justify-between gap-4">
            <div>
              <p className="mb-2 flex items-center gap-2 text-xs font-medium text-sky-300">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                TELEGRAM STORAGE
              </p>
              <h1 className="text-3xl font-semibold tracking-tight text-white sm:text-4xl">{sectionLabel}</h1>
              <p className="mt-2 text-sm text-slate-400">
                {section === 'vault'
                  ? vaultUnlocked ? 'Encrypted metadata · Session expires after 12 hours' : 'Locked · Your files stay hidden until unlocked'
                  : section === 'dashboard'
                    ? fileDataUnavailable
                      ? 'Drive data unavailable'
                      : `${activeFiles.length.toLocaleString()} files · ${formatBytes(statSize)} stored`
                    : fileDataUnavailable
                      ? 'Drive data unavailable'
                      : `${sectionFiles.length.toLocaleString()} ${sectionFiles.length === 1 ? 'file' : 'files'} in this view`}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              {section !== 'dashboard' && (
                <button type="button" onClick={() => changeSection('dashboard')} className="inline-flex items-center gap-2 rounded-xl border border-white/10 px-3.5 py-2.5 text-sm text-slate-200 hover:bg-white/5">
                  <ArrowLeft className="h-4 w-4" /> Back to dashboard
                </button>
              )}
              {section === 'vault' && vaultUnlocked ? (
                <button type="button" onClick={lockVault} className="inline-flex items-center gap-2 rounded-xl border border-violet-300/20 bg-violet-300/10 px-4 py-2.5 text-sm font-semibold text-violet-200 hover:bg-violet-300/15">
                  <LockKeyhole className="h-4 w-4" /> Lock vault
                </button>
              ) : (
                <>
                  {section === 'vault' && (
                    <button type="button" onClick={() => setVaultPrompt(true)} className="inline-flex items-center gap-2 rounded-xl border border-violet-300/20 bg-violet-300/10 px-4 py-2.5 text-sm font-semibold text-violet-200">
                      <KeyRound className="h-4 w-4" /> Unlock vault
                    </button>
                  )}
                  {section !== 'vault' && (
                    <>
                      {adminKey && (
                        <button type="button" onClick={createFolder} className="rounded-xl border border-white/10 px-3.5 py-2.5 text-sm text-slate-200 hover:bg-white/5">
                          <Folder className="mr-2 inline h-4 w-4" />New folder
                        </button>
                      )}
                      <button type="button" onClick={() => inputRef.current?.click()} disabled={uploading} className="rounded-xl bg-sky-400 px-4 py-2.5 text-sm font-semibold text-slate-950 hover:bg-sky-300 disabled:opacity-50">
                        <Upload className="mr-2 inline h-4 w-4" />{uploading ? `Uploading ${uploadProgress?.percent ?? 0}%` : 'Upload'}
                      </button>
                      <input ref={inputRef} type="file" multiple hidden onChange={uploadFiles} />
                    </>
                  )}
                </>
              )}
            </div>
          </section>

          {uploadProgress && (
            <section className="mb-6 rounded-xl border border-sky-500/20 bg-white p-3" role="status" aria-live="polite">
              <div className="mb-2 flex items-center justify-between gap-3 text-xs">
                <span className="min-w-0 truncate font-medium text-slate-700">
                  {uploadProgress.percent === 100
                    ? uploadProgress.fileName
                    : `Uploading ${uploadProgress.fileIndex}/${uploadProgress.totalFiles}: ${uploadProgress.fileName}`}
                </span>
                <span className="shrink-0 font-semibold text-sky-700">{uploadProgress.percent}%</span>
              </div>
              <div
                className="h-2 overflow-hidden rounded-full bg-slate-200"
                role="progressbar"
                aria-label="File upload progress"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={uploadProgress.percent}
              >
                <div className="h-full rounded-full bg-sky-600 transition-[width] duration-150" style={{ width: `${uploadProgress.percent}%` }} />
              </div>
            </section>
          )}

          {section === 'dashboard' && (
            <>
              <section className="mb-7 grid grid-cols-2 gap-3 xl:grid-cols-5">
                {[
                  { title: 'All files', value: activeFiles.length, detail: formatBytes(statSize), icon: HardDrive, tint: 'text-sky-300 bg-sky-300/10' },
                  { title: 'Photos', value: counts.photos, detail: `${formatBytes(categoryStorage.image?.size || 0)} stored`, icon: Image, tint: 'text-fuchsia-300 bg-fuchsia-300/10' },
                  { title: 'Videos', value: counts.videos, detail: `${formatBytes(categoryStorage.video?.size || 0)} stored`, icon: Video, tint: 'text-indigo-300 bg-indigo-300/10' },
                  { title: 'Documents', value: counts.documents, detail: `${formatBytes(categoryStorage.document?.size || 0)} stored`, icon: FileText, tint: 'text-amber-300 bg-amber-300/10' },
                  { title: 'Audio', value: counts.audio, detail: `${formatBytes(categoryStorage.audio?.size || 0)} stored`, icon: AudioLines, tint: 'text-violet-300 bg-violet-300/10' },
                  { title: 'Others', value: counts.others, detail: `${formatBytes(categoryStorage.other?.size || 0)} stored`, icon: Archive, tint: 'text-emerald-300 bg-emerald-300/10' },
                ].map(({ title, value, detail, icon: Icon, tint }) => (
                  <button key={title} type="button" onClick={() => changeSection(title === 'All files' ? 'all' : title.toLowerCase())} className="rounded-2xl border border-white/5 bg-slate-900/50 p-4 text-left transition hover:border-white/10 hover:bg-slate-900 sm:p-5">
                    <div className="flex items-center justify-between">
                      <p className="text-xs font-medium text-slate-400">{title}</p>
                      <span className={`rounded-xl p-2 ${tint}`}><Icon className="h-4 w-4" /></span>
                    </div>
                    <p className="mt-3 text-2xl font-semibold tracking-tight text-white">
                      {loading ? '…' : fileDataUnavailable ? '—' : value.toLocaleString()}
                    </p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      {loading ? 'Loading…' : fileDataUnavailable ? 'Unavailable until data loads' : detail}
                    </p>
                  </button>
                ))}
              </section>

              {(data.folder_stats || []).length > 0 && (
                <section className="mb-8">
                  <div className="mb-4 flex items-end justify-between">
                    <div>
                      <p className="text-xs font-medium text-slate-500">Storage explorer</p>
                      <h2 className="mt-1 text-lg font-semibold text-white">Usage by folder</h2>
                    </div>
                    <button
                      type="button"
                      onClick={() => { changeSection('all'); chooseFolder('all'); }}
                      className="text-xs font-semibold text-sky-300 hover:text-sky-200"
                    >
                      Browse all folders <ChevronRight className="ml-1 inline h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                    {data.folder_stats.slice(0, 6).map((item) => (
                      <button
                        key={item.path}
                        type="button"
                        onClick={() => { changeSection('all'); chooseFolder(item.path); }}
                        className="flex items-center gap-3 rounded-2xl border border-white/5 bg-slate-900/50 p-4 text-left transition hover:border-white/10 hover:bg-slate-900"
                      >
                        <span className="rounded-xl bg-sky-300/10 p-2.5 text-sky-300"><Folder className="h-4 w-4" /></span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm font-medium text-slate-100">{item.path}</span>
                          <span className="mt-1 block text-[11px] text-slate-500">{item.count} files · {formatBytes(item.size)}</span>
                        </span>
                      </button>
                    ))}
                  </div>
                </section>
              )}

              {adminKey && <section className="mb-8 overflow-hidden rounded-3xl border border-sky-200/10 bg-gradient-to-br from-sky-400/[0.12] via-indigo-500/[0.08] to-violet-500/[0.12] p-5 sm:p-7">
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div>
                    <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-sky-200">
                      <Sparkles className="h-4 w-4" /> Your library, in sync
                    </div>
                    <h2 className="text-xl font-semibold text-white">Everything you save, beautifully organized.</h2>
                    <p className="mt-2 text-sm text-slate-300/70">
                      {sync?.running ? `Scanning channel · ${sync.scanned} messages checked` : `Last sync: ${latestSyncTime}`}
                    </p>
                    {sync?.error && <p role="alert" className="mt-2 max-w-2xl text-xs text-rose-200">{sync.error}</p>}
                  </div>
                  <div className="flex gap-2">
                    <button type="button" onClick={() => startSync(false)} disabled={sync?.running} className="rounded-xl bg-white px-4 py-2.5 text-sm font-semibold text-slate-950 hover:bg-sky-50 disabled:opacity-50">
                      {sync?.running ? 'Syncing…' : 'Sync now'}
                    </button>
                    <button type="button" onClick={() => startSync(true)} disabled={sync?.running} title="Scan all channel history and reconcile deleted messages" aria-label="Run full channel scan" className="rounded-xl border border-white/15 bg-white/5 px-3 py-2.5 text-sm text-white hover:bg-white/10 disabled:opacity-50">
                      <MoreHorizontal className="h-4 w-4" />
                    </button>
                  </div>
                </div>
                <div className="mt-5 grid grid-cols-2 gap-3 border-t border-white/10 pt-4 text-xs sm:grid-cols-4">
                  <div><p className="text-slate-400">Imported</p><p className="mt-1 font-semibold text-white">{sync?.imported || 0}</p></div>
                  <div><p className="text-slate-400">Scanned</p><p className="mt-1 font-semibold text-white">{sync?.scanned || 0}</p></div>
                  <div><p className="text-slate-400">Newly missing</p><p className="mt-1 font-semibold text-white">{sync?.missing || 0}</p></div>
                  <div><p className="text-slate-400">Sync state</p><p className="mt-1 font-semibold capitalize text-white">{sync?.status || 'loading'}</p></div>
                </div>
              </section>}

              {photos.length > 0 && (
                <section className="mb-8">
                  <div className="mb-4 flex items-end justify-between">
                    <div>
                      <p className="text-xs font-medium text-slate-500">A little inspiration</p>
                      <h2 className="mt-1 text-lg font-semibold text-white">Recent highlights</h2>
                    </div>
                    <button type="button" onClick={() => changeSection('photos')} className="text-xs font-semibold text-sky-300 hover:text-sky-200">All photos <ChevronRight className="ml-1 inline h-3.5 w-3.5" /></button>
                  </div>
                  <div className="grid grid-cols-3 gap-2 sm:grid-cols-4 lg:grid-cols-6">
                    {photos.slice(0, 6).map((file) => (
                      <button key={file.id} type="button" onClick={() => setPreview(file)} className="group relative aspect-square overflow-hidden rounded-2xl bg-slate-900">
                        <img src={`/stream/${file.message_id}`} loading="lazy" alt={file.name} className="h-full w-full object-cover transition duration-500 group-hover:scale-105" />
                        <span className="theme-dark-control absolute inset-x-0 bottom-0 truncate bg-gradient-to-t from-black/80 to-transparent px-3 pb-2 pt-8 text-left text-[10px] text-white">{file.name}</span>
                      </button>
                    ))}
                  </div>
                </section>
              )}
            </>
          )}

          {section !== 'dashboard' && (
            <section className="mb-5 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                {section !== 'vault' && (
                  <>
                    <label className="sr-only" htmlFor="folder-filter">Filter by folder</label>
                    <select id="folder-filter" value={folder} onChange={(event) => chooseFolder(event.target.value)} className="rounded-xl border border-white/10 bg-slate-900 px-3 py-2.5 text-xs text-slate-200">
                      <option value="all">All folders</option>
                      {data.folders.map((path) => <option key={path} value={path}>{path}</option>)}
                    </select>
                    <select value={dateFilter} onChange={(event) => setDateFilter(event.target.value)} aria-label="Filter by date" className="rounded-xl border border-white/10 bg-slate-900 px-3 py-2.5 text-xs text-slate-200">
                      <option value="all">Any date</option><option value="today">Last 24 hours</option><option value="week">Last 7 days</option><option value="month">Last 30 days</option>
                    </select>
                  </>
                )}
                <select value={sort} onChange={(event) => setSort(event.target.value)} aria-label="Sort files" className="rounded-xl border border-white/10 bg-slate-900 px-3 py-2.5 text-xs text-slate-200">
                  <option value="newest">Newest first</option><option value="oldest">Oldest first</option><option value="largest">Largest first</option><option value="name">Name A–Z</option>
                </select>
              </div>
              <div className="flex items-center gap-1 rounded-xl border border-white/10 p-1">
                <button type="button" onClick={() => setListMode(false)} aria-label="Grid view" className={`rounded-lg p-2 ${!listMode ? 'bg-white/10 text-white' : 'text-slate-500'}`}>
                  <LayoutDashboard className="h-4 w-4" />
                </button>
                <button type="button" onClick={() => setListMode(true)} aria-label="List view" className={`rounded-lg p-2 ${listMode ? 'bg-white/10 text-white' : 'text-slate-500'}`}>
                  <List className="h-4 w-4" />
                </button>
              </div>
            </section>
          )}

          {section === 'dashboard' && (
            <div className="mb-4 flex items-end justify-between">
              <div>
                <p className="text-xs text-slate-500">A quick look at what you saved</p>
                <h2 className="mt-1 text-lg font-semibold text-white">Recently uploaded</h2>
              </div>
              <button type="button" onClick={() => changeSection('all')} className="text-xs font-semibold text-sky-300 hover:text-sky-200">
                Browse all <ChevronRight className="ml-1 inline h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {selected.length > 0 && section !== 'vault' && (
            <section className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-sky-300/15 bg-sky-300/5 p-3">
              <p className="text-sm font-medium text-sky-100">{selected.length} selected</p>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" onClick={() => setSelected(sectionFiles.map((file) => file.id))} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-slate-200 hover:bg-white/5">
                  Select visible
                </button>
                <select value={moveFolder} onChange={(event) => setMoveFolder(event.target.value)} aria-label="Move selected files to folder" className="rounded-lg border border-white/10 bg-slate-950 px-2.5 py-2 text-xs text-slate-200">
                  {data.folders.map((path) => <option key={path} value={path}>{path}</option>)}
                </select>
                <button type="button" onClick={bulkMove} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-slate-200 hover:bg-white/5">Move</button>
                <button type="button" onClick={bulkDownload} className="rounded-lg border border-white/10 px-3 py-2 text-xs text-slate-200 hover:bg-white/5">Download</button>
                <button type="button" onClick={bulkDelete} className="rounded-lg border border-rose-300/20 bg-rose-300/5 px-3 py-2 text-xs text-rose-200 hover:bg-rose-300/10">Delete</button>
                <button type="button" onClick={() => setSelected([])} aria-label="Clear selection" className="rounded-lg p-2 text-slate-400 hover:bg-white/5"><X className="h-4 w-4" /></button>
              </div>
            </section>
          )}

          {error && (
            <div role="alert" className="mb-5 flex items-start justify-between gap-4 rounded-2xl border border-rose-300/20 bg-rose-300/5 p-4 text-sm text-rose-200">
              <p>{error}</p>
              <button type="button" onClick={() => setError('')} aria-label="Dismiss error"><X className="h-4 w-4" /></button>
            </div>
          )}
          {filesError && hasLoadedFiles && (
            <div role="alert" className="mb-5 flex items-center justify-between gap-4 rounded-2xl border border-amber-300/20 bg-amber-300/5 p-4 text-sm text-amber-100">
              <p>Could not refresh drive data: {filesError}. Showing the last successfully loaded data.</p>
              <button
                type="button"
                onClick={loadFiles}
                className="shrink-0 rounded-lg border border-white/10 px-3 py-1.5 text-xs hover:bg-white/5"
              >
                Retry
              </button>
            </div>
          )}

          {loading && section !== 'vault' ? <LoadingGrid /> : filesError && !hasLoadedFiles && section !== 'vault' ? (
            <div role="alert" className="rounded-3xl border border-rose-300/20 bg-rose-300/5 px-6 py-16 text-center">
              <p className="text-sm font-medium text-rose-200">{filesError}</p>
              <button
                type="button"
                onClick={loadFiles}
                className="mt-5 rounded-xl border border-white/10 px-4 py-2.5 text-sm text-slate-200 hover:bg-white/5"
              >
                Retry loading drive
              </button>
            </div>
          ) : pageFiles.length ? (
            (timelineGroups.length > 0 && !listMode
              ? timelineGroups.map(([date, files]) => (
                <section key={date} className="mb-8">
                  <h2 className="mb-3 text-sm font-semibold text-slate-300">
                    {date === 'unknown' ? 'Date unavailable' : formatUploadDate(`${date}T12:00:00Z`)}
                  </h2>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
                    {files.map(renderFileCard)}
                  </div>
                </section>
              ))
              : (
                <div className={listMode ? 'space-y-2' : 'grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6'}>
                  {pageFiles.map(renderFileCard)}
                </div>
              ))
          ) : section === 'vault' && !vaultUnlocked ? (
            <div className="rounded-3xl border border-violet-300/10 bg-gradient-to-br from-violet-400/[0.08] to-slate-900/30 px-6 py-20 text-center">
              <LockKeyhole className="mx-auto h-10 w-10 text-violet-200" />
              <h2 className="mt-5 text-lg font-semibold text-white">Your private space is locked</h2>
              <p className="mx-auto mt-2 max-w-md text-sm text-slate-400">Vault filenames, thumbnails and metadata remain encrypted on the server until you unlock this session.</p>
              <button type="button" onClick={() => setVaultPrompt(true)} className="mt-6 rounded-xl bg-violet-300 px-4 py-2.5 text-sm font-semibold text-slate-950 hover:bg-violet-200">Unlock vault</button>
              {!vaultConfigured && <p className="mt-4 text-xs text-amber-200">Configure VAULT_SECRET on the server to enable this feature.</p>}
            </div>
          ) : loading ? (
            <LoadingGrid />
          ) : (
            <div className="rounded-3xl border border-white/5 bg-slate-900/30 px-6 py-20 text-center">
              <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-sky-300/10 text-sky-200">
                {section === 'favorites' ? <Heart className="h-6 w-6" /> : section === 'photos' ? <Image className="h-6 w-6" /> : <Folder className="h-6 w-6" />}
              </div>
              <h2 className="mt-5 text-lg font-semibold text-white">
                {section === 'favorites' ? 'Nothing starred yet' : `No ${section === 'all' ? '' : `${sectionLabel.toLowerCase()} `}files here`}
              </h2>
              <p className="mx-auto mt-2 max-w-md text-sm text-slate-400">
                {section === 'favorites'
                  ? 'Tap the heart on any file to keep it close.'
                  : 'Upload files or sync your Telegram channel to fill this space.'}
              </p>
              {section !== 'vault' && <button type="button" onClick={() => startSync(false)} className="mt-5 rounded-xl border border-white/10 px-4 py-2.5 text-sm text-slate-200 hover:bg-white/5">Sync Telegram</button>}
            </div>
          )}

          <footer className="mt-10 flex flex-wrap items-center justify-between gap-3 border-t border-white/5 pt-4 text-[11px] text-slate-500">
            <span>Original Telegram upload times shown in Asia/Kolkata</span>
            <span className="inline-flex items-center gap-1.5"><Clock3 className="h-3.5 w-3.5" /> Sync {sync?.status || 'checking'}</span>
          </footer>
        </main>
      </div>

      {preview && (
        <PreviewOverlay
          file={preview}
          files={section === 'vault' ? vaultFiles : section === 'dashboard' ? activeFiles : pageFiles}
          vaultMode={section === 'vault'}
          onChange={setPreview}
          onClose={() => setPreview(null)}
        />
      )}

      {vaultPrompt && (
        <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
          <form onSubmit={unlockVault} className="w-full max-w-md rounded-3xl border border-violet-200/15 bg-[#111526] p-6 shadow-2xl shadow-black/50">
            <div className="flex items-start justify-between gap-3">
              <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-violet-300/10 text-violet-200"><LockKeyhole className="h-5 w-5" /></div>
              <button type="button" onClick={() => { setVaultPrompt(false); setVaultKey(''); }} aria-label="Close vault unlock" className="rounded-lg p-2 text-slate-400 hover:bg-white/5"><X className="h-4 w-4" /></button>
            </div>
            <h2 className="mt-5 text-xl font-semibold text-white">Unlock Private Vault</h2>
            <p className="mt-2 text-sm text-slate-400">Your key is sent to the server for verification and is never saved in browser storage.</p>
            <input
              type="password"
              autoComplete="current-password"
              value={vaultKey}
              onChange={(event) => setVaultKey(event.target.value)}
              required
              autoFocus
              placeholder="Enter your vault key"
              className="mt-5 w-full rounded-xl border border-white/10 bg-slate-950 px-4 py-3 text-sm text-white outline-none focus:border-violet-300/40"
            />
            <button type="submit" className="mt-4 w-full rounded-xl bg-violet-300 px-4 py-3 text-sm font-semibold text-slate-950 hover:bg-violet-200">Unlock securely</button>
            {!vaultConfigured && <p className="mt-3 text-xs text-amber-200">The server does not have VAULT_SECRET configured.</p>}
          </form>
        </div>
      )}
    </div>
  );
}
