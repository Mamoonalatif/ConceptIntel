// Keeps every open tab fresh. The server bumps a counter whenever anything is saved anywhere; this checks it every few
// seconds and, when it moved, drops the GET cache and tells whatever is on screen to re-read its data.
//
// A page opts in with useLiveData(reload). Reloading only re-fetches: it never touches what someone is typing.
import { useEffect, useRef } from 'react';
import api, { clearApiCache, setSyncStamp } from '../services/http';

const EVENT = 'ci:data-changed';
const POLL_MS = 4000;
let started = false;
let last: number | null = null;

async function check() {
  if (document.hidden) return;
  try {
    // fetch, not api.get: a cached GET would answer with the same number forever.
    const base = String(api.defaults.baseURL || '').replace(/\/$/, '');
    const r = await fetch(`${base}/sync/version`, { cache: 'no-store' });
    if (!r.ok) return;
    const { version, boot } = await r.json();
    setSyncStamp(`${boot ?? ''}:${version}`);
    if (last !== null && version !== last) {
      clearApiCache();
      window.dispatchEvent(new Event(EVENT));
    }
    last = version;
  } catch { /* offline or backend restarting: try again next tick */ }
}

export function startLiveSync() {
  if (started) return;
  started = true;
  check();
  setInterval(check, POLL_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); }); // catch up on returning to the tab
}

export function useLiveData(reload: () => void) {
  const ref = useRef(reload);
  ref.current = reload;
  useEffect(() => {
    let t: ReturnType<typeof setTimeout> | undefined;
    const on = () => { clearTimeout(t); t = setTimeout(() => ref.current(), 250); };
    window.addEventListener(EVENT, on);
    return () => { window.removeEventListener(EVENT, on); clearTimeout(t); };
  }, []);
}
