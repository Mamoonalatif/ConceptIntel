// Helper for downloading protected files from the API.
// Assignment/submission download endpoints require the Authorization header (they're
// not public URLs), so a plain <a href> won't work - fetch as a blob with the token
// attached, then trigger a save via a throwaway object URL.
export async function downloadAuthenticated(url: string, filename: string): Promise<void> {
  const token = localStorage.getItem('token') || sessionStorage.getItem('token');
  const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new Error(`Download failed (${res.status})`);
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(objectUrl);
}

// Opens a protected file in a new browser tab (inline viewer, PDFs jump to `page`) instead of saving it.
export async function openAuthenticated(url: string, page?: number | null): Promise<void> {
  // Open the tab first, while the click is still fresh, so the browser's popup blocker lets it through;
  // the file is put into it once it has arrived.
  const win = window.open('', '_blank');
  if (win) win.document.write('<p style="font-family:sans-serif;padding:24px">Opening the file…</p>');
  try {
    const token = localStorage.getItem('token') || sessionStorage.getItem('token');
    const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!res.ok) throw new Error(`Open failed (${res.status})`);
    const blob = await res.blob();
    const typed = blob.type && blob.type !== 'application/octet-stream' ? blob : new Blob([blob], { type: 'application/pdf' });
    const target = URL.createObjectURL(typed) + (page ? `#page=${page}` : '');
    if (win) win.location.href = target; else window.open(target, '_blank');
  } catch (e) {
    win?.close();
    throw e;
  }
}
