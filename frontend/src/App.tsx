// Root component: sets up providers (React Query, Auth) and defines every route,
// with guards that enforce login and role/authority access.
import React from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate, useParams } from 'react-router-dom';
import { AuthProvider, useAuth } from './context/AuthContext';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ErrorBoundary } from './components/ErrorBoundary';

// Pages
import { LandingPage } from './pages/LandingPage';
import { AboutPage } from './pages/AboutPage';
import Login from './pages/Login';
import Register from './pages/Register';
const RubricTemplatesPage = React.lazy(() => import('./pages/RubricTemplatesPage'));
const ForgotPassword = React.lazy(() => import('./pages/ForgotPassword'));
const ResetPassword = React.lazy(() => import('./pages/ResetPassword'));
const VerifyEmail = React.lazy(() => import('./pages/VerifyEmail'));
const RequestTeacherAccess = React.lazy(() => import('./pages/RequestTeacherAccess'));
const TeacherDashboard = React.lazy(() => import('./pages/TeacherDashboard'));
const StudentDashboard = React.lazy(() => import('./pages/StudentDashboard'));
const AdminDashboard = React.lazy(() => import('./pages/AdminDashboard'));
const ModelComparisonPage = React.lazy(() => import('./pages/ModelComparisonPage'));
const ProgramCoordinatorDashboard = React.lazy(() => import('./pages/ProgramCoordinatorDashboard'));
const CourseCoordinatorDashboard = React.lazy(() => import('./pages/CourseCoordinatorDashboard'));
const CourseDetail = React.lazy(() => import('./pages/CourseDetail'));
const KnowledgeGraph = React.lazy(() => import('./pages/KnowledgeGraph'));
const StudentConceptMap = React.lazy(() => import('./components/StudentConceptMap').then((m) => ({ default: m.StudentConceptMap })));
const CourseSchedule = React.lazy(() => import('./pages/CourseSchedule'));
const JoinCourse = React.lazy(() => import('./pages/JoinCourse'));
const ProfilePage = React.lazy(() => import('./pages/ProfilePage'));
const CalendarPage = React.lazy(() => import('./pages/CalendarPage'));
const AssistantPage = React.lazy(() => import('./pages/AssistantPage'));
const SettingsPage = React.lazy(() => import('./pages/SettingsPage'));
const AnalyticsDashboard = React.lazy(() => import('./pages/AnalyticsDashboard'));
const ContentStudioPage = React.lazy(() => import('./pages/ContentStudioPage'));
const GamePlayerPage = React.lazy(() => import('./pages/GamePlayerPage'));
const LectureNoteViewerPage = React.lazy(() => import('./pages/LectureNoteViewerPage'));
const ContentViewerPage = React.lazy(() => import('./pages/ContentViewerPage'));
import NotFoundPage from './pages/NotFoundPage';
import { FoxSpinner } from './components/FoxSpinner';
import { defaultDashboardFor } from './lib/roleNav';
import { installPrefetch } from './lib/prefetch';

installPrefetch(); // load a page's code as soon as a link to it is pointed at

// Shared React Query client (server-state cache) for the whole app.
const queryClient = new QueryClient();

// Additive coordinator permissions a teacher account can hold.
type Authority = 'program_coordinator' | 'course_coordinator';

// True if the user holds the given coordinator authority (admins hold all).
const hasAuthority = (user: { role: string; is_program_coordinator: boolean; is_course_coordinator: boolean }, authority: Authority) => {
  if (user.role === 'admin') return true; // admin always has every coordinator authority too
  return authority === 'program_coordinator' ? user.is_program_coordinator : user.is_course_coordinator;
};

// Route wrapper to check if user is authenticated.
// Flow: wait for session load -> require token -> wait for user -> check role/authority,
// redirecting to login or the user's own dashboard when a check fails.
const PrivateRoute: React.FC<{
  children: React.ReactElement;
  requiredRole?: 'teacher' | 'student' | 'admin';
  requiredAuthority?: Authority; // additive coordinator authority, independent of requiredRole
}> = ({ children, requiredRole, requiredAuthority }) => {
  const { user, token, isLoading } = useAuth();

  if (isLoading) {
    return (
      <div className="min-h-screen bg-background flex flex-col items-center justify-center gap-3">
        <FoxSpinner className="w-12 h-12" label="Authenticating session..." />
      </div>
    );
  }

  if (!token) {
    return <Navigate to="/login" replace />;
  }

  // token is set but the /auth/me fetch it triggered hasn't resolved yet - render
  // nothing (rather than the protected page with a null user) until it does, so a
  // requiredRole/requiredAuthority check below never runs against a user that just
  // hasn't loaded yet. Skipping this used to let the wrong dashboard render for a
  // moment right after login, before the redirect below caught up.
  if (!user) {
    return (
      <div className="min-h-screen bg-background flex flex-col items-center justify-center gap-3">
        <FoxSpinner className="w-12 h-12" label="Authenticating session..." />
      </div>
    );
  }

  if (requiredRole && user.role !== requiredRole) {
    return <Navigate to={defaultDashboardFor(user.role)} replace />;
  }

  if (requiredAuthority && !hasAuthority(user, requiredAuthority)) {
    return <Navigate to={defaultDashboardFor(user.role)} replace />;
  }

  return children;
};

// Route wrapper for guest pages (login/register): logged-in users are redirected to their dashboard.
const GuestRoute: React.FC<{ children: React.ReactElement }> = ({ children }) => {
  const { user, token, isLoading } = useAuth();

  if (isLoading) {
    return null; // Silent load
  }

  if (token && user) {
    return <Navigate to={defaultDashboardFor(user.role)} replace />;
  }

  return children;
};

