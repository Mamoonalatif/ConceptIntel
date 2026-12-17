// Teacher dashboard: lists the teacher's courses as cards (join code, theme colour, link
// to manage), shows summary stats and provides a modal to create a new course from the
// predefined catalog with live form validation.
import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { courseService } from '../services/api';
import { apiErrorMessage } from '../lib/apiError';
import { AppShell, type NavItem } from '../components/AppShell';
import { TodayTeachingWidget } from '../components/TodayTeachingWidget';
import { EmptyStateIllustration } from '../components/illustrations';
import { CourseFilterBar, filterCourses, NO_COURSE_FILTERS, type CourseFilters } from '../components/CourseFilterBar';
import { SearchableSelect } from '../components/SearchableSelect';
import { COURSE_THEME_PALETTE, getCourseBannerClass } from '../lib/courseTheme';
import { useAutoRefresh } from '../hooks/useAutoRefresh';
import {
  Plus, BookOpen, Hash, Users, ArrowRight, ShieldCheck,
  Star, RefreshCw, X, HelpCircle, BarChart3, Network, GraduationCap, FileText,
  Check, Link as LinkIcon
} from 'lucide-react';

// A course the teacher owns, as returned by the API.
interface Course {
  id: number;
  name: string;
  code: string;
  semester: string;
  enrollment_code: string;
  max_students: number | null;
  status: string;
  prerequisite_course_id: number | null;
  catalog_id: number | null;
  description: string | null;
  enrollment_start: string | null;
  enrollment_end: string | null;
  start_date: string | null;
  end_date: string | null;
  theme_color: string | null;
}

// A predefined catalog course that a new course instance is based on.
interface CatalogEntry {
  id: number;
  name: string;
  code: string;
  prerequisite_catalog_id: number | null;
}

// Description length limits (in words) enforced by the create-course form.
// wordCount counts whitespace-separated words; todayStr gives today's date as YYYY-MM-DD.
const DESCRIPTION_MIN_WORDS = 5;
const DESCRIPTION_MAX_WORDS = 250;
const wordCount = (text: string) => (text.trim() ? text.trim().split(/\s+/).length : 0);
const todayStr = () => new Date().toISOString().slice(0, 10);

