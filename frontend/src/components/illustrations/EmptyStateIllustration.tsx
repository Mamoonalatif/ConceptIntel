import React from 'react';
import FoxMascot from '../FoxMascot';

/**
 * The fox shown in empty states. It fills whatever box the caller gives it (`w-14 h-14`, `w-28 h-28`, ...).
 *
 * It used to draw the fox at a fixed 150px inside a caller-sized box (often 56px) plus 16px padding, so it spilled
 * far outside the box and covered the text underneath ("No AI review runs yet..."). Now the mascot is 100% of the
 * wrapper, the wrapper has no padding, and a caller that gives no size gets a sensible default.
 */
export const EmptyStateIllustration: React.FC<{ className?: string }> = ({ className = '' }) => {
  const hasSize = /(^|\s)(w|h|size)-\S+/.test(className);
  return (
    <div className={`relative flex shrink-0 items-center justify-center ${hasSize ? '' : 'w-28 h-28'} ${className}`}>
      <FoxMascot pose="supportive" role="student" size="100%" animated={false} />
    </div>
  );
};

export default EmptyStateIllustration;
