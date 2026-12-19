// Prefetch: start loading a page BEFORE it is clicked. Pointing at (or tabbing to, or touching) any in-app link loads that
// page's code and the one request every course page needs, so by the time the click lands there is little left to wait for.
// A few popular pages are also loaded when the browser is idle after startup. Nothing here changes what a page does.
import api from '../services/http';

type Loader = () => Promise<unknown>;

// Same import() paths as the React.lazy calls in App.tsx, so the bundler fetches each chunk once and reuses it.
const ROUTES: Array<[RegExp, Loader]> = [
  [/^\/teacher\/?$/, () => import('../pages/TeacherDashboard')],
  [/^\/student\/?$/, () => import('../pages/StudentDashboard')],
  [/^\/admin\/?$/, () => import('../pages/AdminDashboard')],
  [/^\/course\/\d+\/schedule\/?$/, () => import('../pages/CourseSchedule')],
  [/^\/course\/\d+\/graph\/?$/, () => import('../pages/KnowledgeGraph')],
  [/^\/course\/\d+\/?$/, () => import('../pages/CourseDetail')],
  [/^\/content-studio/, () => import('../pages/ContentStudioPage')],
  [/^\/content\/\d+\/\d+/, () => import('../pages/ContentViewerPage')],
  [/^\/program-coordinator/, () => import('../pages/ProgramCoordinatorDashboard')],
  [/^\/course-coordinator/, () => import('../pages/CourseCoordinatorDashboard')],
  [/^\/lecture-notes\//, () => import('../pages/LectureNoteViewerPage')],
  [/^\/calendar/, () => import('../pages/CalendarPage')],
  [/^\/assistant/, () => import('../pages/AssistantPage')],
  [/^\/analytics/, () => import('../pages/AnalyticsDashboard')],
  [/^\/settings/, () => import('../pages/SettingsPage')],
  [/^\/profile/, () => import('../pages/ProfilePage')],
  [/^\/rubric-templates/, () => import('../pages/RubricTemplatesPage')],
];

const done = new Set<string>();

/** Loads the code (and, for a course page, its course record) for an in-app path. Safe to call repeatedly. */
export function prefetchPath(path: string) {
  if (done.has(path)) return;
  done.add(path);
  const hit = ROUTES.find(([re]) => re.test(path));
  if (hit) hit[1]().catch(() => done.delete(path));
  const course = path.match(/^\/course\/(\d+)\/?$/);
  if (course) api.get(`/courses/${course[1]}`).catch(() => undefined); // lands in the GET cache that the page reads
}

const pathFromEvent = (e: Event): string | null => {
  const a = (e.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
  if (!a || a.target === '_blank' || a.origin !== window.location.origin) return null;
  return a.pathname;
};

let installed = false;
/** Call once at startup. */
export function installPrefetch() {
  if (installed) return;
  installed = true;
  const on = (e: Event) => { const p = pathFromEvent(e); if (p) prefetchPath(p); };
  document.addEventListener('pointerover', on, { passive: true });
  document.addEventListener('focusin', on, { passive: true });
  document.addEventListener('touchstart', on, { passive: true });
  // After startup, quietly load the pages people open most.
  const idle = (window as any).requestIdleCallback || ((fn: () => void) => setTimeout(fn, 2500));
  idle(() => ['/content-studio', '/calendar', '/analytics'].forEach(prefetchPath));
}
