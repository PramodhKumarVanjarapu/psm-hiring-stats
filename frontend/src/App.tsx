import { Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "./auth";
import { Layout } from "./components/Layout";
import { Loading } from "./components/ui";
import { TrackerLayout } from "./interviews/common";
import { ActiveFunnelPage, HiringDrivePage, HiringDrivesPage, TrackerStudentPage, TrackerStudentsPage } from "./interviews/records";
import { DailyInterviewsPage } from "./interviews/reports";
import { CompaniesPage, CompanyPage } from "./pages/Companies";
import { ConflictsPage } from "./pages/Conflicts";
import { JobPage } from "./pages/Job";
import { JobsPage } from "./pages/Jobs";
import { LoginPage } from "./pages/Login";
import { NewAnalysisPage } from "./pages/NewAnalysis";
import { OverviewPage } from "./pages/Overview";
import { ResumeShortlistingPage } from "./pages/ResumeShortlisting";
import { SettingsPage } from "./pages/Settings";
import { StudentPage } from "./pages/Student";
import { StudentsPage } from "./pages/Students";

export function App() {
  const { user, ready, can } = useAuth();
  if (!ready) return <div className="p-8"><Loading /></div>;
  if (!user) return <LoginPage />;
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<OverviewPage />} />
        <Route path="analyses/new" element={can("editor") ? <NewAnalysisPage /> : <Navigate to="/" />} />
        <Route path="analyses/:id" element={<NewAnalysisPage />} />
        <Route path="jobs" element={<JobsPage />} />
        <Route path="jobs/:jobId" element={<JobPage />} />
        <Route path="resume-shortlisting" element={<ResumeShortlistingPage />} />
        <Route path="resume-shortlisting/:id" element={<ResumeShortlistingPage />} />
        <Route path="companies" element={<CompaniesPage />} />
        <Route path="companies/:name" element={<CompanyPage />} />
        <Route path="students" element={<StudentsPage />} />
        <Route path="students/:id" element={<StudentPage />} />
        <Route path="interviews" element={<TrackerLayout />}>
          <Route index element={<DailyInterviewsPage />} />
          <Route path="students" element={<TrackerStudentsPage />} />
          <Route path="students/:sid" element={<TrackerStudentPage />} />
          <Route path="funnel" element={<ActiveFunnelPage />} />
          <Route path="drives" element={<HiringDrivesPage />} />
          <Route path="drives/:jid" element={<HiringDrivePage />} />
        </Route>
        <Route path="conflicts" element={<ConflictsPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/" />} />
      </Route>
    </Routes>
  );
}
