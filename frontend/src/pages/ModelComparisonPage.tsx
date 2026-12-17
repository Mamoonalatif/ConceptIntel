// Admin page: which AI model the app uses now, how candidate models compared on the same text (benchmark reports),
// and how accurate each model was according to a teacher's blind ratings.
import React, { useCallback, useEffect, useState } from 'react';
import { ArrowLeft, Shield, Upload, FlaskConical } from 'lucide-react';
import { AppShell, type NavItem } from '../components/AppShell';
import { modelEvalService, type ModelEvalOverview, type RatingResult } from '../services/modelEval';
import { apiErrorMessage } from '../lib/apiError';

const card = 'glass-panel rounded-2xl p-6 border border-border shadow-card';

const ModelComparisonPage: React.FC = () => {
  const [data, setData] = useState<ModelEvalOverview | null>(null);
  const [error, setError] = useState('');
  const [sheet, setSheet] = useState<File | null>(null);
  const [key, setKey] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [scoreError, setScoreError] = useState('');
  const [latest, setLatest] = useState<RatingResult | null>(null);

  const load = useCallback(() => {
    modelEvalService.overview()
      .then((d) => { setData(d); setError(''); })
      .catch((err) => setError(apiErrorMessage(err, 'Could not load the model comparison.')));
  }, []);
  useEffect(() => { load(); }, [load]);

  const score = async () => {
    if (!sheet || !key) return;
    setBusy(true); setScoreError('');
    try { setLatest(await modelEvalService.scoreRatings(sheet, key)); load(); }
    catch (err) { setScoreError(apiErrorMessage(err, 'Could not score those files.')); }
    finally { setBusy(false); }
  };

  const navItems: NavItem[] = [
    { key: 'back', label: 'Back to Admin Console', icon: ArrowLeft, href: '/admin' },
    { key: 'models', label: 'Model Comparison', icon: FlaskConical, active: true },
  ];
  const ratings = latest ? [latest, ...(data?.ratings || []).filter((r) => r.name !== latest.name)] : (data?.ratings || []);

  return (
    <AppShell roleLabel="Admin Console" logoIcon={Shield} navItems={navItems}>
      <div className="space-y-6">
        <div>
          <h1 className="text-xl font-bold text-text-primary">Model comparison</h1>
          <p className="text-sm text-text-muted mt-1">
            Which AI model the app uses, how candidate models compared on the same text, and how accurate each was
            according to a teacher who did not know which model wrote what.
          </p>
        </div>
        {error && <div className="text-sm text-rose-600">{error}</div>}

        {data && (
          <div className={card}>
            <h2 className="text-base font-bold text-text-primary mb-2">In use now</h2>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1 text-[13px]">
              <div><dt className="text-text-muted inline">Provider: </dt><dd className="inline font-semibold">{data.active.provider}{data.active.paid ? ' (paid)' : ''}</dd></div>
              <div><dt className="text-text-muted inline">Text and concept model: </dt><dd className="inline font-semibold break-all">{data.active.text_model}</dd></div>
              <div><dt className="text-text-muted inline">Game model: </dt><dd className="inline font-semibold break-all">{data.active.game_model}</dd></div>
            </dl>
          </div>
        )}

        <div className={card}>
          <h2 className="text-base font-bold text-text-primary mb-1">Teacher ratings (blind)</h2>
          <p className="text-[12px] text-text-muted mb-3">
            Upload the sheet the teacher filled in and the matching key file. Accuracy = correct / (correct + wrong);
            "unclear" and unrated rows are counted separately.
          </p>
          <div className="flex items-center gap-3 flex-wrap text-[13px]">
            <label className="inline-flex items-center gap-2">Rated sheet (.csv)
              <input type="file" accept=".csv" onChange={(e) => setSheet(e.target.files?.[0] || null)} /></label>
            <label className="inline-flex items-center gap-2">Key (.txt)
              <input type="file" accept=".txt" onChange={(e) => setKey(e.target.files?.[0] || null)} /></label>
            <button type="button" disabled={!sheet || !key || busy} onClick={score}
              className="text-[12px] font-semibold px-3 py-1.5 rounded-lg border border-border hover:bg-background disabled:opacity-50 inline-flex items-center gap-1.5">
              <Upload className="w-3.5 h-3.5" /> {busy ? 'Scoring…' : 'Score ratings'}
            </button>
          </div>
          {scoreError && <p className="text-[12px] text-rose-600 mt-2" role="alert">{scoreError}</p>}
          {ratings.length === 0 ? (
            <p className="text-[12px] text-text-muted mt-3">No ratings scored yet.</p>
          ) : ratings.map((r) => (
            <div key={r.name} className="mt-4">
              <p className="text-[12px] text-text-muted">Scored {r.scored_at}</p>
              <table className="w-full text-[13px] mt-1">
                <thead><tr className="text-left text-text-muted">
                  <th className="py-1 pr-3">Model</th><th className="pr-3">Accuracy</th><th className="pr-3">Correct</th>
                  <th className="pr-3">Wrong</th><th className="pr-3">Unclear</th><th>Unrated</th></tr></thead>
                <tbody>{r.models.map((m) => (
                  <tr key={m.model} className="border-t border-border/60">
                    <td className="py-1 pr-3 break-all">{m.model}</td>
                    <td className="pr-3 font-semibold">{m.accuracy === null ? '—' : `${m.accuracy}%`}</td>
                    <td className="pr-3">{m.correct}</td><td className="pr-3">{m.wrong}</td>
                    <td className="pr-3">{m.unclear}</td><td>{m.unrated}</td></tr>))}
                </tbody>
              </table>
            </div>
          ))}
        </div>

        <div className={card}>
          <h2 className="text-base font-bold text-text-primary mb-1">Benchmark runs</h2>
          <p className="text-[12px] text-text-muted mb-3">
            Created by <code>scripts/benchmark_models.py</code>. Higher is better for valid JSON, described, grounded and
            evidence %; lower for latency, junk, dangling prerequisites and duplicates.
          </p>
          {data && data.reports.length === 0 && <p className="text-[12px] text-text-muted">No benchmark has been run yet.</p>}
          {data?.reports.map((r) => (
            <div key={r.name} className="mb-5 last:mb-0">
              <p className="text-[12px] text-text-muted mb-1">
                {r.run_at}{r.runs_per_model ? ` · ${r.runs_per_model} call(s) per model` : ''}{r.input ? ` · ${r.input}` : ''}
              </p>
              <div className="overflow-x-auto">
                <table className="w-full text-[12px]">
                  <thead><tr className="text-left text-text-muted">
                    {r.columns.map((c) => <th key={c} className="py-1 pr-3 whitespace-nowrap">{c}</th>)}</tr></thead>
                  <tbody>{r.rows.map((row) => (
                    <tr key={row.Model} className="border-t border-border/60">
                      {r.columns.map((c) => <td key={c} className="py-1 pr-3 whitespace-nowrap">{row[c]}</td>)}</tr>))}
                  </tbody>
                </table>
              </div>
              {Object.keys(r.errors).length > 0 && (
                <details className="mt-1"><summary className="text-[12px] text-text-muted cursor-pointer">Errors seen</summary>
                  {Object.entries(r.errors).map(([m, e]) => (
                    <p key={m} className="text-[11px] text-text-secondary break-words"><b>{m}:</b> {e}</p>))}
                </details>
              )}
            </div>
          ))}
        </div>
      </div>
    </AppShell>
  );
};

export default ModelComparisonPage;
