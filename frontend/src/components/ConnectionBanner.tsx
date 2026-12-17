// A calm, app-wide notice shown while the server can't be reached (no internet, server off, database unreachable).
// Pages keep working and show whatever data they already have; the banner clears itself on the next good response.
import React, { useEffect, useState } from 'react';
import { WifiOff } from 'lucide-react';
import { isConnectionDown } from '../services/http';

export const ConnectionBanner: React.FC = () => {
  const [down, setDown] = useState(isConnectionDown());
  useEffect(() => {
    const update = () => setDown(isConnectionDown());
    window.addEventListener('conceptintel:connection', update);
    return () => window.removeEventListener('conceptintel:connection', update);
  }, []);
  if (!down) return null;
  return (
    <div role="alert" className="mb-4 flex items-start justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-[13px] text-amber-800">
      <span className="flex items-start gap-2">
        <WifiOff className="w-4 h-4 mt-0.5 shrink-0" />
        <span>
          <b>Can&apos;t reach the server right now.</b> Check your internet connection. Some pages may look empty or out of date
          until it is back - your work is not lost, and this message goes away on its own.
        </span>
      </span>
      <button type="button" onClick={() => window.location.reload()}
        className="shrink-0 font-semibold underline hover:text-amber-900">Retry</button>
    </div>
  );
};
