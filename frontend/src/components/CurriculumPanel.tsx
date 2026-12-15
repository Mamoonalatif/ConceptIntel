// Outline-first concept generation for a course (teacher only), in the order it has to happen:
//   1. generate Chapters + Topics from the uploaded course outline, review/edit, approve
//   2. upload course content (PDF) and say which chapters it covers
//   3. generate concepts for chapters whose text was found - nothing is generated for a
//      chapter without a complete upload
import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2, AlertTriangle, Upload, RefreshCw, Sparkles, Plus, Trash2, ListTree, FileText,
} from 'lucide-react';
import {
  curriculumService, uploadService,
  type OutlineState, type ChapterCoverage, type BookMapProposal, type MapJob,
} from '../services/api';
import { apiErrorMessage } from '../lib/apiError';

/** The bits of an uploaded file this panel needs (the page owns the full list). */
export interface PanelFile { id: number; filename: string; file_size?: number; status: string; material_kind?: string }

interface Props {
  courseId: number;
  /** Called after a generation job starts so the page can refresh its job list. */
  onJobStarted?: () => void;
  /** The course's uploaded files, so an existing one can be assigned to chapters instead of uploading it again. */
  files?: PanelFile[];
  /** Called with a file this panel just uploaded, so the page's Files list shows it immediately. */
  onFileUploaded?: (file: any) => void;
  /** Reports the outline's status ("None" | "Draft" | "Approved") so the page can show one generate flow. */
  onOutlineStatus?: (status: string) => void;
}

type DraftChapter = { title: string; topicsText: string };

/** useState that also keeps its value in sessionStorage, so it survives this panel unmounting when the teacher
 *  switches to another tab of the course page and back (it stays per browser tab, and is gone when the tab closes). */
function usePersistedState<T>(key: string, initial: T): [T, React.Dispatch<React.SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => {
    try {
      const saved = sessionStorage.getItem(key);
      return saved !== null ? (JSON.parse(saved) as T) : initial;
    } catch { return initial; }
  });
  useEffect(() => {
    try { sessionStorage.setItem(key, JSON.stringify(value)); } catch { /* storage full or blocked: just not persisted */ }
  }, [key, value]);
  return [value, setValue];
}

const toDraft = (o: OutlineState): DraftChapter[] =>
  o.chapters.map((c) => ({ title: c.title, topicsText: c.topics.join('\n') }));

const fromDraft = (d: DraftChapter[]) =>
  d.map((c) => ({ title: c.title.trim(), topics: c.topicsText.split('\n').map((t) => t.trim()).filter(Boolean) }))
    .filter((c) => c.title);

const METHOD_LABEL: Record<string, string> = {
  whole_file: 'whole file',
  heading: 'chapter found in file',
  pending: 'waiting for text',
  mapped: 'matched to a book chapter',
  unresolved: 'start not found',
};