// Main page component.
const TeacherDashboard: React.FC = () => {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [copiedCourseId, setCopiedCourseId] = useState<number | null>(null);

  const [courses, setCourses] = useState<Course[]>([]);
  const [courseFilters, setCourseFilters] = useState<CourseFilters>(NO_COURSE_FILTERS);
  const visibleCourses = filterCourses(courses, courseFilters);
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [showModal, setShowModal] = useState(false);
  const [catalogId, setCatalogId] = useState<string>('');
  const [semester, setSemester] = useState('Semester 2');
  const [description, setDescription] = useState('');
  const [enrollmentStart, setEnrollmentStart] = useState('');
  const [enrollmentEnd, setEnrollmentEnd] = useState('');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [maxStudents, setMaxStudents] = useState<string>('');
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  // Loads this teacher's courses; 'silent' is used by auto-refresh (no spinner/error).
  const fetchCourses = async (silent = false) => {
    try {
      if (!silent) setLoading(true);
      const data = await courseService.getTeacherCourses();
      setCourses(data);
    } catch {
      if (!silent) setError('Failed to fetch courses. Verify API connection.');
    } finally {
      if (!silent) setLoading(false);
    }
  };

  // Loads the catalog used by the course-creation dropdown.
  const fetchCatalog = async () => {
    try {
      const data = await courseService.getCatalog();
      setCatalog(data);
    } catch {
      setError('Failed to fetch course catalog. Verify API connection.');
    }
  };

  // Load courses and catalog once on mount.
  useEffect(() => {
    fetchCourses();
    fetchCatalog();
  }, []);

  // Live-updates without a manual refresh (e.g. a course's file-processing status
  // or graph_status changing in the background).
  useAutoRefresh(() => fetchCourses(true));

  // Clear every field of the create-course form.
  const resetForm = () => {
    setCatalogId('');
    setSemester('Semester 2');
    setDescription('');
    setEnrollmentStart('');
    setEnrollmentEnd('');
    setStartDate('');
    setEndDate('');
    setMaxStudents('');
    setFormError('');
  };

  // Catalog entry picked in the form and its prerequisite (shown read-only).
  const selectedCatalogEntry = catalog.find(c => c.id === parseInt(catalogId));
  const prerequisiteEntry = selectedCatalogEntry?.prerequisite_catalog_id
    ? catalog.find(c => c.id === selectedCatalogEntry.prerequisite_catalog_id)
    : null;

  // Per-field, live-computed validation - recalculated every render from current
  // field values, so each message appears the moment the relevant field changes
  // rather than only after clicking Create Course.
  const today = todayStr();
  const descWordCount = wordCount(description);
  const descriptionError = description && (descWordCount < DESCRIPTION_MIN_WORDS || descWordCount > DESCRIPTION_MAX_WORDS)
    ? `Description must be between ${DESCRIPTION_MIN_WORDS} and ${DESCRIPTION_MAX_WORDS} words.`
    : '';
  const enrollmentStartError = enrollmentStart && enrollmentStart < today
    ? 'Enrollment start must not be in the past.'
    : '';
  const enrollmentEndError = enrollmentEnd && enrollmentStart && enrollmentStart >= enrollmentEnd
    ? 'Enrollment end must be after enrollment start.'
    : enrollmentEnd && startDate && enrollmentEnd > startDate
    ? 'Enrollment end must be on or before the course start date.'
    : '';
  const startDateError = startDate && startDate < today
    ? 'Course start date must not be in the past.'
    : '';
  const endDateError = endDate && startDate && endDate <= startDate
    ? 'Course end date must be after the course start date.'
    : '';

  const hasFieldErrors = Boolean(descriptionError || enrollmentStartError || enrollmentEndError || startDateError || endDateError);

  // Submit handler for the create-course form: runs final checks, calls the API, then
  // closes the modal and reloads the list.
  const handleCreateCourse = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setFormError('');

    if (!catalogId) {
      setFormError('Please select a course from the catalog.');
      return;
    }
    if (!enrollmentStart || !enrollmentEnd || !startDate || !endDate) {
      setFormError('All dates are required.');
      return;
    }
    if (hasFieldErrors) {
      setFormError('Fix the errors below before creating the course.');
      return;
    }

    setSubmitting(true);
    try {
      await courseService.create({
        catalog_id: parseInt(catalogId),
        semester,
        description,
        enrollment_start: enrollmentStart,
        enrollment_end: enrollmentEnd,
        start_date: startDate,
        end_date: endDate,
        max_students: maxStudents ? parseInt(maxStudents) : undefined,
      });
      resetForm();
      setShowModal(false);
      fetchCourses();
    } catch (err: any) {
      setError(apiErrorMessage(err, 'Failed to create course'));
    } finally {
      setSubmitting(false);
    }
  };

  // Number of courses currently open for enrolment (for the stats card).
  const totalOpen = courses.filter(c => c.status.toLowerCase() === 'open').length;

  // Copy a shareable student join URL to the clipboard and flash a 'Copied' state for 2s.
  const copyJoinLink = (courseId: number, code: string) => {
    const link = `${window.location.origin}/join/${code}`;
    navigator.clipboard.writeText(link).then(() => {
      setCopiedCourseId(courseId);
      setTimeout(() => setCopiedCourseId(null), 2000);
    });
  };

  // Change a course's banner colour.
  const handleSetThemeColor = (courseId: number, themeColor: string) => {
    // Optimistic - recolors instantly on click, not after the network round trip.
    const previous = courses.find((c) => c.id === courseId)?.theme_color ?? null;
    setCourses((prev) => prev.map((c) => (c.id === courseId ? { ...c, theme_color: themeColor } : c)));
    courseService.update(courseId, { theme_color: themeColor }).catch(() => {
      setCourses((prev) => prev.map((c) => (c.id === courseId ? { ...c, theme_color: previous } : c)));
    });
  };

  // Sidebar navigation entries for the app shell.
  const navItems: NavItem[] = [
    { key: 'courses', label: 'My Courses', icon: BookOpen, active: true },
    // Coordinator authority is additive on top of the teacher role - if this
    // teacher has been given one, surface a link to that panel too.
    ...(user?.is_program_coordinator
      ? [{ key: 'program-coordinator', label: 'Program Coordinator Panel', icon: ShieldCheck, onClick: () => navigate('/program-coordinator') }]
      : []),
    ...(user?.is_course_coordinator
      ? [{ key: 'course-coordinator', label: 'Course Coordinator Panel', icon: ShieldCheck, onClick: () => navigate('/course-coordinator') }]
      : []),
  ];

  return (
    <AppShell
      roleLabel="Teacher Portal"
      logoIcon={BookOpen}
      navItems={navItems}
      headerActions={
        <button
          id="create-course-btn"
          onClick={() => setShowModal(true)}
          className="btn-primary"
          title="Create a new class"
        >
          <Plus className="w-4 h-4" />
          Create Course
        </button>
      }
    >
        {/* Welcome + Stats Row */}
        <div className="grid grid-cols-1 lg:grid-cols-4 gap-6 mb-8">
          {/* Welcome */}
          <div className="lg:col-span-2 glass-panel rounded-2xl p-6 border border-border shadow-card animate-fade-up flex items-center justify-between gap-4">
            <div>
              <p className="text-sm text-text-muted font-medium">Welcome back,</p>
              <h2 className="text-2xl font-extrabold text-text-primary flex items-center gap-2 mt-0.5">
                {user?.full_name} <Star className="w-5 h-5 text-amber-400" />
              </h2>
              <p className="text-text-secondary text-sm mt-2">
                Manage courses, build concept graphs, and track student progress.
              </p>
            </div>
          </div>

          {/* Stat: Total Courses */}
          <div className="glass-panel rounded-2xl p-6 border border-border shadow-card animate-fade-up" style={{ animationDelay: '0.05s' }}>
            <div className="flex items-center gap-3 mb-1">
              <div className="stat-icon-bg bg-primary-muted">
                <BarChart3 className="w-5 h-5 text-primary" />
              </div>
              <div>
                <p className="text-xs text-text-muted font-medium uppercase tracking-wider">Courses</p>
                <p className="text-2xl font-extrabold text-text-primary">{courses.length}</p>
              </div>
            </div>
            <p className="text-xs text-text-muted">{totalOpen} active / open</p>
          </div>

          {/* Stat: Graphs Built */}
          <div className="glass-panel rounded-2xl p-6 border border-border shadow-card animate-fade-up" style={{ animationDelay: '0.1s' }}>
            <div className="flex items-center gap-3 mb-1">
              <div className="stat-icon-bg bg-secondary-muted">
                <Network className="w-5 h-5 text-secondary" />
              </div>
              <div>
                <p className="text-xs text-text-muted font-medium uppercase tracking-wider">Concept Graphs</p>
                <p className="text-2xl font-extrabold text-text-primary">{courses.length}</p>
              </div>
            </div>
            <p className="text-xs text-text-muted">One per course</p>
          </div>
        </div>

        {/* Error Banner */}
        {error && (
          <div className="bg-red-50 border border-red-200 text-red-600 dark:bg-red-500/10 dark:border-red-500/30 dark:text-red-400 rounded-xl p-4 flex items-center gap-3 mb-6 text-sm animate-fade-in">
            <X className="w-5 h-5 cursor-pointer shrink-0" onClick={() => setError('')} />
            <span>{error}</span>
          </div>
        )}

        {/* Courses Grid */}
        {loading ? (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {[1, 2, 3].map((i) => (
              <div key={i} className="glass-panel rounded-2xl p-6 h-64 border border-border">
                <div className="flex justify-between mb-4">
                  <div className="shimmer-loader h-6 w-20 rounded-lg" />
                  <div className="shimmer-loader h-5 w-14 rounded-full" />
                </div>
                <div className="shimmer-loader h-6 rounded-lg w-3/4 mb-3" />
                <div className="shimmer-loader h-4 rounded-lg w-1/2 mb-2" />
                <div className="shimmer-loader h-4 rounded-lg w-2/3" />
              </div>
            ))}
          </div>
        ) : courses.length === 0 ? (
          <div className="text-center max-w-md mx-auto mt-16 animate-fade-up">
            <EmptyStateIllustration className="w-32 h-32 mx-auto mb-4" />
            <h3 className="text-lg font-bold text-text-primary mb-1.5">No classes yet</h3>
            <p className="text-text-secondary mb-6 text-sm">
              Create your first class to start uploading materials and inviting students.
            </p>
            <button
              onClick={() => setShowModal(true)}
              className="btn-primary"
            >
              <Plus className="w-4 h-4" />
              Create Class
            </button>
          </div>
        ) : (
          <div>
            <TodayTeachingWidget role="teacher" courses={courses.map((c) => ({ id: c.id, name: c.name }))} />
            <div className="flex items-center justify-between mb-5">
              <h3 className="text-base font-bold text-text-primary flex items-center gap-2">
                <GraduationCap className="w-4 h-4 text-primary" />
                Your Courses
              </h3>
              <span className="text-xs text-text-muted">{courses.length} total</span>
            </div>

            {courses.length > 1 && (
              <CourseFilterBar items={courses} value={courseFilters} onChange={setCourseFilters} shown={visibleCourses.length} />
            )}
            {courses.length > 0 && visibleCourses.length === 0 && (
              <div className="text-sm text-text-muted py-6 text-center">No course matches these filters.</div>
            )}
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
              {visibleCourses.map((course, i) => {
                const prereqCourse = courses.find(c => c.id === course.prerequisite_course_id);
                return (
                  <div
                    key={course.id}
                    id={`course-card-${course.id}`}
                    className="group glass-panel-interactive rounded-2xl overflow-hidden border border-border/40 animate-fade-up transition-all cursor-pointer"
                    style={{ animationDelay: `${i * 0.05}s` }}
                    onClick={() => navigate(`/course/${course.id}`)}
                  >
                    {/* Classroom-style banner */}
                    <div className={`relative h-28 px-5 pt-4 pb-8 bg-gradient-to-br ${getCourseBannerClass(course)}`}>
                      <div className="flex items-center justify-between">
                        <span className="bg-white/20 backdrop-blur-sm text-white text-[12px] font-bold px-2.5 py-1 rounded-lg flex items-center gap-1">
                          <Hash className="w-3 h-3" />
                          {course.code || 'NO-CODE'}
                        </span>
                        <span className={`text-[12px] font-bold px-2.5 py-1 rounded-full ${
                          course.status.toLowerCase() === 'open'
                            ? 'bg-white/90 text-emerald-700'
                            : 'bg-white/90 text-amber-700'
                        }`}>
                          {course.status}
                        </span>
                      </div>
                      <h3 className="text-white font-bold text-lg leading-snug line-clamp-2 mt-2 drop-shadow-sm">
                        {course.name}
                      </h3>
                      <p className="text-white/80 text-xs mt-0.5">{course.semester}</p>

                      {/* Theme color picker - Classroom lets you customize a class's banner color */}
                      <div
                        className="absolute top-2 right-2 flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity bg-black/20 backdrop-blur-sm rounded-full px-1.5 py-1"
                        onClick={(e) => e.stopPropagation()}
                      >
                        {Object.keys(COURSE_THEME_PALETTE).map((key) => (
                          <button
                            key={key}
                            onClick={() => handleSetThemeColor(course.id, key)}
                            className={`w-3.5 h-3.5 rounded-full bg-gradient-to-br ${COURSE_THEME_PALETTE[key]} ${
                              course.theme_color === key ? 'ring-2 ring-white' : ''
                            }`}
                            title={key}
                          />
                        ))}
                      </div>

                      {/* Overlapping avatar */}
                      <div className="absolute -bottom-5 right-4 w-11 h-11 rounded-full bg-surface p-0.5 shadow-md">
                        <div className="w-full h-full rounded-full bg-primary-muted flex items-center justify-center">
                          <GraduationCap className="w-5 h-5 text-primary" />
                        </div>
                      </div>
                    </div>

                    {/* Body — lean, quick-glance only */}
                    <div className="pt-7 px-5 pb-5">
                      <div className="flex items-center gap-4 text-xs text-text-secondary mb-4">
                        <span className="flex items-center gap-1.5">
                          <Users className="w-3.5 h-3.5 text-text-muted" />
                          {course.max_students ? `Max ${course.max_students}` : 'No limit'}
                        </span>
                        {prereqCourse && (
                          <span className="flex items-center gap-1.5 truncate">
                            <ShieldCheck className="w-3.5 h-3.5 text-primary shrink-0" />
                            <span className="text-primary font-medium truncate">{prereqCourse.name}</span>
                          </span>
                        )}
                      </div>

                      <div className="border-t border-border pt-3.5 flex items-center justify-between gap-2">
                        <div>
                          <p className="text-[11px] text-text-muted uppercase tracking-wider font-medium">Join Code</p>
                          <p className="text-sm font-mono font-extrabold text-text-primary tracking-widest bg-background border border-border px-2 py-0.5 rounded-lg mt-0.5 select-all">
                            {course.enrollment_code}
                          </p>
                        </div>
                        <div className="flex items-center gap-3 shrink-0">
                          <button
                            onClick={(e) => { e.stopPropagation(); copyJoinLink(course.id, course.enrollment_code); }}
                            className="flex items-center gap-1 text-xs font-bold text-text-secondary hover:text-primary transition-all"
                            title="Copy a shareable join link for students"
                          >
                            {copiedCourseId === course.id ? (
                              <><Check className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" /> Copied</>
                            ) : (
                              <><LinkIcon className="w-3.5 h-3.5" /> Copy Link</>
                            )}
                          </button>
                          <button
                            id={`manage-course-${course.id}`}
                            onClick={(e) => { e.stopPropagation(); navigate(`/course/${course.id}`); }}
                            className="flex items-center gap-1.5 text-xs font-bold text-primary hover:text-primary-hover transition-all"
                          >
                            <span>Manage</span>
                            <ArrowRight className="w-4 h-4 group-hover:translate-x-0.5 transition-transform" />
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

      {/* Create Course Modal */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/20 backdrop-blur-sm" onClick={(e) => e.target === e.currentTarget && setShowModal(false)}>
          <div className="w-full max-w-lg bg-surface rounded-2xl shadow-hover border border-border overflow-hidden animate-fade-up max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between px-6 py-4 border-b border-border bg-background">
              <div className="flex items-center gap-2">
                <div className="w-8 h-8 bg-primary-muted rounded-lg flex items-center justify-center">
                  <Plus className="w-4 h-4 text-primary" />
                </div>
                <h3 className="text-base font-bold text-text-primary">Create New Course</h3>
              </div>
              <button onClick={() => setShowModal(false)} className="text-text-muted hover:text-text-primary p-1 rounded-lg hover:bg-background transition-all">
                <X className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleCreateCourse} className="p-6 space-y-4">
              {formError && (
                <div className="bg-red-50 border border-red-200 text-red-600 dark:bg-red-500/10 dark:border-red-500/30 dark:text-red-400 rounded-xl p-3 text-sm">
                  {formError}
                </div>
              )}

              <div>
                <label className="block text-sm font-semibold text-text-secondary mb-1.5">Course *</label>
                <SearchableSelect
                  required
                  value={catalogId}
                  onChange={setCatalogId}
                  placeholder="Select a predefined course..."
                  options={catalog.map((c) => ({ value: String(c.id), label: `${c.name} (${c.code})` }))}
                />
              </div>

              {selectedCatalogEntry && (
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-semibold text-text-secondary mb-1.5">Course Code</label>
                    <input type="text" disabled className="input-light bg-background text-text-muted" value={selectedCatalogEntry.code} readOnly />
                  </div>
                  <div>
                    <label className="block text-sm font-semibold text-text-secondary mb-1.5 flex items-center gap-1">
                      Prerequisite <HelpCircle className="w-3.5 h-3.5 text-text-muted" />
                    </label>
                    <p className="input-light bg-background text-text-muted flex items-center">
                      {prerequisiteEntry ? `Prerequisite: ${prerequisiteEntry.name}` : 'No prerequisite'}
                    </p>
                  </div>
                </div>
              )}

              <div>
                <label className="block text-sm font-semibold text-text-secondary mb-1.5">Semester *</label>
                <input
                  type="text"
                  required
                  placeholder="e.g. Semester 2"
                  className="input-light"
                  value={semester}
                  onChange={(e) => setSemester(e.target.value)}
                />
              </div>

              <div>
                <label className="block text-sm font-semibold text-text-secondary mb-1.5 flex items-center justify-between">
                  <span className="flex items-center gap-1"><FileText className="w-3.5 h-3.5" /> Description *</span>
                  <span className={`text-xs font-normal ${descriptionError ? 'text-rose-500 dark:text-rose-400' : 'text-emerald-600 dark:text-emerald-400'}`}>
                    {descWordCount}/{DESCRIPTION_MAX_WORDS} words
                  </span>
                </label>
                <textarea
                  required
                  rows={4}
                  placeholder={`Briefly describe this course (${DESCRIPTION_MIN_WORDS}-${DESCRIPTION_MAX_WORDS} words)`}
                  className={`input-light resize-none ${descriptionError ? 'input-error' : ''}`}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
                {descriptionError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{descriptionError}</p>}
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-semibold text-text-secondary mb-1.5">Enrollment Start *</label>
                  <input
                    type="date"
                    required
                    className={`input-light ${enrollmentStartError ? 'input-error' : ''}`}
                    value={enrollmentStart}
                    onChange={(e) => setEnrollmentStart(e.target.value)}
                  />
                  {enrollmentStartError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{enrollmentStartError}</p>}
                </div>
                <div>
                  <label className="block text-sm font-semibold text-text-secondary mb-1.5">Enrollment End *</label>
                  <input
                    type="date"
                    required
                    className={`input-light ${enrollmentEndError ? 'input-error' : ''}`}
                    value={enrollmentEnd}
                    onChange={(e) => setEnrollmentEnd(e.target.value)}
                  />
                  {enrollmentEndError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{enrollmentEndError}</p>}
                </div>
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-semibold text-text-secondary mb-1.5">Course Start *</label>
                  <input
                    type="date"
                    required
                    className={`input-light ${startDateError ? 'input-error' : ''}`}
                    value={startDate}
                    onChange={(e) => setStartDate(e.target.value)}
                  />
                  {startDateError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{startDateError}</p>}
                </div>
                <div>
                  <label className="block text-sm font-semibold text-text-secondary mb-1.5">Course End *</label>
                  <input
                    type="date"
                    required
                    className={`input-light ${endDateError ? 'input-error' : ''}`}
                    value={endDate}
                    onChange={(e) => setEndDate(e.target.value)}
                  />
                  {endDateError && <p className="text-xs text-red-600 dark:text-red-400 mt-1.5">{endDateError}</p>}
                </div>
              </div>

              <div>
                <label className="block text-sm font-semibold text-text-secondary mb-1.5">Max Capacity (optional)</label>
                <input
                  type="number"
                  min="1"
                  max="500"
                  placeholder="No limit"
                  className="input-light"
                  value={maxStudents}
                  onChange={(e) => setMaxStudents(e.target.value)}
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-4 border-t border-border">
                <button type="button" onClick={() => setShowModal(false)} className="btn-ghost">Cancel</button>
                <button
                  type="submit"
                  id="create-course-submit"
                  disabled={submitting}
                  className="btn-primary disabled:opacity-60"
                >
                  {submitting ? (
                    <><RefreshCw className="w-4 h-4 animate-spin" /> Creating...</>
                  ) : (
                    <><Plus className="w-4 h-4" /> Create Course</>
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </AppShell>
  );
};

export default TeacherDashboard;
