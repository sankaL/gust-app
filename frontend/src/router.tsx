import { lazy, type ComponentType } from 'react'
import { createBrowserRouter } from 'react-router-dom'

import { LoginRoute } from './routes/LoginRoute'
import { ManageGroupsRoute } from './routes/ManageGroupsRoute'
import { RootRoute } from './routes/RootRoute'

function lazyRoute<T extends ComponentType>(loader: () => Promise<T>) {
  return lazy(async () => ({ default: await loader() }))
}

const AppShell = lazyRoute(() => import('./components/AppShell').then((module) => module.AppShell))
const CaptureRoute = lazyRoute(() =>
  import('./routes/CaptureRoute').then((module) => module.CaptureRoute)
)
const TasksRoute = lazyRoute(() => import('./routes/TasksRoute').then((module) => module.TasksRoute))
const CompletedTasksRoute = lazyRoute(() =>
  import('./routes/CompletedTasksRoute').then((module) => module.CompletedTasksRoute)
)
const TaskDetailRoute = lazyRoute(() =>
  import('./routes/TaskDetailRoute').then((module) => module.TaskDetailRoute)
)
const SettingsRoute = lazyRoute(() =>
  import('./routes/SettingsRoute').then((module) => module.SettingsRoute)
)
export const router = createBrowserRouter([
  {
    path: '/',
    element: <RootRoute />,
  },
  {
    path: '/login',
    element: <LoginRoute />
  },
  {
    path: '/',
    element: <AppShell />,
    children: [
      {
        path: 'capture',
        element: <CaptureRoute />
      },
      {
        path: 'tasks',
        element: <TasksRoute />
      },
      {
        path: 'tasks/completed',
        element: <CompletedTasksRoute />
      },
      {
        path: 'tasks/groups',
        element: <ManageGroupsRoute />
      },
      {
        path: 'tasks/:taskId',
        element: <TaskDetailRoute />
      },
      {
        path: 'settings',
        element: <SettingsRoute />
      }
    ]
  },
  ...(import.meta.env.MODE === 'ios' ? [] : [{
    path: '/desktop/*',
    lazy: () => import('./desktopRoutes').then((module) => ({ Component: module.DesktopRoutes })),
  }])
])