export const CurriculumPanel: React.FC<Props> = ({ courseId, onJobStarted, files = [], onFileUploaded, onOutlineStatus }) => {
  const [outline, setOutline] = useState<OutlineState | null>(null);
  const [draft, setDraft] = useState<DraftChapter[]>([]);
  const [dirty, setDirty] = useState(false);
  const [coverage, setCoverage] = useState<ChapterCoverage[]>([]);
  const [uploadChapters, setUploadChapters] = usePersistedState<number[]>(`curriculum-upload-chapters:${courseId}`, []);
  const [wholeChapter, setWholeChapter] = usePersistedState<boolean>(`curriculum-whole-chapter:${courseId}`, true);
  const [genChapters, setGenChapters] = usePersistedState<number[]>(`curriculum-gen-chapters:${courseId}`, []);
  const [busy, setBusy] = useState<string>('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [existingFileId, setExistingFileId] = useState<number | ''>('');
  // AI chapter mapping for a whole-book PDF: the proposal the teacher is reviewing, and their edits to it.
  // The AI mapping runs as a job on the server, so it survives leaving this tab; the panel re-reads the jobs on mount.
  const [mapJobs, setMapJobs] = useState<Record<string, MapJob>>({});
  const [mapEdits, setMapEdits] = useState<Record<number, number[]>>({});
  const [editsFor, setEditsFor] = useState<number | null>(null);
  const mapJob: MapJob | undefined = existingFileId !== '' ? mapJobs[String(existingFileId)] : undefined;
  const mapProposal: BookMapProposal | null = mapJob?.status === 'done' ? mapJob.result : null;
  const mapRunning = mapJob?.status === 'running';
  const fileKey = `curriculum-file:${courseId}`;
  const editsKey = (fid: number) => `curriculum-map-edits:${courseId}:${fid}`;

  const load = useCallback(async () => {
    try {
      const o = await curriculumService.getOutline(courseId);
      setOutline(o);
      onOutlineStatus?.(o.status);
      setDraft((prev) => (dirty ? prev : toDraft(o)));
      if (o.status === 'Approved') {
        setCoverage((await curriculumService.getCoverage(courseId)).chapters);
      } else {
        setCoverage([]);
      }
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not load the course outline structure.'));
    }
  }, [courseId, dirty]);

  useEffect(() => { load(); }, [courseId]); // eslint-disable-line react-hooks/exhaustive-deps

  // Restored ticks can refer to chapters that changed meanwhile (outline regenerated, file removed): drop them.
  useEffect(() => {
    if (coverage.length === 0) return;
    const all = new Set(coverage.map((c) => c.chapter_id));
    const ready = new Set(coverage.filter((c) => c.ready).map((c) => c.chapter_id));
    setUploadChapters((prev) => (prev.every((i) => all.has(i)) ? prev : prev.filter((i) => all.has(i))));
    setGenChapters((prev) => (prev.every((i) => ready.has(i)) ? prev : prev.filter((i) => ready.has(i))));
  }, [coverage]); // eslint-disable-line react-hooks/exhaustive-deps

  // Reattach to AI mapping jobs: on mount (e.g. coming back from another tab) and every 2.5s while one is running.
  const refreshMapJobs = useCallback(async () => {
    try { setMapJobs(await curriculumService.getMapJobs(courseId)); } catch { /* next tick retries */ }
  }, [courseId]);
  useEffect(() => { refreshMapJobs(); }, [refreshMapJobs]);
  const anyMapRunning = Object.values(mapJobs).some((j) => j.status === 'running');
  useEffect(() => {
    if (!anyMapRunning) return;
    const t = setInterval(() => { if (document.visibilityState === 'visible') refreshMapJobs(); }, 2500);
    return () => clearInterval(t);
  }, [anyMapRunning, refreshMapJobs]);

  // Remember which file was chosen, and re-select the file a job belongs to when coming back.
  useEffect(() => {
    if (existingFileId !== '') return;
    const jobFile = Object.keys(mapJobs)[0];
    const saved = sessionStorage.getItem(fileKey);
    if (jobFile) setExistingFileId(Number(jobFile));
    else if (saved) setExistingFileId(Number(saved));
  }, [mapJobs, existingFileId, fileKey]);
  useEffect(() => { if (existingFileId !== '') sessionStorage.setItem(fileKey, String(existingFileId)); }, [existingFileId, fileKey]);

  // The teacher's edits to a proposal survive switching tabs too (kept per file for this browser session).
  useEffect(() => {
    if (!mapProposal || existingFileId === '' || editsFor === existingFileId) return;
    let initial: Record<number, number[]> = Object.fromEntries(mapProposal.mapping.map((m) => [m.chapter_id, m.book_chapters]));
    try {
      const saved = sessionStorage.getItem(editsKey(existingFileId));
      if (saved) initial = { ...initial, ...JSON.parse(saved) };
    } catch { /* ignore a corrupt saved value */ }
    setMapEdits(initial);
    setEditsFor(existingFileId);
  }, [mapProposal, existingFileId, editsFor]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (existingFileId !== '' && editsFor === existingFileId) sessionStorage.setItem(editsKey(existingFileId), JSON.stringify(mapEdits));
  }, [mapEdits, editsFor, existingFileId]); // eslint-disable-line react-hooks/exhaustive-deps

  // While any chapter's file is still being processed, re-check every 5s so the list updates by itself when the
  // processing finishes (it used to say "updates when it finishes" and then never did until a manual refresh).
  // Only the coverage is re-read, and only while something is actually pending.
  // ... or while chapter finding is still running in the background (segments are 'pending' on a finished file).
  const stillProcessing = coverage.some((c) => c.files.some((f) =>
    (f.file_status !== 'Completed' && f.file_status !== 'Failed') || f.method === 'pending'));
  useEffect(() => {
    if (!stillProcessing) return;
    const timer = setInterval(async () => {
      if (document.visibilityState !== 'visible') return;
      try { setCoverage((await curriculumService.getCoverage(courseId)).chapters); } catch { /* next tick retries */ }
    }, 5000);
    return () => clearInterval(timer);
  }, [stillProcessing, courseId]);

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key); setError(''); setNotice('');
    try { await fn(); } catch (err) { setError(apiErrorMessage(err, 'That did not work.')); } finally { setBusy(''); }
  };

  const applyOutline = (o: OutlineState) => { setOutline(o); setDraft(toDraft(o)); setDirty(false); };

  const handleGenerateOutline = () => run('outline', async () => {
    applyOutline(await curriculumService.generateOutline(courseId));
    setNotice('Chapters and topics proposed from your outline. Review them, fix anything off, then approve.');
  });

  const handleSave = () => run('save', async () => {
    applyOutline(await curriculumService.saveOutline(courseId, fromDraft(draft)));
    setNotice('Saved. Approve it when it matches the university outline.');
  });

  const handleApprove = () => run('approve', async () => {
    if (dirty) applyOutline(await curriculumService.saveOutline(courseId, fromDraft(draft)));
    const o = await curriculumService.approveOutline(courseId);
    applyOutline(o);
    setCoverage((await curriculumService.getCoverage(courseId)).chapters);
    setNotice('Outline approved. You can now upload course content against its chapters.');
  });

  const handleUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    run('upload', async () => {
      const added = await uploadService.uploadFile(courseId, file, 'material', { chapterIds: uploadChapters, chaptersComplete: wholeChapter });
      onFileUploaded?.(added);   // shows in the Files list right away, no page refresh needed
      setNotice(`"${file.name}" uploaded for ${uploadChapters.length} chapter(s). Processing started - the chapters below update when it finishes.`);
      setUploadChapters([]);
      await load();
    });
  };

  // Assign a file that is already uploaded to the ticked chapters (no second upload of the same book).
  const handleUseExisting = () => run('assign', async () => {
    if (existingFileId === '') return;
    const f = files.find((x) => x.id === existingFileId);
    await curriculumService.declareChapters(existingFileId, uploadChapters, wholeChapter);
    setNotice(`"${f?.filename ?? 'File'}" assigned to ${uploadChapters.length} chapter(s).`);
    setUploadChapters([]);
    sessionStorage.removeItem(fileKey);
    setExistingFileId('');
    const ready = await refreshCoverageAndTickReady();
    setNotice(ready > 0
      ? `"${f?.filename ?? 'File'}" assigned. ${ready} chapter(s) are ready and ticked in step 3.`
      : `"${f?.filename ?? 'File'}" assigned, but chapter starts are still being looked for or were not found. If this is a whole book, use "Find chapters with AI" below.`);
  });

  const handleProposeMap = async () => {
    if (existingFileId === '') return;
    setError(''); setNotice('');
    sessionStorage.removeItem(editsKey(existingFileId));
    setEditsFor(null);
    try {
      await curriculumService.startBookMapping(existingFileId);
      setNotice('The AI is reading the book in the background. You can open other tabs; the result will be here when you come back.');
      await refreshMapJobs();
    } catch (err) { setError(apiErrorMessage(err, 'Could not start the chapter mapping.')); }
  };

  const handleCancelMap = async () => {
    if (existingFileId === '') return;
    try { await curriculumService.dismissMapJob(existingFileId); } catch { /* it is gone either way */ }
    sessionStorage.removeItem(editsKey(existingFileId));
    setEditsFor(null);
    await refreshMapJobs();
  };

  // After chapters become ready, tick them all so "Generate concepts" is enabled right away.
  const refreshCoverageAndTickReady = async () => {
    const cov = (await curriculumService.getCoverage(courseId)).chapters;
    setCoverage(cov);
    setGenChapters(cov.filter((c) => c.ready).map((c) => c.chapter_id));
    return cov.filter((c) => c.ready).length;
  };

  const handleConfirmMap = () => run('confirmMap', async () => {
    if (existingFileId === '' || !mapProposal) return;
    await curriculumService.confirmBookMapping(
      existingFileId, mapProposal.mapping.map((m) => ({ chapter_id: m.chapter_id, book_chapters: (mapEdits[m.chapter_id] ?? []).filter((n) => n > 0) })));
    sessionStorage.removeItem(editsKey(existingFileId));
    setEditsFor(null);
    await refreshMapJobs();
    const ready = await refreshCoverageAndTickReady();
    setNotice(`Chapter mapping saved. ${ready} chapter(s) are ready and ticked in step 3 - press "Generate concepts" there.`);
  });

  const handleGenerate = () => run('generate', async () => {
    const r = await curriculumService.generate(courseId, genChapters);
    setNotice(`Concept generation started for chapter(s) ${r.chapters.join(', ')}. You will review the result before it reaches the graph.`);
    setGenChapters([]);
    onJobStarted?.();
  });

  const toggle = (list: number[], set: (v: number[]) => void, id: number) =>
    set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);

  if (!outline) {
    return error ? <div className="text-sm text-red-600">{error}</div> : null;
  }

  const approved = outline.status === 'Approved';

  return (
    <div className="glass-panel rounded-2xl p-6 border border-border shadow-card space-y-5">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-base font-bold text-text-primary flex items-center gap-2">
          <ListTree className="w-4.5 h-4.5 text-primary" />
          Chapters, topics &amp; concepts
        </h3>
        <button onClick={load} className="btn-ghost text-xs px-3 py-1.5" title="Refresh">
          <RefreshCw className="w-3.5 h-3.5" /> Refresh
        </button>
      </div>

      {error && (
        <div role="alert" className="sticky top-2 z-20 shadow-md bg-red-50 border border-red-200 text-red-600 dark:bg-red-950 dark:border-red-500/30 dark:text-red-400 rounded-xl p-3 flex items-start gap-2 text-sm">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {error}
        </div>
      )}
      {notice && (
        <div role="status" className="sticky top-2 z-20 shadow-md bg-primary-muted border border-primary/20 text-primary rounded-xl p-3 flex items-start gap-2 text-sm backdrop-blur">
          <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0" /> {notice}
        </div>
      )}

      {/* Step 1 - outline structure */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="text-sm font-bold text-text-primary">
            1. Review the outline structure
            <span className={`ml-2 text-[11px] font-semibold px-2 py-0.5 rounded-full ${
              approved ? 'bg-green-100 text-green-700 dark:bg-green-500/15 dark:text-green-400'
                       : 'bg-amber-100 text-amber-700 dark:bg-amber-500/15 dark:text-amber-400'}`}>
              {outline.status === 'None' ? 'Not started' : outline.status}
            </span>
          </h4>
          <button onClick={handleGenerateOutline} disabled={!!busy} className="btn-primary text-xs px-3 py-1.5">
            {busy === 'outline' ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            {outline.status === 'None' ? 'Generate from uploaded outline' : 'Regenerate from outline'}
          </button>
        </div>
        {outline.status === 'None' && draft.length === 0 && (
          <p className="text-[12px] text-text-muted">
            Upload the course outline (as “Course outline”), then generate. Chapters and topics are taken only from it.
          </p>
        )}

        {draft.length > 0 && (
          <div className="space-y-3">
            {draft.map((c, i) => (
              <div key={i} className="border border-border rounded-xl p-3 bg-background space-y-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold text-text-muted w-16 shrink-0">Chapter {i + 1}</span>
                  <input className="input-light flex-1 text-sm" value={c.title} placeholder="Chapter title"
                    onChange={(e) => { setDraft(draft.map((x, j) => (j === i ? { ...x, title: e.target.value } : x))); setDirty(true); }} />
                  <button type="button" className="p-1.5 text-text-muted hover:text-red-500" title="Remove chapter"
                    onClick={() => { setDraft(draft.filter((_, j) => j !== i)); setDirty(true); }}>
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
                <textarea className="input-light w-full text-sm min-h-[72px]" value={c.topicsText}
                  placeholder="One topic per line"
                  onChange={(e) => { setDraft(draft.map((x, j) => (j === i ? { ...x, topicsText: e.target.value } : x))); setDirty(true); }} />
              </div>
            ))}
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-ghost text-xs px-3 py-1.5"
                onClick={() => { setDraft([...draft, { title: '', topicsText: '' }]); setDirty(true); }}>
                <Plus className="w-3.5 h-3.5" /> Add chapter
              </button>
              {dirty && (
                <button onClick={handleSave} disabled={!!busy} className="btn-ghost text-xs px-3 py-1.5">Save changes</button>
              )}
              {(!approved || dirty) && (
                <button onClick={handleApprove} disabled={!!busy} className="btn-primary text-xs px-3 py-1.5">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Approve structure
                </button>
              )}
            </div>
            {approved && !dirty && (
              <p className="text-[12px] text-text-muted">
                Once content is uploaded, chapters can be renamed and their topics edited, but not added or removed.
              </p>
            )}
          </div>
        )}
      </section>

      {/* Step 2 - upload content against chapters */}
      <section className={`space-y-3 ${approved ? '' : 'opacity-50 pointer-events-none'}`}>
        <h4 className="text-sm font-bold text-text-primary">2. Upload course content</h4>
        <p className="text-[12px] text-text-muted">
          Tick every chapter the PDF contains. With one chapter the whole file is that chapter; with several, the
          system finds where each one starts.
        </p>
        <div className="flex flex-wrap gap-2">
          {outline.chapters.map((c) => (
            <label key={c.id} className={`flex items-center gap-1.5 text-xs rounded-lg border px-2.5 py-1.5 cursor-pointer ${
              uploadChapters.includes(c.id) ? 'border-primary/40 bg-primary-muted text-primary' : 'border-border bg-background text-text-secondary'}`}>
              <input type="checkbox" className="accent-primary" checked={uploadChapters.includes(c.id)}
                onChange={() => toggle(uploadChapters, setUploadChapters, c.id)} />
              Ch {c.number}: {c.title}
            </label>
          ))}
        </div>
        <label className="flex items-center gap-2 text-xs text-text-secondary">
          <input type="checkbox" className="accent-primary" checked={wholeChapter} onChange={(e) => setWholeChapter(e.target.checked)} />
          This file contains the whole of each ticked chapter
        </label>
        <div className={`relative border-2 border-dashed border-border rounded-xl p-5 text-center bg-background ${
          uploadChapters.length === 0 || busy === 'upload' ? 'opacity-60' : 'hover:border-primary/40'}`}>
          <input type="file" accept=".pdf,.docx,.pptx,.ppt,.txt" onChange={handleUpload}
            disabled={uploadChapters.length === 0 || !!busy}
            className="absolute inset-0 w-full h-full opacity-0 cursor-pointer disabled:cursor-not-allowed" />
          <div className="flex flex-col items-center gap-1 pointer-events-none">
            {busy === 'upload' ? <RefreshCw className="w-6 h-6 text-primary animate-spin" /> : <Upload className="w-6 h-6 text-primary" />}
            <p className="text-sm font-semibold text-text-primary">
              {uploadChapters.length === 0 ? 'Tick the chapter(s) first' : `Upload PDF for ${uploadChapters.length} chapter(s)`}
            </p>
          </div>
        </div>

        {/* Or reuse a file that is already uploaded - e.g. a book uploaded from the Files tab. */}
        {files.filter((f) => f.material_kind !== 'outline').length > 0 && (
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-background p-3">
            <span className="text-xs font-semibold text-text-secondary">Or use a file you already uploaded:</span>
            <select
              value={existingFileId}
              onChange={(e) => { setExistingFileId(e.target.value ? Number(e.target.value) : ''); setEditsFor(null); }}
              disabled={!!busy}
              className="min-w-[14rem] max-w-full flex-1 px-2.5 py-1.5 text-xs border border-border rounded-lg bg-surface"
              aria-label="Existing uploaded file"
            >
              <option value="">Choose a file...</option>
              {files.filter((f) => f.material_kind !== 'outline').map((f) => (
                <option key={f.id} value={f.id} disabled={f.status !== 'Completed'}>
                  {f.filename}{f.status !== 'Completed' ? ` (${f.status})` : ''}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={handleUseExisting}
              disabled={!!busy || existingFileId === '' || uploadChapters.length === 0}
              title={uploadChapters.length === 0 ? 'Tick the chapter(s) first' : 'Assign this file to the ticked chapters'}
              className="btn-primary text-xs px-3 py-1.5"
            >
              {busy === 'assign' ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <FileText className="w-3.5 h-3.5" />}
              Use for {uploadChapters.length || 'ticked'} chapter(s)
            </button>
          </div>
        )}

        {/* Whole book: let the AI find the book's own chapters and suggest which matches each outline chapter. */}
        {existingFileId !== '' && (
          <div className="rounded-xl border border-border bg-background p-3 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-[12px] text-text-muted flex-1 min-w-[16rem]">
                Is this a whole book whose chapters are numbered differently from your outline? Let the AI find the book's
                chapters and suggest which one matches each of yours. You check the result before anything is used.
              </p>
              <button type="button" onClick={handleProposeMap} disabled={!!busy || mapRunning} className="btn-ghost text-xs px-3 py-1.5">
                {mapRunning ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                {mapRunning ? 'Reading the book...' : mapProposal ? 'Run again' : 'Find chapters with AI'}
              </button>
            </div>
            {mapRunning && (
              <p className="text-[12px] text-primary">Working in the background - you can switch tabs and come back.</p>
            )}
            {mapJob?.status === 'error' && <p className="text-[12px] text-red-600">{mapJob.error}</p>}
            {mapProposal && mapProposal.book_chapters.length === 0 && (
              <p className="text-[12px] text-amber-600">
                No chapter headings were found in this file, so it cannot be split by chapter. Upload per-chapter files instead.
              </p>
            )}

            {mapProposal && mapProposal.book_chapters.length > 0 && (
              <div className="space-y-2">
                <p className="text-xs font-semibold text-text-primary">
                  Found {mapProposal.book_chapters.length} chapters in the book. Check each match; an outline chapter can use several book chapters:
                </p>
                <div className="space-y-1.5">
                  {mapProposal.mapping.map((m) => (
                    <div key={m.chapter_id} className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="w-full sm:w-1/2 text-text-secondary">Ch {m.number}: {m.title}</span>
                      <div className="flex-1 min-w-[12rem] space-y-1">
                        {(mapEdits[m.chapter_id] ?? []).length === 0 && (
                          <p className="text-text-muted italic">Not in this book</p>
                        )}
                        {(mapEdits[m.chapter_id] ?? []).map((num, idx) => (
                          <div key={idx} className="flex items-center gap-1">
                            <select
                              value={num}
                              onChange={(e) => {
                                const next = [...(mapEdits[m.chapter_id] ?? [])];
                                next[idx] = Number(e.target.value);
                                setMapEdits({ ...mapEdits, [m.chapter_id]: next });
                              }}
                              className="flex-1 px-2 py-1 border border-border rounded-lg bg-surface"
                              aria-label={`Book chapter ${idx + 1} for outline chapter ${m.number}`}
                            >
                              {mapProposal.book_chapters.map((b) => (
                                <option key={b.number} value={b.number}>Book ch {b.number}: {b.title}</option>
                              ))}
                            </select>
                            <button type="button" title="Remove this book chapter" aria-label="Remove this book chapter"
                              onClick={() => setMapEdits({ ...mapEdits, [m.chapter_id]: (mapEdits[m.chapter_id] ?? []).filter((_, i) => i !== idx) })}
                              className="p-1 text-text-muted hover:text-red-600"><Trash2 className="w-3.5 h-3.5" /></button>
                          </div>
                        ))}
                        <button type="button" className="text-primary hover:underline"
                          onClick={() => setMapEdits({ ...mapEdits, [m.chapter_id]: [...(mapEdits[m.chapter_id] ?? []), mapProposal.book_chapters[0].number] })}>
                          + Add a book chapter
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
                <div className="flex gap-2">
                  <button type="button" onClick={handleConfirmMap} disabled={!!busy} className="btn-primary text-xs px-3 py-1.5">
                    {busy === 'confirmMap' ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle2 className="w-3.5 h-3.5" />}
                    Confirm mapping
                  </button>
                  <button type="button" onClick={handleCancelMap} disabled={!!busy} className="btn-ghost text-xs px-3 py-1.5">Cancel</button>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Step 3 - what is ready, generate */}
      <section className={`space-y-3 ${approved ? '' : 'opacity-50 pointer-events-none'}`}>
        <h4 className="text-sm font-bold text-text-primary">3. Generate concepts</h4>
        <div className="space-y-2">
          {coverage.map((c) => (
            <label key={c.chapter_id} className={`flex items-start gap-3 rounded-xl border p-3 ${
              c.ready ? 'border-border bg-background cursor-pointer' : 'border-border/60 bg-background/60'}`}>
              <input type="checkbox" className="accent-primary mt-1" disabled={!c.ready} checked={genChapters.includes(c.chapter_id)}
                onChange={() => toggle(genChapters, setGenChapters, c.chapter_id)} />
              <div className="flex-1 min-w-0">
                <div className="text-sm font-semibold text-text-primary">Chapter {c.number}: {c.title}</div>
                {c.files.length === 0 ? (
                  <div className="text-[12px] text-text-muted">No content uploaded - no concepts will be generated for this chapter.</div>
                ) : c.files.map((f) => (
                  <div key={f.file_id} className="text-[12px] text-text-muted flex flex-wrap items-center gap-1.5">
                    <FileText className="w-3 h-3" /> {f.filename} · {METHOD_LABEL[f.method] ?? f.method}
                    {!f.complete && <span className="text-amber-600">· not marked as the whole chapter</span>}
                    {f.file_status !== 'Completed' && <span className="text-amber-600">· {f.file_status}</span>}
                    {f.method === 'unresolved' && (
                      <span className="text-red-600">· the chapter's start wasn't found - use "Find chapters with AI" in step 2, or upload that chapter separately</span>
                    )}
                  </div>
                ))}
              </div>
              {c.ready && <CheckCircle2 className="w-4 h-4 text-green-600 mt-1 shrink-0" />}
            </label>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button onClick={handleGenerate} disabled={genChapters.length === 0 || !!busy} className="btn-primary text-xs px-3 py-1.5 disabled:opacity-50">
            {busy === 'generate' ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            Generate concepts for {genChapters.length || 'selected'} chapter(s)
          </button>
          {coverage.some((c) => c.ready) && (
            <button type="button" className="btn-ghost text-xs px-3 py-1.5" disabled={!!busy}
              onClick={() => setGenChapters(coverage.filter((c) => c.ready).map((c) => c.chapter_id))}>
              Select all ready ({coverage.filter((c) => c.ready).length})
            </button>
          )}
          {genChapters.length === 0 && (
            <span className="text-[12px] text-text-muted">
              {coverage.some((c) => c.ready)
                ? 'Tick the chapter(s) above (or "Select all ready") to enable this button.'
                : 'No chapter is ready yet - assign a file to chapters in step 2 first.'}
            </span>
          )}
        </div>
      </section>
    </div>
  );
};
