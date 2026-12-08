import React, { useState, useEffect } from 'react';
import CloudDashboard from './components/CloudDashboard';
import PreviewPage from './components/PreviewPage';

export default function App() {
  const [searchQuery, setSearchQuery] = useState('');
  const [messageId, setMessageId] = useState(null);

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

  if (messageId) {
    return <PreviewPage messageId={messageId} />;
  }

  return (
    <CloudDashboard searchQuery={searchQuery} setSearchQuery={setSearchQuery} />
  );
}
