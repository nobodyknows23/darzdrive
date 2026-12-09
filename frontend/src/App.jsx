import React, { useState, useEffect } from 'react';
import CloudDashboard from './components/CloudDashboard';
import PreviewPage from './components/PreviewPage';
import FeaturePage, { dashboardSectionForPath } from './components/PlatformPage';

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
  const pageName = window.location.pathname.split('/').pop();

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
        />
      );
    }
    return <FeaturePage pageName={pageName} />;
  }
  if (pageName.endsWith('.html')) {
    return <FeaturePage pageName="404.html" />;
  }

  return (
    <CloudDashboard searchQuery={searchQuery} setSearchQuery={setSearchQuery} />
  );
}
