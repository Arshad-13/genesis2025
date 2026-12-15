// src/App.jsx
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AuthProvider } from './contexts/AuthContext';
import ProtectedRoute from './components/ProtectedRoute';
import ErrorBoundary from './components/ErrorBoundary';
import { lazy, Suspense } from 'react';
import Auth from './pages/Auth';
import Home from './pages/Home';

// Protected pages are code-split: each loads (with its chart libraries) only when first visited.
// Home and Auth stay in the main bundle so the first paint needs no extra request.
const Dashboard = lazy(() => import('./pages/Dashboard'));
const MarketPredict = lazy(() => import('./pages/MarketPredict'));
const Reports = lazy(() => import('./pages/Reports'));
const StrategyArena = lazy(() => import('./pages/StrategyArena'));
const SurveillanceDashboard = lazy(() => import('./pages/SurveillanceDashboard'));
const MicrostructureLab = lazy(() => import('./pages/MicrostructureLab'));

const pageFallback = (
  <div style={{ padding: '2rem', color: '#8b949e', fontFamily: 'monospace' }}>Loading…</div>
);

function App() {
  return (
    <ErrorBoundary fallbackMessage="The application encountered an error. Please refresh the page.">
      <BrowserRouter>
        <AuthProvider>
          <Suspense fallback={pageFallback}>
          <Routes>
            {/* Public Routes */}
            <Route path="/auth" element={<Auth />} />
            <Route 
              path="/" 
              element={
                <ErrorBoundary fallbackMessage="Error loading Home page.">
                  <Home />
                </ErrorBoundary>
              } 
            />

            {/* Protected Routes */}
            <Route
              path="/dashboard"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Dashboard.">
                    <Dashboard />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            <Route
              path="/market-predict"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Market Predict page.">
                    <MarketPredict />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            <Route
              path="/reports"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Reports page.">
                    <Reports />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            <Route
              path="/strategy-arena"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Strategy Arena.">
                    <StrategyArena />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            <Route
              path="/surveillance"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Surveillance Dashboard.">
                    <SurveillanceDashboard />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            <Route
              path="/lab"
              element={
                <ProtectedRoute>
                  <ErrorBoundary fallbackMessage="Error loading Microstructure Lab.">
                    <MicrostructureLab />
                  </ErrorBoundary>
                </ProtectedRoute>
              }
            />

            {/* Fallback Route */}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </Suspense>
        </AuthProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}

export default App;