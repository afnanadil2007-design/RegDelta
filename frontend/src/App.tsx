import { lazy, Suspense } from "react";
import { Route, Routes } from "react-router-dom";

import { AppShell } from "@/components/AppShell";
import { Skeleton } from "@/components/ui/feedback";
import Ask from "@/pages/Ask";
import AssessmentWorkspace from "@/pages/AssessmentWorkspace";
import Assessments from "@/pages/Assessments";
import CircularDetail from "@/pages/CircularDetail";
import Circulars from "@/pages/Circulars";
import DocumentHistory from "@/pages/DocumentHistory";
import DocumentUpload from "@/pages/DocumentUpload";
import NotFound from "@/pages/NotFound";
import Overview from "@/pages/Overview";
import PointInTime from "@/pages/PointInTime";
import { PolicyDetail, PolicyLibrary } from "@/pages/PolicyLibrary";
import { Actions, ReportPreview, Reports } from "@/pages/Reports";
import Search from "@/pages/Search";
import WorkspaceSettings from "@/pages/WorkspaceSettings";

// The charts library is only needed on the evaluation page.
const Evaluation = lazy(() => import("@/pages/Evaluation"));

export default function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Overview />} />
        <Route path="circulars" element={<Circulars />} />
        <Route path="circulars/:circularId" element={<CircularDetail />} />
        <Route path="documents" element={<Circulars />} />
        <Route path="documents/policies" element={<PolicyLibrary />} />
        <Route path="documents/policies/:policyId" element={<PolicyDetail />} />
        <Route path="documents/upload" element={<DocumentUpload />} />
        <Route path="documents/uploads" element={<DocumentHistory />} />
        <Route path="documents/uploads/:documentId" element={<DocumentUpload />} />
        <Route path="search" element={<Search />} />
        <Route path="ask" element={<Ask />} />
        <Route path="settings" element={<WorkspaceSettings />} />
        <Route path="assessments" element={<Assessments />} />
        <Route path="assessments/:runId" element={<AssessmentWorkspace />} />
        <Route path="reports" element={<Reports />} />
        <Route path="reports/actions" element={<Actions />} />
        <Route path="reports/:runId" element={<ReportPreview />} />
        <Route path="point-in-time" element={<PointInTime />} />
        <Route
          path="evaluation"
          element={
            <Suspense fallback={<Skeleton lines={6} label="the evaluation page" />}>
              <Evaluation />
            </Suspense>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
