import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import { resolveMediaUrlWithBase as resolveMediaUrl } from './mediaUrl.ts';

const frontendRoot = resolve(import.meta.dirname, '../..');

function readSrc(relPath: string): string {
  return readFileSync(resolve(frontendRoot, relPath), 'utf8');
}

test('resolveMediaUrl handles relative paths, legacy localhost URLs, stale API origins, and external CDN URLs', () => {
  assert.equal(resolveMediaUrl(null, 'https://api.mychair.co.in/api/v1'), '');
  assert.equal(resolveMediaUrl('', 'https://api.mychair.co.in/api/v1'), '');
  assert.equal(resolveMediaUrl('blob:http://localhost:5173/123', 'https://api.mychair.co.in/api/v1'), 'blob:http://localhost:5173/123');
  assert.equal(resolveMediaUrl('data:image/png;base64,AAA', 'https://api.mychair.co.in/api/v1'), 'data:image/png;base64,AAA');

  // Relative API-served avatar path -> resolved against configured API origin
  assert.equal(
    resolveMediaUrl('/api/v1/profile/avatar-files/u1-abc.png', 'https://api.mychair.co.in/api/v1'),
    'https://api.mychair.co.in/api/v1/profile/avatar-files/u1-abc.png'
  );

  // Relative API_BASE_URL fallback (e.g. reverse proxy) -> stays clean root-relative without throwing
  assert.equal(
    resolveMediaUrl('/api/v1/profile/avatar-files/u1-abc.png', '/api/v1'),
    '/api/v1/profile/avatar-files/u1-abc.png'
  );

  // Legacy localhost URL stored in DB -> rewritten to active production API origin
  assert.equal(
    resolveMediaUrl('http://localhost:8000/api/v1/profile/avatar-files/u1-abc.png', 'https://api.mychair.co.in/api/v1'),
    'https://api.mychair.co.in/api/v1/profile/avatar-files/u1-abc.png'
  );

  // Stale API domain for API-served avatar -> rewritten to active API origin
  assert.equal(
    resolveMediaUrl('http://old-api.onrender.com/api/v1/profile/avatar-files/u1-abc.png', 'https://api.mychair.co.in/api/v1'),
    'https://api.mychair.co.in/api/v1/profile/avatar-files/u1-abc.png'
  );

  // External CDN / S3 public URL -> preserved unchanged
  assert.equal(
    resolveMediaUrl('https://cdn.mychair.co.in/avatars/u1-abc.png', 'https://api.mychair.co.in/api/v1'),
    'https://cdn.mychair.co.in/avatars/u1-abc.png'
  );
});

test('all avatar display consumers use UserAvatar for graceful broken-image fallback and profileApi updates getProfile cache immediately', () => {
  const userAvatarSrc = readSrc('src/components/common/UserAvatar.tsx');
  assert.match(userAvatarSrc, /onError=\{\(\) => setHasError\(true\)\}/);
  assert.match(userAvatarSrc, /setHasError\(false\)/);

  for (const relPath of [
    'src/pages/Profile/index.tsx',
    'src/components/layout/Header/index.tsx',
    'src/components/layout/Sidebar/index.tsx',
    'src/components/layout/staff/StaffMobileHeader.tsx',
    'src/components/layout/staff/StaffMoreMenu.tsx',
  ]) {
    const src = readSrc(relPath);
    assert.match(src, /UserAvatar/, `${relPath} must render UserAvatar`);
  }

  const profileApiSrc = readSrc('src/redux/slices/profile/profileApi.ts');
  assert.match(profileApiSrc, /upsertQueryData\('getProfile'/);
});
