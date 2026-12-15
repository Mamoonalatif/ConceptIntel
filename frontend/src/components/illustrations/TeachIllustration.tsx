import React from 'react';
import FoxMascot from '../FoxMascot';

export const TeachIllustration: React.FC<{ className?: string }> = ({ className = '' }) => (
  <div className={`flex flex-col items-center justify-center space-y-3 py-2 ${className}`}>
    {/* Scales with the box the page gives it (never larger than 210px) so it can't spill over its neighbours. */}
    <div className="w-full aspect-square mx-auto" style={{ maxWidth: 210 }}>
      <FoxMascot pose="focused" role="teacher" size="100%" animated={true} />
    </div>
    <div className="bg-surface/95 backdrop-blur-md rounded-2xl px-4 py-2 shadow-sm border border-border flex items-center gap-2">
      <span className="text-lg">👨‍🏫</span>
      <span className="text-xs font-bold text-primary">Teacher Supervised AI</span>
    </div>
  </div>
);

export default TeachIllustration;
