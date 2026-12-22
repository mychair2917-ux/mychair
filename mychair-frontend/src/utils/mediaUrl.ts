export function resolveApiOrigin(apiBaseUrl: string | undefined): string {
  const candidate = (apiBaseUrl || '').trim();
  if (candidate.startsWith('http://') || candidate.startsWith('https://')) {
    try {
      return new URL(candidate).origin;
    } catch {
      return '';
    }
  }
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin;
  }
  return '';
}

/**
 * Pure URL resolution helper decoupled from Vite's `import.meta.env`.
 */
export function resolveMediaUrlWithBase(
  url: string | null | undefined,
  apiBaseUrl: string | undefined
): string {
  if (!url) return '';
  const trimmed = url.trim();
  if (!trimmed) return '';
  if (trimmed.startsWith('blob:') || trimmed.startsWith('data:')) {
    return trimmed;
  }

  const apiOrigin = resolveApiOrigin(apiBaseUrl);

  try {
    if (!trimmed.startsWith('http://') && !trimmed.startsWith('https://')) {
      const normalizedPath = trimmed.replace(/^\//, '');
      return apiOrigin ? `${apiOrigin.replace(/\/$/, '')}/${normalizedPath}` : `/${normalizedPath}`;
    }

    const urlObj = new URL(trimmed);
    const isLocalHost = urlObj.hostname === 'localhost' || urlObj.hostname === '127.0.0.1';
    const isApiServedAsset =
      urlObj.pathname.includes('/profile/avatar-files/') ||
      urlObj.pathname.includes('/expenses/receipt-files/');

    if (apiOrigin && (isLocalHost || isApiServedAsset)) {
      return `${apiOrigin.replace(/\/$/, '')}${urlObj.pathname}${urlObj.search}`;
    }

    return trimmed;
  } catch {
    return trimmed;
  }
}
