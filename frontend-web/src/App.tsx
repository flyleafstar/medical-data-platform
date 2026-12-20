import React from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { PlatformProvider } from "./context/PlatformContext";
import { AnnotationPage } from "./pages/AnnotationPage";
import { ArchivePage } from "./pages/ArchivePage";
import { DatasetsPage } from "./pages/DatasetsPage";
import { FusionPage } from "./pages/FusionPage";
import { GovernancePage } from "./pages/GovernancePage";
import { IngestionPage } from "./pages/IngestionPage";
import { PrivacyPage } from "./pages/PrivacyPage";
import { QualityPage } from "./pages/QualityPage";
import { SearchPage } from "./pages/SearchPage";
import { SystemPage } from "./pages/SystemPage";

export const App: React.FC = () => {
  return (
    <PlatformProvider>
      <BrowserRouter>
        <Layout>
          <Routes>
            <Route path="/" element={<Navigate to="/ingestion" replace />} />
            <Route path="/ingestion" element={<IngestionPage />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/quality" element={<QualityPage />} />
            <Route path="/governance" element={<GovernancePage />} />
            <Route path="/fusion" element={<FusionPage />} />
            <Route path="/annotation" element={<AnnotationPage />} />
            <Route path="/archive" element={<ArchivePage />} />
            <Route path="/datasets" element={<DatasetsPage />} />
            <Route path="/search" element={<SearchPage />} />
            <Route path="/system" element={<SystemPage />} />
            <Route path="*" element={<Navigate to="/ingestion" replace />} />
          </Routes>
        </Layout>
      </BrowserRouter>
    </PlatformProvider>
  );
};

export default App;
