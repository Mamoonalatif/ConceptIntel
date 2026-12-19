// LectureFiles: uploaded lecture slides/notes inside Content Studio. Teachers choose per file
// whether students can see it (same switch as Files & search); students see only shared files.
import React, { useEffect, useState } from 'react';
import { FileText, Download, ExternalLink, Eye, EyeOff, RefreshCw } from 'lucide-react';
import { uploadService, API_URL } from '../../services/api';
import { downloadAuthenticated, openAuthenticated } from '../../lib/download';
import { apiErrorMessage } from '../../lib/apiError';

interface FileRow {
  id: number;
  filename: string;
  file_size: number;
  material_kind?: string;
  visible_to_students?: boolean;
}

export const LectureFiles: React.FC<{ courseId: number; canManage: boolean }> = ({ courseId, canManage }) => {
  const [files, setFiles] = useState<FileRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = async () => {
    try {
      const data: FileRow[] = await uploadService.getCourseFiles(courseId);
      setFiles(data.filter((f) => f.material_kind !== 'outline'));
      setError('');
    } catch (err) {
      setError(apiErrorMessage(err, 'Could not load files.'));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => { load(); }, [courseId]);

  // Flips the badge at once, tells the server in the background, and flips it back only if the server refuses.
  const toggle = async (f: FileRow) => {
    const set = (v: boolean) => setFiles((prev) => prev.map((x) => (x.id === f.id ? { ...x, visible_to_students: v } : x)));
    set(!f.visible_to_students);
    try {
      await uploadService.setFileVisibility(f.id, !f.visible_to_students);
    } catch (err) {
      set(!!f.visible_to_students);
      setError(apiErrorMessage(err, 'Could not change visibility.'));
    }
  };

  if (loading) return <div className="flex items-center gap-2 text-sm text-text-muted"><RefreshCw className="w-4 h-4 animate-spin" /> Loading files…</div>;

  return (
    <div className="card p-5">
      <h3 className="text-base font-bold text-text-primary">Lecture files</h3>
      <p className="text-xs text-text-muted mb-4">
        {canManage
          ? 'Choose which uploaded lecture slides and notes students can see, alongside the flashcards and quizzes you approve.'
          : 'Lecture slides and notes shared by your teacher.'}
      </p>
      {error && <p className="text-sm text-rose-500 mb-3">{error}</p>}
      {files.length === 0 ? (
        <p className="text-sm text-text-muted">{canManage ? 'No lecture files uploaded yet. Upload them in the course’s Files & search tab.' : 'No lecture files shared yet.'}</p>
      ) : (
        <ul className="divide-y divide-border">
          {files.map((f) => (
            <li key={f.id} className="flex items-center gap-3 py-3">
              <FileText className="w-4 h-4 text-text-muted shrink-0" />
              <span className="flex-1 truncate text-sm font-medium text-text-primary" title={f.filename}>{f.filename}</span>
              <button
                onClick={() => openAuthenticated(`${API_URL}/files/${f.id}`).catch((e) => setError(apiErrorMessage(e, 'Could not open this file.')))}
                className="p-1.5 border border-border rounded-lg text-text-muted hover:text-primary" title="Open in a new window"
              >
                <ExternalLink className="w-3.5 h-3.5" />
              </button>
              <button
                onClick={() => downloadAuthenticated(`${API_URL}/files/${f.id}`, f.filename).catch((e) => setError(apiErrorMessage(e, 'Download failed.')))}
                className="p-1.5 border border-border rounded-lg text-text-muted hover:text-primary" title="Download"
              >
                <Download className="w-3.5 h-3.5" />
              </button>
              {canManage && (
                <button
                  onClick={() => toggle(f)}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-xs font-bold ${
                    f.visible_to_students ? 'bg-primary-muted border-primary/30 text-primary' : 'bg-background border-border text-text-muted'
                  }`}
                >
                  {f.visible_to_students ? <><Eye className="w-3.5 h-3.5" /> Shown to students</> : <><EyeOff className="w-3.5 h-3.5" /> Hidden</>}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
