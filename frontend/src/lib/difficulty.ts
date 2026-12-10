// Difficulty vocabulary shared by every screen that shows or picks a difficulty
// (content library, generator, question bank, study modes, concept games).

/** The three difficulty levels the backend understands (matches backend app/core/difficulty.py). */
export const DIFFICULTIES = ['Easy', 'Medium', 'Hard'] as const;

/** CSS class of the coloured difficulty badge, e.g. 'Hard' -> 'badge-hard' (defaults to medium). */
export const badgeClassFor = (d: string) => `badge-${(d || 'medium').toLowerCase()}`;
