import { API_BASE_URL } from '../config/api';
import { resolveMediaUrlWithBase } from './mediaUrl';

/**
 * Resolves a potentially relative media/file path to a fully qualified URL.
 * - Preserves blob:/data: URIs and external CDN/object-storage URLs.
 * - Rewrites legacy localhost URLs and API-served avatar/receipt paths to the active API origin.
 */
export function resolveMediaUrl(
  url: string | null | undefined,
  apiBaseUrl: string | undefined = API_BASE_URL
): string {
  return resolveMediaUrlWithBase(url, apiBaseUrl);
}
