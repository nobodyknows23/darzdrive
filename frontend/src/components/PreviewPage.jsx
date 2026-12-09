import React, { useEffect, useState } from 'react';
import { ArrowLeft, Download } from 'lucide-react';
import { formatBytes, getFileTypeInfo } from '../utils';

export default function PreviewPage({ messageId }) {
  const [file, setFile] = useState(null);
  const [error, setError] = useState('');
  const shareToken = new URLSearchParams(window.location.search).get('share_token');
  const shareQuery = shareToken ? `?share_token=${encodeURIComponent(shareToken)}` : '';

  useEffect(() => {
    let active = true;
    fetch(`/api/files/by-message/${encodeURIComponent(messageId)}${shareQuery}`)
      .then(async (response) => {
        if (!response.ok) throw new Error('File not found in your configured channel.');
        return response.json();
      })
      .then((result) => { if (active) setFile(result); })
      .catch((err) => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [messageId, shareQuery]);

  if (error) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#080c14] p-5 text-slate-200">
        <section className="max-w-md rounded-2xl border border-white/10 bg-[#111726] p-8 text-center">
          <h1 className="text-xl font-bold text-white">File unavailable</h1>
          <p className="my-5 text-sm text-slate-400">{error}</p>
          <a href="/" className="inline-flex items-center gap-2 rounded-xl border border-white/10 px-4 py-2 text-sm font-semibold text-sky-400 hover:bg-white/5">
            <ArrowLeft className="h-4 w-4" /> Back to My Drive
          </a>
        </section>
      </main>
    );
  }
  if (!file) return <div className="flex min-h-screen items-center justify-center bg-[#080c14] text-slate-400">Loading preview…</div>;

  const type = getFileTypeInfo(file.mime_type, file.name);
  const streamUrl = `/stream/${file.message_id}${shareQuery}`;
  const downloadUrl = `/stream/${file.message_id}/${encodeURIComponent(file.name)}?dl=1${shareToken ? `&share_token=${encodeURIComponent(shareToken)}` : ''}`;
  const backUrl = `/?folder=${encodeURIComponent(file.folder || '/')}`;
  const videos = (file.siblings || []).filter((item) => getFileTypeInfo(item.mime_type, item.name).isVideo);

  let preview;
  if (type.isVideo) {
    preview = <video controls playsInline className="max-h-[75vh] w-full rounded-xl bg-black" src={streamUrl} />;
  } else if (type.isAudio) {
    preview = <audio controls className="w-full" src={streamUrl} />;
  } else if (type.isImage) {
    preview = <img className="mx-auto max-h-[75vh] max-w-full rounded-xl object-contain" src={streamUrl} alt={file.name} />;
  } else if (type.isPdf) {
    preview = <iframe className="h-[75vh] w-full rounded-xl bg-white" src={streamUrl} title={file.name} />;
  } else {
    preview = (
      <div className="rounded-xl border border-white/10 bg-slate-950 p-10 text-center text-slate-300">
        Preview is not available for this file type.
      </div>
    );
  }

  return (
    <main className="min-h-screen bg-[#080c14] px-4 py-6 text-slate-100 sm:px-6 lg:px-8">
      <div className="mx-auto max-w-6xl">
        <header className="mb-5 flex flex-wrap items-center justify-between gap-3">
          <a href={backUrl} className="inline-flex items-center gap-2 rounded-xl border border-white/10 px-4 py-2 text-sm font-semibold text-slate-300 hover:bg-white/5">
            <ArrowLeft className="h-4 w-4" /> Back to My Drive
          </a>
          <a href={downloadUrl} className="inline-flex items-center gap-2 rounded-xl bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400">
            <Download className="h-4 w-4" /> Download
          </a>
        </header>
        <section className="rounded-2xl border border-white/10 bg-[#111726] p-4 sm:p-6">
          <div className="mb-5">
            <h1 className="break-words text-xl font-bold text-white">{file.name}</h1>
            <p className="mt-1 text-sm text-slate-400">{file.folder} · {formatBytes(file.size)}</p>
            {file.caption && <p className="mt-2 whitespace-pre-wrap text-sm text-slate-500">{file.caption}</p>}
          </div>
          {preview}
        </section>
        {videos.length > 1 && (
          <nav className="mt-5 flex flex-wrap gap-2" aria-label="Videos in this folder">
            {videos.map((item) => (
              <a key={item.id} href={`/watch/${item.message_id}`} className={`rounded-lg px-3 py-2 text-xs ${item.id === file.id ? 'bg-sky-500 text-slate-950' : 'bg-slate-800 text-slate-300 hover:bg-slate-700'}`}>
                {item.name}
              </a>
            ))}
          </nav>
        )}
      </div>
    </main>
  );
}
