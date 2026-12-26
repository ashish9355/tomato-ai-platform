import { Suspense, lazy } from 'react'
import type { ReactNode } from 'react'
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { useAuth } from './auth'
import { Layout } from './components/Layout'
import { ConfirmHost, Toaster } from './components/Overlays'
import { EmptyState, Skeleton } from './components/ui'
import Login from './pages/Login'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const Teams = lazy(() => import('./pages/Teams'))
const TeamDetail = lazy(() => import('./pages/TeamDetail'))
const RoutingPolicies = lazy(() => import('./pages/RoutingPolicies'))
const Providers = lazy(() => import('./pages/Providers'))
const Prompts = lazy(() => import('./pages/Prompts'))
const PromptDetail = lazy(() => import('./pages/PromptDetail'))
const Evals = lazy(() => import('./pages/Evals'))
const EvalDetail = lazy(() => import('./pages/EvalDetail'))
const Traces = lazy(() => import('./pages/Traces'))
const TraceDetail = lazy(() => import('./pages/TraceDetail'))
const Experiments = lazy(() => import('./pages/Experiments'))
const CachePage = lazy(() => import('./pages/Cache'))
const Audit = lazy(() => import('./pages/Audit'))

function RequireAuth({ children }: { children: ReactNode }) {
  const { token, loginRequired } = useAuth()
  const location = useLocation()
  if (loginRequired === null) return <PageFallback />
  if (loginRequired && !token) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
  return <>{children}</>
}

function PageFallback() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-8 w-64" />
      <Skeleton className="h-28" />
      <Skeleton className="h-72" />
    </div>
  )
}

function NotFound() {
  return (
    <EmptyState
      title="Page not found"
      description="The page you are looking for does not exist."
      action={
        <Link className="btn btn-primary" to="/">
          Go to dashboard
        </Link>
      }
    />
  )
}

const page = (el: ReactNode) => <Suspense fallback={<PageFallback />}>{el}</Suspense>

export default function App() {
  return (
    <>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route
          element={
            <RequireAuth>
              <Layout />
            </RequireAuth>
          }
        >
          <Route index element={page(<Dashboard />)} />
          <Route path="teams" element={page(<Teams />)} />
          <Route path="teams/:id" element={page(<TeamDetail />)} />
          <Route path="routes" element={page(<RoutingPolicies />)} />
          <Route path="providers" element={page(<Providers />)} />
          <Route path="prompts" element={page(<Prompts />)} />
          <Route path="prompts/:id" element={page(<PromptDetail />)} />
          <Route path="evals" element={page(<Evals />)} />
          <Route path="evals/:id" element={page(<EvalDetail />)} />
          <Route path="traces" element={page(<Traces />)} />
          <Route path="traces/:id" element={page(<TraceDetail />)} />
          <Route path="experiments" element={page(<Experiments />)} />
          <Route path="cache" element={page(<CachePage />)} />
          <Route path="audit" element={page(<Audit />)} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
      <Toaster />
      <ConfirmHost />
    </>
  )
}
