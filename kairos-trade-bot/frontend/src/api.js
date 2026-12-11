import { supabase } from './supabase.js';

const apiBase = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

export async function api(path, { method = 'GET', body, signal } = {}) {
  if (!supabase) throw new Error('Supabase is not configured for this app.');
  const { data: { session }, error: sessionError } = await supabase.auth.getSession();
  if (sessionError || !session?.access_token) {
    throw new Error('Your session expired. Sign in again to continue.');
  }
  const headers = new Headers({ Authorization: `Bearer ${session.access_token}` });
  if (body !== undefined) headers.set('Content-Type', 'application/json');

  let response;
  try {
    response = await fetch(`${apiBase}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch {
    throw new Error('Kairos API could not be reached. Check the API URL and connection.');
  }

  const payload = await response.json().catch(() => null);
  if (response.status === 401) {
    await supabase.auth.signOut();
    throw new Error('Your session expired. Sign in again to continue.');
  }
  if (!response.ok) {
    const detail = payload?.detail;
    const safeMessage = typeof detail === 'string'
      ? detail
      : Array.isArray(detail)
        ? detail.map((item) => item?.msg).filter(Boolean).join(' ')
        : 'Request failed. Please try again.';
    throw new Error(safeMessage || 'Request failed. Please try again.');
  }
  return payload;
}