// Declares the router and all routes (public, shared, and role-protected).
const AppContent: React.FC = () => {
  return (
    <Router>
      <ErrorBoundary>
      <Routes>
        {/* Public Guest Routes */}
        <Route path="/" element={<LandingPage />} />
        <Route path="/about" element={<AboutPage />} />
        <Route path="/login" element={<GuestRoute><Login /></GuestRoute>} />
        <Route path="/register" element={<GuestRoute><Register /></GuestRoute>} />
        <Route path="/forgot-password" element={<GuestRoute><ForgotPassword /></GuestRoute>} />
        <Route path="/reset-password" element={<GuestRoute><ResetPassword /></GuestRoute>} />
        <Route path="/verify-email" element={<GuestRoute><VerifyEmail /></GuestRoute>} />
        <Route path="/request-teacher-access" element={<RequestTeacherAccess />} />
        <Route path="/join/:code" element={<JoinCourse />} />

        {/* Shared Profile Page (all authenticated roles) */}
        <Route
          path="/profile"
          element={
            <PrivateRoute>
              <ProfilePage />
            </PrivateRoute>
          }
        />

        {/* Shared global destinations (all authenticated roles) */}
        <Route
          path="/calendar"
          element={
            <PrivateRoute>
              <CalendarPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/assistant"
          element={
            <PrivateRoute>
              <AssistantPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/settings"
          element={
            <PrivateRoute>
              <SettingsPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/analytics"
          element={
            <PrivateRoute>
              <AnalyticsDashboard />
            </PrivateRoute>
          }
        />
        <Route
          path="/rubric-templates"
          element={
            <PrivateRoute>
              <RubricTemplatesPage />
            </PrivateRoute>
          }
        />
        {/* Content Studio - generating/reviewing AI study material and concept games.
            Open to every signed-in role: it renders as an authoring surface for
            teachers and a read-only library plus game launcher for students. */}
        <Route
          path="/content-studio"
          element={
            <PrivateRoute>
              <ContentStudioPage />
            </PrivateRoute>
          }
        />
        {/* Full-screen view of one generated item, opened in its own tab from the
            library. A real route rather than a modal so it can be bookmarked, shared
            and printed. */}
        <Route
          path="/lecture-notes/:courseId/:noteId"
          element={
            <PrivateRoute>
              <LectureNoteViewerPage />
            </PrivateRoute>
          }
        />
        <Route
          path="/content/:courseId/:contentId"
          element={
            <PrivateRoute>
              <ContentViewerPage />
            </PrivateRoute>
          }
        />
        {/* Full-screen host for one generated game, opened in its own tab. The
            untrusted LLM-authored markup is mounted in a sandboxed iframe here rather
            than being navigated to directly - see GamePlayerPage for why a blob: URL
            would not be safe. */}
        <Route
          path="/game/:gameId"
          element={
            <PrivateRoute>
              <GamePlayerPage />
            </PrivateRoute>
          }
        />

        {/* Teacher Protected Dashboard */}
        <Route
          path="/teacher"
          element={
            <PrivateRoute requiredRole="teacher">
              <TeacherDashboard />
            </PrivateRoute>
          }
        />

        {/* Student Protected Dashboard */}
        <Route
          path="/student"
          element={
            <PrivateRoute requiredRole="student">
              <StudentDashboard />
            </PrivateRoute>
          }
        />

        {/* Admin Protected Dashboard */}
        <Route
          path="/admin"
          element={
            <PrivateRoute requiredRole="admin">
              <AdminDashboard />
            </PrivateRoute>
          }
        />
        <Route
          path="/admin/model-comparison"
          element={
            <PrivateRoute requiredRole="admin">
              <ModelComparisonPage />
            </PrivateRoute>
          }
        />

        {/* Program Coordinator Protected Dashboard - an additive authority on a
            teacher account (or admin), not a separate base role */}
        <Route
          path="/program-coordinator"
          element={
            <PrivateRoute requiredAuthority="program_coordinator">
              <ProgramCoordinatorDashboard />
            </PrivateRoute>
          }
        />

        {/* Course Coordinator Protected Dashboard - same additive-authority pattern */}
        <Route
          path="/course-coordinator"
          element={
            <PrivateRoute requiredAuthority="course_coordinator">
              <CourseCoordinatorDashboard />
            </PrivateRoute>
          }
        />

        {/* Shared Course Viewer */}
        <Route 
          path="/course/:courseId" 
          element={
            <PrivateRoute>
              <CourseDetail />
            </PrivateRoute>
          } 
        />

        {/* Shared Concept Graph Canvas */}
        <Route
          path="/course/:courseId/graph"
          element={
            <PrivateRoute>
              <GraphRoute />
            </PrivateRoute>
          }
        />

        {/* Course Schedule/Outline Preview */}
        <Route
          path="/course/:courseId/schedule"
          element={
            <PrivateRoute>
              <CourseSchedule />
            </PrivateRoute>
          }
        />

        {/* Catch-all */}
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
      </ErrorBoundary>
    </Router>
  );
};

// App root: wraps the routes in the query-cache and auth providers.
const App: React.FC = () => {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <AppContent />
      </AuthProvider>
    </QueryClientProvider>
  );
};

// Teachers get the full editable graph; students get their read-only mastery map.
const GraphRoute: React.FC = () => {
  const { user } = useAuth();
  const { courseId } = useParams<{ courseId: string }>();
  if (user?.role === 'student') return <StudentConceptMap courseId={Number(courseId)} />;
  return <KnowledgeGraph />;
};

export default App;
